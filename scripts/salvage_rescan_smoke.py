"""Replay the next farming day's scan against one independent native batch."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.salvage_audit import observe_native, prepare_batch, reconcile
from drive_disc_manager.marks import reconcile_scan
from drive_disc_manager.store import digest, fingerprint, read, save


def disc(label, suit, main, stats, *, marked=False):
    return dict(id=label, setKey=suit, slotKey='4', mainStatKey=main, rarity='S', observedGrade='S', level=0,
                substats=[dict(key=stat, upgrades=1) for stat in stats], observedValues=dict(main={main:7.5}, subs=stats),
                markState='marked' if marked else 'unmarked', trash=marked, lockState='unlocked', lock=False, ownerState='bag')


def warehouse(*discs):
    return dict(format='ZOD', dbVersion=2, source='Zenless Optimizer', version=1, characters=[], wengines=[],
                discs=list(discs), audit=dict(game_total=len(discs), exported=len(discs), delta=0))


def smoke(root):
    old = disc('old', 'SwingJazz', 'atk_', {'crit_':2.4, 'hp':112, 'pen':9}, marked=True)
    kept = disc('keep', 'PolarMetal', 'hp_', {'crit_':2.4, 'atk':19, 'pen':9})
    drop = disc('new', 'AstralVoice', 'hp_', {'atk_':3, 'def':15, 'pen':9})
    before = warehouse(old, kept)
    report = dict(inventory=digest(before), configuration='fixture')
    batch = prepare_batch(before, report, {}, 'A及以下')
    batch.update(account=1, started=10, nativeAtPreview=None)

    def replay(label, *after, state=1):
        account = root/label
        save(account/'preview.json', dict(report, discs=[dict(fp=fingerprint(kept), set=kept['setKey'],
             slot='4', main='hp_', level=0)]))
        save(account/'markers.json', {fingerprint(old): dict(state='already-discarded')})
        save(account/'dismantle-preview.json', batch)
        observe_native(account, 1, dict(account=1, updated=11, status=state), 12)
        fresh = warehouse(*after)
        reconcile(account, fresh)
        result = read(account/'dismantle-result.json')
        reconcile(account, fresh)
        assert read(account/'dismantle-result.json') == result
        return result

    for state in (1, 3):
        result = replay('added'+str(state), dict(kept, id='rescanned-keep'), drop, state=state)
        assert result['status'] == 'reconciled', result['resolution']
        assert result['beforeTotal'] == result['afterTotal'] == 2 and result['newDiscs'] == 1
        assert result['observations'] == {'已不在库存':1} and len(result['entries']) == 1
    lost = replay('lost', drop)
    assert lost['status'] == 'needs_review'
    assert [(e['set'], e['after'], e['count']) for e in lost['stockChanges']] == [
        ('PolarMetal', '清单外少盘', 1), ('AstralVoice', '本次多出', 1)]
    alias = dict(old, id='looks-new', setKey='摇摆爵士', trash=False, markState='unmarked')
    assert replay('lookalike', kept, alias)['status'] == 'needs_review'
    unclear = replay('unclear', kept, dict(drop, observedValues=None))
    assert unclear['status'] == 'needs_review' and unclear['stockChanges'][0]['after'] == '词条数值未读全'
    assert replay('still-marked', old, kept, drop)['status'] == 'needs_review'
    assert replay('duplicate', kept, drop, dict(drop, id='twin'))['status'] == 'needs_review'
    assert replay('older-batch', kept)['status'] == 'reconciled'
    # A later *new* drop with the old physical stats is not the player's undo.
    account = root/'added1'
    later = warehouse(kept, drop, dict(old, id='new-copy', trash=False, markState='unmarked'))
    assert fingerprint(old) not in reconcile_scan(account, later)
    # A mark cleared on a disc which remained in the warehouse still belongs to the player.
    account = root/'still-there'
    replay('still-there', kept, dict(old, trash=False, markState='unmarked'))
    assert fingerprint(old) in reconcile_scan(account, later)
    del batch['entries'][0]['shape']  # Receipts already written by v0.2.0.
    assert replay('legacy-arrival', kept, drop)['status'] == 'needs_review'
    assert replay('legacy-exact', kept)['status'] == 'reconciled'

    # A low-grade spare locked this run and a newly marked worn disc stay out of the native scope.
    low = dict(kept, rarity='A', observedGrade='A')
    worn = dict(low, id='worn', setKey='SwingJazz', location='Soldier11', ownerState='worn')
    rotated = dict(low, id='replace', setKey='AstralVoice', lock=True, lockState='locked')
    scan = warehouse(low, worn, rotated, old)
    scope = dict(inventory=digest(scan), configuration='fixture')
    checked = prepare_batch(scan, scope, {fingerprint(rotated):'marked', fingerprint(worn):'marked'}, 'A及以下',
                            confirmed_locks={fingerprint(low):True, fingerprint(rotated):False})
    assert [(e['set'], e['source']) for e in checked['entries']] == [
        ('AstralVoice','本轮观察到弃置'), ('SwingJazz','游戏原有弃置')]

    scan = warehouse(kept)
    empty = prepare_batch(scan, dict(inventory=digest(scan), configuration='fixture'), {}, 'A及以下')
    for label, done, state, after, wanted in [
            ('still-marking', False, 1, [kept], None), ('no-disc', True, 1, [kept], 'reconciled'),
            ('new-drop', True, 1, [kept,drop], 'reconciled'), ('missing', True, 1, [drop], 'needs_review'),
            ('new-unclear', True, 1, [kept,dict(drop,observedValues=None)], 'needs_review'),
            ('no-finish', True, 3, [kept], 'needs_review')]:
        account = root/label
        save(account/'dismantle-preview.json', dict(empty, marksVerified=done, account=1, started=10))
        observe_native(account, 1, dict(account=1, status=state, updated=11), 12)
        reconcile(account, warehouse(*after))
        result = read(account/'dismantle-result.json', {})
        assert result.get('status') == wanted, (label,result)
        if label == 'new-drop':
            assert result['newDiscs'] == 1 and not result['entries']

    # If the host continues into dismantling after a marker interruption, only
    # a mark observed in THIS batch is a known addition to the old marks.
    fresh_scan = warehouse(old, kept, drop)
    kept_fp, drop_fp = fingerprint(kept), fingerprint(drop)
    planned = dict(inventory=digest(fresh_scan), configuration='fixture', discs=[
        dict(fp=fp, decision='弃置候选') for fp in (kept_fp, drop_fp)])
    starting = prepare_batch(fresh_scan, planned, {}, 'A及以下', before_marking=True)
    starting.update(account=1, started=10, nativeAtPreview=None)
    for state, wanted in [('marked','reconciled'), ('pending','needs_review')]:
        account = root/('stopped-'+state)
        save(account/'dismantle-preview.json', starting)
        stamp = dict(batch=starting['batch'], inventory=starting['inventory'], time=11)
        save(account/'markers.json', {kept_fp:dict(stamp, state=state, intended='mark'),
                                      drop_fp:dict(stamp, state='marked', batch='older')})
        observe_native(account, 1, dict(account=1, updated=12, status=1), 13)
        reconcile(account, warehouse(drop))
        result = read(account/'dismantle-result.json')
        assert result['status'] == wanted and {e['fp'] for e in result['entries']} == {fingerprint(old),kept_fp}
        assert (read(account/'markers.json')[kept_fp]['state'] == 'absent-after-rescan') == (state == 'marked')


def frozen_fifteen():
    """A disc already +15 when the round starts gets no game action and stops a native batch that could take it."""
    from drive_disc_manager.planner import FROZEN15, plan
    from drive_disc_manager.store import defaults
    rules = dict(version='fixture', fields={'matrix/SwingJazz/4':['atk_'], 'matrix/SwingJazz/4/known':['atk_']})
    full = dict(disc('full', 'SwingJazz', 'hp_', {'atk':19, 'def':15, 'pen':9, 'hp':112}),
                level=15, rarity='A', observedGrade='A')
    z = warehouse(full)
    cfg = defaults()
    assert cfg['protect15'] and cfg['includeOwned']
    report = plan(z, cfg, rules, {})
    row, = report['discs']
    assert row['frozenFifteen'] and row['decision'] == '待复核'
    assert not any(row.get(key) for key in ('checkForDiscard', 'outgrown', 'upgrade'))
    usable = warehouse(dict(disc('scored', 'SwingJazz', 'atk_', {'crit_':2.4, 'hp':112, 'pen':9, 'def':15}),
                            level=15))
    kept, = plan(usable, cfg, rules, {})['discs']
    assert kept['frozenFifteen'] and kept['decision'] != '弃置候选' and not kept.get('checkForDiscard')
    try:
        prepare_batch(z, report, {}, 'A及以下')
    except ValueError as exc:
        assert '满级盘' in str(exc)
    else:
        raise AssertionError('轮初 +15 低品级盘进入了拆解范围')
    preview = prepare_batch(z, report, {}, 'A及以下', existing_only=True)
    assert [e['why'] for e in preview['frozenFifteenAtRisk']] == ['品级在拆解范围内']
    # A disc marked before the round stays marked and still stops the batch, whatever its grade.
    marked = warehouse(dict(full, rarity='S', observedGrade='S', trash=True, markState='marked'))
    try:
        prepare_batch(marked, plan(marked, cfg, rules, {}), {}, 'B')
    except ValueError as exc:
        assert '满级盘' in str(exc)
    else:
        raise AssertionError('轮初 +15 已弃置盘进入了拆解范围')
    locked = warehouse(dict(full, lock=True, lockState='locked'))
    assert not prepare_batch(locked, plan(locked, cfg, rules, {}), {}, 'A及以下')['frozenFifteenAtRisk']
    # Upgraded to +15 during this round, or protection switched off: the ordinary rules apply.
    for options, start in ((dict(cfg), ()), (dict(cfg, protect15=False), None)):
        free, = plan(z, options, rules, {}, fifteen_at_start=start)['discs']
        assert not free.get('frozenFifteen') and FROZEN15 not in free['reasons']
    assert prepare_batch(z, plan(z, dict(cfg, protect15=False), rules, {}), {}, 'A及以下')['entries']
    marked_low = warehouse(dict(full, level=0, trash=True, markState='marked'))
    conflict = plan(marked_low, cfg, rules, {})
    item, = conflict['discs']
    item.update(markConflict=True, decision='保留')
    try:
        prepare_batch(marked_low, conflict, {}, 'B')
    except ValueError as exc:
        assert '冲突' in str(exc)
    else:
        raise AssertionError('保留盘尚未撤销弃置却通过了拆解交接')
    assert not prepare_batch(marked_low, conflict, {item['fp']: 'unmarked'}, 'B',
                             confirmed_locks={item['fp']: True})['entries']


def single_pass_handoff():
    """The all-marked native selector is stopped, while a precise manual UID white list survives."""
    from types import ModuleType, SimpleNamespace
    from time import time_ns
    from unittest.mock import patch
    from drive_disc_manager.salvage_audit import ProtectedDismantle
    from drive_disc_manager.store import config

    utils = ModuleType('one_dragon.utils')
    with TemporaryDirectory() as temp:
        home = Path(temp)
        utils.os_utils = SimpleNamespace(get_work_dir=lambda:str(home))
        modules = {'one_dragon':ModuleType('one_dragon'), 'one_dragon.utils':utils}
        with patch.dict(sys.modules, modules):
            from drive_disc_manager import dismantle
            root = home/'1'
            stopped = []
            run = SimpleNamespace(is_context_running=True, stop_running=lambda:stopped.append(True))
            app = SimpleNamespace(root=root, account=1, group='one_dragon',
                                  ctx=SimpleNamespace(current_instance_idx=1, run_context=run))
            native = SimpleNamespace(dismantle_level='A及以下', dismantle_abandon=True)
            native_state = dict(account=1, updated=10, status=0, day='day')
            full = dict(disc('326', 'SwingJazz', 'hp_', {'crit_':2.4, 'hp':112, 'pen':9, 'def':15}), level=15)
            review = disc('12', 'PolarMetal', 'hp_', {'crit_':2.4, 'atk':19, 'pen':9}, marked=True)
            trash = disc('100', 'AstralVoice', 'hp_', {'atk_':3, 'def':15, 'pen':9}, marked=True)
            pending = disc('101', 'SwingJazz', 'atk_', {'crit_':2.4, 'atk':19, 'pen':9}, marked=True)
            keep = disc('102', 'PolarMetal', 'atk_', {'crit_':2.4, 'atk':19, 'pen':9})
            snapshot = warehouse(full, review, trash, pending, keep)
            stamp = time_ns() - 10_000_000_000
            snapshot.update(source='zzz-drive-exporter', networkPreview=True, exportFile=str(home/'export.json'),
                            exportWrittenNs=stamp)
            snapshot.pop('audit', None)  # The live CN export is authoritative without an OCR audit block.
            rows = [dict(fp=fingerprint(d), exportUid=d['id'], decision='弃置候选' if d in (trash, pending) else '待复核',
                         frozenFifteen=d is full) for d in snapshot['discs']]
            report = dict(inventory=digest(snapshot), configuration=digest(config(root)), discs=rows)
            with patch.object(dismantle, 'following_native', return_value=(native, 'day')), \
                    patch.object(dismantle, 'native_run', return_value=native_state):
                token = dismantle.start_single_pass(app, report, snapshot, protected_uids={'326'}, review_uids={'12'})
                assert token['nativePending'] and not token['nativeAllowed'] and not stopped
                assert token['reviewStateBefore']['12']['mark'] == 'marked'
                assert set(token['nativeScopeUids']) == {'100', '101'}
                try:
                    dismantle.finalize_single_pass(app, token, [trash], unfinished_uids={'101'},
                                                   protected_uids={'326'}, review_uids={'12'})
                except ProtectedDismantle as exc:
                    blocked = exc.receipt
                else:
                    raise AssertionError('待核旧弃置盘进入了原生全选范围')
                assert stopped == [True]
                assert blocked['manualSelection']['uids'] == ['100']
                assert set(blocked['manualSelection']['excludedUids']) == {'12', '101', '326'}
                assert {e['uid'] for e in blocked['entries']} == {'100'}
                assert blocked['reviewStateBefore']['12']['mark'] == blocked['reviewStateAfter']['12']['mark'] == 'marked'
                persisted = read(root/'dismantle-preview.json')
                assert persisted['handoffBlocked'] and not persisted['nativeAllowed']
                assert persisted['reviewStateAfter']['12']['mark'] == 'marked'

                # Even if an external caller ignores the stop, losing a protected UID cannot reconcile cleanly.
                native_done = dict(account=1, updated=stamp/1e9+1, status=1, day='day')
                save(root/'dismantle-result.json', dict(persisted, status='pending', independentNative=native_done))
                fresh = dict(snapshot, source='OhMyZZZ CN', networkPreview=False,
                             discs=[d for d in snapshot['discs'] if d['id'] != '12'], exportWrittenNs=stamp+2_000_000_000)
                fresh['audit'] = dict(game_total=4, exported=4, delta=0)
                from drive_disc_manager.salvage_audit import reconcile
                reconcile(root, fresh)
                audited = read(root/'dismantle-result.json')
                assert audited['status'] == 'needs_review'
                assert any(row.get('uid') == '12' and row['after'] == '受保护盘离库' and row['issue']
                           for row in audited['stockChanges'])

                # A failure stops the following native app and preserves the orchestration exception type.
                save(root/'dismantle-result.json', {})
                token = dismantle.start_single_pass(app, report, snapshot, protected_uids={'326'}, review_uids={'12'})
                failure = RuntimeError('synthetic interruption')
                try:
                    dismantle.finalize_single_pass(app, token, [trash], protected_uids={'326'}, review_uids={'12'},
                                                   failure=failure)
                except RuntimeError as exc:
                    assert exc is failure
                else:
                    raise AssertionError('原异常被拆解保护异常替换')
                assert stopped == [True, True]

                # Once the review disc is positively unmarked, the exact safe UID scope can hand off.
                safe_review = dict(review, markState='unmarked', trash=False)
                safe_snapshot = dict(snapshot, discs=[safe_review if d['id'] == '12' else d for d in snapshot['discs']])
                safe_report = dict(report, inventory=digest(safe_snapshot))
                token = dismantle.start_single_pass(app, safe_report, safe_snapshot, protected_uids={'326'}, review_uids={'12'})
                batch = dismantle.finalize_single_pass(app, token, [], protected_uids={'326'}, review_uids={'12'})
                assert batch == token['batch'] and stopped == [True, True]
                handed_off = read(root/'dismantle-preview.json')
                assert handed_off['nativeAllowed'] and set(handed_off['nativeScopeUids']) == {'100', '101'}
                assert '12' not in handed_off['nativeScopeUids'] and '326' not in handed_off['nativeScopeUids']


if __name__ == '__main__':
    with TemporaryDirectory() as temp:
        smoke(Path(temp))
    frozen_fifteen()
    single_pass_handoff()
    print('PASS next-day salvage reconciliation, protected UID handoff and interrupted runs')
