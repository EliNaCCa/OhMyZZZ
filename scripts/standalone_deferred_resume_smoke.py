"""Offline post-salvage deferred-resume samples, including departures and a new +15 drop."""
from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import time_ns
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.cn_export import SOURCE, file_stamp, normalize_disc
from drive_disc_manager.deferred_resume import prepare, run_saved, validate_plan, write_bundle
from drive_disc_manager.disc_order import FILE as ORDER
from drive_disc_manager.incremental_marks import FILE, INSPECT_PROGRESS
from drive_disc_manager.salvage_audit import uid_item
from drive_disc_manager.single_pass import _review
from drive_disc_manager.stat_reading import checked_values
from drive_disc_manager.store import digest, fingerprint, save
from types import SimpleNamespace as NS


def make_disc(uid, level=0, *, lock=False, marked=False):
    upgrades = 1 + level//3
    return normalize_disc(dict(id=str(uid), setKey='SoulRock', rarity='S', slotKey='1', mainStatKey='hp',
                               substats=[dict(key=key, upgrades=upgrades if index == 0 else 1)
                                         for index, key in enumerate(('crit_', 'crit_dmg_', 'def_', 'pen'))],
                               level=level, location='', lock=lock, trash=marked, markKnown=True))


def plan_row(disc, *, decision='保留', quality='试强化', target=None, review=None, frozen=False):
    uid = disc['id']
    row = dict(id=uid, exportUid=uid, set=disc['setKey'], slot='1', main='hp', level=disc['level'],
               fp=fingerprint(disc), observedValues=disc['observedValues'],
               rolls={s['key']:s['upgrades'] for s in disc['substats']}, location='', ownerState='bag',
               scannedLock=disc['lockState'], marked=disc['trash'], decision=decision, qualityDecision=quality,
               review=review or [], ambiguous=False, reasons=[], recommendations=[], explanation=[], ruleUses=[],
               managedSpareLock=False, manualKeep=False, manualUnlock=False)
    if target is not None:
        row['upgrade'] = dict(target=target)
    if frozen:
        row['frozenFifteen'] = True
    return row


def export_at(home, name, discs, written_ns, login, started):
    raw = home/name
    save(raw, {})
    os.utime(raw, ns=(written_ns, written_ns))
    exported = dict(format='ZOD', version=1, dbVersion=2, source=SOURCE, networkPreview=True,
                    characters=[], wengines=[], discs=deepcopy(discs), exportFile=str(raw), exportWrittenNs=written_ns,
                    exportStamp=list(file_stamp(raw.stat())), verifiedLogin=dict(account='1', login=login, started=started))
    count = dict(account='1', warehouseTotal=len(discs), login=login, observedAt=written_ns/1e9+.1,
                 inventoryDigest=digest(exported))
    return exported, count


def rank_state(exported, ranks):
    return dict(live={uid:dict(number=rank) for uid, rank in ranks.items()}, source=exported['exportFile'],
                stamp=exported['exportWrittenNs'], exportStamp=exported['exportStamp'], bound='都和网络库存对上了')


