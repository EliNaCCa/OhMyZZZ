"""Three-disc smoke for replacing a spare with no game, account or network access."""
import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


def smoke(home):
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src'), str(home/'plugins')]
    from drive_disc_manager.live import Marker
    from drive_disc_manager.marks import clear_manual_exception, owns_spare, reconcile_scan
    from drive_disc_manager.planner import plan
    from drive_disc_manager.store import defaults, digest, fingerprint, read, save

    def disc(number, subs, locked=False):
        return dict(id=number, setKey='SwingJazz', slotKey='4', level=0, rarity='S', mainStatKey='def_',
                    substats=[dict(key=k, upgrades=0) for k in subs], observedValues=dict(main={'def_':12}, subs=subs),
                    markState='unmarked', trash=False, lockState='locked' if locked else 'unlocked', lock=locked)

    old = disc('1', {'crit_':2.4, 'hp':112, 'atk':19})
    fresh = disc('2', {'crit_':2.4, 'crit_dmg_':4.8, 'atk_':3})
    manual = disc('3', {'pen':9, 'hp':112, 'atk':19}, locked=True)
    old_id, new_id, manual_id = map(fingerprint, (old, fresh, manual))
    cfg = dict(defaults(), reserve=1, trimRecommended=True, applyMarkers=True, run_scanner=True, includeOwned=False)
    names = {'SwingJazz':'摇摆爵士'}
    rules = dict(version='fixture', fields={'matrix/SwingJazz/4':['def_'], 'matrix/SwingJazz/4/known':['def_']})

    def inventory(*discs):
        return dict(format='ZOD', version=1, dbVersion=2, characters=[], wengines=[], discs=list(discs),
                    audit=dict(game_total=len(discs), exported=len(discs), delta=0))

    with TemporaryDirectory() as directory, patch('drive_disc_manager.live.time.sleep'):
        root = Path(directory)/'1'
        history_path = root/'markers.json'
        clicked = []

        def scan(z):
            save(root/'inventory.json', z)
            reconcile_scan(root, z, names)
            save(root/'config.json', cfg)
            marker = Marker.__new__(Marker)
            marker.root, marker.cfg = root, cfg
            marker.guard = lambda: None
            marker.history = read(history_path, {})
            marker.report = plan(z, cfg, rules, names, history=marker.history)
            marker.rows = {row['fp']:row for row in marker.report['discs']}
            marker.seen_counts = Counter(row['fp'] for row in marker.report['discs'])
            marker.observed, marker.released = {}, set()
            marker.confirmed_locks = {}
            return marker

        def visit(marker, mode, d):
            fp = fingerprint(d)
            marker.detail = lambda:(fp, d['lockState'], d['markState'], bool(d.get('location')))
            def click(point):
                assert read(history_path)[fp]['state'] == 'pending'
                if point.x == 1530:
                    d['lock'] = not d['lock']
                    d['lockState'] = 'locked' if d['lock'] else 'unlocked'
                else:
                    assert point.x == 1447 and not d['lock'] and not d['trash']
                    d.update(trash=True, markState='marked')
                clicked.append((d['id'], mode))
            marker.app = SimpleNamespace(ctx=SimpleNamespace(controller=SimpleNamespace(click=click)))
            assert marker.handle_disc(mode, marker.detail(), marker.rows[fp])

        m = scan(inventory(old, manual))
        assert m.rows[old_id]['reasons'] == ['备用 · 通用']
        visit(m, 'lock', old)
        assert owns_spare(m.history[old_id], old['observedValues'])
        original = deepcopy(m.history)
        m = scan(inventory(old, fresh, manual))
        assert m.rows[old_id]['reasons'] == ['备用 · 通用'] and m.rows[new_id]['decision'] == '弃置候选'
        group = m.report['reserveCoverage'][0]
        assert group['eligible'] == 2 and group['kept'] == group['purposes'][0]['covered'] == 1
        assert m.rows[manual_id]['reasons'] == ['游戏内已锁定']
        from drive_disc_manager.reserve_policy import quota_impact
        impact = quota_impact(m.report, {'set':'SwingJazz'}, dict(cfg,reserve=0), {})
        assert impact['after'] == 2 and impact['spares'] == 1 and impact['newCandidates'] == 0
        cfg['reserve'] = 0
        capped = scan(inventory(old, fresh, manual))
        zero = capped.report['reserveCoverage'][0]
        assert zero['kept'] == zero['fixedExtra'] == 1 and zero['purposes'][0]['covered'] == 0
        assert capped.rows[old_id]['decision'] == '保留'
        cfg['reserve'] = 1
        cfg['rotateSpareLocks'] = True
        tie = disc('tie', {'crit_':2.4, 'pen':9, 'def':15})
        # This pair reverses its raw fingerprint order when its set name is translated.
        def picked(rows):
            return [r['id'] for r in rows if r['decision'] == '保留']
        unlocked = dict(old, lock=False, lockState='unlocked')
        def preview_pair(pair): return plan(inventory(*pair), cfg, rules, names)['discs']
        base_pair = [unlocked, tie]
        assert picked(preview_pair(base_pair)) == picked(preview_pair([dict(d, setKey='摇摆爵士') for d in reversed(base_pair)]))
        equal = scan(inventory(tie, old))
        assert picked(equal.report['discs']) == [old['id']] and not equal.phase_targets('release')
        # A single double-crit disc can fill both extra purposes outside the team's gear.
        special = [dict(purpose='偏暴击', count=1), dict(purpose='偏暴伤', count=1)]
        multi_cfg = dict(cfg, reserve=0, reserve_rules=special)
        overlap = plan(inventory(fresh,dict(old,location='Nicole'),manual),multi_cfg,rules,names)
        uses = overlap['reserveCoverage'][0]
        assert uses['kept'] == uses['eligible'] == 1 and [p['covered'] for p in uses['purposes']] == [0,1,1]
        impact = quota_impact(overlap, {'set':'SwingJazz'}, multi_cfg, {})
        assert impact['byPurpose'] == {'偏暴击':1, '偏暴伤':1} and impact['spares'] == impact['shared'] == 1
        for name, excluded in [('偏暴击', 'crit_dmg_'), ('偏暴伤', 'crit_')]:
            other = disc('other', {excluded:4.8 if excluded == 'crit_dmg_' else 2.4, 'atk_':3, 'def':15})
            one = dict(multi_cfg, reserve_rules=[dict(purpose=name, count=1)])
            assert plan(inventory(other),one,rules,names)['discs'][0]['decision'] == '弃置候选'
            one['reserve_rules'][0]['stats'] = ['atk_']
            assert plan(inventory(other),one,rules,names)['discs'][0]['reasons'] == ['备用 · '+name]
        for extra, pins in [({'location':'TestAgent'}, []), ({}, [old_id])]:
            cfg['pins'] = pins
            m = scan(inventory(dict(old, **extra), fresh, manual))
            if extra:
                assert m.rows[old_id]['decision'] == '弃置候选' and not m.rows[old_id]['reasons']
            else:
                assert m.rows[old_id]['decision'] == '保留' and m.rows[old_id]['reasons']
        cfg['pins'] = []
        m = scan(inventory(old, fresh, manual))
        assert m.rows[old_id]['decision'] == '弃置候选' and m.rows[new_id]['reasons'] == ['备用 · 通用']
        m.newly_marked = []
        assert m.rows[manual_id]['reasons'] == ['游戏内已锁定']
        original_report = deepcopy(m.report)
        impact = quota_impact(m.report, {'set':'SwingJazz'}, dict(cfg,reserve=0), {})
        assert impact == dict(total=3,before=2,after=1,potential=0,newCandidates=1,newGameChecks=0,spares=0,groups=1,byPurpose={},shared=0)
        assert m.report == original_report
        visit(m, 'lock', fresh)
        visit(m, 'lock', manual)
        visit(m, 'release', old)
        m.released.clear()
        try:
            visit(m, 'mark', old)
        except ValueError as exc:
            assert '本轮' in str(exc)
        else:
            raise AssertionError('stale release admitted')
        m.released.add(old_id)
        visit(m, 'mark', old)
        assert clicked == [('1','lock'), ('2','lock'), ('1','release'), ('1','mark')]
        assert m.confirmed_locks == {new_id:True, manual_id:True, old_id:False}
        assert m.newly_marked == [dict(set='SwingJazz', slot='4', main='def_', level=0)]
        m = scan(inventory(old, fresh, manual))
        assert m.rows[old_id]['decision'] == '已弃置'
        for d in (fresh, manual): visit(m, 'lock', d)
        assert len(clicked) == 4

        # User unlock, undo exception, collision, old-version lock and interrupted click.
        old.update(trash=False, markState='unmarked')
        save(history_path, original)
        z = inventory(old, fresh, manual)
        m = scan(z)
        assert m.rows[old_id]['manualUnlock'] and m.rows[old_id]['decision'] == '保留'
        visit(m, 'lock', old)
        assert not old['lock']
        clear_manual_exception(root, m.rows[old_id], digest(z), names)
        assert old_id not in read(history_path)
        old.update(lock=True, lockState='locked')
        for z in (inventory(old, dict(old, id='4', setKey='摇摆爵士')), inventory(fresh),
                  inventory(dict(old, observedValues=None))):
            save(history_path, original)
            reconcile_scan(root, z, names)
            assert 'spareLock' not in read(history_path)[old_id]
        save(history_path, {old_id:dict(state='locked')})
        assert scan(inventory(old)).rows[old_id]['reasons'] == ['游戏内已锁定']
        for state in ('released','pending'):
            save(history_path, {old_id:dict(state=state, intended='release', values=old['observedValues'])})
            reconcile_scan(root, inventory(dict(old, observedValues=None)), names)
            assert read(history_path)[old_id]['state'] == state
            m = scan(inventory(old))
            assert m.rows[old_id]['manualUnlock'] and not m.rows[old_id]['managedSpareLock']
        # The interrupted item might have disappeared in an independent native run.
        pending = {old_id: dict(state='pending', intended='mark', values=old['observedValues'])}
        save(history_path, pending)
        reconcile_scan(root, inventory(dict(fresh, observedValues=None)), names)
        assert read(history_path) == pending
        reconcile_scan(root, inventory(fresh), names)
        retired = read(history_path)[old_id]
        assert retired['state']=='absent-after-rescan' and retired['intended']=='mark'
        assert retired['values']==old['observedValues'] and 'spareLock' not in retired
        # Read under its Chinese title, the same disc settles the interrupted mark under its current spelling.
        translated = dict(old, setKey='摇摆爵士')
        save(history_path, pending)
        reconcile_scan(root, inventory(translated), names)
        recovered = read(history_path)
        assert list(recovered) == [fingerprint(translated)], recovered
        assert recovered[fingerprint(translated)]['state'] == 'manual-keep'
        assert recovered[fingerprint(translated)]['values'] == old['observedValues']
        assert len(clicked) == 4
        # A fresh scan containing only an already discarded piece has no reversible work.
        only_marked = dict(old, trash=True, markState='marked', lock=False,lockState='unlocked')
        m = scan(inventory(only_marked))
        m.app = SimpleNamespace(ctx=None, account=1, group='one_dragon')
        with patch('drive_disc_manager.live.marker_conflict',return_value=''), patch.object(m,'apply') as apply:
            assert m.run() == {} and m.report['discs'][0]['decision'] == '已弃置'
            apply.assert_not_called()
        unmarked = dict(only_marked, trash=False, markState='unmarked')
        z = inventory(unmarked, fresh, manual)
        m = scan(z)
        assert m.rows[old_id]['manualKeep'] and '手动撤销弃置后保留' in m.rows[old_id]['reasons']
        assert old_id not in cfg['pins']
        clear_manual_exception(root, m.rows[old_id], digest(z), names)
        assert scan(z).rows[old_id]['reasons'] == ['备用 · 通用']
        cfg['reserve'] = 0
        assert scan(z).rows[old_id]['decision'] == '弃置候选' and len(clicked) == 4
    print('PASS spare quotas across scans, purpose overlap, stable ties, rotation and manual protection')


