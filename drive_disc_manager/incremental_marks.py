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
            point = type(point)(point.x, point.y - 44)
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


def _native_departures(app, pinned, wiki, cn, cn_ranks, base, previous, old_ranks):
    """Close an exact native batch after the surviving warehouse positions confirm its result."""
    from time import time
    from one_dragon.utils import os_utils
    from .salvage_audit import native_run, needs_review, observe_native, record, uid_item
    root = app.root
    preview = read(root/'dismantle-preview.json', {})
    result = read(root/'dismantle-result.json', {})
    if (preview.get('ocrBaseInventory') != previous['ocrBaseInventory'] or not preview.get('nativeAllowed')
            or preview.get('operationInventory') != base.get('inventory')):
        if needs_review(result):
            raise ValueError('请先核对上次拆解结果')
        return set()
    native = native_run(Path(os_utils.get_work_dir()), app.account)
    observe_native(root, app.account, native, time())
    result = read(root/'dismantle-result.json', {})
    if result.get('batch') != preview.get('batch'):
        if needs_review(result):
            raise ValueError('上次拆解与当前批次不符')
        return set()
    if result.get('ocrDeparturesVerified') and result.get('status') == 'reconciled':
        from .daily_stock import current
        batches = (current(root, cn) or {}).get('dismantles', ())
        if not any(b.get('batch') == result['batch'] and set(b['scope']) == set(result['nativeScopeUids'])
                   and b['previousRanks'] == digest(old_ranks) and b['previousInventory'] == digest(previous) for b in batches):
            raise ValueError('拆解结果缺少本轮存活位置的回执')
        return set(result['nativeScopeUids'])
    entries = result.get('entries', [])
    scope = {e['uid'] for e in entries}
    excluded = set(base['protected']) | set(base['review'])
    for key in ('protectedUids', 'reviewUids', 'unfinishedUids', 'deferredUids'):
        excluded.update(result.get(key, ()))
    if (not native or native.get('status') != 1 or native != result.get('independentNative')
            or result.get('status') not in ('pending', 'native_completed') or scope & excluded
            or result.get('account') != app.account or result.get('nativeDay') != native.get('day')
            or result.get('marksVerified') is not True or result.get('nativeAllowed') is not True
            or any(result.get(k) for k in ('handoffBlocked', 'uninspectedUids', 'unreadMarks', 'unresolvedGrades',
                                          'protectedDismantleAtRisk', 'nativeSkipped'))
            or not scope or len(scope) != len(entries) or sorted(scope) != sorted(result.get('nativeScopeUids', []))
            or result.get('beforeTotal') != len(old_ranks) or not scope <= old_ranks.keys()
            or result.get('beforeUids') != {d['id']:uid_item(d) for d in previous['discs']}
            or any(preview.get(k) != result.get(k) for k in ('nativeDay','account','marksVerified','nativeAllowed',
                   'ocrBaseInventory','operationInventory','entries','nativeScopeUids','beforeUids','configuration'))):
        raise ValueError('本轮拆解范围、原生成功记录或执行前库存未能核实')
    from .recent_discs import collect_dismantle
    proof = collect_dismantle(app, pinned, wiki, cn, cn_ranks, previous, old_ranks, scope, result['batch'])
    result = dict(result, status='reconciled', ocrDeparturesVerified=True, observedAt=time(),
                  afterTotal=len(old_ranks)-len(scope), afterInventory=digest(proof[0]),
                  observations={'已不在库存':len(scope)}, entries=[dict(e, after='已不在库存') for e in entries],
                  resolution='已按原生拆解清单和存活盘位核对')
    record(root, result)
    return scope


def _may_have_departed(disc, protected, marker):
    """Only for a local disc with no matching panel in a verified later login."""
    from .marks import PROTECTIONS
    return ((disc['rarity'] in ('A', 'B') or disc.get('markState') == 'marked')
            and disc['id'] not in protected and disc.get('lockState') == 'unlocked'
            and disc.get('ownerState') == 'bag' and not disc.get('location')
            and not marker.get('conflict') and marker.get('state') not in PROTECTIONS)


