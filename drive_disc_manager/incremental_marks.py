"""Daily CN marking. The export names the targets, the warehouse verifies every action."""
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path
from time import time_ns

from .inventory_comparison import attribute_key, bind_observations, execution_plan
from .store import InventoryUnavailable, digest, equipment_keys, fingerprint, read, save


FILE = 'mark-checkpoint.json'
INSPECT_PROGRESS = 'mark-inspect-progress.json'


def intent(row):
    # A newly assigned team or a change in a spare quota can affect an old UID.
    reasons = set(row['reasons'])
    if row['decision'] == '保留' and len(reasons) > 1:
        reasons.discard('游戏内已锁定')  # Applying our own lock does not change the keep decision.
    return digest([row['decision'], sorted(reasons), sorted(row['review']),
                   row.get('checkForDiscard', False), row.get('markConflict', False),
                   row['decision'] != '保留' and row.get('managedSpareLock'),
                   row.get('manualUnlock'), row.get('manualKeep')])


def attributes(disc):
    # Legacy suit spellings give another digest: such a disc is read again, never inherited.
    return digest([fingerprint(disc), disc.get('location'), disc.get('observedValues')])


def continued(root, baseline, exported):
    """The checkpoint facts this export may build on, or None for a first pass.

    A weekly calibration writes each login to its own file. That file continues the checkpoint only
    when the warehouse verified it for this account after the checkpoint, and some disc is unchanged.
    worklist still compares every disc on its own."""
    facts = baseline.get('facts')
    if baseline.get('version') != 1 or baseline.get('account') != root.name or not facts:
        return None
    if baseline.get('file') == exported['exportFile']:
        return facts
    login = exported.get('verifiedLogin')
    if (not isinstance(login, dict) or login.get('account') != root.name
            or type(login.get('started')) not in (int, float) or login['started'] * 1e9 <= baseline['finished']
            or exported['exportWrittenNs'] <= baseline['finished']):
        return None
    if not any(facts.get(d['id'], {}).get('attributes') == attributes(d) for d in exported['discs']):
        return None
    return facts


def already_processed(root, baseline, exported):
    if baseline.get('version') == 2:
        from .single_pass import finished_export
        return finished_export(root, baseline, exported)
    from .disc_order import trusted_ranks
    return (baseline.get('version') == 1 and baseline.get('account') == root.name and bool(baseline.get('facts'))
            and baseline.get('file') == exported.get('exportFile')
            and exported['exportWrittenNs'] <= baseline['finished'] and trusted_ranks(root, exported) is None)


def check_file(exported):
    from .cn_export import same_export
    path = Path(exported['exportFile'])
    if not same_export(path, path.stat(), exported) or exported['exportWrittenNs'] > time_ns():
        raise ValueError('国服仓库导出已变化，请重新整理')


def checkpoint(root, exported, planned, view, report, marker):
    check_file(exported)
    if view.get('exportInventory') != digest(exported) or planned['inventory'] != view['exportInventory']:
        raise ValueError('国服仓库与本次整理记录不匹配')
    rows = {r['exportUid']:r for r in report['discs']}
    goals = {r['exportUid']:intent(r) for r in planned['discs']}
    facts = {}
    from .loadout import fielded_profiles
    from .store import config
    cfg = config(root)
    if digest(cfg) != report['configuration']:
        raise ValueError('留盘设置已变化，请重新整理')
    fielded = fielded_profiles(cfg, cfg['fieldProfile']) if not planned.get('triageOnly') and cfg.get('fieldProfile') else []
    equipped = {uid for p in fielded for uid in planned['assignments'][p['name']]['ids']}
    wearers = {planned['previewBindings'][p['name']] for p in fielded}
    for item in view['discs']:
        uid = item['id']
        fp = rows[uid]['fp']
        disc = dict(item)
        if not rows[uid]['ambiguous']:
            if fp in marker.confirmed_locks:
                disc['lock'] = marker.confirmed_locks[fp]
                disc['lockState'] = 'locked' if disc['lock'] else 'unlocked'
            if marker.observed.get(fp) in ('marked', 'unmarked'):
                disc['markState'] = marker.observed[fp]
                disc['trash'] = disc['markState'] == 'marked'
        after = rows[uid]
        if marker.observed.get(fp) == 'marked' and not after['ambiguous']:
            after = dict(after, decision='已弃置', reasons=['游戏已标记弃置'], review=[], managedSpareLock=False)
        facts[uid] = dict(disc=disc, action=intent(after), goal=goals[uid])
        if uid in equipped or (disc.get('location') and disc['location'] in wearers):
            facts[uid]['recheckWearer'] = True
    for disc in exported['discs']:
        facts[disc['id']]['attributes'] = attributes(disc)
    record = dict(version=1, account=root.name, file=exported['exportFile'],
                  stamp=exported['exportWrittenNs'], finished=time_ns(), facts=facts)
    if view['audit'].get('incremental'):
        record['checkedThisRun'] = len(view['audit']['verifiedUids'])
    save(root/FILE, record)


