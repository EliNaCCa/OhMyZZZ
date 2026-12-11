"""Read a completed standalone ranked round and verify UID-specific salvage evidence. No game input.

CLI: python standalone_salvage.py ACCOUNT_DIR ATTEMPT_RESULT STARTED_NS ATTEMPT_AT PLAN_DIGEST
The result is JSON on stdout. Supply the expected attempt's `at` from its launch progress.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.disc_order import trusted_ranks
from drive_disc_manager.salvage_audit import needs_review, uid_item
from drive_disc_manager.stat_reading import checked_values
from drive_disc_manager.store import digest, fingerprint, read

BATCH_LIMIT = 300


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _salvage_controls(disc):
    return (disc.get('markState') == 'marked' and disc.get('trash') is True
            and disc.get('lockState') == 'unlocked' and disc.get('lock') is False
            and disc.get('ownerState') == 'bag' and disc.get('location') == '')


def _panel(disc):
    return dict(item=uid_item(disc), values=checked_values(disc, 1))


def _revision_basis(root, directory, checkpoint, raw, ranks, plan):
    from drive_disc_manager.round_revision import file_hash, load_manifest, physical_view
    from drive_disc_manager.single_pass import _review, _same_export
    revision = load_manifest(directory)
    parent = read(directory/'parent-checkpoint.json')
    frozen = set(checkpoint['protected'])
    _require(revision['revision'] == checkpoint['revision'] and revision['parent'] == parent['startedNs'] == checkpoint['parentStartedNs']
             and revision['account'] == parent['account'] == root.name and _same_export(parent, raw)
             and revision['rawInventory'] == parent['inventory'] == digest(raw)
             and revision['inventory'] == checkpoint['inventory'] == plan['inventory']
             and revision['configuration'] == checkpoint['configuration'] and revision['rulesDigest'] == checkpoint['rulesDigest']
             and revision['lineupAlgorithm'] == plan['lineupAlgorithm'] == checkpoint['lineupAlgorithm']
             and frozen == set(parent['protected']) == set(revision['protected'])
             and set(parent['review']) <= set(revision['review']) <= set(checkpoint['review']), '换版来源或保护集合不符')
    old_dir = root/'mark-actions'/str(parent['startedNs'])
    old_files = [old_dir/'plan.json', *old_dir.glob('uid-*.json')]
    prefix = old_dir.relative_to(root).as_posix() + '/'
    _require({p.relative_to(root).as_posix():file_hash(p) for p in old_files} ==
             {k:v for k,v in revision['inputDigests'].items() if k.startswith(prefix)}, '旧轮逐 UID 证据已变化')
    old_plan = read(old_files[0])
    initial_review = {r['exportUid'] for r in old_plan['discs'] if _review(r)}
    _require(old_plan['inventory'] == parent['inventory'] and initial_review <= set(parent['review'])
             and {r['exportUid'] for r in old_plan['discs'] if r.get('frozenFifteen')} == frozen, '旧轮初保护计划不符')
    evidence = read(directory/'parent-evidence.json')
    physical, done = physical_view(raw, ranks, parent, (read(p) for p in old_files[1:]), evidence['spends'], evidence['markers'])
    working = read(directory/'working-inventory.json')
    _require(physical == working and digest(working) == revision['inventory'], '旧轮已核实操作与换版实物摘要不符')
    for before, after in zip(raw['discs'], working['discs']):
        if before['id'] in frozen or before['id'] in initial_review:
            _require(uid_item(before) == uid_item(after) and all(before.get(k) == after.get(k)
                     for k in ('trash', 'lock', 'location', 'observedValues')), f"轮初保护 UID {before['id']} 在换版前发生变化")
    queue = read(directory/'queue.json')
    carry, work = set(queue['carriedDone']), set(queue['work'])
    _require(carry == done - work - frozen - set(revision['review']) and len(carry) == len(queue['carriedDone'])
             and work <= ranks.keys() and len(work) == len(queue['work']) and not work & (frozen | set(revision['review'])),
             '换版继承完成或待处理 UID 不符')
    return working, carry


def final_state(root, manifest):
    """Reopen the exact verified physical snapshot and planning rows used for the departure audit."""
    proof, merged, rows = _recover(root, Path(manifest['attemptResult']), manifest['startedNs'],
                                   manifest['attemptAt'], manifest['planDigest'], require_current=False)
    _require(proof['executionInventory'] == manifest['executionInventory'] and proof['revision'] == manifest['revision'],
             '拆解回执与最终实物摘要不符')
    return merged, rows


def recover(root, attempt_result, started_ns, attempt_at, plan_digest):
    return _recover(root, attempt_result, started_ns, attempt_at, plan_digest)[0]


def _deferred_basis(directory, checkpoint, progress, result, ranks, started_ns, finished, physical, rows):
    listed = progress.get('deferredUids')
    _require(progress.get('stage') == 'materials-deferred' and checkpoint.get('stage') == 'active'
             and checkpoint.get('materialSweep') == '' and result.get('success') is False
             and isinstance(listed, list) and listed and len(listed) == progress.get('deferred')
             and result.get('message') == progress.get('error'), '缺料延后回执与整轮断点不符')
    deferred = {}
    for item in listed:
        uid = item.get('uid')
        receipt = read(directory / f'uid-{uid}.json')
        disc = receipt.get('disc') or physical.get(uid)
        _require(uid in ranks and uid not in deferred and item.get('rank') == ranks[uid] == receipt.get('rank')
                 and receipt.get('stage') == 'deferred' and receipt.get('reason')
                 and receipt.get('revision') == checkpoint.get('revision')
                 and started_ns <= receipt.get('updatedNs', 0) <= finished
                 and disc and item.get('level') == disc['level'] and disc.get('trash') is False
                 and ((receipt.get('row') or rows[uid]).get('upgrade') or {}).get('target') == item.get('target'),
                 f'UID {uid} 的缺料延后回执不符')
        deferred[uid] = dict(receipt, disc=disc)
    return deferred


def _recover(root, attempt_result, started_ns, attempt_at, plan_digest, *, require_current=True):
    from drive_disc_manager.dismantle import _merged_final_snapshot
    from drive_disc_manager.incremental_marks import FILE, INSPECT_PROGRESS, check_file
    from drive_disc_manager.owned_stock import STOCK_REVISION
    from drive_disc_manager.single_pass import _review, _same_export
    from drive_disc_manager.store import config
    from drive_disc_manager.salvage_audit import native_block_reason

    checkpoint = read(root / FILE)
    progress = read(root / INSPECT_PROGRESS)
    blocked = progress.get('stage') == 'handoff-blocked' and checkpoint.get('stage') == 'active'
    material_deferred = progress.get('stage') == 'materials-deferred' and checkpoint.get('stage') == 'active'
    _require(checkpoint.get('version') == 2 and checkpoint.get('account') == root.name
             and checkpoint.get('startedNs') == progress.get('startedNs') == started_ns
             and (blocked or material_deferred or checkpoint.get('stage') == progress.get('stage') == 'done')
             and progress.get('pending') == 0 and checkpoint.get('field') is None,
             '指定的独立逐盘整理尚无同轮完成回执')
    launch = read(attempt_result.with_suffix('.progress.json'))
    result = read(attempt_result)
    finished = progress['updatedNs'] if blocked or material_deferred else checkpoint['finished']
    _require(launch['at'] == result.get('at') == attempt_at
             and attempt_at * 1e9 <= finished <= progress['updatedNs']
             and attempt_result.stat().st_mtime_ns >= finished, '指定启动回执与本轮不符')
    if blocked:
        handoff = read(root / 'dismantle-preview.json')
        reason = native_block_reason(handoff)
        _require(reason and result.get('success') is False
                 and reason == result.get('error') == progress.get('error') == handoff.get('nativeBlockReason')
                 and handoff.get('handoffBlocked') is True and handoff.get('nativeAllowed') is False
                 and handoff.get('singlePass') is True and handoff.get('unfinishedUids') == []
                 and handoff.get('account') == int(root.name) and handoff.get('started', 0) >= attempt_at
                 and handoff.get('operationInventory') == checkpoint['inventory'], '原生交接未证明逐盘完成')
    elif not material_deferred:
        _require(result.get('success') is True and result.get('stage') == '整理入口返回' and not result.get('error'),
                 '指定启动回执未与本次成功返回对应')
    exported = read(root / 'cn-inventory.json')
    _require(_same_export(checkpoint, exported)
             and digest(config(root)) == checkpoint['configuration'] and digest(read(root/'rules.json', {})) == checkpoint['rulesDigest']
             and exported.get('verifiedLogin', {}).get('account') == root.name, '账号、库存、配置或规则已变化')
    check_file(exported)
    ranks = trusted_ranks(root, exported)
    directory = root / 'mark-actions' / str(started_ns)
    plan = read(directory / 'plan.json')
    raw_inventory = digest(exported)
    carry = set()
    if checkpoint.get('revision'):
        _require(ranks, '换版缺少可信顺序号')
        exported, carry = _revision_basis(root, directory, checkpoint, exported, ranks, plan)
    else:
        _require(raw_inventory == checkpoint['inventory'], '轮初导出与回执绑定不符')
    _require(digest(plan) == plan_digest and plan['inventory'] == checkpoint['inventory']
             and plan['configuration'] == checkpoint['configuration'] and not plan['issues'], '轮初计划不符')
    if require_current and plan.get('ownedStock'):
        _require(plan.get('stockRevision') == STOCK_REVISION, '留盘规则已更新，旧拆解清单不可继续使用')
    rows = {row['exportUid']: row for row in plan['discs']}
    _require(ranks and rows.keys() == ranks.keys() and len(rows) == len(plan['discs']) == len(exported['discs'])
             and launch['total'] == result['total'] == len(rows), '全仓数量、UID 或获得顺序号不符')
    _require(not needs_review(read(root / 'dismantle-result.json', {}))
             and read(root / 'upgrade-result.json', {}).get('status') != 'pending'
             and not any(entry.get('state') in ('pending', 'released') for entry in read(root / 'markers.json', {}).values()),
             '仍有未对账操作')
    frozen = set(checkpoint['protected'])
    initial_review = {uid for uid, row in rows.items() if _review(row)}
    review = set(checkpoint['review'])
    _require(frozen == {uid for uid, row in rows.items() if row.get('frozenFifteen')}
             and initial_review <= review <= rows.keys(), '轮初保护或待核 UID 不符')
    final, deferred = {}, {}
    if material_deferred:
        deferred = _deferred_basis(directory, checkpoint, progress, result, ranks, started_ns, finished,
                                   {d['id']:d for d in exported['discs']}, rows)
    inherited = {d['id']:dict(d, exportUid=d['id'], exportSet=d['setKey']) for d in exported['discs'] if d['id'] in carry}
    for path in directory.glob('uid-*.json'):
        receipt = read(path)
        uid = receipt['uid']
        if uid in deferred:
            continue
        _require(path.name == f'uid-{uid}.json' and uid in ranks and uid not in final
                 and ranks[uid] == receipt['rank'] and receipt['stage'] == 'done'
                 and receipt.get('revision') == checkpoint.get('revision')
                 and started_ns <= receipt['updatedNs'] <= finished, f'UID {uid} 的完成回执不符')
        disc, row = receipt['disc'], receipt['row']
        _require(uid == disc['id'] == disc.get('exportUid') == row['id'] == row['exportUid']
                 and row['level'] == disc['level'] and row['fp'] == fingerprint(disc)
                 and row['observedValues'] == disc['observedValues'], f'UID {uid} 的最终盘面与决策不符')
        final[uid], rows[uid] = disc, row
    new_done = set(final)
    final = inherited | final
    _require(len(final) == progress['verified'], '逐 UID 完成数与最终交接不符')
    if not blocked and not material_deferred:
        _require(len(final) == checkpoint['checkedThisRun']
                 and result.get('message') == f'国服库存 {len(rows)} 张，逐张处理完成 {len(final)} 张',
                 '逐 UID 完成数与最终交接不符')
    # A disc can legitimately reach review after an upgrade. Read-only comparison is against
    # the initial sets. The final union excludes those new review UIDs from every batch below.
    merged, original = _merged_final_snapshot({'_snapshot': exported}, final.values(), set(deferred), frozen, initial_review)
    if deferred:
        merged = dict(merged, discs=[deferred[d['id']]['disc'] if d['id'] in deferred else d for d in merged['discs']])
    execution_inventory = digest(merged)
    if blocked:
        _require(execution_inventory == handoff.get('executionInventory') == handoff.get('inventory')
                 and frozen == set(handoff['protectedUids']) and review == set(handoff['reviewUids']),
                 '交接回执与逐 UID 盘面不符')
    for uid, disc in final.items():
        before, after = uid_item(original[uid]), uid_item(disc)
        _require(all(before[k] == after[k] for k in ('set', 'slot', 'main', 'rarity'))
                 and before['level'] <= after['level']
                 and (before['level'] != after['level'] or before['rolls'] == after['rolls'])
                 and all(after['rolls'].get(k, 0) >= n for k, n in before['rolls'].items()),
                 f'UID {uid} 的最终盘面与轮初实物不符')
    whitelist, needs_controls = {}, {}
    for disc in sorted(merged['discs'], key=lambda d: ranks[d['id']]):
        uid = disc['id']
        row = rows[uid]
        if (uid in deferred or uid in frozen or uid in review or _review(row) or row.get('manualKeep') or row.get('manualUnlock')
                or row.get('markConflict') or row.get('needsUnequip') or row.get('upgrade')
                or row['decision'] not in ('已弃置', '弃置候选') or row.get('qualityDecision') != '弃置'
                or disc.get('markState') != 'marked' or disc.get('trash') is not True or disc.get('lock') is not False
                or disc.get('lockState') == 'locked' or disc.get('ownerState') == 'worn' or disc.get('location')):
            continue
        evidence = dict(warehouseRank=ranks[uid], **_panel(disc))
        _require(evidence['values'] and row.get('marked') is True, f'UID {uid} 的弃置盘面证据不全')
        if uid in final:
            _require(_salvage_controls(disc) and disc.get('observedGrade') == disc['rarity']
                     and (uid not in new_done or row.get('scannedLock') == 'unlocked' and row.get('ownerState') == 'bag'),
                     f'UID {uid} 的最终控件不一致')
            whitelist[uid] = evidence
        else:
            needs_controls[uid] = evidence
    manifest = dict(account=root.name, startedNs=started_ns, finishedNs=finished, planDigest=plan_digest,
                    attemptResult=str(attempt_result.resolve()), attemptAt=attempt_at, revision=checkpoint.get('revision'),
                    inventory=raw_inventory, workingInventory=checkpoint['inventory'], executionInventory=execution_inventory,
                    verified=len(final), carriedDoneUids=sorted(carry-new_done), newDoneUids=sorted(new_done),
                    deferredUids=sorted(deferred, key=ranks.__getitem__),
                    protectedUids=sorted(frozen), reviewUids=sorted(review), whitelist=whitelist, needsControls=needs_controls)
    return manifest, merged, rows


def _match(entry, disc):
    _require(_salvage_controls(disc) and disc.get('observedGrade') == disc.get('rarity')
             and entry['values'] and _panel(disc) == {'item': entry['item'], 'values': entry['values']},
             '选中实物的盘面、品级、标记、锁定或穿戴不符')


def confirm_controls(manifest, readings):
    """Accept repeated, rank-bound warehouse observations from uid_reader, before any dismantling."""
    ready = dict(manifest['whitelist'])
    pending = dict(manifest['needsControls'])
    for rank, disc in readings:
        uid = disc['exportUid']
        entry = pending.get(uid)
        _require(entry and uid == disc['id'] and rank == entry['warehouseRank'], '补读 UID 或获得顺序号不符')
        _match(entry, disc)
        ready[uid] = pending.pop(uid)
    return dict(manifest, whitelist=ready, needsControls=pending)


def prior_marked_readings(root, manifest, audit):
    """Reuse only UID/rank-bound controls for untouched discs of this exact login."""
    exported = read(root / 'cn-inventory.json')
    ranks = trusted_ranks(root, exported)
    _require(digest(exported) == manifest['inventory'] and ranks
             and exported['verifiedLogin']['account'] == root.name == manifest['account']
             and audit['login'] == exported['verifiedLogin']['login']
             and audit['finished'] * 1e9 < manifest['startedNs']
             and audit['stage'] == '本轮核对完成', '旧标复读与当前账号、登录或轮次不符')
    expected = {d['id']: ranks[d['id']] for d in exported['discs'] if d.get('markState') == 'marked'}
    records = {row['uid']: row for row in audit['results']}
    _require(audit['warehouseTotal'] == len(ranks) and audit['targetSignature'] == digest(sorted(expected.items()))
             and records.keys() == expected.keys() and len(records) == len(audit['results']) == audit['verified']
             and not (audit['remaining'] or audit['mismatches'] or audit['unread']), '旧标复读清单不完整')
    for uid, entry in manifest['needsControls'].items():
        row = records.get(uid)
        if row is None:
            continue
        _require(row['number'] == expected[uid] == entry['warehouseRank'] and row['status'] == 'verified'
                 and not row['differences'] and row['expectedKey'] == row['observedKey'], f'旧标 UID {uid} 未核实')
        for key in ('observed', 'secondObserved', 'bound'):
            _match(entry, row[key])
        yield row['number'], dict(row['bound'], id=uid, exportUid=uid)


def batches(manifest, size=BATCH_LIMIT):
    """Split the remaining whitelist into at most 300, or a smaller explicitly requested batch."""
    _require(type(size) is int and 0 < size <= BATCH_LIMIT, '逐批数量必须为 1 至 300')
    ordered = sorted(manifest['whitelist'], key=lambda uid: manifest['whitelist'][uid]['warehouseRank'])
    return [ordered[i:i + size] for i in range(0, len(ordered), size)]


def verify_selection(manifest, expected, page_order, selected, count, capacity):
    """Verify any nonempty selection up to the page capacity; a full 300 is never required.

    page_order maps independently established current salvage positions to UID, never warehouse ranks.
    selected contains (absolute salvage position, detail reading) for each observed checkmark.
    count and capacity are separately read from the game's selection counter.
    """
    _require(type(count) is int and type(capacity) is int and 0 < count <= capacity == BATCH_LIMIT
             and count == len(expected) == len(set(expected)) == len(selected), '拆解页张数或上限不符')
    _require(len(set(page_order.values())) == len(page_order), '拆解页 UID 顺序有重复')
    remaining = set(expected)
    _require(remaining <= manifest['whitelist'].keys(), '批次含白名单外 UID')
    for position, disc in selected:
        uid = page_order.get(position)
        _require(type(position) is int and position > 0 and uid in remaining
                 and disc.get('exportUid', uid) == uid, '拆解页存在错选、重复或未绑定的格子')
        _match(manifest['whitelist'][uid], disc)
        remaining.remove(uid)
    return list(expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account_dir', type=Path)
    parser.add_argument('attempt_result', type=Path)
    parser.add_argument('started_ns', type=int)
    parser.add_argument('attempt_at', type=float)
    parser.add_argument('plan_digest')
    parser.add_argument('--prior-audit', type=Path, help='同次登录已标盘的仓库逐 UID 复读回执')
    args = parser.parse_args()
    root = args.account_dir.resolve()
    sys.path.append(str(root.parents[2] / 'src'))
    report = recover(root, args.attempt_result, args.started_ns, args.attempt_at, args.plan_digest)
    if args.prior_audit:
        audit = read(args.prior_audit)
        report = confirm_controls(report, prior_marked_readings(root, report, audit))
        report['priorAudit'] = dict(file=str(args.prior_audit), digest=digest(audit), login=audit['login'])
    print(json.dumps(dict(report, batches=batches(report)), ensure_ascii=False))


if __name__ == '__main__':
    main()
