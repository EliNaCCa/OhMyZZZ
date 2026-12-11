"""Reconcile a completed standalone round with a later full export. Read-only; no game input.

CLI: python standalone_final_audit.py ACCOUNT_DIR ATTEMPT_RESULT STARTED_NS ATTEMPT_AT PLAN_DIGEST
     AFTER_INVENTORY WAREHOUSE_COUNT
AFTER_INVENTORY is the plugin-normalized CN inventory from a later login. WAREHOUSE_COUNT is a
JSON receipt containing warehouseTotal, login and observedAt (or finished). The login must match
the later export, and the count observation must not predate that export. inventoryDigest is
checked as well when the count receipt provides it.

Optional --dismantle-receipt PATH arguments identify actual batch submissions. Each receipt must
contain account, startedNs, planDigest, batchId, expectedUids, pageOrder, selected
([{position, disc}]), selectionCount, selectionCapacity, status=submitted|completed, success=true
and submittedAt. Every receipt also needs postBatch.warehouseCount. With sameGameProcess=true and
noOtherInventoryChanges=true, advance_batch derives the surviving UID/rank table and marks departures
pending-final-inventory. A normal complete afterInventory plus warehouseRanks can independently check
a batch instead. Selection is always rechecked; only the final complete inventory verifies departures.

The completion and per-UID identity checks are exactly standalone_salvage.recover's; its manifest
is not reimplemented here. JSON goes to stdout and no file is written. Exit 0 means full acceptance,
1 means a complete but rejected reconciliation, and 2 means missing/interrupted evidence.
"""
import argparse
import json
import math
from pathlib import Path
import sys
from time import time, time_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.cn_export import SOURCE
from drive_disc_manager.incremental_marks import check_file
from drive_disc_manager.salvage_audit import uid_item
from drive_disc_manager.single_pass import _review
from drive_disc_manager.store import digest, inventory, read
from scripts.lineup_stock_report import DISCARD, EMBRYO, FINISHED, _category
from scripts.standalone_salvage import confirm_controls, prior_marked_readings, recover, verify_selection

PROTECTED = '轮初只读例外'
REVIEW = '不适配已有状态/待核'
INTERMEDIATE = '中间档'
UNKNOWN = '未知'
CATEGORY_ORDER = ('discardPending', 'qualified15', 'future0', 'readonly15', 'review', 'intermediate', 'unknown')
CATEGORY_LABELS = dict(zip(CATEGORY_ORDER, (DISCARD, FINISHED, EMBRYO, PROTECTED, REVIEW, INTERMEDIATE, UNKNOWN)))


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _uid_key(uid):
    return (0, int(uid)) if uid.isdecimal() else (1, uid)


def _blocked(stage, message, *, completion=False, manifest=None):
    result = dict(accepted=False, status='blocked', conclusion='无法验收', stage=stage,
                  completionReceipt=completion, error=message)
    if manifest is not None:
        result.update(account=manifest.get('account'), startedNs=manifest.get('startedNs'),
                      finishedNs=manifest.get('finishedNs'), planDigest=manifest.get('planDigest'),
                      manifestDigest=digest(manifest))
    return result


def expected_final_state(root, manifest):
    """Use the salvage owner's single implementation for recovered and carried final state."""
    from scripts.standalone_salvage import final_state

    return final_state(root, manifest)


def _same_fields(before, after):
    first, second = uid_item(before), uid_item(after)
    fields = [key for key in first if first[key] != second[key]]
    for key in ('lock', 'trash'):
        if before.get(key) is not after.get(key):
            fields.append(key)
    if (before.get('location') or '') != (after.get('location') or ''):
        fields.append('location')
    return fields