def needs_first_read(disc, row, native, owned_stock=False):
    from .salvage_audit import GRADE_FILTERS
    if row.get('frozenFifteen'):
        # The native all-discard handoff needs live proof for unlocked discs whose network mark is explicitly clear.
        # They stay read-only; locked or unknown-mark +15 discs need no OCR, and a known mark still blocks dismantling.
        return bool(native and native.dismantle_abandon and not disc['lock'] and disc.get('markState') == 'unmarked')
    if native and (native.dismantle_abandon or disc['rarity'] in GRADE_FILTERS.get(native.dismantle_level, {'S', 'A', 'B'})):
        return True
    if row.get('review') or row.get('ambiguous'):
        return False
    if disc['rarity'] == 'S' and row['level'] == 15 and row.get('ownedUses'):
        return True  # Even a locked incumbent may set the floor for a growing piece.
    return (row.get('checkForDiscard') or row.get('markConflict') or row.get('upgrade') or
            (owned_stock and row['decision'] == '弃置候选' and
             (row.get('scannedLock') == 'locked' or (disc.get('ownerState') == 'worn' and disc.get('location')))) or
            (row['decision'] == '保留' and (not disc['lock'] or row.get('managedSpareLock'))))


def worklist(exported, planned, previous, names, native, *, first_pass=False):
    reverse = equipment_keys(names)
    groups = defaultdict(list)
    dirty = set()
    plans = {r['exportUid']:r for r in planned['discs']}
    for disc in exported['discs']:
        uid = disc['id']
        groups[attribute_key(disc, 1, names, reverse)].append(uid)
        old = previous.get(uid, {})
        if first_pass:
            if needs_first_read(disc, plans[uid], native, planned.get('ownedStock', False)):
                dirty.add(uid)
            continue
        # A file that reads the game's discard mark outranks the last observation when they differ.
        mark = disc.get('markState', 'unknown')
        if (old.get('attributes') != attributes(disc) or old.get('recheckWearer') or old.get('goal') != intent(plans[uid])
                or old['disc'].get('lock') != disc['lock'] or (mark != 'unknown' and
                    old['disc'].get('markState') not in ('unknown', mark))):
            dirty.add(uid)
    return groups, dirty


def find_readings(exported, names, groups, wanted, observations, *, order=None, record_first_order=False):
    """Order affects speed only. Stop as soon as every requested unique item matches."""
    from .equip_targets import reading_identity
    reverse = equipment_keys(names)
    catalogue = {d['id']:d for d in exported['discs']}
    waiting = {key:ids[0] for key, ids in groups.items() if len(ids) == 1 and ids[0] in wanted}
    order_targets = {key for key,ids in groups.items() if len(ids) == 1 and catalogue[ids[0]]['rarity'] == 'S'} if record_first_order else set()
    found = {}
    if not waiting and not order_targets:
        return found
    for sample, repeat in observations:
        key = attribute_key(sample, 1, names, reverse)
        if key not in groups:
            raise InventoryUnavailable('游戏里有国服导出未收录的盘，请刷新仓库导出')
        if order is not None and len(groups[key]) == 1:
            uid = groups[key][0]
            if (sample.get('observedGrade') == catalogue[uid]['rarity'] and sample.get('observedValues') and
                    sample['observedValues'] == catalogue[uid].get('observedValues')):
                order.see(sample, uid)
                order_targets.discard(key)
        if key not in waiting:
            if not waiting and not order_targets:
                return found
            continue
        uid = waiting[key]
        row = bind_observations(catalogue[uid], [sample], 1, 1)
        if row['markState'] == 'unknown' or reading_identity(repeat()) != reading_identity(sample):
            continue
        if row['lock'] != catalogue[uid]['lock']:
            raise ValueError('游戏里的锁定状态与国服导出不同，请刷新仓库导出')
        found[uid] = (row, sample)
        del waiting[key]
        if not waiting and not order_targets:
            return found
    if not waiting:
        return found
    raise ValueError(f'还有 {len(waiting)} 张盘没在仓库里对上，请刷新国服导出后再整理')