with TemporaryDirectory() as tmp:
    home = Path(tmp)
    root = home/'1'
    finished = time_ns()-20_000_000_000
    before_discs = [make_disc(1, marked=True), make_disc(2), make_disc(3, 15, lock=True),
                    make_disc(4), make_disc(5, 9, lock=True), make_disc(6, 3)]
    expected = dict(discs=before_discs)
    rows = {'1':plan_row(before_discs[0], decision='已弃置', quality='弃置'),
            '2':plan_row(before_discs[1], target=3),
            '3':plan_row(before_discs[2], quality='成品', frozen=True),
            '4':plan_row(before_discs[3], quality='待复核', review=['旧待核']),
            '5':plan_row(before_discs[4], quality='成品'),
            '6':plan_row(before_discs[5], target=6)}
    base_plan = dict(inventory='original-inventory', configuration='cfg', rules='rules', networkPreview=True,
                     ownedStock=False, issues=[], discs=list(rows.values()))
    save(root/'mark-actions'/'100'/'plan.json', base_plan)
    plan_digest = digest(base_plan)
    save(root/'mark-actions'/'100'/'uid-2.json',
         dict(uid='2', rank=9, stage='deferred', reason='镀剂不足', disc=before_discs[1], row=rows['2']))
    save(root/'mark-actions'/'100'/'uid-6.json',
         dict(uid='6', rank=8, stage='deferred', reason='镀剂不足', disc=before_discs[5], row=rows['6']))
    progress = dict(stage='materials-deferred', startedNs=100,
                    deferredUids=[dict(uid='6', rank=8, level=3, target=6),
                                  dict(uid='2', rank=9, level=0, target=3)])
    save(root/INSPECT_PROGRESS, progress)
    baseline = dict(version=2, account='1', stage='active', startedNs=100, inventory='original-inventory',
                    protected=['3'], review=['4'])
    save(root/FILE, baseline)
    manifest = dict(account='1', startedNs=100, finishedNs=finished, planDigest=plan_digest,
                    workingInventory='original-inventory', protectedUids=['3'], reviewUids=['4'], deferredUids=['2', '6'],
                    whitelist={'1':dict(warehouseRank=10, item=uid_item(dict(before_discs[0], exportUid='1')),
                                        values=checked_values(before_discs[0], 1))}, needsControls={})
    selected = dict(before_discs[0], exportUid='1', lockState='unlocked', ownerState='bag', observedGrade='S')
    batch_after, batch_count = export_at(home, 'batch.raw.json', before_discs[1:], finished+2_000_000_000,
                                         'batch-login', (finished+1_500_000_000)/1e9)
    receipt = dict(account='1', startedNs=100, planDigest=plan_digest, batchId='b1', expectedUids=['1'],
                   pageOrder={'8':'1'}, selected=[dict(position=8, disc=selected)], selectionCount=1,
                   selectionCapacity=300, status='submitted', success=True, submittedAt=(finished+1_000_000_000)/1e9,
                   postBatch=dict(afterInventory=batch_after, warehouseCount=batch_count,
                                  warehouseRanks={'6':1, '5':2, '4':3, '3':4, '2':5}))
    # Two deferred levels prepare without any picker pre-scan; a new +15 gets only a new rank and review hold.
    final_discs = [make_disc(30, 15, lock=True), *before_discs[1:]]
    final_after, final_count = export_at(home, 'final.raw.json', final_discs, finished+6_000_000_000,
                                         'final-login', (finished+5_000_000_000)/1e9)
    final_ranks = {'30':1, '6':2, '5':3, '4':4, '3':5, '2':6}
    state = rank_state(final_after, final_ranks)
    result = prepare(root, manifest, expected, [receipt], state, final_after, final_count)
    assert result['accepted'] is True and result['summary']['deferred'] == 2
    assert result['summary']['added'] == 1 and result['summary']['protected'] == 1
    entries = {entry['uid']:entry for entry in result['planned']['deferredResume']['deferred']}
    assert (entries['6']['warehouseRank'], entries['6']['level'], entries['6']['target']) == (2, 3, 6)
    assert (entries['2']['warehouseRank'], entries['2']['level'], entries['2']['target']) == (6, 0, 3)
    assert all('rank' not in entry for entry in entries.values())
    assert entries['6']['warehouseRank'] != 8 and entries['2']['warehouseRank'] != 9
    assert 'materialReceipt' not in result['planned']['deferredResume']
    assert result['planned']['deferredResume']['protectedUids'] == ['3']
    assert result['planned']['deferredResume']['reviewUids'] == ['4']
    planned_rows = {row['exportUid']:row for row in result['planned']['discs']}
    assert _review(planned_rows['30']) and not planned_rows['30'].get('frozenFifteen')
    assert not planned_rows['30'].get('upgrade') and not planned_rows['30'].get('checkForDiscard')
    assert planned_rows['2']['upgrade']['target'] == 3 and not _review(planned_rows['2'])
    assert planned_rows['6']['upgrade']['target'] == 6 and not _review(planned_rows['6'])
    assert planned_rows['3']['frozenFifteen'] is True and not _review(planned_rows['3'])
    validate_plan(root, baseline, final_after, result['planned'], final_ranks)

    # The launch adapter reuses the existing ranked entry with current ranks, never a game probe of its own.
    save(root/'cn-inventory.json', final_after)
    save(root/ORDER, state)
    app = NS(root=root)
    output = write_bundle(result, home/'bundle')
    with patch('drive_disc_manager.single_pass.run_ranked', return_value='resumed') as ranked:
        assert run_saved(app, NS(), output, home/'wiki.json') == 'resumed'
        args = ranked.call_args.args
        assert args[2] == final_after
        assert {entry['uid']:entry['warehouseRank'] for entry in args[3]['deferredResume']['deferred']} == {'6':2, '2':6}
        assert args[-1] == final_ranks

    # A disappeared deferred UID, changed surviving panel, or unbound new ranks can never be rebound.
    missing_discs = [disc for disc in final_discs if disc['id'] != '2']
    missing_after, missing_count = export_at(home, 'missing.raw.json', missing_discs, finished+8_000_000_000,
                                             'missing-login', (finished+7_000_000_000)/1e9)
    missing_ranks = {disc['id']:rank for rank, disc in enumerate(sorted(missing_discs, key=lambda d:int(d['id']), reverse=True), 1)}
    try:
        prepare(root, manifest, expected, [receipt], rank_state(missing_after, missing_ranks),
                missing_after, missing_count)
    except ValueError as exc:
        assert '旧 UID 消失' in str(exc)
    else:
        raise AssertionError('a disappeared deferred UID was accepted')
    changed_discs = deepcopy(final_discs)
    changed_discs[1] = make_disc(2, 3)
    changed_after, changed_count = export_at(home, 'changed.raw.json', changed_discs, finished+9_000_000_000,
                                             'changed-login', (finished+8_500_000_000)/1e9)
    try:
        prepare(root, manifest, expected, [receipt], rank_state(changed_after, final_ranks),
                changed_after, changed_count)
    except ValueError as exc:
        assert '存活盘面发生变化' in str(exc)
    else:
        raise AssertionError('a changed deferred panel was accepted')
    bad_state = dict(state, stamp=state['stamp']+1)
    try:
        prepare(root, manifest, expected, [receipt], bad_state, final_after, final_count)
    except ValueError as exc:
        assert '新获得顺序号' in str(exc)
    else:
        raise AssertionError('ranks from another export were accepted')
print('PASS post-salvage resume: two deferred levels prepare without pre-scan; identity, protection and new ranks hold')