def quality_controls():
    """Quality decisions may adopt/release old locks and restore a mistaken discard, legacy plans may not."""
    from drive_disc_manager.live import Marker
    from drive_disc_manager.marks import owns_spare, reconcile_scan
    from drive_disc_manager.inventory_comparison import match_export
    from drive_disc_manager.store import defaults, digest, fingerprint, read, save
    from drive_disc_manager.upgrade import eligible, permit

    cfg = dict(defaults(), autoUpgrade=True, rotateSpareLocks=False, applyMarkers=True)
    values = dict(main={'def_':12}, subs={'crit_':2.4, 'hp':112, 'atk':19})

    def fixture(uid, decision, *, marked=False, locked=False, reasons=(), upgrade=False, frozen=False):
        identity = {'restore':1, 'retire':2, 'trial':3, 'legacy':4, 'protected':5, 'frozen':6, 'worn':7}[uid]
        slot = '5' if uid == 'restore' else '4'
        disc = dict(id=uid, setKey='SwingJazz', slotKey=slot, mainStatValue=identity,
                    level=0, rarity='S', mainStatKey='def_',
                    substats=[dict(key=k, upgrades=0) for k in values['subs']], observedValues=values,
                    lock=locked, lockState='locked' if locked else 'unlocked',
                    trash=marked, markState='marked' if marked else 'unmarked', ownerState='bag', location='')
        fp = fingerprint(disc)
        row = dict(fp=fp, id=uid, exportUid=uid, pinKeys=[fp], set=disc['setKey'], slot=slot, main=disc['mainStatKey'],
                   level=0, observedValues=values, decision=decision, reasons=list(reasons), explanation=[], review=[],
                   ambiguous=False, marked=marked, scannedLock=disc['lockState'], manualUnlock=False, manualKeep=False,
                   managedSpareLock=False, baseReasons=[], ownedUses={'alpha':{}}, ownerState='bag', location='')
        if marked and decision == '保留':
            row['markConflict'] = True
        if upgrade:
            row['upgrade'] = dict(target=3)
        if frozen:
            row['frozenFifteen'] = True
        return disc, row

    restored, restore_row = fixture('restore', '保留', marked=True, reasons=['试强化'], upgrade=True)
    retired, retire_row = fixture('retire', '弃置候选', locked=True)
    trial, trial_row = fixture('trial', '保留', locked=True, reasons=['试强化'], upgrade=True)
    legacy, legacy_row = fixture('legacy', '弃置候选', locked=True)
    protected, protected_row = fixture('protected', '弃置候选', locked=True, reasons=['手动保护'])
    frozen, frozen_row = fixture('frozen', '保留', marked=True, reasons=['试强化'], upgrade=True, frozen=True)
    fixtures = [(restored, restore_row), (retired, retire_row), (trial, trial_row),
                (legacy, legacy_row), (protected, protected_row), (frozen, frozen_row)]

    with TemporaryDirectory() as directory, patch('drive_disc_manager.live.time.sleep'):
        root = Path(directory)/'1'
        save(root/'config.json', cfg)
        marker = Marker.__new__(Marker)
        marker.root, marker.cfg = root, cfg
        marker.rows = {row['fp']:row for _, row in fixtures}
        marker.seen_counts = Counter(marker.rows.keys())
        marker.scope = None
        marker.history = {}
        marker.observed, marker.released, marker.confirmed_locks = {}, set(), {}
        marker.newly_marked, marker.batch = [], 'quality-test'
        marker.report = dict(ownedStock=True, inventory='quality-inventory', configuration=digest(cfg),
                             discs=list(marker.rows.values()))
        states = {row['fp']:[disc['lockState'], disc['markState'], False] for disc, row in fixtures}
        active = None
        clicks = []
        reads = Counter()

        def detail():
            reads[active] += 1
            return active, *states[active]

        def click(point):
            record = read(root/'markers.json')[active]
            assert record['state'] == 'pending' and record['uid'] == marker.rows[active]['exportUid']
            if point.x == 1447:
                states[active][1] = 'unmarked' if states[active][1] == 'marked' else 'marked'
            else:
                assert point.x == 1530
                states[active][0] = 'unlocked' if states[active][0] == 'locked' else 'locked'
            clicks.append((active, point.x))

        marker.detail = detail
        marker.guard = lambda: None
        marker.app = SimpleNamespace(ctx=SimpleNamespace(controller=SimpleNamespace(click=click)))

        locks = set(marker.phase_targets('lock'))
        assert locks == {restore_row['fp'], trial_row['fp']}, (locks, restore_row['fp'], trial_row['fp'])
        assert set(marker.phase_targets('release')) == {retire_row['fp'], legacy_row['fp']}

        active = restore_row['fp']
        marker.report = dict(marker.report, ownedStock=False)
        try:
            marker.handle_disc('lock', detail(), restore_row)
        except ValueError as exc:
            assert '重新扫描' in str(exc)
        else:
            raise AssertionError('legacy plan restored a discard without the quality decision')
        assert not clicks and states[active][1] == 'marked'
        marker.report = dict(marker.report, ownedStock=True)
        before = reads[active]
        assert marker.handle_disc('lock', detail(), restore_row)
        assert reads[active] - before >= 5  # Initial evidence and a fresh read on both sides of both clicks.
        assert states[active] == ['locked', 'unmarked', False]
        receipt = read(root/'markers.json')[active]
        assert receipt['action'] == 'lock' and receipt['restoredFrom'] == 'marked'
        assert receipt['result'] == dict(lock='locked', mark='unmarked') and receipt['reasons'] == ['试强化']
        assert owns_spare(receipt, values, uid=marker.rows[active]['exportUid']) and marker.confirmed_locks[active]

        active = retire_row['fp']
        before = reads[active]
        assert marker.handle_disc('release', detail(), retire_row)
        assert reads[active] - before >= 3
        assert read(root/'markers.json')[active]['action'] == 'release'
        before = len(clicks)
        old_detail = detail()
        stale_frames = iter((old_detail, old_detail, None))
        with patch.object(marker, 'detail', side_effect=lambda:next(stale_frames, detail())):
            assert marker.handle_disc('mark', old_detail, retire_row)
        assert len(clicks) == before + 1
        assert states[active] == ['unlocked', 'marked', False]
        assert read(root/'markers.json')[active]['action'] == 'mark'
        assert read(root/'markers.json')[active]['releasedFrom'] == 'locked'

        worn, worn_row = fixture('worn', '弃置候选')
        worn.update(location='Nicole', ownerState='worn')
        worn_row.update(location='Nicole', ownerState='worn', needsUnequip=True)
        marker.rows[worn_row['fp']] = worn_row
        marker.seen_counts[worn_row['fp']] = 1
        marker.report['discs'].append(worn_row)
        states[worn_row['fp']] = ['unlocked', 'unmarked', True]
        from drive_disc_manager.incremental_marks import needs_first_read
        assert needs_first_read(worn, worn_row, None, True)
        assert not needs_first_read(dict(worn, location='', ownerState='bag'), worn_row, None, True)
        active = worn_row['fp']
        assert active in marker.phase_targets('mark')
        before = len(clicks)
        assert marker.handle_disc('mark', detail(), worn_row)
        assert len(clicks) == before + 1 and states[active] == ['unlocked', 'marked', True]
        assert read(root/'markers.json')[active]['action'] == 'mark'

        active = trial_row['fp']
        before = len(clicks)
        assert marker.handle_disc('lock', detail(), trial_row)
        assert len(clicks) == before and owns_spare(read(root/'markers.json')[active], values, uid=marker.rows[active]['exportUid'])
        assert read(root/'markers.json')[active]['action'] == 'verify-lock' and eligible(trial_row)

        # The UID plan inherits verified controls only after the same physical disc matches.
        assert eligible(restore_row)
        current_restored = dict(restored, trash=False, markState='unmarked', lock=True, lockState='locked')
        physical = [dict(trial, exportUid='trial'), dict(current_restored, exportUid='restore')]
        remote = [dict(d, substats=[dict(s, upgrades=1) for s in d['substats']]) for d in (trial, restored)]
        snapshot = dict(format='ZOD', version=1, discs=physical)
        exported = dict(format='ZOOD', version=1, networkPreview=True, discs=remote)
        live_report = dict(marker.report, networkPreview=False, inventory=digest(snapshot),
                           discs=[trial_row, restore_row], configuration='cfg', rules='rules')
        network_plan = dict(networkPreview=True, inventory=digest(exported), configuration='cfg', rules='rules',
                            discs=[dict(trial_row, managedSpareLock=False, ownerState='unknown', location=''),
                                   dict(restore_row, marked=True, managedSpareLock=False, scannedLock='unlocked',
                                        ownerState='unknown', location='')])
        _, peers = match_export(snapshot, live_report, exported, network_plan, {})
        assert permit(peers['trial'], export=True) and permit(peers['restore'], export=True)

        marker.report = dict(marker.report, ownedStock=False)
        assert not marker.phase_targets('release')
        active = legacy_row['fp']
        try:
            marker.handle_disc('release', detail(), legacy_row)
        except ValueError as exc:
            assert '重新扫描' in str(exc)
        else:
            raise AssertionError('legacy plan released a player lock')
        assert not read(root/'markers.json').get(active)

        # A delivered click with an unreadable result or a changed selection stays pending.
        for unreadable in (True, False):
            states[active] = ['locked', 'unmarked', False]
            old_detail = detail()
            frames = [None] * 3 if unreadable else [(trial_row['fp'], 'unlocked', 'unmarked', False)]
            before = len(clicks)
            with patch.object(marker, 'detail', side_effect=[old_detail, *frames]):
                try:
                    marker.change('release', old_detail, 'released')
                except ValueError as exc:
                    assert '先对账' in str(exc), exc
                else:
                    raise AssertionError('unverified toggle reported as complete')
            pending_click = read(root/'markers.json')[active]
            assert len(clicks) == before + 1 and pending_click['state'] == 'pending'
            assert pending_click['uid'] == legacy_row['exportUid'] and pending_click['intended'] == 'release'

        # An interrupted unmark is not promoted to a permanent manual-keep exception.
        marker.report = dict(marker.report, ownedStock=True)
        pending = dict(state='pending', intended='unmark', values=values, uid=restore_row['id'])
        save(root/'markers.json', {restore_row['fp']:pending})
        current = dict(restored, trash=False, markState='unmarked', lock=True, lockState='locked')
        z = dict(format='ZOD', version=1, dbVersion=2, characters=[], wengines=[],
                 discs=[current], audit=dict(game_total=1, exported=1, delta=0))
        reconcile_scan(root, z, {'SwingJazz':'摇摆爵士'})
        recovered = read(root/'markers.json')
        assert recovered[restore_row['fp']]['state'] == 'restored', recovered
    print('PASS quality old-lock release, trial-lock receipts, discard restoration and legacy lock protection')