def _classification(uid, row, disc, mismatched, protected, review):
    if uid in protected:
        return 'readonly15'
    if uid in review or _review(row):
        return 'review'
    if mismatched:
        return 'unknown'
    actual = dict(row, level=disc['level'], marked=disc.get('markState') == 'marked')
    category = _category(actual)
    if category == DISCARD:
        pending = (disc.get('markState') == 'marked' and disc.get('trash') is True
                   and disc.get('lock') is False and not (disc.get('location') or ''))
        return 'discardPending' if pending else 'review'
    if disc['level'] not in (0, 15):
        return 'intermediate'
    if category == FINISHED:
        return 'qualified15'
    if category == EMBRYO:
        return 'future0'
    # A zero-level item still waiting for an applicable upgrade, a manual hold, a mark conflict,
    # or any other existing non-final state is explicit review work, never a future-use embryo.
    return 'review'


def _export_evidence(manifest, after, count_receipt, earliest, *, inclusive=False):
    """Validate one complete post-round export and its same-login warehouse count."""
    _require(after.get('source') == SOURCE and after.get('networkPreview') is True,
             '后置库存不是完整国服登录导出')
    discs, _ = inventory(after, preview_only=True)
    check_file(after)
    finished_ns = manifest['finishedNs']
    written_ns = after.get('exportWrittenNs')
    login = after.get('verifiedLogin') or {}
    started = login.get('started')
    _require(login.get('account') == manifest['account'] and isinstance(login.get('login'), str) and login['login']
             and type(written_ns) is int and finished_ns < written_ns <= time_ns()
             and isinstance(started, (int, float)) and not isinstance(started, bool) and math.isfinite(started)
             and (started >= earliest if inclusive else started > earliest) and started <= written_ns/1e9,
             '后置库存不是本轮完成后的本账号新登录导出')
    total = count_receipt.get('warehouseTotal')
    observed = count_receipt.get('observedAt', count_receipt.get('finished'))
    _require(type(total) is int and total >= 0 and count_receipt.get('login') == login['login']
             and count_receipt.get('account', manifest['account']) == manifest['account']
             and isinstance(observed, (int, float)) and not isinstance(observed, bool) and math.isfinite(observed)
             and written_ns/1e9 <= observed <= time(),
             '仓库数量证据未绑定后置导出的登录和时间')
    if 'inventoryDigest' in count_receipt:
        _require(count_receipt['inventoryDigest'] == digest(after), '仓库数量证据绑定了另一份库存')
    return discs, written_ns, login, started, observed, total


def _derived_snapshot(manifest, before, verified, post, submitted_at):
    """Advance ranks from an actual submission without claiming independent UID departure proof."""
    count_receipt = post['warehouseCount']
    total = count_receipt.get('warehouseTotal')
    observed = count_receipt.get('observedAt', count_receipt.get('finished'))
    _require(post.get('sameGameProcess') is True and post.get('noOtherInventoryChanges') is True
             and count_receipt.get('account', manifest['account']) == manifest['account']
             and type(total) is int and total >= 0
             and isinstance(observed, (int, float)) and not isinstance(observed, bool)
             and math.isfinite(observed) and submitted_at <= observed <= time(),
             '批后现场计数、同进程或无其他增删证据不符')
    before_discs = {disc['id']:disc for disc in before['discs']}
    survivors = set(before_discs) - set(verified)
    _require(total == len(survivors), '批后标题总数与已选离库数量不符')
    try:
        ordered = sorted(survivors, key=lambda uid:int(uid), reverse=True)
    except ValueError as exc:
        raise ValueError('实物 UID 不是可获得顺序的数字') from exc
    ranks = {uid:rank for rank, uid in enumerate(ordered, 1)}
    proof = dict(kind='derived-submission-v1', account=manifest['account'], warehouseTotal=total,
                 observedAt=observed, departureStatus='pending-final-inventory',
                 conclusion='根据实际提交推导，逐个离库尚待最终库存核对')
    return dict(before, discs=[before_discs[uid] for uid in ordered], physicalEvidence=proof), ranks, observed


