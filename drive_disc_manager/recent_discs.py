"""Read the newest visible discs under the current warehouse filter."""
from time import sleep, time

from .disc_probe import SelectionUnconfirmed, read_selected
from .scan_copies import scroll_thumb, viewport_stamp
from .scanner_ocr.adapter import guarded
from .stat_reading import checked_values, format_stats
from .store import digest
from .warehouse import warehouse_header
from .warehouse_sort import newest_first


class ResumeMismatch(ValueError):
    """The warehouse no longer shows what a saved whole review read: start over."""


class ReferenceMismatch(ValueError):
    """The ordered network inventory cannot confirm newly read positions."""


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


def read_front_row(scanner, total, guard, count, *, previous=None, exact=False, confirm=True, resume=None,
                   progress=None, reference=None, require_controls=None):
    """Read the newest `count` discs by place, newest first; exact allows any count up to the whole warehouse.

    Three rows are read per screen and the list advances two, so each screen's first row must match discs
    already read before anything new is kept: equal-looking discs stay separate places. The bottom row is
    read only on the last screen, because clicking it scrolls the game's list on its own.
    confirm=False takes one panel reading per disc instead of two equal ones.

    A whole review (exact, confirm=False) reports each finished screen to progress(discs, start, thumb): every
    disc read so far, the place index of the screen's top row and its scrollbar thumb. resume=dict(discs,
    start, thumb) is one such report. It continues from that screen only after the top row of the warehouse
    and the screen's two middle rows read exactly as saved, observed values and lock/mark state included;
    anything else raises ResumeMismatch. Scroll counts alone never place the saved screen.
    A reference is an independently verified, acquisition-ordered inventory. With one, each new
    position must match that inventory, so the overlap need not be read again on every screen.
    A selection-border failure discards only the current screen's partial readings and re-anchors one fresh
    viewport. This covers the native grid recentering an edge card without turning 45 good cards into a resume
    token; a repeated failure stops the read.
    """
    from one_dragon.base.geometry.point import Point
    from .warehouse_seats import COLUMNS, ROWS, SCREEN

    if type(count) is not int or not 1 <= count <= (max(total, 1) if exact else 9):
        raise ValueError('超出一次可读取的盘位数量')
    if total == 0:
        return []
    if reference is not None and (confirm or not exact or count != total or previous is not None):
        raise ValueError('盘位对照只能用于整仓核对')
    old = previous or {}
    baseline = old.get('warehouseCount')
    gain = max(0, total - baseline) if type(baseline) is int else 0
    initial = min(total, max(count, gain))
    anchor = [d.get('fingerprint') for d in old.get('discs', [])[:3]]
    if len(anchor) < 2 or not all(anchor) or len(set(anchor)) != len(anchor):
        anchor = []
    limit = min(total, initial + SCREEN) if anchor else initial
    last_start = max(0, ((total-1)//COLUMNS - ROWS + 1)*COLUMNS)
    # The game can recenter a selected edge card. Whole reviews advance one row
    # at a time so the middle rows still overlap without clicking the top edge.
    advance = 2 if confirm else 1
    if resume is not None:
        saved, resume_start = resume['discs'], resume['start']
        if (confirm or not exact or total <= SCREEN or type(resume_start) is not int or resume_start % COLUMNS
                or not 0 <= resume_start <= last_start
                or len(saved) != (total if resume_start == last_start else resume_start + SCREEN - COLUMNS)):
            raise ResumeMismatch('全仓复核断点与当前仓库盘数对不上')
    if not newest_first(scanner, total, guard):
        raise ValueError('这次没能确认哪一端是最新的盘')

    # Only reuse an OCR answer when the entire banner is pixel-identical.
    header_pixels = header_result = None
    controls = {}
    def header(ocr, shot):
        from numpy import array_equal
        nonlocal header_pixels, header_result
        pixels = shot[:200, :1250]
        if header_pixels is None or not array_equal(pixels, header_pixels):
            header_result = warehouse_header(ocr, shot)
            header_pixels = pixels.copy()
        return header_result

    read_header = warehouse_header if confirm else header

    def frame():
        guard()
        shot = scanner.screenshot()
        if (shot is None or shot.shape[:2] != (1080, 1920)
                or read_header(scanner.ctx.ocr, shot) != ('驱动仓库', total)):
            raise ValueError('仓库画面或盘数已变化')
        return shot

    def read_card(grid, shot, point, center, col):
        options = {'require_controls':not exact if require_controls is None else require_controls}
        for attempt in range(2):
            if not grid.click(center):
                raise ValueError('没能选中当前盘位')
            grid.move(Point(40, 182))
            sleep(.35)
            settled = grid.settle()
            if not confirm:
                options.update(frame=settled, header=header, controls=controls)
            try:
                return read_selected(scanner, total, guard, target=center, confirm=confirm, **options)
            except SelectionUnconfirmed:
                if attempt:
                    raise
                current = frame()
                before = viewport_stamp(shot, col, current_thumb) if total > SCREEN else None
                if ((total > SCREEN and (before is None or viewport_stamp(current, col) != before)) or
                        not any(abs(hit.x-point.x) < 20 and abs(hit.y-point.y) < 20
                                for hit in grid.detect(current))):
                    raise

    def reread(grid, shot, row, top):
        # One saved row read again in place: a card differing twice means this is not the saved screen.
        points = grid.detect(shot)
        line = (grid.fit(points) if points else [])[row:row+1]
        for col in range(COLUMNS):
            place = resume_start*(not top) + row*COLUMNS + col
            point = line[0][col] if line and col < len(line[0]) else None
            if (point is None or abs(point.x - (167 + 135*col)) >= 20
                    or not any(abs(hit.x-point.x) < 20 and abs(hit.y-point.y) < 20 for hit in points)):
                raise ResumeMismatch(f'断点页第 {place+1} 位盘不在原处')
            center = Point(167 + 135*col, 275 + 174*row if top else point.y - 44)
            if all(digest(read_card(grid, shot, point, center, col)) != digest(saved[place]) for _ in range(2)):
                raise ResumeMismatch(f'第 {place+1} 位盘面与全仓复核断点不符')

    with guarded(scanner, guard) as grid:
        grid.scroll(-120)
        sleep(.5)
        discs = []
        start = 0
        thumb = None
        if resume is not None:
            shot = frame()
            current_thumb = scroll_thumb(shot)
            if current_thumb is None or current_thumb[1] > 7:
                raise ValueError('仓库滚动位置未确认，没能核对全仓复核断点')
            reread(grid, shot, 0, True)
            # Single wheel steps, then the scrollbar thumb says how far the list really went.
            steps = resume_start // COLUMNS
            for _ in range(steps):
                guard()
                grid.scroll(1)
                sleep(.3)
            want = resume['thumb'][1]
            row_px = (want - current_thumb[1]) / steps if steps else 1
            if row_px <= 0:
                raise ResumeMismatch('全仓复核断点的滚动位置对不上')
            for attempt in range(6):
                shot = frame()
                current_thumb = scroll_thumb(shot)
                if current_thumb is None:
                    raise ResumeMismatch('没能确认全仓复核断点页的滚动位置')
                gap = (want - current_thumb[1]) / row_px
                if abs(gap) < .5:
                    break
                if attempt == 5:
                    raise ResumeMismatch('没能回到全仓复核断点所在页')
                for _ in range(max(1, round(abs(gap)))):
                    guard()
                    grid.scroll(1 if gap > 0 else -1)
                    sleep(.55)
            for row in (1, 2):
                reread(grid, shot, row, not resume_start)
            discs, start, thumb = list(saved), resume_start, current_thumb
            if len(discs) < total:
                grid.scroll(advance)
                sleep(.55)
        restarted = False
        while len(discs) < limit:
            screen_start, screen_count = start, len(discs)
            shot = frame()
            current_thumb = scroll_thumb(shot) if total > SCREEN else None
            if total > SCREEN and (current_thumb is None or (not discs and current_thumb[1] > 7)
                                   or (thumb is not None and not restarted and current_thumb[1] <= thumb[1])):
                raise ValueError(f'仓库滚动位置未确认，已核对 {len(discs)} 张')
            thumb = current_thumb
            points = grid.detect(shot)
            if not points:
                raise ValueError('没读到当前筛选下的盘位')
            rows = grid.fit(points)
            first_screen = not discs
            skip = 0 if first_screen or confirm else COLUMNS * (1 if reference is None else 2)
            starts = [0] if first_screen else [i for i in range(start+COLUMNS, start+advance*COLUMNS+1, COLUMNS)
                                               if i+skip < len(discs) + (reference is not None) and i <= last_start]
            seen = []
            restart = False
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
                    except SelectionUnconfirmed as exc:
                        start = screen_start
                        del discs[screen_count:]
                        if restarted:
                            raise ValueError(f'已核对 {len(discs)} 张 · 当前盘选中框连续未读清') from exc
                        restarted = restart = True
                        break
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
                    if reference is not None and not reference(starts[0]+offset, disc):
                        raise ReferenceMismatch(f'第 {starts[0]+offset+1} 位盘与国服获得顺序不一致')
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
                            if progress:
                                progress(discs, start, thumb)
                            return discs
                if restart:
                    break
                if skip+len(seen) != (row+1)*COLUMNS or (row == ROWS-2 and start < last_start):
                    break
            if restart:
                continue
            if len(starts) != 1 or skip+len(seen) != (SCREEN-COLUMNS if start < last_start else SCREEN):
                raise ValueError(f'仓库盘位未读齐，已核对 {len(discs)} 张')
            if progress:
                progress(discs, start, thumb)
            restarted = False
            grid.scroll(advance)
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


def _daily_read(app, pinned, wiki, previous=None, *, strict=False):
    from .daily_stock import alignment_issue, plan, record as keep_new
    from .scanner_data import open_scanner
    from .scanner_ocr.adapter import scanner_status
    from .store import equipment_names, read, save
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
    scanner = open_scanner(ctx, app.account, app.group)
    started = time()
    leave_disc_detail(scanner, guard)
    dictionary = read(wiki, {})
    names = equipment_names(dictionary) | pinned[0].get('aliases', {})
    total = enter_warehouse(scanner, guard)
    cfg = pinned[0]
    stock = plan(app.root, cfg, total, previous=previous)
    observed = None
    if stock and not stock.get('error'):
        # Read the middle rows on scrolled pages so selecting a clipped edge card cannot move the list.
        observed = read_front_row(scanner, total, guard, stock['count'], exact=True, confirm=False, require_controls=True)
        discs = observed[:max(stock['gain'], min(3, total))]
    else:
        if strict and stock:
            discs = []
        else:
            recent = read(app.root/'recent-discs.json', {})
            if recent.get('status') != 'verified' or str(recent.get('account')) != str(app.account):
                recent = {'warehouseCount':read(app.root/'scan-observations.json', {}).get('total')}
            discs = read_front_row(scanner, total, guard, 3, previous=recent)
    guard()
    if strict and stock and (stock['gain'] < 0 or not stock.get('error')):
        issue = alignment_issue(stock, observed or [], names)
        if issue:
            # Start at the newest end again. A single bad OCR frame is not an inventory conflict.
            retry_total = enter_warehouse(scanner, guard)
            if retry_total != total:
                raise ValueError('增量复读期间仓库数量变化，请重新整理')
            if not stock.get('error'):
                observed = read_front_row(scanner, total, guard, stock['count'], exact=True,
                                          confirm=False, require_controls=True)
                discs = observed[:max(stock['gain'], min(3, total))]
            guard()
            confirmed_issue = alignment_issue(stock, observed or [], names)
            if confirmed_issue == issue:
                from .cn_export import InventoryConflict
                keep_new(app.root, stock, observed or [], names, time())
                raise InventoryConflict(f'增量重新定位复读仍无法核实 · {issue}')
            if confirmed_issue:
                raise ValueError(f'两次增量复读结果不同 · {confirmed_issue}')
    if stock:
        keep_new(app.root, stock, observed or [], names, time())
    recent = dict(account=app.account, started=started, finished=time(), status='verified',
                  warehouseCount=total, discs=discs, rules=pinned[1].get('version'))
    recent['rows'] = describe(app.root, recent, dictionary, pinned=pinned)
    guard()
    save(app.root/'recent-discs.json', recent)
    return len(discs), stock


def daily_read(app, pinned, wiki):
    """Keep the original latest-disc / preview-only caller contract."""
    return _daily_read(app, pinned, wiki)[0]


def collect_daily_working(app, pinned, wiki, cn_ranks, previous=None):
    """Read the live prefix and anchors, then return an executable whole snapshot and its ranks.

    previous may refresh any local anchors from valid old-round receipts. Zero growth is a real anchor check;
    a shrink, equal-count displacement, unknown controls or stale proof raises instead of returning the CN base.
    """
    from .daily_stock import current, working_inventory
    from .store import read

    _, stock = _daily_read(app, pinned, wiki, previous=previous, strict=True)
    result = working_inventory(app.root, stock['cn'], cn_ranks) if stock else None
    if result is None:
        cn = stock['cn'] if stock else read(app.root/'cn-inventory.json', {})
        state = current(app.root, cn)
        reason = state.get('stalled') if state else None
        raise ValueError(reason or '本次新旧库存合计、可信顺序或三个旧盘锚点未完成核对')
    return result


def collect_dismantle(app, pinned, wiki, cn, cn_ranks, previous, previous_ranks, selected_uids, batch):
    """Verify one native batch's surviving anchors at their compressed ranks, then return the rebased working.

    A completed batch replays idempotently. An unreadable frame leaves the previous snapshot available for a
    fresh read of the already-submitted batch. A confirmed disagreement stalls this CN generation.
    """
    from .daily_stock import ANCHORS, current, plan_dismantle, record_dismantle, working_inventory
    from .scanner_data import open_scanner
    from .scanner_ocr.adapter import scanner_status
    from .store import equipment_names, read
    from .uid_reposition import UidRepositionFailed, uid_reader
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
    scanner = open_scanner(ctx, app.account, app.group)
    leave_disc_detail(scanner, guard)
    total = enter_warehouse(scanner, guard)
    proof = plan_dismantle(app.root, cn, cn_ranks, previous, previous_ranks, selected_uids, total, batch)
    names = equipment_names(read(wiki, {})) | pinned[0].get('aliases', {})
    if proof.get('error'):
        record_dismantle(app.root, proof, {}, names, time())
        raise ValueError(proof['error'])
    if not proof.get('already'):
        observed = {}
        sides = {anchor['uid']:[] for anchor in proof['anchors']}
        for side in proof['sides']:
            for uid in side:
                sides[uid].append(side)
        last_unreadable = None
        with uid_reader(scanner, total, guard, names) as locate:
            for anchor in proof['anchors']:
                uid = anchor['uid']
                if all(sum(neighbor in observed for neighbor in side) >= min(ANCHORS, len(side)) for side in sides[uid]):
                    continue
                try:
                    _, sample = locate(uid, anchor['rank'], anchor['disc'])
                except UidRepositionFailed as exc:
                    last_unreadable = exc
                    guard()
                    continue
                observed[anchor['uid']] = dict(rank=anchor['rank'], disc=sample)
        guard()
        if last_unreadable and any(sum(uid in observed for uid in side) < min(ANCHORS, len(side))
                                   for side in proof['sides']):
            raise last_unreadable
        if not record_dismantle(app.root, proof, observed, names, time()):
            state = current(app.root, cn)
            raise ValueError((state or {}).get('stalled') or '拆解存活锚点未通过')
    result = working_inventory(app.root, cn, cn_ranks)
    if result is None:
        raise ValueError('拆解后的库存、批号或排名尚未完成核实')
    return result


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