def spellings():
    """One suit read as its canonical key, the old English name without punctuation or its Chinese title."""
    from drive_disc_manager.marks import clear_manual_exception, reconcile_scan
    from drive_disc_manager.planner import plan
    from drive_disc_manager.store import defaults, digest, fingerprint, read, save

    suit = "Phaethon'sMelody"
    names = {suit:'法厄同之歌'}
    rules = dict(version='fixture', fields={f'matrix/{suit}/4':['def_'], f'matrix/{suit}/4/known':['def_']})
    cfg = dict(defaults(), reserve=0, trimRecommended=True)
    values = dict(main={'def_':12}, subs={'crit_':2.4, 'hp':112, 'atk':19})
    current = dict(id='1', setKey=suit, slotKey='4', level=0, rarity='S', mainStatKey='def_',
                   substats=[dict(key=k, upgrades=0) for k in values['subs']], observedValues=values,
                   markState='unmarked', trash=False, lockState='unlocked', lock=False)
    spelled = {name:fingerprint(dict(current, setKey=name)) for name in (suit, 'PhaethonsMelody', '法厄同之歌')}

    def inventory(*discs):
        return dict(format='ZOD', version=1, dbVersion=2, characters=[], wengines=[], discs=list(discs),
                    audit=dict(game_total=len(discs), exported=len(discs), delta=0))

    def row(z, history=None, **options):
        rows = plan(z, dict(cfg, **options), rules, names, history=history or {})['discs']
        return rows[0] if len(rows) == 1 else rows

    z = inventory(current)
    for name, key in spelled.items():
        assert '手动保护' in row(z, pins=[key])['reasons'], name
        assert row(z, {key:dict(state='manual-keep', values=values)})['manualKeep'], name
    # Two discs share the identity once both titles resolve: another spelling names neither.
    twins = inventory(current, dict(current, id='2', setKey='法厄同之歌'))
    assert not any('手动保护' in r['reasons'] for r in row(twins, pins=[spelled['PhaethonsMelody']]))
    assert not any(r['manualKeep'] for r in row(twins, {spelled['PhaethonsMelody']:dict(state='manual-keep')}))
    # A record naming an export UID belongs to that disc, under any key.
    bound = inventory(dict(current, exportUid='7'))
    assert not row(bound, {spelled['法厄同之歌']:dict(state='manual-keep', uid='8')})['manualKeep']
    assert row(bound, {'elsewhere':dict(state='manual-keep', uid='7')})['manualKeep']

    locked = inventory(dict(current, lock=True, lockState='locked'))
    receipt = dict(state='locked', time=2, spareLock=dict(origin='verified-spare-lock-v1', values=values))
    assert row(locked, {spelled['PhaethonsMelody']:receipt})['managedSpareLock']
    copies = row(locked, {spelled['PhaethonsMelody']:receipt, spelled['法厄同之歌']:receipt})
    assert not copies['managedSpareLock'] and copies['scannedLock'] == 'locked'
    assert '不同读法的标记记录不一致，留待复核' not in copies['review']
    with TemporaryDirectory() as directory:
        root = Path(directory)/'1'
        path = root/'markers.json'
        save(path, {spelled['法厄同之歌']:dict(state='manual-keep')})
        reconcile_scan(root, z, names)
        assert read(path) == {spelled[suit]:dict(state='manual-keep', values=values)}, read(path)
        # Disagreeing records keep their protection, release nothing and wait for the player.
        conflicted = {spelled['法厄同之歌']:dict(state='manual-keep', values=values, time=1), spelled[suit]:receipt}
        save(path, conflicted)
        save(root/'inventory.json', locked)
        reconcile_scan(root, locked, names)
        assert read(path) == conflicted
        disputed = row(locked, read(path))
        assert disputed['manualKeep'] and not disputed['managedSpareLock'] and disputed['decision'] == '保留'
        assert '不同读法的标记记录不一致，留待复核' in disputed['review']
        clear_manual_exception(root, disputed, digest(locked), names)
        assert read(path) == {}
    print('PASS canonical, old English and Chinese suit spellings keep pins and marker history')


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--home', type=Path, required=True)
    smoke(args.parse_args().home.resolve())
    quality_controls()
    spellings()