def advance_batch(manifest, before, receipt):
    """Verify one actual submission and return the manifest bound to its new physical snapshot.

    ``before`` is the recovered final state for the first batch, then the prior manifest's
    ``currentSnapshot``. A same-process count and no-other-changes attestation are enough to derive
    the next ranks, explicitly pending final inventory. A normal complete afterInventory with new
    warehouseRanks may instead supply independent per-batch evidence; neither replaces final audit.
    """
    submitted_at = receipt.get('submittedAt')
    previous_observed = manifest.get('currentObservedAt', manifest['finishedNs']/1e9)
    batch_id = receipt.get('batchId')
    _require(receipt.get('account') == manifest['account']
             and receipt.get('startedNs') == manifest['startedNs']
             and receipt.get('planDigest') == manifest['planDigest']
             and receipt.get('status') in ('submitted', 'completed') and receipt.get('success') is True
             and isinstance(batch_id, (str, int)) and not isinstance(batch_id, bool)
             and batch_id not in {entry['batchId'] for entry in manifest.get('batchHistory', ())}
             and isinstance(submitted_at, (int, float)) and not isinstance(submitted_at, bool)
             and math.isfinite(submitted_at) and previous_observed < submitted_at,
             '拆解回执未绑定本轮、实际成功提交和批后实物核对')
    raw_order = receipt.get('pageOrder')
    _require(isinstance(raw_order, dict), '拆解回执缺少逐格 UID 顺序')
    try:
        page_order = {int(position):uid for position, uid in raw_order.items()}
        selected = [(entry['position'], entry['disc']) for entry in receipt.get('selected', ())]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('拆解回执的格子或选中盘面格式不符') from exc
    expected_uids = receipt.get('expectedUids')
    _require(isinstance(expected_uids, list) and all(isinstance(uid, str) for uid in expected_uids),
             '拆解回执缺少逐批 UID 清单')
    verified = verify_selection(manifest, expected_uids, page_order, selected,
                                receipt.get('selectionCount'), receipt.get('selectionCapacity'))
    _require(not set(verified) & set(manifest.get('submittedUids', ())), '不同拆解批次重复申报同一 UID')

    post = receipt.get('postBatch')
    _require(isinstance(post, dict) and isinstance(post.get('warehouseCount'), dict),
             '拆解回执缺少批后现场计数')
    count_receipt = post['warehouseCount']
    after = post.get('afterInventory')
    if after is None:
        after, ranks, observed = _derived_snapshot(manifest, before, verified, post, submitted_at)
        discs, total = after['discs'], count_receipt['warehouseTotal']
        written_ns = login_started = None
        login = {}
    else:
        ranks = post.get('warehouseRanks')
        _require(isinstance(after, dict) and isinstance(ranks, dict),
                 '批后实物快照或新顺序号格式不符')
        discs, written_ns, login, login_started, observed, total = _export_evidence(
            manifest, after, count_receipt, submitted_at, inclusive=True)
        _require(total == len(discs), '批后仓库数量与实物快照不符')

    before_discs = {disc['id']:disc for disc in before['discs']}
    actual = {disc['id']:disc for disc in discs}
    _require(len(before_discs) == len(before['discs']) and len(actual) == len(discs), '批前后实物 UID 有重复')
    before_uids, after_uids = set(before_discs), set(actual)
    departed = before_uids - after_uids
    _require(departed == set(verified) and not (after_uids - before_uids),
             '批后离库 UID 与实际已选集合不一致')
    changed = [uid for uid in before_uids & after_uids if _same_fields(before_discs[uid], actual[uid])]
    _require(not changed, f'批后未拆实物发生变化: {sorted(changed, key=_uid_key)}')
    _require(set(ranks) == after_uids
             and all(type(rank) is int and rank > 0 for rank in ranks.values())
             and sorted(ranks.values()) == list(range(1, len(ranks) + 1)),
             '批后新获得顺序号未完整覆盖实物快照')

    def rebind(entries):
        return {uid:dict(entry, warehouseRank=ranks[uid]) for uid, entry in entries.items() if uid in after_uids}

    derived = after.get('physicalEvidence', {}).get('kind') == 'derived-submission-v1'
    summary = dict(batchId=batch_id, submittedAt=submitted_at, count=len(verified),
                   uids=sorted(verified, key=_uid_key), snapshotDigest=digest(after),
                   evidenceKind='derived-submission' if derived else 'complete-inventory',
                   departureStatus='pending-final-inventory', warehouseTotal=total,
                   warehouseRanksDigest=digest(ranks), login=login.get('login'), countObservedAt=observed)
    return dict(manifest, whitelist=rebind(manifest['whitelist']),
                needsControls=rebind(manifest['needsControls']), currentSnapshot=after,
                currentCountReceipt=count_receipt, currentInventory=digest(after),
                currentWarehouseRanks=ranks, currentWarehouseTotal=total,
                currentExportWrittenNs=written_ns, currentLoginStarted=login_started,
                currentObservedAt=observed,
                submittedUids=sorted(set(manifest.get('submittedUids', ())) | set(verified), key=_uid_key),
                batchHistory=[*manifest.get('batchHistory', ()), summary])