def weekly_binding(app, scanner, pinned, wiki, cn, after, path, guard, names):
    """Bind local receipts to the new login while the prior CN and its ranks are still available."""
    from .cn_export import file_stamp
    from .disc_order import trusted_ranks
    from .recent_discs import collect_daily_working, read_front_row
    from .single_pass import _carry_review, _daily_parent, _settle_daily_tokens
    from .upgrade import pending_trial, same_reading
    root = app.root
    base = read(root/FILE, {})
    if base.get('version') != 2:
        if pending_trial(root) or any(e.get('state') in ('pending', 'released') for e in read(root/'markers.json', {}).values()):
            raise ValueError('周校准前需先核对上次写入回执')
        return None
    cn_ranks = trusted_ranks(root, cn)
    if cn_ranks is None and not base.get('ocrBaseInventory') and not pending_trial(root) and not any(
            e.get('state') in ('pending', 'released') for e in read(root/'markers.json', {}).values()):
        return None
    if cn_ranks is None:
        raise ValueError('周校准缺少上次已核实的国服顺序')
    physical, ranks, carry = _daily_parent(root, cn, cn_ranks, base)
    physical = dict(physical, ocrBaseInventory=digest(cn))
    removed = _native_departures(app, pinned, wiki, cn, cn_ranks, base, physical, ranks)
    if removed:
        physical = dict(physical, discs=[d for d in physical['discs'] if d['id'] not in removed])
    if pending_trial(root) or any(e.get('state') in ('pending','released') for e in read(root/'markers.json', {}).values()):
        _, shifted = collect_daily_working(app, pinned, wiki, cn_ranks, previous=physical)
        _settle_daily_tokens(root, scanner, cn, base, ranks, shifted, physical, names, guard)
        physical, ranks, carry = _daily_parent(root, cn, cn_ranks, base)
    old = {d['id']:d for d in physical['discs'] if d['id'] not in removed}
    actual = list(reversed(after))  # The normalizer sorts real UIDs oldest first.
    actual_ids = [d['id'] for d in actual]
    actual_set = set(actual_ids)
    cn_ids = {d['id'] for d in cn['discs']}
    additions = [d for d in actual if d['id'] not in cn_ids]
    if actual[:len(additions)] != additions or not actual_set.intersection(cn_ids):
        raise ValueError('周校准的新增编号或旧盘顺序不符')
    reverse = equipment_keys(names)
    by_panel = {}
    for disc in additions:
        by_panel.setdefault(attribute_key(disc, 1, names, reverse), []).append(disc)
    mapped = {}
    from .marks import marker_for, uid_index
    history = read(root/'markers.json', {})
    markers_by_uid = uid_index(history)
    protected = set(base['protected']) | set(base['review']) | set(carry['unfinished'])
    departed_local = []
    for uid, disc in old.items():
        if disc.get('ocrLocal'):
            candidates = by_panel.get(attribute_key(disc, 1, names, reverse), ())
            if not candidates:
                # A native dismantle can happen before the plugin has published its own selection.
                # A verified login may omit only local discs that were already safe to dismantle.
                marker = marker_for(history, [fingerprint(disc)], uid, markers_by_uid)
                if _may_have_departed(disc, protected, marker):
                    departed_local.append(uid)
                    continue
            matches = [candidate['id'] for candidate in candidates if same_reading(disc, candidate, names, reverse)]
            if len(matches) != 1 or matches[0] in mapped.values():
                raise ValueError(f'本地盘 {uid} 与新登录编号无法唯一对应，请核对周校准')
            mapped[uid] = matches[0]
    old_order = [mapped.get(uid, uid) for uid in sorted(old, key=ranks.__getitem__)
                 if uid in mapped or uid in actual_set]
    if not old_order or actual_ids[-len(old_order):] != old_order:
        raise ValueError('周校准无法按已核实的旧盘位置回接本地编号')
    confirm = min(len(actual), len(additions) + 3)
    samples = read_front_row(scanner, len(actual), guard, confirm, exact=True, require_controls=True)
    if len(samples) != confirm or any(not same_reading(d, sample, names, reverse) for d,sample in zip(actual, samples)):
        raise ValueError('周校准新增盘或相邻旧盘的实物读取与登录库存不符')
    unfinished = set(carry['unfinished']) - removed
    if any(mapped.get(uid, uid) not in actual_set for uid in unfinished):
        raise ValueError('上轮未完成的实物未在本次登录库存中找到，请先核对回执')
    def translate(uids):
        return sorted(mapped.get(uid, uid) for uid in uids if uid not in removed and mapped.get(uid, uid) in actual_set)
    # A carried completion is an actual post-action reading. A login may omit its controls or show a change.
    # In either case retain the receipt and visit the translated ID before counting it as complete again.
    current = {d['id']:d for d in actual}
    keep_done, recheck = [], []
    for uid in carry['done']:
        real = mapped.get(uid, uid)
        if uid not in old or real not in current:
            continue
        before, fresh = old[uid], current[real]
        same = (same_reading(before, fresh, names, reverse) and fresh.get('lockState') in ('locked','unlocked')
                and fresh.get('markState') in ('marked','unmarked') and fresh.get('ownerState') in ('bag','worn')
                and all(fresh.get(k) == before.get(k) for k in ('lockState','markState','ownerState','location')))
        (keep_done if same else recheck).append(real)
    frozen = translate(base['protected'])
    if pinned[0].get('protect15'):
        known = set(old_order)
        frozen.extend(d['id'] for d in actual if d['id'] not in known and d['level'] == 15)
    proof = dict(account=root.name, parent=digest(base), targetFile=str(path.resolve()), stamp=list(file_stamp(path.stat())),
                 discs=digest(after), prefix=actual_ids[:confirm], mapping=mapped, protected=sorted(frozen),
                 departedLocal=sorted(departed_local),
                 review=translate(_carry_review(root, base)), carry=dict(done=sorted(keep_done),
                 unfinished=sorted(set(translate(carry['unfinished'])) | set(recheck))))
    guard()
    save(root/'mark-actions'/str(base['startedNs'])/'weekly-binding.json', proof)
    return [d['id'] for d in additions]


