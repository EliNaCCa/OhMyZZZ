"""Small offline final-ledger samples: no game, account files, or real inventory is touched."""
from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import time_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if len(sys.argv) > 1:
    sys.path.append(str(Path(sys.argv[1])/'src'))
from drive_disc_manager.cn_export import SOURCE, file_stamp, normalize_disc
from drive_disc_manager.salvage_audit import uid_item
from drive_disc_manager.stat_reading import checked_values
from drive_disc_manager.store import digest, save
from scripts.standalone_final_audit import advance_batch, audit_round, reconcile


def make_disc(uid, level=0, *, lock=False, marked=False):
    upgrades = 1 + level // 3
    return normalize_disc(dict(id=str(uid), setKey='SoulRock', rarity='S', slotKey='1', mainStatKey='hp',
                               substats=[dict(key=key, upgrades=upgrades if index == 0 else 1)
                                         for index, key in enumerate(('crit_', 'crit_dmg_', 'def_', 'pen'))],
                               level=level, location='', lock=lock, trash=marked, markKnown=True))


def row(uid, level, decision, quality, **extra):
    return dict(id=str(uid), exportUid=str(uid), level=level, decision=decision, qualityDecision=quality,
                review=extra.pop('review', []), ambiguous=False, **extra)


with TemporaryDirectory() as tmp:
    home = Path(tmp)
    raw = home/'after.raw.json'
    save(raw, {})
    finished = time_ns() - 20_000_000_000
    written = raw.stat().st_mtime_ns
    login = 'post-round-login'
    manifest = dict(account='1', startedNs=finished-5_000_000_000, finishedNs=finished,
                    planDigest='plan', executionInventory='execution', protectedUids=['4'], reviewUids=[])
    expected_discs = [make_disc(1, marked=True), make_disc(2, 15, lock=True), make_disc(3), make_disc(4, 15, lock=True)]
    expected = dict(discs=expected_discs)
    rows = {
        '1':row(1, 0, '已弃置', '弃置'),
        '2':row(2, 15, '保留', '成品'),
        '3':row(3, 0, '保留', '备用 · 未强化胚子', ownedUses=[]),
        '4':row(4, 15, '保留', '成品', frozenFifteen=True),
    }
    selected_disc = dict(expected_discs[0], exportUid='1', lockState='unlocked', ownerState='bag', observedGrade='S')
    manifest['whitelist'] = {'1':dict(warehouseRank=7, item=uid_item(selected_disc),
                                      values=checked_values(selected_disc, 1))}
    manifest['needsControls'] = {}
    salvage_receipt = dict(account='1', startedNs=manifest['startedNs'], planDigest='plan', batchId='batch-1',
                           expectedUids=['1'], pageOrder={'7':'1'},
                           selected=[dict(position=7, disc=selected_disc)], selectionCount=1, selectionCapacity=300,
                           status='submitted', success=True, submittedAt=(finished+500_000_000)/1e9)

    def evidence(discs, observed=None, *, file_name='after.raw.json', written_ns=written,
                 login_id=login, login_started=(finished+1_000_000_000)/1e9):
        raw_path = home/file_name
        if not raw_path.exists():
            save(raw_path, {})
        os.utime(raw_path, ns=(written_ns, written_ns))
        after = dict(format='ZOD', version=1, dbVersion=2, source=SOURCE, networkPreview=True,
                     characters=[], wengines=[], discs=deepcopy(discs), exportFile=str(raw_path), exportWrittenNs=written_ns,
                     exportStamp=list(file_stamp(raw_path.stat())),
                     verifiedLogin=dict(account='1', login=login_id, started=login_started))
        count = dict(account='1', warehouseTotal=len(discs), login=login_id,
                     observedAt=observed if observed is not None else written_ns/1e9, inventoryDigest=digest(after))
        return after, count

    after, count = evidence(expected_discs)
    passed = reconcile(manifest, expected, rows, after, count)
    assert passed['accepted'] is True and passed['conclusion'] == '全仓验收通过'
    assert [passed['categories'][key]['uids'] for key in
            ('discardPending', 'qualified15', 'future0', 'readonly15')] == [['1'], ['2'], ['3'], ['4']]
    assert passed['totals']['classified'] == passed['totals']['afterExport'] == 4

    # A verified, authorized and actually submitted batch explains its physical departures.
    after, count = evidence(expected_discs[1:])
    salvage_receipt['postBatch'] = dict(afterInventory=after, warehouseCount=count,
                                        warehouseRanks={'2':1, '3':2, '4':3})
    advanced = advance_batch(manifest, expected, salvage_receipt)
    assert advanced['currentSnapshot'] == after and advanced['submittedUids'] == ['1']
    assert advanced['currentWarehouseRanks']['2'] == 1 and advanced['whitelist'] == {}
    dismantled = reconcile(manifest, expected, rows, after, count, [salvage_receipt])
    assert dismantled['accepted'] is True and dismantled['verifiedDismantled']['uids'] == ['1']
    assert dismantled['verifiedDismantled']['batches'][0]['snapshotDigest'] == digest(after)
    assert dismantled['uidChanges']['missingUids'] == []
    assert dismantled['uidChanges']['verifiedDepartedUids'] == ['1']
    assert dismantled['totals']['roundStart'] == 4 and dismantled['totals']['afterExport'] == 3
    assert dismantled['totals']['classified'] == 3 and dismantled['totals']['verifiedDeparted'] == 1

    # Submission without departure is an inconsistency; unverified or unauthorized UIDs are never exempted.
    after, count = evidence(expected_discs)
    still_present = reconcile(manifest, expected, rows, after, count, [salvage_receipt])
    assert still_present['accepted'] is False
    assert still_present['uidChanges']['submittedButPresentUids'] == ['1']
    bad_selection = deepcopy(salvage_receipt)
    bad_selection['selected'][0]['disc'] = dict(selected_disc, lock=True, lockState='locked')
    for bad in (dict(salvage_receipt, expectedUids=['2']), dict(salvage_receipt, success=False), bad_selection):
        try:
            reconcile(manifest, expected, rows, after, count, [bad])
        except ValueError:
            pass
        else:
            raise AssertionError('invalid dismantle receipt exempted a UID')

    # Two one-disc batches use derived ranks; only the final complete inventory proves departures.
    base = finished/1e9
    after2, count2 = evidence(expected_discs[2:], base+8, file_name='batch2.raw.json',
                              written_ns=finished+7_000_000_000, login_id='batch-2-login', login_started=base+6)
    selected_disc2 = dict(expected_discs[1], exportUid='2', lock=False, lockState='unlocked', ownerState='bag',
                          location='', trash=True, markState='marked', observedGrade='S')
    chain_manifest = deepcopy(manifest)
    chain_manifest['whitelist']['2'] = dict(warehouseRank=6, item=uid_item(selected_disc2),
                                             values=checked_values(selected_disc2, 1))
    receipt1 = deepcopy(salvage_receipt)
    receipt1.update(submittedAt=base+1,
                    postBatch=dict(warehouseCount=dict(account='1', warehouseTotal=3, observedAt=base+4),
                                   sameGameProcess=True, noOtherInventoryChanges=True))
    receipt2 = dict(receipt1, batchId='batch-2', expectedUids=['2'], pageOrder={'4':'2'},
                    selected=[dict(position=4, disc=selected_disc2)], submittedAt=base+5,
                    postBatch=dict(warehouseCount=dict(account='1', warehouseTotal=2, observedAt=base+8),
                                   sameGameProcess=True, noOtherInventoryChanges=True))
    chain_first = advance_batch(chain_manifest, expected, receipt1)
    assert chain_first['whitelist']['2']['warehouseRank'] == 3
    assert chain_first['submittedUids'] == ['1']
    assert chain_first['currentSnapshot']['physicalEvidence']['departureStatus'] == 'pending-final-inventory'
    assert chain_first['batchHistory'][0]['evidenceKind'] == 'derived-submission'
    chained = reconcile(chain_manifest, expected, rows, after2, count2, [receipt1, receipt2])
    assert chained['accepted'] is True and chained['verifiedDismantled']['uids'] == ['1', '2']
    assert [entry['count'] for entry in chained['verifiedDismantled']['batches']] == [1, 1]
    assert {entry['departureStatus'] for entry in chained['verifiedDismantled']['batches']} == {'pending-final-inventory'}

    missing_post = deepcopy(receipt1)
    missing_post.pop('postBatch')
    bad_count = deepcopy(receipt1)
    bad_count['postBatch']['warehouseCount']['warehouseTotal'] = 4
    bad_process = deepcopy(receipt1)
    bad_process['postBatch']['sameGameProcess'] = False
    for bad in (missing_post, bad_count, bad_process):
        try:
            advance_batch(chain_manifest, expected, bad)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid post-batch evidence advanced the salvage manifest')

    # A same-sized export with a different physical UID is not a passing four-disc partition.
    changed = deepcopy(expected_discs)
    changed[2] = make_disc(30)
    after, count = evidence(changed)
    rejected = reconcile(manifest, expected, rows, after, count)
    assert rejected['accepted'] is False
    assert rejected['uidChanges']['missingUids'] == ['3'] and rejected['uidChanges']['addedUids'] == ['30']
    assert rejected['uidChanges']['verifiedDepartedUids'] == []
    assert rejected['categories']['unknown']['uids'] == ['30']
    assert rejected['totals']['classified'] == rejected['totals']['afterExport'] == 4

    # Round-start +15 remains a separate allowed exception, but any control change is a violation.
    changed = deepcopy(expected_discs)
    changed[3]['lock'] = False
    changed[3]['lockState'] = 'unknown'
    after, count = evidence(changed)
    rejected = reconcile(manifest, expected, rows, after, count)
    assert rejected['accepted'] is False and rejected['categories']['readonly15']['uids'] == ['4']
    assert rejected['readonly15']['violationUids'] == ['4']
    assert 'lock' in rejected['stateMismatches'][0]['fields']

    # Existing review state and a material-stop +4 are shown explicitly, not folded into final classes.
    review_disc = make_disc(5)
    stopped_disc = make_disc(6, 4)
    marked_disc = make_disc(7, 9, marked=True)
    discs = expected_discs + [review_disc, stopped_disc, marked_disc]
    expected6 = dict(discs=discs)
    rows6 = dict(rows, **{
        '5':row(5, 0, '待复核', '待复核', review=['用途待核']),
        '6':row(6, 4, '保留', '试强化', note='镀剂不足'),
        '7':row(7, 9, '已弃置', '弃置'),
    })
    manifest6 = dict(manifest, reviewUids=['5'])
    after, count = evidence(discs)
    rejected = reconcile(manifest6, expected6, rows6, after, count)
    assert rejected['accepted'] is False and rejected['categories']['review']['uids'] == ['5']
    assert rejected['categories']['intermediate']['uids'] == ['6']
    assert rejected['categories']['discardPending']['uids'] == ['1', '7']
    assert rejected['totals']['classified'] == rejected['totals']['afterExport'] == len(discs)
    assert {issue['code'] for issue in rejected['blockingIssues']} >= {'review_or_existing_state', 'unfinished_tiers'}

    # An active/interrupted ledger never reaches post-evidence parsing and cannot print a pass.
    root = home/'1'
    save(root/'mark-checkpoint.json', dict(version=2, account='1', startedNs=1, stage='active'))
    save(root/'mark-inspect-progress.json', dict(startedNs=1, stage='error', pending=1))
    blocked = audit_round(root, home/'missing-result.json', 1, 1.0, 'plan', home/'none.json', home/'none.json')
    assert blocked['accepted'] is False and blocked['status'] == 'blocked'
    assert blocked['completionReceipt'] is False and blocked['stage'] == 'completion'

print('PASS final classes and verified dismantle departures; unauthorized/invalid batches, unexplained UID changes, protection violations, review and interruptions never pass')