def _submitted_batches(manifest, expected, receipts, final_observed):
    """Revalidate each selection and derived/new ranks without pre-certifying departures."""
    submitted, summaries = set(), []
    current, before = manifest, expected
    for receipt in receipts:
        current = advance_batch(current, before, receipt)
        _require(current['currentObservedAt'] <= final_observed, '批后核对晚于最终验收证据')
        summary = current['batchHistory'][-1]
        submitted.update(summary['uids'])
        summaries.append(summary)
        before = current['currentSnapshot']
    return submitted, summaries


def reconcile(manifest, expected, rows, after, count_receipt, dismantle_receipts=()):
    """Return a complete actual-inventory partition; evidence failures raise instead of passing."""
    discs, written_ns, login, _, observed, total = _export_evidence(
        manifest, after, count_receipt, manifest['finishedNs']/1e9)
    finished_ns = manifest['finishedNs']
    submitted, submitted_batches = _submitted_batches(manifest, expected, dismantle_receipts, observed)

    expected_discs = {disc['id']:disc for disc in expected['discs']}
    actual = {disc['id']:disc for disc in discs}
    before_uids, after_uids = set(expected_discs), set(actual)
    absent = before_uids - after_uids
    departed = absent & submitted
    submitted_present = after_uids & submitted
    missing = sorted(absent - departed, key=_uid_key)
    added = sorted(after_uids-before_uids, key=_uid_key)
    grouped = {key:[] for key in CATEGORY_ORDER}
    grouped['unknown'].extend(added)
    mismatches = []
    protected, review = set(manifest['protectedUids']), set(manifest['reviewUids'])
    protection_violations = set(protected) - after_uids
    for uid in sorted(after_uids & before_uids, key=_uid_key):
        fields = _same_fields(expected_discs[uid], actual[uid])
        if fields:
            mismatches.append(dict(uid=uid, fields=fields))
            if uid in protected:
                protection_violations.add(uid)
        grouped[_classification(uid, rows[uid], actual[uid], bool(fields), protected, review)].append(uid)

    categories = {key:dict(label=CATEGORY_LABELS[key], count=len(grouped[key]), uids=grouped[key])
                  for key in CATEGORY_ORDER}
    classified = sum(entry['count'] for entry in categories.values())
    issues = []
    if missing or added:
        issues.append(dict(code='uid_set_changed', missingUids=missing, addedUids=added))
    if submitted_present:
        issues.append(dict(code='submitted_but_not_departed',
                           uids=sorted(submitted_present, key=_uid_key)))
    if mismatches:
        issues.append(dict(code='final_state_mismatch', uids=[entry['uid'] for entry in mismatches]))
    if protection_violations:
        issues.append(dict(code='readonly15_changed', uids=sorted(protection_violations, key=_uid_key)))
    if total != len(discs):
        issues.append(dict(code='warehouse_count_mismatch', warehouseTotal=total, exportedTotal=len(discs)))
    if classified != len(discs):
        issues.append(dict(code='partition_mismatch', classified=classified, exportedTotal=len(discs)))
    for key, code in (('review', 'review_or_existing_state'), ('intermediate', 'unfinished_tiers'),
                      ('unknown', 'unknown_discs')):
        if grouped[key]:
            issues.append(dict(code=code, uids=grouped[key]))
    accepted = not issues
    return dict(
        accepted=accepted, status='passed' if accepted else 'rejected',
        conclusion='全仓验收通过' if accepted else '全仓验收未通过', stage='reconciled', completionReceipt=True,
        postRoundExport=True, warehouseCountEvidence=True, account=manifest['account'],
        startedNs=manifest['startedNs'], finishedNs=finished_ns, planDigest=manifest['planDigest'],
        executionInventory=manifest['executionInventory'], manifestDigest=digest(manifest),
        categories=categories,
        verifiedDismantled=dict(count=len(departed), uids=sorted(departed, key=_uid_key),
                                batches=submitted_batches),
        totals=dict(roundStart=len(before_uids), afterExport=len(after_uids), warehouseObserved=total,
                    classified=classified, partitionMatches=classified == len(after_uids),
                    survivingRoundUids=len(before_uids & after_uids), verifiedDeparted=len(departed),
                    unexplainedMissing=len(missing), added=len(added),
                    uidSetMatches=not missing and not added, warehouseCountMatches=total == len(discs)),
        uidChanges=dict(missingUids=missing, addedUids=added,
                        verifiedDepartedUids=sorted(departed, key=_uid_key),
                        submittedButPresentUids=sorted(submitted_present, key=_uid_key)),
        stateMismatches=mismatches,
        readonly15=dict(expectedUids=sorted(protected, key=_uid_key),
                        violationUids=sorted(protection_violations, key=_uid_key)),
        evidence=dict(afterInventoryDigest=digest(after), exportFile=after['exportFile'],
                      exportWrittenNs=written_ns, login=login['login'], countObservedAt=observed),
        blockingIssues=issues,
    )


