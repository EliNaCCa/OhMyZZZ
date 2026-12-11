"""Bind a material-deferred round to confirmed post-salvage exports, without game input."""
from collections import Counter
from copy import deepcopy
from pathlib import Path

from .disc_order import snapshot_ranks, trusted_ranks
from .incremental_marks import FILE, INSPECT_PROGRESS
from .salvage_audit import uid_item
from .single_pass import _review
from .store import config, digest, fingerprint, read, save


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _uid_key(uid):
    return (0, int(uid)) if uid.isdecimal() else (1, uid)


def _same_fields(before, after):
    from scripts.standalone_final_audit import _same_fields as changed

    return changed(before, after)


def _held_row(disc, original, reason, protected):
    """Keep an out-of-scope physical UID visible but unable to authorize work or salvage."""
    row = deepcopy(original) if original is not None else {}
    row.update(fp=fingerprint(disc), id=disc['id'], exportUid=disc['id'], set=disc.get('exportSet', disc['setKey']),
               slot=str(disc['slotKey']), main=disc['mainStatKey'], level=disc['level'],
               location=disc.get('location', ''), rolls={s['key']:s['upgrades'] for s in disc['substats']},
               observedValues=disc.get('observedValues'), scannedLock=disc.get('lockState', 'unknown'),
               marked=disc.get('trash') is True, ownerState=disc.get('ownerState', 'unknown'),
               managedSpareLock=False, manualKeep=False, manualUnlock=False, ambiguous=False)
    row.setdefault('reasons', [])
    row.setdefault('recommendations', [])
    row.setdefault('explanation', [])
    row.setdefault('ruleUses', [])
    row.setdefault('pinKeys', ['cn-uid/'+disc['id']])
    for key in ('upgrade', 'upgradeFloor', 'spendingFloors', 'checkForDiscard', 'outgrown', 'markConflict'):
        row.pop(key, None)
    if protected:
        row['frozenFifteen'] = True
        row.setdefault('review', [])
        return row
    row.pop('frozenFifteen', None)
    old_review = list(row.get('review') or [])
    row.update(decision='待复核', qualityDecision='待复核', review=[*old_review, reason])
    return row


def _build_plan(base_plan, manifest, current, exported, ranks, deferred):
    rows = {row['exportUid']:row for row in base_plan['discs']}
    protected = set(manifest['protectedUids'])
    old_review = set(manifest['reviewUids'])
    added = sorted(set(ranks) - {row['exportUid'] for row in base_plan['discs']}, key=_uid_key)
    actual = {disc['id']:disc for disc in exported['discs']}
    deferred_rows = {entry['uid']:entry['row'] for entry in deferred}
    scope = deferred_rows.keys()
    planned_rows = []
    for uid in sorted(actual, key=lambda item:ranks[item]):
        if uid in scope:
            row = deepcopy(deferred_rows[uid])
        else:
            reason = '第一轮轮初 +15，续跑继续只读' if uid in protected else '不在原缺料延后集合，本次续跑不处理'
            row = _held_row(actual[uid], rows.get(uid), reason, uid in protected)
        planned_rows.append(row)
    resume = dict(version=1, account=manifest['account'], startedNs=manifest['startedNs'],
                  planDigest=manifest['planDigest'], sourceManifestDigest=digest(manifest),
                  sourceInventory=manifest['workingInventory'],
                  currentInventory=digest(exported), exportFile=exported['exportFile'],
                  exportWrittenNs=exported['exportWrittenNs'], login=exported['verifiedLogin']['login'],
                  protectedUids=sorted(protected, key=_uid_key), reviewUids=sorted(old_review, key=_uid_key),
                  deferred=deferred, addedUids=added, batchHistory=deepcopy(current.get('batchHistory', [])))
    public_deferred = [{key:value for key, value in entry.items() if key != 'row'} for entry in deferred]
    resume['deferred'] = public_deferred
    planned = dict(base_plan, discs=planned_rows, inventory=digest(exported), issues=[],
                   networkPreview=True, assignments={}, previewBindings={}, reusedAssignments=False,
                   deferredResume=resume)
    planned['counts'] = dict(Counter(row['decision'] for row in planned_rows))
    planned['qualityCounts'] = dict(Counter(row.get('qualityDecision', '待复核') for row in planned_rows))
    # The private planning row is needed by CurrentActions; the durable scope receipt never carries old ranks.
    result = dict(resume, deferred=deferred)
    return planned, result


