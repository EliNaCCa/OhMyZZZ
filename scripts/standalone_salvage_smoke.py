"""Exercise standalone salvage recovery and the pre-submit batch check without game input."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import time_ns

sys.path.append(str(Path(sys.argv[1]) / 'src'))
from standalone_salvage import batches, confirm_controls, final_state, recover, verify_selection
from drive_disc_manager.cn_export import file_stamp, normalize_disc
from drive_disc_manager.owned_stock import STOCK_REVISION
from drive_disc_manager.store import config, digest, fingerprint, save


def refuses(action, text):
    try:
        action()
    except ValueError as exc:
        assert text in str(exc), exc
    else:
        raise AssertionError(f'missing rejection: {text}')


with TemporaryDirectory() as tmp:
    root = Path(tmp) / '1'
    raw = root / 'login.json'
    save(raw, {})
    stamp = file_stamp(raw.stat())
    start = time_ns() - 6_000_000_000
    at = (start + 1_000_000_000) / 1e9
    finished = start + 4_000_000_000
    discs, rows = [], []
    for n in range(1, 7):
        uid = str(n)
        rolls = [('atk_', 1), ('crit_', 1), ('def', 1)]
        if n == 4:
            rolls.append(('hp_', 5))
        disc = normalize_disc(dict(id=uid, setKey='SoulRock', slotKey='1', mainStatKey='hp', rarity='S',
                                   level=15 if n == 4 else 0, lock=False, location='', markKnown=True, trash=n != 1,
                                   substats=[dict(key=k, upgrades=v) for k, v in rolls]))
        discs.append(disc)
        rows.append(dict(id=uid, exportUid=uid, level=disc['level'], decision='已弃置' if n != 1 else '保留',
                         qualityDecision='弃置', marked=disc['trash'], review=['hold'] if n == 3 else [],
                         frozenFifteen=n == 4, fp=fingerprint(disc), observedValues=disc['observedValues']))
    exported = dict(source='zzz-drive-exporter', exportFile=str(raw), exportWrittenNs=stamp[-1], exportStamp=list(stamp),
                    discs=discs, verifiedLogin={'account': '1'})
    cfg = digest(config(root))
    plan = dict(inventory=digest(exported), configuration=cfg, issues=[], discs=rows,
                ownedStock=True, stockRevision=STOCK_REVISION)
    checkpoint = dict(version=2, stage='done', account='1', file=str(raw), stamp=stamp[-1], exportStamp=list(stamp),
                      inventory=digest(exported), configuration=cfg, rulesDigest=digest({}), protected=['4'], review=['3','6'],
                      startedNs=start, finished=finished, checkedThisRun=3, field=None)
    directory = root / 'mark-actions' / str(start)
    save(root / 'cn-inventory.json', exported)
    save(root / 'mark-checkpoint.json', checkpoint)
    save(directory / 'plan.json', plan)
    save(root / 'cn-disc-order.json', dict(source=str(raw), stamp=stamp[-1], exportStamp=list(stamp),
                                          bound='都和网络库存对上了', live={str(i): {'number': 7-i} for i in range(1, 7)}))
    progress = dict(startedNs=start, updatedNs=finished+1, stage='done', verified=3, pending=0)
    save(root / 'mark-inspect-progress.json', progress)
    attempt = root / 'result.json'
    save(attempt.with_suffix('.progress.json'), dict(at=at, total=6))
    save(attempt, dict(at=at, total=6, stage='整理入口返回', success=True, message='国服库存 6 张，逐张处理完成 3 张'))

    def observed(n):
        return dict(discs[n-1], exportUid=str(n), ownerState='bag', lockState='unlocked', observedGrade='S',
                    trash=True, markState='marked')

    def done(n, disc, decision):
        row = dict(rows[n-1], decision=decision, marked=disc['trash'], scannedLock=disc['lockState'], ownerState=disc['ownerState'])
        receipt = dict(uid=str(n), rank=7-n, updatedNs=finished-1, stage='done', disc=disc, row=row)
        save(directory / f'uid-{n}.json', receipt)
        return receipt

    first = done(1, observed(1), '已弃置')
    done(5, dict(observed(5), lock=True, lockState='locked', trash=False, markState='unmarked'), '保留')
    done(6, observed(6), '已弃置')
    stale = dict(plan, stockRevision=STOCK_REVISION-1)
    save(directory / 'plan.json', stale)
    refuses(lambda: recover(root, attempt, start, at, digest(stale)), '旧拆解清单')
    save(directory / 'plan.json', plan)
    run = lambda: recover(root, attempt, start, at, digest(plan))
    manifest = run()
    save(directory / 'plan.json', stale)
    historical, _ = final_state(root, dict(manifest, planDigest=digest(stale)))
    assert {d['id'] for d in historical['discs']} == {str(i) for i in range(1, 7)}
    save(directory / 'plan.json', plan)
    assert set(manifest['whitelist']) == {'1'} and set(manifest['needsControls']) == {'2'}
    refuses(lambda: confirm_controls(manifest, [(5, dict(observed(2), ownerState='unknown'))]), '穿戴不符')
    manifest = confirm_controls(manifest, [(5, observed(2))])
    batch, = batches(manifest)
    assert batch == ['2', '1']
    assert batches(manifest, 1) == [['2'], ['1']]
    for size in (0, 301, True, 1.5):
        refuses(lambda: batches(manifest, size), '1 至 300')
    page = {1: '3', 2: '2', 7: '1'}
    selected = [(7, observed(1)), (2, observed(2))]
    assert verify_selection(manifest, ['1'], page, selected[:1], 1, 300) == ['1']
    assert verify_selection(manifest, batch, page, selected, 2, 300) == batch
    # Same panel, same count, wrong physical UID. Count and fingerprint alone would pass.
    for wrong in [[(1, observed(3)), selected[1]], [selected[1], selected[1]], [(7, observed(2)), selected[1]]]:
        refuses(lambda: verify_selection(manifest, batch, page, wrong, 2, 300), '格子')
    refuses(lambda: verify_selection(manifest, batch, page, selected, 1, 300), '张数')
    for override in [dict(lock=True), dict(ownerState='worn', location='X'), dict(trash=False), dict(level=3)]:
        refuses(lambda: verify_selection(manifest, batch, page, [(7, dict(observed(1), **override)), selected[1]], 2, 300), '不符')
    refuses(lambda: recover(root, attempt, start, at-1, digest(plan)), '启动回执')
    save(directory / 'uid-1.json', dict(first, stage='tier'))
    refuses(run, '完成回执')
    save(directory / 'uid-1.json', first)
    save(root / 'mark-inspect-progress.json', dict(progress, stage='processing', pending=1))
    refuses(run, '同轮完成回执')
    from drive_disc_manager.salvage_audit import native_block_reason
    handoff = dict(account=1, started=at, singlePass=True, handoffBlocked=True, nativeAllowed=False,
                   protectedDismantleAtRisk=[dict(uid='3', kind='review')], unfinishedUids=[],
                   protectedUids=['4'], reviewUids=['3', '6'], operationInventory=checkpoint['inventory'],
                   executionInventory=manifest['executionInventory'], inventory=manifest['executionInventory'])
    reason = native_block_reason(handoff)
    handoff['nativeBlockReason'] = reason
    save(root / 'mark-checkpoint.json', dict(checkpoint, stage='active'))
    save(root / 'mark-inspect-progress.json', dict(progress, stage='handoff-blocked', error=reason))
    save(root / 'dismantle-preview.json', handoff)
    save(attempt, dict(at=at, total=6, error=reason, success=False))
    assert set(run()['whitelist']) == {'1'}
    save(root / 'dismantle-preview.json', dict(handoff, unfinishedUids=['1']))
    refuses(run, '未证明逐盘完成')
    many = {str(i): {'warehouseRank': i} for i in range(1, 302)}
    assert [len(b) for b in batches({'whitelist': many})] == [300, 1]
    refuses(lambda: verify_selection({'whitelist': many}, list(many), {}, [None]*301, 301, 300), '上限')

    # The raw disc is +0, but an inherited verified spend ended at +3. There is no child UID-1 receipt.
    from drive_disc_manager.round_revision import ARTIFACTS, file_hash
    from drive_disc_manager.store import read
    child_start = finished - 250_000_000
    child = root/'mark-actions'/str(child_start)
    after = normalize_disc(dict(discs[0], level=3, markKnown=True, trash=True,
                                substats=[*discs[0]['substats'], dict(key='hp_', upgrades=1)]))
    after.update(exportUid='1', ownerState='bag', lockState='unlocked', observedGrade='S')
    old_row = dict(first['row'], level=3, fp=fingerprint(after), observedValues=after['observedValues'])
    save(directory/'uid-1.json', dict(first, disc=after, row=old_row, updatedNs=child_start-1))
    parents = [read(path) for path in directory.glob('uid-*.json')]
    physical = {d['id']:d for d in discs}
    for entry in parents:
        uid = entry['uid']
        physical[uid] = dict(physical[uid], **entry['disc'])
    working = dict(exported, discs=list(physical.values()))
    replanned = dict(plan, inventory=digest(working), lineupAlgorithm='new',
                     discs=[old_row if r['id']=='1' else r for r in rows])
    save(child/'working-inventory.json', working)
    save(child/'plan.json', replanned)
    save(child/'queue.json', dict(work=['2'], carriedDone=['1','5']))
    save(child/'lineup-stock.json', {})
    save(child/'parent-checkpoint.json', dict(checkpoint, stage='active'))
    spend = dict(status='verified', before=0, level=3, target=3,
                 evidence=dict(uid='1', beforeFingerprint=fingerprint(discs[0]), after=after))
    save(child/'parent-evidence.json', dict(spends=[[child_start-2, spend]], markers={}))
    revision = dict(account=root.name, parent=start, rawInventory=digest(exported), inventory=digest(working),
                    configuration=cfg, rulesDigest=digest({}), protected=['4'], review=['3','6'], lineupAlgorithm='new',
                    artifacts={name:file_hash(child/name) for name in ARTIFACTS},
                    inputDigests={p.relative_to(root).as_posix():file_hash(p) for p in directory.glob('*.json')})
    revision['revision'] = digest(revision)
    save(child/'revision.json', revision)
    save(root/'mark-checkpoint.json', dict(checkpoint, startedNs=child_start, parentStartedNs=start,
                                          inventory=digest(working), lineupAlgorithm='new', revision=revision['revision']))
    save(root/'mark-inspect-progress.json', dict(progress, startedNs=child_start))
    current = dict(first, uid='2', rank=5, updatedNs=finished-1, disc=observed(2),
                   row=dict(first['row'], id='2', exportUid='2'), revision=revision['revision'])
    save(child/'uid-2.json', current)
    save(attempt, dict(at=at, total=6, stage='整理入口返回', success=True, message='国服库存 6 张，逐张处理完成 3 张'))
    revised = lambda: recover(root, attempt, child_start, at, digest(replanned))
    manifest = revised()
    assert manifest['whitelist']['1']['item']['level'] == 3 and set(manifest['whitelist']) == {'1', '2'}
    assert manifest['carriedDoneUids'] == ['1','5'] and manifest['newDoneUids'] == ['2']
    merged, final_rows = final_state(root, manifest)
    assert merged['discs'][0]['level'] == final_rows['1']['level'] == 3
    save(child/'uid-2.json', dict(current, revision='superseded'))
    refuses(revised, '完成回执')
    save(child/'uid-2.json', current)
    save(directory/'uid-1.json', first)
    refuses(revised, '旧轮逐 UID 证据已变化')

    # Material shortage is a completion only for material-free work; those upgradeable UIDs remain unsalvageable.
    save(directory/'uid-1.json', dict(first, disc=after, row=old_row, updatedNs=child_start-1))
    deferred = dict(current, uid='2', stage='deferred', reason='镀剂不足', row=dict(current['row'], upgrade=dict(target=3)),
                    disc=dict(observed(2), lock=True, lockState='locked', trash=False, markState='unmarked'))
    rows[1]['upgrade'] = dict(target=3)
    replanned['discs'][1]['upgrade'] = dict(target=3)
    save(child/'plan.json', replanned)
    revision = dict(revision, inventory=replanned['inventory'])
    revision.pop('revision')
    revision['artifacts'] = {name:file_hash(child/name) for name in ARTIFACTS}
    revision['revision'] = digest(revision)
    save(child/'revision.json', revision)
    save(root/'mark-checkpoint.json', dict(read(root/'mark-checkpoint.json'), revision=revision['revision'],
                                           inventory=replanned['inventory']))
    deferred['revision'] = revision['revision']
    save(child/'uid-2.json', deferred)
    message = '镀剂不足：本轮 3 张目标中无须镀剂的动作已完成 2 张，1 张保留当前档位待补料后续升：2(#5 +0→+3)'
    save(root/'mark-checkpoint.json', dict(read(root/'mark-checkpoint.json'), stage='active', materialSweep=''))
    save(root/'mark-inspect-progress.json', dict(progress, startedNs=child_start, stage='materials-deferred', verified=2,
                                                 deferred=1, error=message, deferredUids=[dict(uid='2', rank=5, level=0, target=3)]))
    save(attempt, dict(at=at, total=6, success=False, message=message))
    revised = lambda: recover(root, attempt, child_start, at, digest(replanned))
    material = revised()
    assert material['deferredUids'] == ['2'] and set(material['whitelist']) == {'1'}
    merged, _ = final_state(root, material)
    assert next(d for d in merged['discs'] if d['id'] == '2')['level'] == 0
    save(child/'uid-2.json', dict(deferred, stage='interrupted'))
    refuses(revised, '缺料延后回执')
print('PASS standalone round, final controls, existing marks, protected/review UIDs, stale/partial receipts, per-item selection and 300 cap')
