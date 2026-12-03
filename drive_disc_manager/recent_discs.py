"""Read the newest visible discs under the current warehouse filter."""
from time import sleep, time

from .disc_probe import SelectionUnconfirmed, read_selected
from .manual_equip import guarded_grid
from .scan_copies import scroll_thumb, viewport_stamp
from .stat_reading import checked_values, format_stats
from .warehouse import warehouse_header
from .warehouse_sort import newest_first


def leave_disc_detail(scanner, guard):
    from one_dragon.base.geometry.point import Point
    from .upgrade_ui import back_button, tokens
    # The previous preview can leave the material picker open. Back out of
    # recognized disc screens only, leaving any selected materials unspent.
    visited = set()
    for _ in range(2):
        guard()
        shot = scanner.screenshot()
        if shot is None or shot.shape[:2] != (1080, 1920) or warehouse_header(scanner.ctx.ocr, shot)[0]:
            return
        words = tokens(scanner.ctx.ocr, shot)
        back = back_button(words, shot)
        if not back or back in visited:
            return
        visited.add(back)
        guard()
        if not scanner.ctx.controller.click(Point(*back)):
            raise ValueError('驱动盘页面没有关闭')
        sleep(.7)


def read_front_row(scanner, total, guard, count, *, previous=None, exact=False, confirm=True):
    """Read the newest `count` discs by place, newest first; exact allows any count up to the whole warehouse.

    Three rows are read per screen and the list advances two, so each screen's first row must match discs
    already read before anything new is kept: equal-looking discs stay separate places. The bottom row is
    read only on the last screen, because clicking it scrolls the game's list on its own.
    confirm=False takes one panel reading per disc instead of two equal ones.
    """
    from one_dragon.base.geometry.point import Point
    from .warehouse_seats import COLUMNS, ROWS, SCREEN

    if type(count) is not int or not 1 <= count <= (max(total, 1) if exact else 9):
        raise ValueError('超出一次可读取的盘位数量')
    if total == 0:
        return []
    old = previous or {}
    baseline = old.get('warehouseCount')
    gain = max(0, total - baseline) if type(baseline) is int else 0
    initial = min(total, max(count, gain))
    anchor = [d.get('fingerprint') for d in old.get('discs', [])[:3]]
    if len(anchor) < 2 or not all(anchor) or len(set(anchor)) != len(anchor):
        anchor = []
    limit = min(total, initial + SCREEN) if anchor else initial
    if not newest_first(scanner, total, guard):
        raise ValueError('这次没能确认哪一端是最新的盘')

    def frame():
        guard()
        shot = scanner.screenshot()
        if shot is None or shot.shape[:2] != (1080, 1920) or warehouse_header(scanner.ctx.ocr, shot) != ('驱动仓库', total):
            raise ValueError('仓库画面或盘数已变化')
        return shot

    def read_card(grid, shot, point, center, col):
        options = {'require_controls': False} if exact else {}
        for attempt in range(2):
            if not grid.ctx.controller.click(center):
                raise ValueError('没能选中当前盘位')
            grid.ctx.controller.mouse_move(Point(40, 182))
            sleep(.35)
            grid._stable_screenshot()
            try:
                return read_selected(scanner, total, guard, target=center, confirm=confirm, **options)
            except SelectionUnconfirmed:
                if attempt:
                    raise
                current = frame()
                before = viewport_stamp(shot, col, current_thumb) if total > SCREEN else None
                if ((total > SCREEN and (before is None or viewport_stamp(current, col) != before)) or
                        not any(abs(hit.x-point.x) < 20 and abs(hit.y-point.y) < 20
                                for hit in grid._detect_points(current))):
                    raise

    with guarded_grid(scanner.drive_disk_scanner, guard) as grid:
        grid.ctx.controller.scroll(-120, grid._scroll_list_center())
        sleep(.5)
        discs = []
        start = 0
        last_start = max(0, ((total-1)//COLUMNS - ROWS + 1)*COLUMNS)
        thumb = None
        while len(discs) < limit:
            shot = frame()
            current_thumb = scroll_thumb(shot) if total > SCREEN else None
            if total > SCREEN and (current_thumb is None or (not discs and current_thumb[1] > 7)
                                   or (thumb is not None and current_thumb[1] <= thumb[1])):
                raise ValueError(f'仓库滚动位置未确认，已核对 {len(discs)} 张')
            thumb = current_thumb
            points = grid._detect_points(shot)
            if not points:
                raise ValueError('没读到当前筛选下的盘位')
            rows, _ = grid._resolve_grid(points)
            first_screen = not discs
            # The game can recenter a selected edge card. Whole reviews advance one row
            # at a time so the middle rows still overlap without clicking the top edge.
            advance = 2 if confirm else 1
            skip = COLUMNS if not confirm and not first_screen else 0
            starts = [0] if first_screen else [i for i in range(start+COLUMNS, start+advance*COLUMNS+1, COLUMNS)
                                               if i+skip < len(discs) and i <= last_start]
            seen = []
            for row in range(skip//COLUMNS, min(len(rows), ROWS)):
                line = rows[row]
                for col, point in enumerate(line[:COLUMNS]):
                    offset = row*COLUMNS + col
                    if (offset != skip + len(seen) or point is None
                            or abs(point.x - (167 + 135*col)) >= 20
                            or not any(abs(hit.x-point.x) < 20 and abs(hit.y-point.y) < 20 for hit in points)):
                        break
                    center = Point(167 + 135*col, 275 + 174*row if first_screen else point.y - 44)
                    try:
                        disc = read_card(grid, shot, point, center, col)
                    except ValueError as exc:
                        raise ValueError(f'已核对 {len(discs)} 张 · {exc}') from exc
                    if not checked_values(disc, 1):
                        raise ValueError(f'已核对 {len(discs)} 张 · 当前盘词条没读清')
                    seen.append(disc)
                    starts = [i for i in starts if i+offset >= len(discs)
                              or disc['fingerprint'] == discs[i+offset]['fingerprint']]
                    if not starts:
                        raise ValueError(f'仓库翻页后重叠盘位对不上，已核对 {len(discs)} 张')
                    if len(starts) != 1 or starts[0]+skip+len(seen) < len(discs):
                        continue
                    start = starts[0]
                    # Read the bottom row only when the list cannot advance further.
                    for item in seen[len(discs)-start-skip:]:
                        discs.append(item)
                        if (anchor and len(discs) >= initial and len(discs)-len(anchor) >= gain
                                and [d['fingerprint'] for d in discs[-len(anchor):]] == anchor):
                            return discs[:max(initial, len(discs)-len(anchor))]
                        if len(discs) >= limit:
                            if anchor:
                                raise ValueError('连续旧盘未对上，请核对仓库或更新国服库存')
                            return discs
                if skip+len(seen) != (row+1)*COLUMNS or (row == ROWS-2 and start < last_start):
                    break
            if len(starts) != 1 or skip+len(seen) != (SCREEN-COLUMNS if start < last_start else SCREEN):
                raise ValueError(f'仓库盘位未读齐，已核对 {len(discs)} 张')
            grid.ctx.controller.scroll(advance, grid._scroll_list_center())
            sleep(.55)
        return discs


def verify_new_discs(scanner, guard, previous, current, names):
    """Verify the acquisition-order prefix against the new UIDs before publishing."""
    from .inventory_comparison import attribute_key
    from .store import equipment_keys

    if not previous:
        return None
    old_ids = {disc['id'] for disc in previous}
    wanted = [disc for disc in current if disc['id'] not in old_ids]
    if not wanted:
        return []
    count = len(wanted)
    # CN normalization orders the inventory by increasing UID.
    if current[-count:] != wanted:
        raise ValueError('新增盘不在获得顺序的最前面，请复核库存')
    observed = read_front_row(scanner, len(current), guard, count, exact=True)
    if len(observed) != count:
        raise ValueError(f'新增 {count} 张，增量 OCR 只读清 {len(observed)} 张')
    reverse = equipment_keys(names)
    for pos, (actual, expected) in enumerate(zip(observed, reversed(wanted)), 1):
        if (attribute_key(actual, 1, names, reverse) != attribute_key(expected, 1, names, reverse)
                or actual.get('observedValues') != expected.get('observedValues')):
            raise ValueError(f'增量 OCR 第 {pos} 张盘与国服库存不符')
    return [disc['id'] for disc in reversed(wanted)]


def daily_read(app, pinned, wiki):
    from .scanner_status import scanner_status
    from .store import read, save
    from .warehouse import enter_warehouse

    ctx = app.ctx
    def guard():
        if ctx.current_instance_idx != app.account or not ctx.run_context.is_context_running:
            raise ValueError('任务已停止或账号已切换')
        if not ctx.controller.game_win.is_win_active:
            raise ValueError('游戏窗口已失去焦点')

    guard()
    ready, reason = scanner_status(ctx, app.account)
    if not ready:
        raise ValueError(reason)
    scanner = ctx.run_context.get_application('inventory_scan', app.account, app.group)
    scanner._ensure_screen_areas()
    started = time()
    leave_disc_detail(scanner, guard)
    total = enter_warehouse(scanner, guard)
    previous = read(app.root/'recent-discs.json', {})
    if previous.get('status') != 'verified' or str(previous.get('account')) != str(app.account):
        previous = {'warehouseCount': read(app.root/'scan-observations.json', {}).get('total')}
    discs = read_front_row(scanner, total, guard, 3, previous=previous)
    guard()
    record = dict(account=app.account, started=started, finished=time(), status='verified',
                  warehouseCount=total, discs=discs, rules=pinned[1].get('version'))
    record['rows'] = describe(app.root, record, read(wiki, {}), pinned=pinned)
    guard()
    save(app.root/'recent-discs.json', record)
    return len(discs)


def describe(root, record, wiki, *, pinned=None):
    from .disc_trace import probe_trace
    from .potential import saved_comparison
    from .store import config, equipment_names, known_agents, read
    cfg, rules = pinned[:2] if pinned else (config(root), read(root/'rules.json', {}))
    names = equipment_names(wiki) | cfg.get('aliases', {})
    agents = known_agents(root)
    comparison = saved_comparison(root, cfg, rules)
    observations = {} if comparison else read(root/'scan-observations.json', {})
    rows = []
    for disc in record['discs']:
        row, _ = probe_trace(dict(status='verified', disc=disc), cfg, rules, wiki, agents, comparison=comparison)
        notes = row['reasons'] + row['explanation'] + row['review']
        rows.append(dict(name=names.get(row['set'], row['set']), slot=row['slot'], level=row['level'],
                         main=format_stats(row['observedValues']['main']), subs=format_stats(row['observedValues']['subs']),
                         suggestion=row.get('probeAdvice', '待比较同类盘'),
                         advice='、'.join(dict.fromkeys(notes)) or '留盘要和仓库里的同类盘比较'))
        if comparison:
            rows[-1]['basis'] = comparison[1]
        elif row.get('trialUse') and observations:
            reference = observed_peer(row, observations, names)
            if reference:
                rows[-1]['reference'] = reference
    return rows


def observed_peer(row, observations, names):
    """Pick an example from a past scan for display. Keep quota decisions in the planner."""
    from datetime import datetime
    from .store import equipment_key, equipment_keys
    reverse = equipment_keys(names)
    use = row['trialUse']
    best_score = 0
    best = None
    for disc in observations.get('rows', []):
        if (disc.get('observedGrade') != 'S' or disc.get('rarity') != 'S' or disc.get('ownerState') != 'bag'
                or disc.get('location') or disc.get('markState') != 'unmarked' or disc.get('lockState') != 'unlocked'
                or str(disc.get('slotKey')) != row['slot'] or disc.get('mainStatKey') != row['main']
                or equipment_key(disc['setKey'], names, reverse) != row['set']):
            continue
        if not isinstance(disc.get('substats'), list):
            continue
        try:
            values = checked_values(disc, 1)
        except (TypeError, KeyError):
            continue
        if not values or (disc['level'], values) == (row['level'], row['observedValues']):
            continue
        score = sum(s['upgrades'] for s in disc['substats'] if s['key'] in use['stats'])
        if score > best_score:
            best, best_score = disc, score
    if best is None:
        return None
    subs = {k:v for k,v in best['observedValues']['subs'].items() if k in use['stats']}
    stamp = datetime.fromtimestamp(observations['at']).strftime('%m-%d')
    return f"{stamp} 扫到的同类盘 +{best['level']} · {format_stats(subs)}（{use['purpose']}有效 {best_score} 档，这张 {use['rolls']} 档）"