def prepare(root, manifest, expected, receipts, rank_state, after=None, count_receipt=None):
    """Replay salvage receipts and create a scoped plan for the unchanged normal ranked entry.

    A later complete export may contain newly acquired UIDs. They remain visible for correct new
    ranks but are review-only in this plan. Missing old UIDs and changed surviving panels are fatal.
    """
    from scripts.standalone_final_audit import _export_evidence, advance_batch

    _require(manifest.get('deferredUids'), '原轮没有可续跑的缺料延后 UID')
    current = manifest
    before = expected
    for receipt in receipts:
        current = advance_batch(current, before, receipt)
        before = current['currentSnapshot']
    _require(current.get('currentSnapshot') is not None, '缺少已确认批后实物快照')
    _require(current.get('batchHistory'), '缺料续跑至少需要一批实际拆解回执')
    if after is None:
        after = current['currentSnapshot']
        count_receipt = current['currentCountReceipt']
        _require(current.get('currentExportWrittenNs') is not None
                 and current['batchHistory'][-1].get('evidenceKind') == 'complete-inventory',
                 '最后一批只有推导快照，续跑需要正常登录导出的完整库存')
        earliest = current['batchHistory'][-1]['submittedAt']
        _export_evidence(manifest, after, count_receipt, earliest, inclusive=True)
    else:
        _require(count_receipt is not None, '批后新导出缺少同登录仓库数量回执')
        _export_evidence(manifest, after, count_receipt, current['currentObservedAt'])
        old = {disc['id']:disc for disc in current['currentSnapshot']['discs']}
        new = {disc['id']:disc for disc in after['discs']}
        _require(len(old) == len(current['currentSnapshot']['discs']) and len(new) == len(after['discs']),
                 '批后实物 UID 有重复')
        _require(not (old.keys() - new.keys()), '最后回执后有旧 UID 消失，不能按缺料续跑解释')
        changed = [uid for uid in old.keys() & new.keys() if _same_fields(old[uid], new[uid])]
        _require(not changed, '最后回执后存活盘面发生变化: '+','.join(sorted(changed, key=_uid_key)))
    _require(count_receipt.get('inventoryDigest') == digest(after), '数量回执没有绑定本次完整库存摘要')
    ranks = snapshot_ranks(rank_state, after)
    _require(ranks is not None, '新获得顺序号未绑定本次完整导出')
    if after is current.get('currentSnapshot'):
        _require(ranks == current['currentWarehouseRanks'], '批后回执与正常导出的新顺序号不一致')
    _require(count_receipt['warehouseTotal'] == len(after['discs']) == len(ranks), '批后 UID 数量与仓库计数不符')

    progress = read(root/INSPECT_PROGRESS)
    directory = root/'mark-actions'/str(manifest['startedNs'])
    base_plan = read(directory/'plan.json')
    _require(progress.get('stage') == 'materials-deferred' and progress.get('startedNs') == manifest['startedNs']
             and digest(base_plan) == manifest['planDigest'], '原缺料进度或计划已变化')
    listed = {item['uid']:item for item in progress.get('deferredUids', [])}
    _require(set(listed) == set(manifest['deferredUids']) and len(listed) == len(manifest['deferredUids']),
             '原缺料 UID 清单不一致')
    expected_discs = {disc['id']:disc for disc in expected['discs']}
    base_rows = {row['exportUid']:row for row in base_plan['discs']}
    actual = {disc['id']:disc for disc in after['discs']}
    protected = set(manifest['protectedUids'])
    review = set(manifest['reviewUids'])
    _require(protected | review <= actual.keys(), '轮初保护或旧待核 UID 在批后库存中缺失')
    for uid in protected:
        _require(actual[uid]['level'] == 15, f'轮初保护 UID {uid} 不是 +15')
    deferred = []
    for uid in sorted(listed, key=lambda item:ranks.get(item, 10**30)):
        _require(uid in actual, f'缺料 UID {uid} 已在批后库存中消失')
        item = listed[uid]
        receipt = read(directory/f'uid-{uid}.json')
        row = deepcopy(receipt.get('row') or base_rows[uid])
        disc = actual[uid]
        _require(receipt.get('stage') == 'deferred' and uid_item(expected_discs[uid]) == uid_item(disc)
                 and row.get('level') == item.get('level') == disc['level']
                 and row.get('fp') == fingerprint(disc) and row.get('observedValues') == disc.get('observedValues')
                 and ((row.get('upgrade') or {}).get('target') == item.get('target')),
                 f'UID {uid} 的延后等级、下一档或盘面未绑定批后实物')
        target = item['target']
        _require(type(target) is int and target == 3*(disc['level']//3+1) <= 15,
                 f'UID {uid} 的下一档不是当前等级的相邻档')
        deferred.append(dict(uid=uid, warehouseRank=ranks[uid], level=disc['level'], target=target,
                             fingerprint=fingerprint(disc), observedValues=disc.get('observedValues'), row=row))
    planned, resume = _build_plan(base_plan, manifest, current, after, ranks, deferred)
    receipt_digests = [digest(receipt) for receipt in receipts]
    planned['deferredResume']['receiptDigests'] = receipt_digests
    resume['receiptDigests'] = receipt_digests
    return dict(accepted=True, status='ready', account=manifest['account'],
                exported=after, planned=planned, ranks=ranks, current=current, resume=resume,
                summary=dict(deferred=len(deferred), protected=len(protected), oldReview=len(review),
                             added=len(resume['addedUids']), batches=len(current['batchHistory']),
                             warehouseTotal=len(after['discs']), inventoryDigest=digest(after),
                             rankBinding='normal-export-bound'))


def validate_plan(root, baseline, exported, planned, ranks):
    """Gate the one normal-path exception that skips a full re-plan for this scoped continuation."""
    resume = planned.get('deferredResume')
    continued = baseline.get('deferredResume') if isinstance(baseline, dict) else None
    original_started = continued.get('startedNs') if continued else baseline.get('startedNs')
    original_inventory = continued.get('sourceInventory') if continued else baseline.get('inventory')
    _require(isinstance(resume, dict) and resume.get('version') == 1
             and baseline.get('version') == 2 and baseline.get('stage') == 'active'
             and baseline.get('account') == root.name == resume.get('account')
             and (continued is None or continued == resume)
             and resume.get('startedNs') == original_started
             and resume.get('sourceInventory') == original_inventory
             and resume.get('currentInventory') == digest(exported)
             and resume.get('exportFile') == exported.get('exportFile')
             and resume.get('exportWrittenNs') == exported.get('exportWrittenNs')
             and resume.get('protectedUids') == baseline.get('protected')
             and set(resume.get('reviewUids', ())) <= set(baseline.get('review', ()))
             and (continued is not None or resume.get('reviewUids') == baseline.get('review')),
             '缺料续跑计划未绑定原轮、账号、保护集合或本次导出')
    original_plan = read(root/'mark-actions'/str(original_started)/'plan.json')
    _require(digest(original_plan) == resume.get('planDigest') and resume.get('batchHistory'),
             '缺料续跑缺少原计划摘要或实际拆解批回执')
    progress = read(root/INSPECT_PROGRESS)
    expected = {item['uid']:item for item in progress.get('deferredUids', [])}
    deferred = {item['uid']:item for item in resume.get('deferred', [])}
    scope_matches = expected.keys() <= deferred.keys() if continued else expected.keys() == deferred.keys()
    _require(progress.get('stage') == 'materials-deferred' and progress.get('startedNs') == baseline['startedNs']
             and len(deferred) == len(resume['deferred']) and scope_matches, '续跑范围不是原轮缺料延后集合')
    rows = {row['exportUid']:row for row in planned['discs']}
    discs = {disc['id']:disc for disc in exported['discs']}
    _require(rows.keys() == discs.keys() == ranks.keys(), '续跑计划、库存或新顺序号 UID 不完整')
    current_directory = root/'mark-actions'/str(baseline['startedNs'])
    for uid, item in expected.items():
        entry = deferred[uid]
        row, disc = rows[uid], discs[uid]
        if continued:
            receipt = read(current_directory/f'uid-{uid}.json')
            _require(receipt.get('stage') == 'deferred' and receipt.get('rank') == ranks[uid],
                     f'UID {uid} 的当前续跑回执或新顺序号不符')
            row = receipt.get('row') or row
            disc = receipt.get('disc') or disc
        _require(entry.get('warehouseRank') == ranks[uid]
                 and item.get('level') == disc['level'] == row.get('level')
                 and item.get('target') == (row.get('upgrade') or {}).get('target')
                 and row.get('fp') == fingerprint(disc)
                 and row.get('observedValues') == disc.get('observedValues'),
                 f'UID {uid} 的新顺序号、延后等级、下一档或盘面不符')
        if not continued:
            _require(entry.get('level') == item['level'] and entry.get('target') == item['target']
                     and entry.get('fingerprint') == row['fp']
                     and entry.get('observedValues') == row['observedValues'],
                     f'UID {uid} 的原延后回执与续跑计划不符')
    protected = set(resume['protectedUids'])
    _require({uid for uid, row in rows.items() if row.get('frozenFifteen')} == protected,
             '第一轮 +15 保护集合被扩大或缩减')
    for uid, row in rows.items():
        if uid not in deferred and uid not in protected:
            _require(_review(row) and not row.get('upgrade') and not row.get('checkForDiscard'),
                     f'范围外 UID {uid} 仍可能被执行')


def write_bundle(result, output):
    _require(result.get('accepted') is True, '实物或计划证据未通过，不写出续跑包')
    output = Path(output)
    _require(not output.exists(), '输出目录已存在')
    output.mkdir(parents=True)
    save(output/'inventory.json', result['exported'])
    save(output/'plan.json', result['planned'])
    save(output/'resume.json', result['resume'])
    return output


def run_saved(app, scanner, bundle, wiki):
    """Resume through the existing ranked round entry; this function is never called by offline preparation."""
    from .single_pass import run_ranked

    bundle = Path(bundle)
    exported = read(bundle/'inventory.json')
    planned = read(bundle/'plan.json')
    baseline = read(app.root/FILE)
    _require(read(app.root/'cn-inventory.json') == exported, '当前账号正常导出与续跑包不一致')
    ranks = trusted_ranks(app.root, exported)
    _require(ranks is not None, '当前账号没有绑定本次导出的新获得顺序号')
    validate_plan(app.root, baseline, exported, planned, ranks)
    cfg = config(app.root)
    rules = read(app.root/'rules.json', {})
    return run_ranked(app, scanner, exported, planned, (cfg, rules, []), wiki, None, baseline, ranks)