@contextmanager
def ranked_readings(scanner, total, guard):
    """One acquisition-order warehouse visit; scroll between screens, never between individual targets."""
    from time import sleep
    from .disc_probe import read_selected
    from .scan_copies import settle_scroll
    from .scanner_ocr.adapter import ensure_areas, guarded
    from .warehouse import enter_warehouse
    from .warehouse_seats import COLUMNS, ROWS
    from .warehouse_sort import newest_first

    ensure_areas(scanner)
    count = enter_warehouse(scanner, guard)
    if count != total:
        from .cn_export import InventoryConflict
        second = enter_warehouse(scanner, guard)
        if second == count:
            raise InventoryConflict(f'两次读到游戏仓库 {count} 张，国服库存 {total} 张')
        if second != total:
            raise ValueError('仓库数量两次读取不一致，请重新打开仓库核对')
    if not newest_first(scanner, total, guard):
        raise ValueError('没能确认仓库按获得顺序从新到旧排列')
    last_top = max(0, (total-1)//COLUMNS - ROWS + 1)
    with guarded(scanner, guard) as grid:
        center = grid.center()
        grid.scroll(-120, center)
        sleep(.5)
        if last_top:
            settled = settle_scroll(grid, guard)
            if settled is None:
                raise ValueError('仓库顶部滚动未停稳，未进行全仓顺扫')
            _, thumb, _ = settled
            if thumb[1] > 7:
                raise ValueError('仓库顶部滚动位置未确认，未进行全仓顺扫')
        else:
            thumb = None
        top = 0
        prior_anchor = prior_point = None

        def anchor(frame, point):
            from .scan_copies import scroll_thumb, selected_position, viewport_stamp
            if frame is None or thumb is None or frame.shape[:2] != (1080, 1920) or scroll_thumb(frame) != thumb:
                return None
            seat = selected_position(frame, point)
            if seat is not None:
                stamp = viewport_stamp(frame, seat[0], thumb)
                if stamp is not None:
                    return seat, thumb, stamp

        def returned_panel(position):
            """Read the old seat only if the next target is on this same, unchanged viewport."""
            row = (position - 1) // COLUMNS
            if (prior_anchor is None or
                    not top <= row < top + ROWS or (row == top + ROWS - 1 and top < last_top)):
                return None
            guard()
            frame = scanner.screenshot()
            if anchor(frame, prior_point) != prior_anchor:
                return None
            # Read header, count, wearer, controls, grade and actual tier on the same witnessed frame.
            return read_selected(scanner, total, guard, target=prior_point, frame=frame, confirm=False)

        def read_position(position):
            nonlocal top, thumb, prior_anchor, prior_point
            prior_anchor = prior_point = None
            if type(position) is not int or not 1 <= position <= total:
                raise ValueError('目标顺序号超出当前仓库，未进行全仓顺扫')
            row, col = divmod(position - 1, COLUMNS)
            if row < top:
                raise ValueError('获得顺序目标没有按仓库顺序读取，未进行全仓顺扫')
            destination, steps = top, 0
            while row - destination >= ROWS - 1 and destination < last_top:
                destination = min(destination+2, last_top)
                steps += 1
            if steps:
                guard()
                grid.scroll(2*steps, center)
                sleep(.55 + .15*steps)
                settled = settle_scroll(grid, guard)
                if settled is None:
                    raise ValueError('目标分屏滚动未停稳，未进行全仓顺扫')
                _, following, points = settled
                if following[1] <= thumb[1]:
                    raise ValueError('目标分屏滚动位置未确认前进，未进行全仓顺扫')
                thumb, top = following, destination
            else:
                guard()
                points = grid.detect(scanner.screenshot())
            if not points:
                return None
            rows = grid.fit(points)
            offset = row - top
            if not 0 <= offset < len(rows) or col >= len(rows[offset]):
                return None
            point = rows[offset][col]
            if point is None or not any(abs(hit.x-point.x) < 20 and abs(hit.y-point.y) < 20 for hit in points):
                return None
            guard()
            if not grid.click(point):
                return None
            grid.park()
            sleep(.35)
            frame = grid.settle()
            prior_point = point
            if frame is not None:
                prior_anchor = anchor(frame, point)
            try:
                return read_selected(scanner, total, guard, target=point)
            except ValueError:
                guard()
                return None

        read_position.returned_panel = returned_panel
        yield read_position


def find_uid_readings(exported, names, wanted, ranks, read_position, repeat, progress=None):
    """Read sorted targets through one positioned session; progress is observational, never a resume token."""
    from .equip_targets import reading_identity
    reverse = equipment_keys(names)
    catalogue = {d['id']:d for d in exported['discs']}
    found = {}
    missing = next((uid for uid in wanted if type(ranks.get(uid)) is not int), None)
    if missing is not None:
        raise ValueError(f'编号 {missing} 缺少可信顺序号，未进行全仓顺扫')
    for uid in sorted(wanted, key=lambda item:ranks[item]):
        disc = catalogue[uid]
        number = ranks[uid]
        if progress is not None:
            progress(uid, number, False)
        sample = read_position(number)
        if sample is not None:
            row = bind_observations(disc, [sample], 1, 1)
            same_attributes = attribute_key(sample, 1, names, reverse) == attribute_key(disc, 1, names, reverse)
            if (same_attributes and row['markState'] != 'unknown'
                    and reading_identity(repeat()) == reading_identity(sample) and row['lock'] == disc['lock']
                    and disc.get('markState', 'unknown') in ('unknown', row['markState'])):
                found[uid] = (row, sample)
                if progress is not None:
                    progress(uid, number, True)
                continue
        raise ValueError(f'编号 {uid} 在顺序号 {number} 的定位、属性或控制状态复读未通过，未进行全仓顺扫，请刷新国服导出后再整理')
    return found


def daily(app, scanner, exported, planned, pinned, wiki, field):
    from .dismantle import handoff, note_existing_marks
    from .equip_targets import equip_cn_targets, warehouse_observations
    from .live import Marker
    from .marks import reconcile_scan
    from .planner import plan
    from .service import preview, reassign_discards, reuse_lineup_stock, round_fifteen
    from .upgrade import pending_trial, recover
    from .salvage_audit import native_run, needs_review, observe_native, reconcile
    from one_dragon.utils import os_utils
    from .store import config, equipment_names, known_agents
    from .task_order import following_native
    from .warehouse import enter_warehouse
    from time import time

    from .disc_order import trusted_ranks
    from .single_pass import run_ranked
    baseline = read(app.root/FILE, {})
    uid_ranks = trusted_ranks(app.root, exported)
    if uid_ranks is not None:
        return run_ranked(app, scanner, exported, planned, pinned, wiki, field, baseline, uid_ranks)
    round_start_fifteen = round_fifteen(planned)
    previous = continued(app.root, baseline, exported)
    first_pass = previous is None
    if first_pass or not pinned[0].get('applyMarkers'):
        raise ValueError('当前国服库存缺少已核实的获得顺序号，请刷新仓库绑定后继续')
    started = time()
    observe_native(app.root, app.account, native_run(Path(os_utils.get_work_dir()), app.account), started)
    prior_batch = read(app.root/'dismantle-result.json', {})
    if needs_review(prior_batch):
        if baseline['file'] != exported['exportFile']:
            raise ValueError('请在「库存记录」核对上次拆解')
        if prior_batch.get('afterInventory') and not prior_batch.get('firstUidObservation'):
            raise ValueError('请在「库存记录」核对上次拆解')
        if not prior_batch.get('afterInventory'):
            raise InventoryUnavailable('等待拆解后的国服库存更新')
    if any(e.get('state') in ('pending', 'released') for e in read(app.root/'markers.json', {}).values()):
        raise ValueError('上次标记尚待核对，请先刷新本账号的获得顺序号')
    check_file(exported)
    if already_processed(app.root, baseline, exported):
        raise InventoryUnavailable('国服仓库导出还没有更新')
    cfg, rules, _warnings = pinned
    dictionary = read(wiki, {})
    names = equipment_names(dictionary) | cfg.get('aliases', {})
    lineup_stock = reuse_lineup_stock(app.root, cfg, rules, planned['inventory'], names, dictionary)
    upcoming = following_native(app.ctx, app.account, app.group)
    native = upcoming[0] if upcoming else None
    previous = previous or {}
    groups, dirty = worklist(exported, planned, previous, names, native, first_pass=first_pass)
    pending = pending_trial(app.root)
    if pending:
        if pending.get('uid') not in {d['id'] for d in exported['discs']}:
            raise ValueError('上次强化的实物编号未在仓库中对上，请核对库存')
        dirty.add(pending['uid'])
    assigned = {uid for result in planned['assignments'].values() for uid in result.get('ids', ())}
    dirty.update(uid for uid in assigned if previous.get(uid, {}).get('disc', {}).get('markState') != 'unmarked')
    total = len(exported['discs'])
    copies = {uid for ids in groups.values() if len(ids) > 1 for uid in ids}
    if prior_batch.get('firstUidObservation') and needs_review(prior_batch):
        survivors = {e['uid'] for e in prior_batch['entries']} & {d['id'] for d in exported['discs']}
        if survivors & copies:
            raise ValueError('上批同属性盘仍在仓库，请在「库存记录」核对')
        dirty.update(survivors)

    def guard():
        if app.ctx.current_instance_idx != app.account or not app.ctx.run_context.is_context_running:
            raise ValueError('账号已切换或任务已停止')
        if not app.ctx.controller.game_win.is_win_active:
            raise ValueError('游戏窗口已失去焦点')
        check_file(exported)

    found = {}

    def inspect(wanted):
        from .disc_order import PageRanks, remember_ranks
        order = PageRanks(total)
        with closing(warehouse_observations(scanner, total, guard, by_acquisition=True)) as observations:
            found.update(find_readings(exported, names, groups, wanted, observations, order=order))
        guard()
        remember_ranks(app.root, exported, order.ranks())

    def decision_view():
        discs = []
        for disc in exported['discs']:
            uid = disc['id']
            if uid in found:
                discs.append(found[uid][0])
            elif uid in copies or previous.get(uid, {}).get('disc', {}).get('markState', 'unknown') == 'unknown':
                discs.append(bind_observations(disc, (), 1, 1))
            else:
                discs.append(previous[uid]['disc'])
        # This working copy is never published as inventory.json or a full game scan.
        return dict(format='ZOD', version=1, dbVersion=2, source='OhMyZZZ CN',
                    discs=discs, characters=exported['characters'], wengines=exported['wengines'],
                    exportInventory=digest(exported), exportFile=exported['exportFile'], exportWrittenNs=exported['exportWrittenNs'],
                    audit=dict(game_total=total, exported=total, delta=0, incremental=True, verifiedUids=sorted(found)))

    from .loadout import fielded_profiles
    fielded = [p['name'] for p in fielded_profiles(cfg, field)] if field else []
    for name in fielded:
        dirty.update(planned['assignments'][name]['ids'])
    guard()
    if not dirty - copies:
        from .scanner_ocr.adapter import ensure_areas
        ensure_areas(scanner)
        if enter_warehouse(scanner, guard) != total:
            raise InventoryUnavailable('仓库盘数有变化，请刷新国服仓库导出')
    inspect(dirty)
    if needs_review(prior_batch) and prior_batch.get('firstUidObservation'):
        reconcile(app.root, decision_view())
        if needs_review(read(app.root/'dismantle-result.json')):
            raise ValueError('请在「库存记录」核对上次拆解')
    recovered = None
    if pending:
        recovered = recover(app.root, pending, decision_view())
        observe_native(app.root, app.account, native_run(Path(os_utils.get_work_dir()), app.account), started)
        reconcile(app.root, exported)
        if needs_review(read(app.root/'dismantle-result.json', {})):
            return app.round_fail('请先到「设置 → 库存记录」核对上次的盘')
        planned = preview(app.root, wiki, snapshot=pinned, expected_inventory=planned['inventory'],
                          triage_only=bool(planned.get('triageOnly')), fifteen_at_start=round_start_fifteen,
                          lineup_stock=lineup_stock)
    while True:
        view = decision_view()
        reconcile_scan(app.root, view, names, verified_uids=found)
        revised = reassign_discards(app.root, wiki, pinned, planned, view)
        if revised is not planned:
            new_assigned = {uid for result in revised['assignments'].values() for uid in result['ids']}
            planned = revised
            replacements = new_assigned - assigned - found.keys() - copies
            assigned = new_assigned
            if replacements:
                inspect(replacements)
                continue
        checked = plan(view, dict(cfg, profiles=[], reserve=0, reserve_rules=[], trimRecommended=True), rules, names,
                       wiki=dictionary, known_owned=known_agents(app.root), history=read(app.root/'markers.json', {}),
                       reserve_profiles=cfg['profiles'], fifteen_at_start=round_start_fifteen,
                       lineup_stock=lineup_stock)
        checked['configuration'] = digest(cfg)
        report = execution_plan(planned, checked, view, cfg=cfg, names=names, fielded=fielded)
        if report['issues']:
            raise ValueError('配装待复核 · '+' / '.join(report['issues']))
        # Live wearer/mark observations can change the spare ranking for an old disc.
        extra = {r['exportUid'] for r in report['discs'] if r['exportUid'] in previous
                 and previous[r['exportUid']]['disc']['markState'] != 'unknown'
                 and intent(r) != previous[r['exportUid']]['action']}
        # Before giving up an old spare verify all replacement spares in its group, even old ones.
        retiring = {(r['set'], r['slot'], r['main']) for r in report['discs']
                    if cfg.get('rotateSpareLocks') and r['managedSpareLock'] and r['decision'] == '弃置候选'}
        extra.update(r['exportUid'] for r in report['discs'] if (r['set'], r['slot'], r['main']) in retiring
                     and any(reason.startswith('备用 · ') for reason in r['reasons']))
        extra -= found.keys() | copies
        if not extra:
            break
        inspect(extra)

    guard()
    if digest(config(app.root)) != report['configuration']:
        raise ValueError('留盘设置已变化，请重新整理')
    note_existing_marks(app, view, started)
    marker = Marker(app, scanner, report, readings=[sample for _, sample in found.values()])
    marker.scope = set(found) - round_start_fifteen
    marker.uid_ranks = uid_ranks
    marker.guard_export = lambda: check_file(exported)
    marker.batch = handoff(app, report, snapshot=view)
    # An interrupted batch must not reuse pre-click controls on a retry.
    save(app.root/FILE, {})
    observed = marker.run()
    if marker.batch:
        handoff(app, report, observed, batch=marker.batch, snapshot=view, confirmed_locks=marker.confirmed_locks)
    guard()
    if field:
        result = equip_cn_targets(app, scanner, cfg, planned, exported, field, names, wiki)
        # The successful next export can refresh the selected agents' wearers.
        # A failed or partially applied loadout leaves the checkpoint invalid.
        if result.is_success:
            checkpoint(app.root, exported, planned, view, report, marker)
        return result
    checkpoint(app.root, exported, planned, view, report, marker)
    message = f'增量整理完成 · 已核对 {len(found)} 张盘' if found else '驱动盘没有变化'
    if recovered:
        message += ' / ' + recovered
    elif cfg.get('autoUpgrade'):
        from .upgrade import run_trials
        message += ' / ' + run_trials(app, scanner, report, view, cfg, names, network_plan=planned,
                                      guard_export=marker.guard_export, uid_ranks=uid_ranks)
    return app.round_success(message)
