"""Execute a CN plan at its trusted acquisition ranks. Each physical UID has its own atomic receipt."""
import re
from time import perf_counter, time_ns

from .incremental_marks import FILE as CHECKPOINT, INSPECT_PROGRESS as PROGRESS
from .store import InventoryUnavailable, config, digest, equipment_names, read, save, saved_keys
from .trial_history import RECEIPT


class MaterialsDeferred(ValueError):
    """Every material-free action is done; the listed UIDs keep their verified tier until materials return."""


# The message an older build wrote when it stopped the round at a confirmed shortage.
LEGACY_SHORTAGE = re.compile(r'镀剂仅够升到 \+(\d+)，未达到下一档 \+(\d+)，本档未扣料')


def _same_export(record, exported):
    return (record.get('file') == exported.get('exportFile') and record.get('stamp') == exported.get('exportWrittenNs')
            and record.get('exportStamp') == list(exported.get('exportStamp', ())))


def finished_export(root, record, exported):
    return (record.get('stage') == 'done' and record.get('account') == root.name and _same_export(record, exported)
            and record['configuration'] == digest(config(root)) and record['rulesDigest'] == digest(read(root/'rules.json', {})))


def _review(row):
    # On a CN preview an ordinary discard candidate is encoded as 待复核 + checkForDiscard.
    return (row.get('review') or row.get('ambiguous') or row.get('qualityDecision') == '待复核'
            or (row['decision'] == '待复核' and not row.get('checkForDiscard')))


def _pending_marks(history, rows):
    pending = {}
    for key, entry in history.items():
        if entry.get('state') not in ('pending', 'released'):
            continue
        uid = entry.get('uid')
        if not uid:
            matches = [uid for uid, row in rows.items() if key in saved_keys(row)]
            if len(matches) == 1:
                uid = matches[0]
        if uid not in rows:
            raise ValueError('上次标记回执缺少可唯一定位的实物编号，请在库存记录核对')
        pending[uid] = entry
    return pending


def _legacy_shortage(root, record, restored, names):
    """Bind an older build's interrupted shortage to this round's last spend and plan, once.

    It holds only while that run's own error report still names the UID: the first new receipt replaces it.
    """
    from .upgrade import same_reading
    progress = read(root/PROGRESS, {})
    uid = progress.get('lastUid')
    receipt = restored.get(uid, {})
    found = LEGACY_SHORTAGE.fullmatch(receipt.get('error', ''))
    trial = read(root/RECEIPT, {})
    disc = receipt.get('disc')
    if (not found or receipt.get('stage') != 'interrupted' or disc is None or progress.get('stage') != 'error'
            or progress.get('startedNs') != record['startedNs'] or progress.get('error') != receipt['error']
            or progress.get('lastRank') != receipt['rank'] or trial.get('status') != 'verified' or trial.get('uid') != uid):
        return None
    reached, goal = map(int, found.groups())
    after = trial['after']
    if (record['startedNs'] <= trial['submittedNs'] < receipt['updatedNs']
            and trial.get('lineupInventory', record['inventory']) == record['inventory']
            and trial.get('exportFile') == record['file'] and trial.get('exportWrittenNs') == record['stamp']
            and after['level'] == disc['level'] == reached and (trial.get('nextUpgrade') or {}).get('target') == goal
            and (receipt['row'].get('upgrade') or {}).get('target') == goal and same_reading(after, disc, names)):
        return uid, receipt['error']
    return None