def activate_weekly(root, cn, pinned, wiki):
    """Publish the new checkpoint last, so restarting anywhere reuses the same verified UID translation."""
    from .disc_order import FILE as ORDER, remember_ranks
    from .service import preview
    from .single_pass import _open_round, _same_export
    base = read(root/FILE, {})
    if base.get('version') != 2 or _same_export(base, cn):
        return False
    directory = root/'mark-actions'/str(base['startedNs'])
    proof = read(directory/'weekly-binding.json', {})
    if not proof and not base.get('ocrBaseInventory'):
        return False
    if (proof.get('account') != root.name or proof.get('parent') != digest(base) or proof.get('discs') != digest(cn['discs'])
            or proof.get('targetFile') != cn['exportFile'] or proof.get('stamp') != list(cn['exportStamp'])):
        raise ValueError('新登录缺少上轮本地编号的实物对应回执')
    check_file(cn)
    ranks = {d['id']:n for n,d in enumerate(reversed(cn['discs']), 1)}
    order = remember_ranks(root, cn, {uid:i for i,uid in enumerate(proof['prefix'], 1)})
    if order.get('order') or any(order['live'][uid]['number'] != rank for uid,rank in ranks.items()):
        raise ValueError('周校准实物顺序与新登录编号顺序不符')
    save(root/ORDER, dict(order, bound='新增前缀和旧盘锚点都和网络库存对上了，已回接原有实物顺序'))
    mapping = proof['mapping']
    history = read(root/'markers.json', {})
    if any(e.get('uid') in mapping for e in history.values()):
        if not (directory/'weekly-marker-history.json').exists():
            save(directory/'weekly-marker-history.json', history)
        from .marks import remap_uids
        save(root/'markers.json', remap_uids(history, mapping))
    working = dict(cn, ocrBaseInventory=digest(cn))
    frozen = set(proof['protected']) if base['stage'] == 'active' else None
    plan = preview(root, wiki, snapshot=pinned, triage_only=True, working_inventory=working, fifteen_at_start=frozen)
    if plan.get('issues'):
        raise ValueError('周校准的配装计划待复核 · '+' / '.join(plan['issues']))
    translated = dict(base, protected=proof['protected'], review=proof['review'])
    _open_round(root, translated, working, plan, pinned[1], None, daily_ranks=ranks, carry=proof['carry'])
    return True