def audit_round(root, attempt_result, started_ns, attempt_at, plan_digest, after_path, count_path,
                dismantle_paths=(), prior_audit_path=None):
    try:
        manifest = recover(root, attempt_result, started_ns, attempt_at, plan_digest)
        if prior_audit_path is not None:
            audit = read(prior_audit_path)
            manifest = confirm_controls(manifest, prior_marked_readings(root, manifest, audit))
            manifest['priorAudit'] = dict(file=str(prior_audit_path), digest=digest(audit), login=audit['login'])
    except (ValueError, OSError) as exc:
        return _blocked('completion', str(exc))
    try:
        expected, rows = expected_final_state(root, manifest)
        after, count_receipt = read(after_path), read(count_path)
        receipts = [read(path) for path in dismantle_paths]
        return reconcile(manifest, expected, rows, after, count_receipt, receipts)
    except (ValueError, OSError) as exc:
        return _blocked('post_round_evidence', str(exc), completion=True, manifest=manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account_dir', type=Path)
    parser.add_argument('attempt_result', type=Path)
    parser.add_argument('started_ns', type=int)
    parser.add_argument('attempt_at', type=float)
    parser.add_argument('plan_digest')
    parser.add_argument('after_inventory', type=Path)
    parser.add_argument('warehouse_count', type=Path)
    parser.add_argument('--dismantle-receipt', type=Path, action='append', default=[],
                        help='实际成功提交的逐批选择和 UID 回执；每批一个路径，可重复')
    parser.add_argument('--prior-audit', type=Path, help='与拆解 manifest 相同的旧标盘逐 UID 复读回执')
    args = parser.parse_args()
    root = args.account_dir.resolve()
    sys.path.append(str(root.parents[2]/'src'))
    report = audit_round(root, args.attempt_result, args.started_ns, args.attempt_at, args.plan_digest,
                         args.after_inventory, args.warehouse_count, args.dismantle_receipt, args.prior_audit)
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report['accepted'] else 2 if report['status'] == 'blocked' else 1)


if __name__ == '__main__':
    main()