def _stamp(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _guard(app, exported, cfg, rules, *, daily=False):
    from .incremental_marks import check_file
    paths = [app.root/name for name in ('config.json', 'rules.json', 'cn-inventory.json', 'cn-disc-order.json')]
    if daily:
        from .daily_stock import FILE
        paths.append(app.root/FILE)
    stamps = [_stamp(path) for path in paths]
    if (app.root.name != str(app.account) or exported.get('verifiedLogin', {}).get('account', app.root.name) != app.root.name
            or config(app.root) != cfg or read(paths[1], {}) != rules or read(paths[2]) != exported):
        raise ValueError('国服库存、账号、设置或规则与本次计划不符')

    session_guard = getattr(app, 'guard_game', None)
    def guard():
        if app.ctx.current_instance_idx != app.account or not app.ctx.run_context.is_context_running:
            raise ValueError('账号已切换或任务已停止')
        if not app.ctx.controller.game_win.is_win_active:
            raise ValueError('游戏窗口已失去焦点')
        if session_guard is not None:
            session_guard()
        check_file(exported)
        if any(_stamp(path) != stamp for path, stamp in zip(paths, stamps)):
            raise ValueError('国服库存、留盘设置或规则已变化，请重新整理')
    return guard


def _carry_review(root, baseline):
    """Drop a hold only when its recorded origin was solely an unpriced set effect."""
    inherited = set(baseline['review'])
    candidates = inherited - set(baseline['protected'])
    while candidates and baseline.get('parentStartedNs'):
        directory = root/'mark-actions'/str(baseline['startedNs'])
        previous = read(directory/'parent-checkpoint.json', {})
        plan = read(directory/'plan.json', {})
        if (previous.get('startedNs') != baseline['parentStartedNs']
                or previous.get('account') != root.name or previous['startedNs'] >= baseline['startedNs']
                or plan.get('inventory') != baseline['inventory']):
            break
        candidates = {row['exportUid'] for row in plan['discs'] if row.get('exportUid') in candidates
                      and row.get('lineupReviewOnly') and row.get('review')
                      and all(note.startswith('四件套收益待核 · ') for note in row['review'])
                      and not (row.get('ambiguous') or row.get('manualKeep') or row.get('manualUnlock'))
                      and not (directory/f"uid-{row['exportUid']}.json").exists()}
        previous_review = set(previous['review'])
        inherited.difference_update(candidates - previous_review)
        candidates.intersection_update(previous_review - set(previous['protected']))
        baseline = previous
    return inherited


def _open_round(root, baseline, exported, planned, rules, field, *, daily_ranks=None, carry=None):
    previous = baseline.get('version') == 2 and baseline.get('account') == root.name
    same = previous and _same_export(baseline, exported)
    inputs = dict(inventory=planned['inventory'], configuration=planned['configuration'], rulesDigest=digest(rules),
                  field=field, lineupAlgorithm=planned.get('lineupAlgorithm'))
    if same and carry is None and all(baseline.get(key) == value for key, value in inputs.items()):
        if baseline['stage'] == 'done':
            raise InventoryUnavailable('国服仓库导出还没有更新')
        directory = root/'mark-actions'/str(baseline['startedNs'])
        return baseline, directory, read(directory/'plan.json')
    if same and daily_ranks is None and any(read(path).get('disc') is not None
                    for path in (root/'mark-actions'/str(baseline['startedNs'])).glob('uid-*.json')):
        # A new plan against a pre-click export cannot account for a different tier, lock or mark.
        raise ValueError('本轮已有实物回执，请先用 replan_round.py 按已核实盘面重算，再续跑')
    ids = {d['id'] for d in exported['discs']}
    frozen = {r['exportUid'] for r in planned['discs'] if r.get('frozenFifteen')}
    review = {r['exportUid'] for r in planned['discs'] if _review(r)}
    if previous and baseline.get('stage') != 'done':
        frozen.update(ids.intersection(baseline['protected']))
        review.update(ids.intersection(_carry_review(root, baseline)))
    record = dict(version=2, stage='active', account=root.name, startedNs=time_ns(), file=exported['exportFile'],
                  stamp=exported['exportWrittenNs'], exportStamp=list(exported.get('exportStamp', ())),
                  protected=sorted(frozen), review=sorted(review), **inputs)
    if planned.get('deferredResume') is not None:
        record['deferredResume'] = planned['deferredResume']
    directory = root/'mark-actions'/str(record['startedNs'])
    if daily_ranks is not None:
        record.update(ocrBaseInventory=exported['ocrBaseInventory'], rankDigest=digest(daily_ranks))
        save(directory/'working-inventory.json', exported)
        save(directory/'ranks.json', daily_ranks)
        if carry is not None:
            record['parentStartedNs'] = baseline['startedNs']
            save(directory/'parent-checkpoint.json', read(root/CHECKPOINT))
            save(directory/'carry.json', carry)
    # Publish the resume pointer only after its immutable full-warehouse plan exists.
    save(directory/'plan.json', planned)
    save(root/CHECKPOINT, record)
    return record, directory, planned


def _daily_parent(root, cn, cn_ranks, base):
    """Replay the last round at its own original ranks, before applying today's prefix."""
    from .round_revision import load_manifest, physical_view, receipts
    if not base:
        return cn, cn_ranks, None
    if base.get('version') != 2 or base.get('account') != root.name or not _same_export(base, cn):
        raise ValueError('增量整理的旧断点与当前国服基准不符，请先核对上次操作')
    directory = root/'mark-actions'/str(base['startedNs'])
    initial, ranks = cn, cn_ranks
    done, unfinished = set(), set()
    if base.get('revision'):
        manifest = load_manifest(directory)
        if manifest['revision'] != base['revision'] or manifest['rawInventory'] != digest(cn):
            raise ValueError('换版轮次与增量基准不符')
        initial = read(directory/'working-inventory.json')
        done.update(read(directory/'queue.json')['carriedDone'])
    elif base.get('ocrBaseInventory'):
        initial, ranks = read(directory/'working-inventory.json'), read(directory/'ranks.json')
        if base['ocrBaseInventory'] != digest(cn) or digest(ranks) != base['rankDigest']:
            raise ValueError('断点工作库存与已核实的增量位置不符')
        inherited = read(directory/'carry.json', {})
        done.update(inherited.get('done', ()))
        unfinished.update(inherited.get('unfinished', ()))
    old_plan = read(directory/'plan.json')
    if (base.get('stage') not in ('active', 'done') or digest(initial) != base['inventory']
            or old_plan['inventory'] != base['inventory'] or {r['exportUid'] for r in old_plan['discs']} != ranks.keys()):
        raise ValueError('旧断点缺少绑定的原始库存或计划')
    selected = [read(p) for p in directory.glob('uid-*.json')]
    if any(r.get('revision') != base.get('revision') for r in selected):
        raise ValueError('旧轮次实物回执的版本不符')
    history = read(root/'markers.json', {})
    settled = {key:v for key,v in history.items() if v.get('state') not in ('pending','released')}
    physical, finished = physical_view(initial, ranks, base, selected,
                                       receipts(root, base['startedNs'], recovering=True), settled)
    visited = {r['uid'] for r in selected}
    done = (done - visited) | finished
    unfinished = (unfinished | visited) - done
    return physical, ranks, dict(done=sorted(done), unfinished=sorted(unfinished))


def _settle_daily_tokens(root, scanner, cn, base, old_ranks, ranks, physical, names, guard):
    """Observe submitted operations at shifted ranks before publishing a new plan or spending."""
    from .uid_reposition import uid_reader
    from .upgrade import advanced, finalize, pending_trial, same_reading
    trial = pending_trial(root)
    history = read(root/'markers.json', {})
    if not trial and not any(e.get('state') in ('pending','released') for e in history.values()):
        return False
    if base.get('stage') != 'active' or not _same_export(base, cn):
        raise ValueError('未决操作缺少原活动轮次，已保留回执')
    directory = root/'mark-actions'/str(base['startedNs'])
    rows = {r['exportUid']:r for r in read(directory/'plan.json')['discs']}
    pending_marks = _pending_marks(history, rows)
    discs = {d['id']:d for d in physical['discs']}
    wanted = set(pending_marks)
    if trial:
        uid = trial.get('uid')
        if (uid not in old_ranks or trial.get('exportFile') != base['file'] or trial.get('exportWrittenNs') != base['stamp']
                or trial.get('submittedNs', 0) < base['startedNs'] or trial.get('lineupInventory', base['inventory']) != base['inventory']
                or trial['before'].get('exportUid') != uid or not same_reading(trial['before'], discs[uid], names)):
            raise ValueError('未决强化与上轮盘面或库存不符')
        wanted.add(uid)
    with uid_reader(scanner, len(ranks), guard, names) as locate:
        for uid in sorted(wanted, key=ranks.__getitem__):
            receipt = read(directory/f'uid-{uid}.json', {})
            if (receipt.get('uid') != uid or receipt.get('rank') != old_ranks[uid] or not receipt.get('disc')
                    or uid in base['protected'] or receipt.get('revision') != base.get('revision')):
                raise ValueError('未决操作缺少同轮已定位实物回执')
            pending = trial if trial and trial['uid'] == uid else None
            marker = pending_marks.get(uid)
            if marker and marker.get('inventory') != base['inventory']:
                raise ValueError('未决标记未绑定上轮计划')
            disc, _ = locate(uid, ranks[uid], discs[uid], pending_trial=pending, allow_control_change=bool(marker))
            guard()
            if pending:
                if read(root/RECEIPT) != pending:
                    raise ValueError('强化回执已变化')
                if same_reading(pending['before'], disc, names):
                    save(root/RECEIPT, dict(pending, status='unchanged', note='增量续跑前复读，仍为原等级'))
                elif disc['level'] == pending['target'] and advanced(pending['before'], disc):
                    finalize(root, pending, disc, copy_verified=True)
                else:
                    raise ValueError('上次扣料结果尚未确认')
            if marker:
                from .marks import filed_key
                from .store import fingerprint
                history = read(root/'markers.json', {})
                key = filed_key(history, fingerprint(disc), uid)
                if history.get(key) != marker or marker.get('uid') != uid or marker.get('values') != disc['observedValues']:
                    raise ValueError('上次标记与实物不符')
                base['review'] = sorted(set(base['review']) | {uid})
                save(root/CHECKPOINT, base)
                history[key] = dict(state='already-discarded' if disc['trash'] else 'manual-keep', uid=uid,
                                    action='observed', time=time_ns()/1e9, result=dict(lock=disc['lockState'], mark=disc['markState']),
                                    values=disc['observedValues'], previous=marker)
                save(root/'markers.json', history)
    return True


def run_ranked(app, scanner, exported, planned, pinned, wiki, field, baseline, ranks, *, working=None, carry=None):
    from .current_actions import CurrentActions, work_needed
    from .dismantle import _merged_final_snapshot, start_single_pass, finalize_single_pass
    from .marks import reconcile_scan
    from .salvage_audit import needs_review
    from .uid_reposition import uid_reader
    from .upgrade import pending_trial, permit

    root = app.root
    cfg, rules, _ = pinned
    guard = _guard(app, exported, cfg, rules, daily=working is not None)
    guard()
    ids = set(ranks)
    same_export = _same_export(baseline, exported)
    if working is not None:
        if (working.get('ocrBaseInventory') != digest(exported) or planned.get('ocrBaseInventory') != working.get('ocrBaseInventory')
                or field or working.get('dailyOcrCount') or any(d.get('dailyOcr') for d in working['discs'])):
            raise ValueError('增量整理未绑定本账号网络基准')
        exported = working
    active_round = (baseline.get('version') == 2 and baseline.get('account') == root.name
                    and baseline.get('stage') == 'active')
    if working is None and baseline.get('revision') and baseline.get('stage') == 'done' and same_export:
        raise InventoryUnavailable('本次换版计划已完成，请先刷新国服库存')
    revised = working is None and baseline.get('revision') and baseline.get('stage') == 'active'
    refreshed = False
    if active_round and not same_export and (revised or baseline.get('lineupAlgorithm') != planned.get('lineupAlgorithm')):
        previous = read(root/PROGRESS, {})
        login = exported.get('verifiedLogin') or {}
        started = login.get('started')
        if (previous.get('startedNs') != baseline['startedNs'] or previous.get('pending') != 0
                or previous.get('stage') != 'materials-deferred' or pending_trial(root)
                or any(entry.get('state') in ('pending', 'released')
                       for entry in read(root/'markers.json', {}).values())
                or login.get('account') != root.name or not login.get('login')
                or type(started) not in (int, float)
                or not previous['updatedNs'] < started * 1e9 <= exported['exportWrittenNs']):
            raise ValueError('旧轮仍需核对，不能转到新登录库存')
        revised = False
        refreshed = True
    if revised:
        from .round_revision import file_hash, load_manifest, model_inputs
        from .service import lineup_algorithm_revision
        directory = root/'mark-actions'/str(baseline['startedNs'])
        manifest = load_manifest(directory)
        if (manifest['account'] != root.name or manifest['revision'] != baseline['revision'] or
                manifest['parent'] != baseline.get('parentStartedNs') or not _same_export(baseline, exported) or
                manifest['rawInventory'] != digest(exported) or manifest['configuration'] != digest(cfg) or
                manifest['rulesDigest'] != digest(rules) or baseline.get('field') != field or
                baseline['protected'] != manifest['protected'] or not set(manifest['review']) <= set(baseline['review']) or
                manifest['inputDigests']['cn-disc-order.json'] != file_hash(root/'cn-disc-order.json') or
                manifest['lineupAlgorithm'] != lineup_algorithm_revision(cfg.get('lineupSimulationMode', 'daily')) or
                any(manifest['inputDigests'][key] != val for key,val in model_inputs(root,wiki).items())):
            raise ValueError('换版计划与当前账号、保护清单、输入或算法不符')
        exported = read(directory/'working-inventory.json')
        planned = read(directory/'plan.json')
        if planned['inventory'] != baseline['inventory'] or planned['inventory'] != manifest['inventory']:
            raise ValueError('换版断点与实物摘要不符')
    if (not exported.get('networkPreview') or exported.get('source') != 'zzz-drive-exporter'
            or not planned.get('networkPreview') or planned.get('dailyOcrCount') or planned.get('issues')
            or planned.get('inventory') != digest(exported) or planned.get('configuration') != digest(cfg)
            or not planned.get('rules') or planned['rules'] != rules.get('version')
            or ids != {r['exportUid'] for r in planned['discs']} or len(ids) != len(planned['discs'])):
        raise ValueError('本次国服库存与全仓配装计划不符，请重新整理')
    if needs_review(read(root/'dismantle-result.json', {})):
        raise ValueError('请先在「库存记录」核对上次拆解清单')
    if planned.get('deferredResume') is not None:
        from .deferred_resume import validate_plan
        validate_plan(root, baseline, exported, planned, ranks)
    # A refreshed login continues the interrupted round. A disc that reached +15 during this round
    # must still compete as an ordinary result, rather than becoming one of the original protected discs.
    if active_round and not same_export and planned.get('deferredResume') is None:
        from .service import preview, reuse_lineup_stock, round_fifteen
        original = ids.intersection(baseline['protected'])
        if round_fifteen(planned) - original:
            dictionary = read(wiki, {})
            names = equipment_names(dictionary) | cfg.get('aliases', {})
            stock = reuse_lineup_stock(root, cfg, rules, planned['inventory'], names, dictionary)
            planned = preview(root, wiki, snapshot=pinned, expected_inventory=planned['inventory'],
                              triage_only=bool(planned.get('triageOnly')), reuse_allocations=bool(field),
                              fifteen_at_start=original, lineup_stock=stock)
            if planned['issues']:
                raise ValueError('配装待复核 · '+' / '.join(planned['issues']))
    if revised:
        record, report = baseline, planned
    else:
        from .service import lineup_report_current
        if not lineup_report_current(planned, cfg):
            raise ValueError('三队计划使用旧版算法，请按当前规则重算')
        if working is None and active_round and not refreshed and baseline.get('lineupAlgorithm') != planned.get('lineupAlgorithm'):
            from .round_revision import reconcile_before_revision
            reconcile_before_revision(root, scanner, exported, ranks, baseline, wiki, guard)
            raise ValueError('旧轮次回执已核对，请用 replan_round.py 生成并启用新计划')
        record, directory, report = _open_round(root, baseline, exported, planned, rules, field,
                                                daily_ranks=ranks if working is not None else None, carry=carry)
    frozen, review = set(record['protected']), set(record['review'])
    rows = {r['exportUid']:r for r in report['discs']}
    lower_grades = {disc['id'] for disc in exported['discs'] if disc['rarity'] in ('A', 'B')}
    review.difference_update(lower_grades)
    plan_review = {uid for uid, row in rows.items() if uid not in lower_grades and _review(row)}
    names = equipment_names(read(wiki, {})) | cfg.get('aliases', {})
    discs = [dict(d, exportUid=d['id'], exportSet=d['setKey']) for d in exported['discs']]
    expected = {d['id']:d for d in discs}
    total = len(discs)
    view = dict(format='ZOD', version=1, dbVersion=2, source='OhMyZZZ CN', discs=discs,
                exportFile=exported['exportFile'], exportWrittenNs=exported['exportWrittenNs'],
                characters=exported['characters'], wengines=exported['wengines'], exportInventory=record['inventory'],
                audit=dict(game_total=total, exported=total, delta=0, incremental=True, verifiedUids=[]))
    history = read(root/'markers.json', {})
    old_marks = _pending_marks(history, rows)
    pending = pending_trial(root)
    if pending and pending.get('uid') not in ids:
        raise ValueError('上次试强化尚无本账号可核对的实物编号')
    final = {uid:expected[uid] for uid in read(directory/'queue.json')['carriedDone']} if revised else {}
    inherited = read(directory/'carry.json', {}) if record.get('ocrBaseInventory') else {}
    final.update((uid, expected[uid]) for uid in inherited.get('done', ()))
    restored = {}

    def persist(uid, stage, disc=None, row=None, **fields):
        receipt = dict(uid=uid, rank=ranks[uid], stage=stage, updatedNs=time_ns(), **fields)
        if revised:
            receipt['revision'] = record['revision']
        if expected[uid].get('ocrLocal'):
            receipt['ocrLocal'] = True
        if disc is not None:
            receipt.update(disc=disc, row=row)
        save(directory/f'uid-{uid}.json', receipt)
        restored[uid] = receipt

    def tier(uid, disc, row):
        persist(uid, 'tier', disc, row)
        expected[uid] = disc

    options = {'cache_path': directory/'lineup-stock.json'} if revised else {}
    actions = CurrentActions(app, scanner, report, view, cfg, names, guard, tier, **options)
    if revised and actions.lineup and actions.lineup.get('error'):
        raise ValueError(actions.lineup['error'])
    for receipt in sorted((read(p) for p in directory.glob('uid-*.json')), key=lambda r:r['updatedNs']):
        uid = receipt['uid']
        if uid not in ids or receipt['rank'] != ranks[uid] or revised and receipt.get('revision') != record['revision']:
            raise ValueError('断点中的盘号与当前获得顺序不符')
        restored[uid] = receipt
        disc = receipt.get('disc')
        if disc is not None:
            actions.restore(uid, disc, receipt['row'])
            expected[uid] = disc
            if receipt['stage'] == 'done':
                final[uid] = disc
    if revised:
        if pending and (pending.get('uid') not in restored or pending.get('submittedNs', 0) < record['startedNs']
                        or pending.get('lineupInventory') != record['inventory']):
            raise ValueError('未决强化缺少当前换版轮次的实物定位回执')
        if any(uid not in restored or entry.get('inventory') != record['inventory'] for uid,entry in old_marks.items()):
            raise ValueError('未决标记缺少当前换版轮次的实物定位回执')
    # Keep a controls-only sweep across interruptions. A finished sweep may try materials again.
    shortage = record.get('materialSweep')
    if shortage is None and not pending:
        previous = read(root/PROGRESS, {})
        if previous.get('startedNs') == record['startedNs'] and previous.get('stage') == 'error':
            shortage = next((r['reason'] for r in restored.values() if r['stage'] == 'deferred'
                             and r.get('reason') and r['updatedNs'] >= record['startedNs']), None)
    if shortage:
        actions.shortage = shortage
        if 'materialSweep' not in record:
            record['materialSweep'] = shortage
            save(root/CHECKPOINT, record)
    legacy = None if pending or shortage else _legacy_shortage(root, record, restored, names)
    if legacy:
        uid, actions.shortage = legacy
        prior = restored[uid]
        record['materialSweep'] = actions.shortage
        save(root/CHECKPOINT, record)
        persist(uid, 'deferred', prior['disc'], prior['row'], reason=actions.shortage, legacyInterruptedNs=prior['updatedNs'])
    def needed(uid):
        return (uid not in lower_grades and uid not in frozen and uid not in review
                and not _review(rows[uid]) and work_needed(rows[uid], cfg))

    # A later finished tier may have changed a previously completed peer's keep/discard decision.
    waiting = {uid for uid in ids if needed(uid)} | set(old_marks)
    if inherited:
        waiting.update(uid for uid in inherited['unfinished'] if uid not in restored)
    waiting.update(uid for uid, r in restored.items() if r['stage'] != 'done')
    if pending:
        waiting.add(pending['uid'])
    for uid in waiting:
        final.pop(uid, None)
    targets = set(waiting) | final.keys()
    # UIDs whose only remaining work is a tier the held materials cannot buy. Never done, never forgotten.
    deferred = {}
    marks_only = dict(cfg, autoUpgrade=False)
    last = {}
    def progress(stage, **fields):
        save(root/PROGRESS, dict(stage=stage, startedNs=record['startedNs'], updatedNs=time_ns(), targets=len(targets),
                                 pending=len(waiting), verified=len(final), deferred=len(deferred), **last, **fields))

    def defer(uid, disc, reason, **fields):
        if record.get('materialSweep') != reason:
            record['materialSweep'] = reason
            save(root/CHECKPOINT, record)
        persist(uid, 'deferred', disc, rows[uid], reason=reason, **fields)
        if disc is not None:
            expected[uid] = disc
        deferred[uid] = reason
        waiting.remove(uid)
    # A UID can enter review after a verified tier. On resume its saved current panel is the
    # read-only baseline for this invocation, while original plan reviews and +15 stay frozen.
    handoff_snapshot, _ = _merged_final_snapshot(
        {'_snapshot': exported}, (r['disc'] for r in restored.values() if r.get('disc')), set(),
        frozen, plan_review)
    handoff = start_single_pass(app, report, handoff_snapshot,
                               protected_uids=frozen, review_uids=review)
    try:
        progress('processing')
        if not waiting:
            from .warehouse import enter_warehouse
            from .cn_export import InventoryConflict
            count = enter_warehouse(scanner, guard)
            if count != total:
                second = enter_warehouse(scanner, guard)
                if second == count:
                    raise InventoryConflict(f'两次读到游戏仓库 {count} 张，国服库存 {total} 张')
                if second != total:
                    raise ValueError('仓库数量两次读取不一致，请重新打开仓库核对')
        with uid_reader(scanner, total, guard, names) as locate:
            while waiting:
                guard()
                recovery = set(old_marks) & waiting
                uid = pending['uid'] if pending else min(recovery or waiting, key=ranks.__getitem__)
                last = dict(lastUid=uid, lastRank=ranks[uid])
                progress('processing')
                prior = restored.get(uid, {})
                if (actions.shortage and not pending and uid not in old_marks and prior.get('stage') in (None, 'deferred', 'done')
                        and needed(uid) and not work_needed(rows[uid], marks_only)
                        and permit(dict(rows[uid], managedSpareLock=True), export=True)):
                    # Already locked and unmarked as planned: its only work is a tier the materials cannot buy.
                    # Adopting an existing game lock as this trial's spare lock waits for that tier's own visit.
                    defer(uid, prior.get('disc'), actions.shortage)
                    progress('processing')
                    continue
                previous = expected[uid]
                # A verified click/tier can land between the atomic operation and the orchestration receipt.
                trial = read(root/'upgrade-result.json', {}) if prior and not pending else {}
                if (trial.get('uid') == uid and trial.get('status') == 'verified'
                        and trial.get('submittedNs', 0) >= record['startedNs'] and trial['after']['level'] >= previous['level']):
                    previous = dict(trial['after'], id=uid, exportUid=uid)
                operation = max((e for e in history.values() if e.get('uid') == uid), key=lambda e:e.get('time', 0), default={}) if prior else {}
                if operation.get('result') and operation.get('time', 0)*1e9 >= record['startedNs']:
                    state = operation['result']
                    previous = dict(previous, lock=state['lock']=='locked', lockState=state['lock'],
                                    trash=state['mark']=='marked', markState=state['mark'])
                started = perf_counter()
                disc, _ = locate(uid, ranks[uid], previous, pending_trial=pending, allow_control_change=uid in old_marks)
                if previous.get('ocrLocal'):
                    disc['ocrLocal'] = True
                # Wall seconds per stage, so a live run shows where each UID's time went.
                timing = dict(locate.timing)
                guard()
                # A verified spend may still need replay into the pre-spend row, even after a second interruption.
                before = expected[uid] if expected[uid]['level'] != disc['level'] else disc
                persist(uid, 'selected', before, rows[uid])
                marker = old_marks.get(uid)
                reason = None
                resume_marker = (marker and marker.get('inventory') == record['inventory'] and prior.get('disc')
                                 and (marker.get('before') or marker.get('state') == 'released' and marker.get('result'))
                                 and uid not in frozen and uid not in review)
                if marker and not resume_marker:
                    view['discs'][actions.indices[uid]] = disc
                    reconcile_scan(root, view, names, verified_uids={uid})
                    history = read(root/'markers.json', {})
                    actions.marker.history = history
                    if uid in _pending_marks(history, rows):
                        raise ValueError('上次标记与当前实物无法对账，请在库存记录核对')
                    del old_marks[uid]
                    # Recovery establishes a manual protection. Do not use the pre-recovery plan to act on it.
                    review.add(uid)
                    record['review'] = sorted(review)
                    save(root/CHECKPOINT, record)
                elif uid not in frozen and uid not in review and not _review(rows[uid]):
                    disc = actions.apply(uid, disc)
                    timing.update(actions.timing)
                    old_marks.pop(uid, None)
                    reason = actions.deferred.get(uid)
                elif pending:
                    # Reconcile an already submitted spend without authorizing another click.
                    from .upgrade import recover
                    view['discs'][actions.indices[uid]] = disc
                    view['audit']['verifiedUids'] = [uid]
                    recover(root, pending, view)
                if pending and pending_trial(root):
                    raise ValueError('上次强化回执尚未对账，已停止本轮整理')
                pending = None
                if _review(rows[uid]):
                    review.add(uid)
                timing['total'] = round(perf_counter() - started, 3)
                if reason:
                    defer(uid, disc, reason, timing=timing)
                else:
                    persist(uid, 'done', disc, rows[uid], timing=timing)
                    expected[uid] = final[uid] = disc
                    waiting.remove(uid)
                if disc['level'] != previous['level']:
                    locate.after_upgrade(disc, expected)
                for changed in actions.changed - {uid}:
                    if needed(changed):
                        final.pop(changed, None)
                        waiting.add(changed)
                        targets.add(changed)
                    elif changed not in old_marks:
                        waiting.discard(changed)
                progress('processing')
        guard()
        result = None
        if field and not deferred:
            from .equip_targets import equip_cn_targets
            result = equip_cn_targets(app, scanner, cfg, planned, exported, field, names, wiki)
            if not result.is_success:
                raise ValueError(getattr(result, 'status', None) or '配装尚未核对完成')
        guard()
    except BaseException as exc:
        if last and last['lastUid'] in waiting:
            uid = last['lastUid']
            prior = restored.get(uid, {})
            persist(uid, 'interrupted', prior.get('disc'), prior.get('row'), error=str(exc))
        progress('error', error=str(exc))
        finalize_single_pass(app, handoff, [disc for uid, disc in final.items() if uid not in waiting],
                             unfinished_uids=waiting | deferred.keys(), protected_uids=frozen, review_uids=review, failure=exc)
        raise
    review.update(uid for uid, row in rows.items() if uid not in lower_grades and _review(row))
    record['review'] = sorted(review)
    if deferred:
        listed = [dict(uid=uid, rank=ranks[uid], level=expected[uid]['level'], target=(rows[uid].get('upgrade') or {}).get('target'))
                  for uid in sorted(deferred, key=ranks.__getitem__)]
        shown = '、'.join(f"{d['uid']}(#{d['rank']} +{d['level']}→+{d['target']})" for d in listed[:20])
        message = (f'{actions.shortage}：本轮 {len(targets)} 张目标中无须镀剂的动作已完成 {len(final)} 张，'
                   f'{len(deferred)} 张保留当前档位待补料后续升：{shown}' + (' 等' if len(listed) > 20 else '')
                   + ('；配装待强化完成后进行' if field else ''))
        progress('materials-deferred', error=message, deferredUids=listed)
        from .task_order import in_group_run
        if not in_group_run(app.ctx, app.group):
            # A standalone run still reports the deferral as its failed result; its salvage audit reads that.
            try:
                finalize_single_pass(app, handoff, list(final.values()), unfinished_uids=set(deferred),
                                     protected_uids=frozen, review_uids=review, failure=MaterialsDeferred(message))
            except MaterialsDeferred:
                record['materialSweep'] = ''
                save(root/CHECKPOINT, record)
                return app.round_fail(message)
        # In a host group a confirmed shortage is not a failure: the later tasks run, and the round stays
        # active so the next run re-reads each deferred UID and upgrades it normally.
        from .dismantle import finish_deferred
        verified = [restored[uid]['disc'] for uid in deferred if restored[uid].get('disc') is not None]
        native, reason = finish_deferred(app, handoff, list(final.values()) + verified, deferred_uids=set(deferred),
                                         protected_uids=frozen, review_uids=review)
        record['materialSweep'] = ''
        save(root/CHECKPOINT, record)
        if native == 'handoff':
            message += '；内置拆解只按已核实的弃置标记继续'
        elif native == 'empty':
            message += '；本轮没有可拆的盘，跳过内置拆解'
        elif native == 'skipped':
            message += f'；本次跳过内置拆解，其余任务照常：{reason}'
        # ManagerApp leaves today's record open, neither done nor failed: a same-day rerun of the group
        # passes this guard again before the native task, and nothing reads the shortage as a failure.
        app.materials_pending = True
        progress('materials-deferred', error=message, deferredUids=listed, native=native, nativeReason=reason)
        return app.round_success(message)
    try:
        finalize_single_pass(app, handoff, list(final.values()), unfinished_uids=(), protected_uids=frozen, review_uids=review)
    except Exception as exc:
        progress('handoff-blocked', error=str(exc))
        save(root/CHECKPOINT, record)
        raise
    save(root/CHECKPOINT, dict(record, stage='done', finished=time_ns(), checkedThisRun=len(final)))
    progress('done')
    if result is not None:
        return result
    if record.get('deferredResume'):
        return app.round_success(f'原缺料延后 {len(record["deferredResume"]["deferred"])} 张已续跑完成 {len(final)} 张；其余库存本轮未处理')
    return app.round_success(f'国服库存 {total} 张，逐张处理完成 {len(final)} 张')