def daily_ranked(app, cn, pinned, wiki):
    """Collect today's prefix and execute a plan over its confirmed positions and old physical receipts."""
    from .disc_order import trusted_ranks
    from .recent_discs import collect_daily_working
    from .scanner_data import open_scanner
    from .service import lineup_report_current, preview
    from .single_pass import _daily_parent, _guard, _settle_daily_tokens, run_ranked
    from .store import equipment_names
    root = app.root
    cfg, rules, _ = pinned
    cn_ranks = trusted_ranks(root, cn)
    if not cn_ranks:
        raise ValueError('本次国服基准缺少已核实的获得顺序')
    guard_base = _guard(app, cn, cfg, rules)
    guard_base()
    base = read(root/FILE, {})
    physical, old_ranks, carry = _daily_parent(root, cn, cn_ranks, base)
    physical = dict(physical, ocrBaseInventory=digest(cn))
    removed = _native_departures(app, pinned, wiki, cn, cn_ranks, base, physical, old_ranks)
    surviving = old_ranks
    if removed:
        physical = dict(physical, discs=[d for d in physical['discs'] if d['id'] not in removed])
        surviving = {uid:n for n, uid in enumerate((uid for uid in sorted(old_ranks, key=old_ranks.__getitem__)
                                                   if uid not in removed), 1)}
        carry = {key:[uid for uid in values if uid not in removed] for key,values in carry.items()}
    working, ranks = collect_daily_working(app, pinned, wiki, cn_ranks, previous=physical)
    guard_base()
    guard = _guard(app, cn, cfg, rules, daily=True)
    guard()
    gain = len(ranks) - len(surviving)
    if gain < 0 or any(ranks.get(uid) != rank + gain for uid, rank in surviving.items()):
        raise ValueError('增量工作库存与旧断点的实物位置不一致')
    scanner = open_scanner(app.ctx, app.account, app.group)
    names = equipment_names(read(wiki, {})) | cfg.get('aliases', {})
    if _settle_daily_tokens(root, scanner, cn, base, old_ranks, ranks, physical, names, guard):
        # Settlement changes the physical evidence. Rebuild from disk on the next invocation before allowing clicks.
        raise ValueError('已复读并核对上次操作回执，请按已核实盘面继续整理')
    directory = root/'mark-actions'/str(base['startedNs']) if base else None
    if base.get('ocrBaseInventory') and base['stage'] == 'active' and not gain and not removed:
        plan = read(directory/'plan.json')
        if base['configuration'] == digest(cfg) and base['rulesDigest'] == digest(rules) and lineup_report_current(plan, cfg):
            initial = read(directory/'working-inventory.json')
            guard()
            return run_ranked(app, scanner, cn, plan, pinned, wiki, None, base, ranks, working=initial)
    prior = {d['id']:d for d in physical['discs']}
    working = dict(working, discs=[prior.get(d['id'], d) for d in working['discs']])
    frozen = set(base['protected']) if base.get('stage') == 'active' else None
    if frozen is not None and cfg.get('protect15'):
        frozen.update(d['id'] for d in working['discs'] if d['id'] not in prior and d['level'] == 15)
    plan = preview(root, wiki, snapshot=pinned, triage_only=True, working_inventory=working, fifteen_at_start=frozen)
    if plan.get('issues'):
        raise ValueError('配装待复核 · '+' / '.join(plan['issues']))
    guard()
    return run_ranked(app, scanner, cn, plan, pinned, wiki, None, base, ranks, working=working, carry=carry)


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
