"""One trial disc against one spare. No game or material spending."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(sys.argv[1])/'src'),
            str(Path(__file__).resolve().parent)]        # the last one: the smokes' shared helpers
import game_data_fixture

from drive_disc_manager.cn_export import normalize_disc
from drive_disc_manager.planner import plan
from drive_disc_manager.store import config, digest, fingerprint, read, save
from drive_disc_manager.upgrade import RECEIPT, eligible, recover, run_trials


def piece(uid, level, stats):
    raw = dict(id=uid, rarity='S', level=level, setKey='TestSet', slotKey='4', mainStatKey='atk_',
               substats=[dict(key=k, upgrades=n) for k,n in stats.items()], lock=False, location='', trash=False)
    return dict(normalize_disc(raw), ownerState='bag', lockState='unlocked', markState='unmarked', trash=False, observedGrade='S')


def stock(discs):
    return dict(format='ZOD', source='Zenless Optimizer', dbVersion=2, version=1, characters=[], wengines=[],
                discs=discs, audit=dict(exported=len(discs), game_total=len(discs), delta=0))


with TemporaryDirectory() as tmp:
    root=Path(tmp)/'1'
    game_data_fixture.install(root)        # the names a note shows are the game's own data: it has to be there
    cfg=dict(config(root), autoUpgrade=True, applyMarkers=True, includeOwned=False, reserve=1, upgradeStepLimit=1)
    save(root/'config.json',cfg)
    app=SimpleNamespace(root=root, account=1,ctx=SimpleNamespace(current_instance_idx=1,
                        controller=SimpleNamespace(game_win=SimpleNamespace(is_win_active=True)),
                        run_context=SimpleNamespace(is_context_running=True)))
    base={'crit_':1,'def':1,'hp':1}; before=piece('1',0,base)
    from drive_disc_manager.potential import verdict
    only_crit = dict(label='偏暴击', stats=['crit_'], minimum=6)
    assert '最多 5 档' in verdict(0, base, [only_crit])
    assert not verdict(0, base, [dict(only_crit, minimum=5)])
    assert not verdict(0, base, [dict(only_crit, stats=['crit_', 'crit_dmg_'])])
    spare=piece('2',15,{'crit_':3,'crit_dmg_':3,'hp':1,'def':1}); snap=stock([before,spare])
    # Reducing two slots to one keeps a trial that can still tie the six-roll spare.
    from drive_disc_manager.reserve_policy import quota_impact
    rules = {'version':'v','fields':{'matrix/TestSet/4':['atk_']}}
    two_slots = dict(cfg, reserve=2, protect15=False, trimRecommended=True)
    one_slot = dict(two_slots, reserve=1)
    original = plan(snap, two_slots, rules, {})
    impact = quota_impact(original, {}, one_slot, {})
    assert impact['after'] == plan(snap, one_slot, rules, {})['counts']['保留'] == 2
    assert impact['spares'] == impact['potential'] == 1 and not impact['newCandidates']
    # This +3 has one useful roll and four upgrades left. The +15 already has six useful rolls.
    weak = piece('1', 3, dict(base, def_=1))
    tested = stock([weak, spare])
    protected_spare = dict(one_slot, protect15=True)
    report_after = plan(tested, protected_spare, rules, {})
    assert report_after['discs'][0]['decision'] == '弃置候选'
    assert report_after['reserveCoverage'][0]['kept'] == report_after['reserveCoverage'][0]['purposes'][0]['covered'] == 0
    same = quota_impact(report_after, {}, protected_spare, {})
    assert same['before'] == same['after'] == 1 and same['spares'] == same['potential'] == 0
    # The player's own protected disc stays outside the extra spare quota.
    just_crit = [dict(purpose='通用', count=1, stats=['crit_'])]
    competing = piece('2', 15, {'crit_':6, 'hp':1, 'def':1, 'hp_':1})
    floor_cfg = dict(cfg, trimRecommended=True, reserve_rules=just_crit, pins=[fingerprint(competing)])
    for other in (competing, dict(competing, lock=True, lockState='locked')):
        local_cfg = dict(floor_cfg, pins=[] if other['lock'] else floor_cfg['pins'])
        small = stock([before, other]); match_rules = {'version':'v','fields':{'matrix/TestSet/4':['atk_']}}
        pick, protected = plan(small,local_cfg,match_rules,{})['discs']
        assert protected['decision'] == '保留' and pick['decision'] == '保留', (pick['reasons'],pick['explanation'])
        assert pick['upgradeFloor'][0]['minimum'] == 0
    report=plan(snap,cfg,{'version':'v','fields':{'matrix/TestSet/4':['atk_']}},{})
    assert report['configuration']==digest(cfg) and eligible(report['discs'][0])
    def observe(*_,**__): yield before,lambda:before
    marker=Mock(); marker.detail.return_value=None
    with (patch('drive_disc_manager.equip_targets.warehouse_observations', observe),
          patch('drive_disc_manager.disc_probe.read_selected',return_value=before),
          patch('drive_disc_manager.live.Marker',return_value=marker),
          patch('drive_disc_manager.upgrade_ui.UpgradeUI') as adapter):
        ui=adapter.return_value; ui.preview.return_value=(0,6)
        ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        try: run_trials(app,None,report,snap,cfg,{})
        except ValueError as exc: assert '+6' in str(exc)
        else: raise AssertionError('accepted a second tier')
        ui.confirm.assert_not_called()
        ui.preview.return_value=(0,2)
        try: run_trials(app,None,report,snap,cfg,{})
        except ValueError as exc: assert '+2' in str(exc)
        else: raise AssertionError('accepted a preview with no new substat tier')
        ui.confirm.assert_not_called()
        ui.preview.return_value=(0,4); ui.read_after.side_effect=ValueError('interrupted')
        try: run_trials(app,None,report,snap,cfg,{})
        except ValueError as exc: assert 'interrupted' in str(exc)
        else: raise AssertionError('unexpected success')
        pending=read(root/RECEIPT); assert pending['status']=='pending' and pending['target']==4
        assert ui.confirm.call_args.args == (0,4)
        good=piece('1',3,dict(base,crit_dmg_=1)); bad=piece('1',3,dict(base,def_=1))
        raised=piece('1',4,dict(base,crit_dmg_=1))
        try: recover(root,pending,stock([good,spare]))
        except ValueError: pass
        else: raise AssertionError('accepted a result different from the submitted preview')
        note = recover(root,pending,stock([raised,spare]))
        assert '+0 → +4' in note and '建议再试到 +6' in note
        assert read(root/RECEIPT)['after']['level'] == 4
        pending = dict(pending, target=3)
        note = recover(root,pending,stock([good,spare]))
        assert '新增暴击伤害 4.8%' in note and '建议再试到 +6' in note
        # A character likes both crit stats; the player's only active use counts crit rate alone.
        from drive_disc_manager.upgrade import after_advice, finalize
        row = dict(pending['row'], roleStats={'主C':['crit_', 'crit_dmg_']})
        assert after_advice(row,good,cfg,{})['target'] == 6
        assert after_advice(row,good,dict(cfg,reserve=0),{}) is None
        assert after_advice(row,good,dict(cfg,reserve_rules=just_crit),{}) is None
        crit_damage = dict(cfg,reserve=0,reserve_rules=[dict(purpose='偏暴伤', count=1)])
        assert after_advice(row,piece('1',6,dict(base,crit_dmg_=2)),crit_damage,{}) is None
        # Returning to the warehouse can select an older +3 that looks like a possible result.
        # Start at the real spend entry so the prior lines and copy counts come from the bag.
        from drive_disc_manager.upgrade import execute
        old_copy = dict(good, id='9', setKey='测试盘')
        alias = {'TestSet':'测试盘'}
        trial_ui = Mock()
        trial_ui.preview.return_value = (0,3)
        trial_ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        trial_ui.read_after.return_value = good
        batch = dict(batch='copy', beforeCounts={fingerprint(d):1 for d in (before,old_copy)}, entries=[])
        save(root/'dismantle-preview.json', batch)
        history = read(root/'markers.json',{})
        try:
            execute(root, trial_ui, pending['row'], before, stock([before,old_copy]), cfg, alias, 'copy')
        except ValueError as exc:
            assert '等下次整理核对' in str(exc), exc
        else:
            raise AssertionError('accepted a pre-existing +3 as the result')
        duplicate = read(root/RECEIPT)
        assert duplicate['status'] == 'pending' and 'after' not in duplicate
        assert read(root/'dismantle-preview.json') == batch and read(root/'markers.json',{}) == history
        assert '仍是原等级' in recover(root,duplicate,stock([before,old_copy]))
        assert read(root/'dismantle-preview.json') == batch
        interrupted = {k:v for k,v in duplicate.items() if k not in ('observedCopy', 'note')}
        assert '停在 +3' in recover(root,dict(interrupted, batch=None),stock([old_copy,good]))
        for changed in ([old_copy,good,spare], [bad,old_copy,spare]):
            try: recover(root,interrupted,stock(changed))
            except ValueError: pass
            else: raise AssertionError('attributed a tier despite other unexplained same-family changes')
        # The actual trial may have gained a different fourth stat.
        try:
            recover(root,duplicate,stock([bad,old_copy,spare]))
        except ValueError as exc:
            assert '待核对' in str(exc), exc
        else:
            raise AssertionError('attributed a lookalike despite a second change to the bag')
        assert '新增防御力' in recover(root,duplicate,stock([bad,old_copy]))
        save(root/'dismantle-preview.json', batch)
        unrelated = dict(spare, setKey='AnotherSet')
        assert '停在 +3' in recover(root,duplicate,stock([old_copy,good,unrelated]))
        assert read(root/RECEIPT)['nextUpgrade'] is None and not read(root/RECEIPT)['outgrown']
        assert read(root/'dismantle-preview.json')['upgradeMoves'] == {fingerprint(before):fingerprint(good)}
        # With a bound UID a second, unrelated drop does not obscure the target's level.
        bound_disc = dict(good, exportUid=good['id'], ownerState='unknown', markState='unknown', observedValues=None)
        bound = dict(stock([bound_disc,old_copy,spare]), source='OhMyZZZ CN', exportFile='account-1.json', exportWrittenNs=2)
        bound['exportWrittenNs'] = duplicate['submittedNs'] + 2
        cn_receipt = dict(duplicate, uid=good['id'], batch=None, exportFile=bound['exportFile'], exportWrittenNs=1)
        stale_before = dict(bound, discs=[dict(before, exportUid=before['id']),old_copy,spare], exportWrittenNs=1)
        for other in (dict(bound, exportFile='other-account.json'), dict(bound, exportWrittenNs=1), stale_before):
            try: recover(root, cn_receipt, other)
            except ValueError: pass
            else: raise AssertionError('used an unrelated or stale export to settle the trial')
        assert '停在 +3' in recover(root, cn_receipt, bound)
        blind = {k:v for k,v in cn_receipt.items() if k != 'observedCopy'}
        for wrong in (stale_before, dict(stale_before, exportWrittenNs=blind['submittedNs']),
                      dict(stale_before, exportWrittenNs=bound['exportWrittenNs'], exportFile='unrelated.json')):
            try: recover(root,blind,wrong)
            except ValueError as exc: assert '国服仓库导出更新' in str(exc)
            else: raise AssertionError('closed a submitted tier using an export from before the click or another file')
        assert trial_ui.confirm.call_count == 1
        print('PASS old +3 in warehouse, unchanged level, different fourth stat, exact copy count and bound UID')
        assert ui.confirm.call_count==1
        ui.preview.return_value = (0,3)
        ui.read_after.side_effect=None;ui.read_after.return_value=bad
        marker.detail.return_value=(fingerprint(bad),'unlocked','unmarked',False)
        def mark(mode,detail,row):
            assert mode=='mark' and row['decision']=='弃置候选' and row['fp']==fingerprint(bad)
            marker.detail.return_value=(fingerprint(bad),'unlocked','marked',False)
            return True
        marker.handle_disc.side_effect=mark
        assert '已标记弃置' in run_trials(app,None,report,snap,cfg,{})
        assert marker.handle_disc.call_count==1 and read(root/RECEIPT)['marked']
    print('PASS +3 vs +6, confirmation recovery, useful fourth line, outgrown spare marked')

    # The OCR and incremental callers share run_trials. Adjacent tiers on one physical disc
    # stay in its picker; a fresh warehouse read is still mandatory before returning.
    chain_root = Path(tmp)/'chain-caller'
    game_data_fixture.install(chain_root)
    chain_cfg = dict(cfg, applyMarkers=False, upgradeStepLimit=2)
    save(chain_root/'config.json', chain_cfg)
    chain_app = SimpleNamespace(root=chain_root, account=1, ctx=SimpleNamespace(current_instance_idx=1,
                    controller=SimpleNamespace(game_win=SimpleNamespace(is_win_active=True)),
                    run_context=SimpleNamespace(is_context_running=True)))
    chain_snap = stock([before, spare])
    chain_report = plan(chain_snap, chain_cfg, rules, {})
    first, second = piece('1',3,dict(base,crit_dmg_=1)), piece('1',6,dict(base,crit_dmg_=1,crit_=2))
    readings = iter((first, second))
    sources, selections = [], []
    def readback(disc, source='material-picker', controls='inherited'):
        result = dict(disc, readbackSource=source, controlsSource=controls, prepareSource=sources[-1])
        result.pop('id', None)
        return result
    def select_once(*args, **kwargs):
        selections.append(args)
        targets = args[3]
        return dict(next(iter(targets.values())), managedSpareLock=False), before
    with (patch('drive_disc_manager.upgrade.select_disc', side_effect=select_once),
          patch('drive_disc_manager.upgrade_ui.UpgradeUI') as adapter):
        ui = adapter.return_value
        ui.chain = True
        def prepare(_before, _target):
            sources.append('material-picker' if prepare.active else 'warehouse')
            prepare.active = True
        prepare.active = False
        ui.prepare.side_effect = prepare
        ui.preview.side_effect = [(0,3),(3,6)]
        ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        ui.read_after.side_effect = lambda: readback(next(readings))
        def finish():
            prepare.active = False
            return dict(second, readbackSource='warehouse', controlsSource='warehouse')
        ui.finish.side_effect = finish
        note = run_trials(chain_app, None, chain_report, chain_snap, chain_cfg, {})
        assert '共 2 档' in note and len(selections) == 1
        assert sources == ['warehouse', 'material-picker']
        assert ui.confirm.call_count == 2 and ui.finish.call_count == 1
        assert read(chain_root/RECEIPT)['after']['prepareSource'] == 'material-picker'

    # A wrong post-submit panel never authorizes another selection or spend. The single
    # recovery exit leaves the pending receipt for the normal warehouse reconciliation.
    bad_root = Path(tmp)/'chain-caller-bad'
    game_data_fixture.install(bad_root)
    save(bad_root/'config.json', chain_cfg)
    bad_app = SimpleNamespace(root=bad_root, account=1, ctx=chain_app.ctx)
    bad_report = plan(chain_snap, chain_cfg, rules, {})
    with (patch('drive_disc_manager.upgrade.select_disc', side_effect=select_once),
          patch('drive_disc_manager.upgrade_ui.UpgradeUI') as adapter):
        ui = adapter.return_value
        ui.chain = True
        ui.preview.return_value = (0,3)
        ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        ui.read_after.return_value = dict(first, slotKey='3', readbackSource='material-picker',
                                         controlsSource='inherited', prepareSource='warehouse')
        try:
            run_trials(bad_app, None, bad_report, chain_snap, chain_cfg, {})
        except ValueError as exc:
            assert '核对' in str(exc)
        else:
            raise AssertionError('a wrong chained result authorized another tier')
        assert ui.confirm.call_count == ui.finish.call_count == 1
        assert read(bad_root/RECEIPT)['status'] == 'pending'
    print('PASS chained run_trials reuses one selection, verifies one exit and stops a bad result once')

    # Run the lock and trial stages against the same two physical pieces.
    from drive_disc_manager.live import Marker
    from drive_disc_manager.marks import owns_spare
    from drive_disc_manager.disc_trace import probe_trace
    natural = piece('11', 0, dict(base, crit_dmg_=1))
    hand = dict(piece('12', 0, {'crit_':1, 'crit_dmg_':1, 'def_':1, 'hp_':1}), lock=True, lockState='locked')
    protected = stock([natural, hand]); report = plan(protected,cfg,rules,{})
    row, personal = report['discs']
    assert eligible(row) and not eligible(personal) and '四词条双暴胚子' in row['reasons']
    detail_row, _ = probe_trace(dict(status='verified', disc=dict(natural, fingerprint=row['fp'])),cfg,rules,{},())
    assert any('建议试到 +3' in note for note in detail_row['explanation'])
    game_disc = dict(natural)
    game = Marker.__new__(Marker); game.root=root; game.report=report; game.cfg=cfg; game.app=app
    game.history={}; game.observed={}; game.confirmed_locks={}; game.rows={r['fp']:r for r in report['discs']}
    game.detail = lambda:(row['fp'], game_disc['lockState'], 'unmarked', False)
    def game_click(point):
        assert point.x == 1530 and not game_disc['lock']
        game_disc.update(lock=True,lockState='locked')
    app.ctx.controller.click = game_click
    with patch('drive_disc_manager.live.time.sleep'):
        assert game.handle_disc('lock',game.detail(),row)
    assert owns_spare(read(root/'markers.json')[row['fp']], natural['observedValues'])
    def pages(*args, by_acquisition):
        assert by_acquisition
        for disc in (hand, game_disc):
            yield disc, lambda:disc
    grown = dict(piece('11',3,dict(base,crit_dmg_=2)), lockState='locked', lock=True)
    with (patch('drive_disc_manager.equip_targets.warehouse_observations',pages),
          patch('drive_disc_manager.disc_probe.read_selected',side_effect=lambda *_:dict(game_disc)),
          patch('drive_disc_manager.upgrade_ui.UpgradeUI') as adapter):
        # A player removes the just-applied lock before the trial. The old scan still says unlocked.
        game_disc.update(lock=False,lockState='unlocked')
        assert '没有找到' in run_trials(app,None,report,protected,cfg,{})
        adapter.assert_not_called()
        # Replay the uninterrupted path from immediately after the confirmed plugin lock.
        game_disc.update(lock=True,lockState='locked')
        ui=adapter.return_value; ui.preview.return_value=(0,3); ui.read_after.return_value=grown
        ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        note = run_trials(app,None,report,protected,cfg,{})
        assert ui.confirm.call_count == 1 and ui.confirm.call_args.args == (0,3)
        assert '暴击伤害 4.8% → 9.6%' in note and owns_spare(read(root/'markers.json')[fingerprint(grown)],grown['observedValues'])
    print('PASS newly locked natural double crit, manual lock and manual unlock, +3 with lock retained')

    # Two +0 drops compete for one spare slot. The second comparison must see the first +3.
    from drive_disc_manager import upgrade
    from drive_disc_manager.salvage_audit import uid_item
    rules = {'version':'v','fields':{'matrix/TestSet/4':['atk_']}}
    cfg.update(upgradeStepLimit=3, trimRecommended=True, inventorySource='cn_export')
    save(root/'config.json', cfg)
    one = piece('1', 0, base)
    two = piece('2', 0, {'crit_dmg_':1,'hp_':1,'def':1})
    spare = piece('3', 15, {'crit_':1,'hp_':3,'def':3,'hp':1})
    locked = dict(piece('4',0,{'crit_':1,'def':1,'hp_':1}), lock=True, lockState='locked')
    bag = {d['id']:dict(d, exportUid=d['id']) for d in (locked, one, two, spare)}
    snap = dict(stock(list(bag.values())), source='OhMyZZZ CN')
    net = dict(snap, source='zzz-drive-exporter', networkPreview=True,
               discs=[dict(d, ownerState='unknown', markState='unknown') for d in bag.values()])
    save(root/'cn-inventory.json', net)
    remote = plan(net, cfg, rules, {}); report = plan(snap,cfg,rules,{})
    assert not eligible(report['discs'][0])
    assert all(eligible(r) for r in report['discs'][1:3])
    save(root/'dismantle-preview.json', dict(batch='b', inventory=report['inventory'],account=1, entries=[],
         beforeCounts={fingerprint(d):1 for d in bag.values()},beforeUids={k:uid_item(d) for k,d in bag.items()}))
    current = []; trace = []; page_sources = []
    def observe(*_, **__):
        for d in bag.values():
            current[:] = [d]
            yield d, lambda:d
    def read_after():
        old = current[0]; stats = upgrade.rolls(old); uid = old['id']
        key = 'crit_dmg_' if uid == '1' else 'crit_'
        stats[key] = stats.get(key,0) + 1
        d = dict(piece(uid, old['level']+3, stats), exportUid=uid)
        bag[uid] = d
        current[:] = [d]
        trace.append((uid, old['level'], read(root/RECEIPT)['row']['upgradeFloor'][0]['minimum']))
        result = dict(d, readbackSource='material-picker', controlsSource='inherited',
                      prepareSource=page_sources[-1])
        for key in ('id', 'exportUid', 'exportSet'):
            result.pop(key, None)
        return result
    with (patch('drive_disc_manager.equip_targets.warehouse_observations', observe),
          patch('drive_disc_manager.disc_probe.read_selected', side_effect=lambda *_:current[0]),
          patch('drive_disc_manager.upgrade_ui.UpgradeUI') as adapter):
        ui = adapter.return_value
        ui.chain = True
        def prepare(before, target):
            assert current[0]['id'] == before['id'] and current[0]['level'] == before['level']
            if prepare.active:
                assert prepare.uid == before['id']
            page_sources.append('material-picker' if prepare.active else 'warehouse')
            prepare.active, prepare.uid = True, before['id']
        prepare.active = False
        def finish():
            prepare.active = False
            result = dict(current[0], readbackSource='warehouse', controlsSource='warehouse')
            for key in ('id', 'exportUid', 'exportSet'):
                result.pop(key, None)
            return result
        ui.prepare.side_effect = prepare
        ui.finish.side_effect = finish
        ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        ui.preview.side_effect = lambda:(current[0]['level'], current[0]['level']+3)
        ui.read_after.side_effect = read_after
        note = run_trials(app,None,report,snap,cfg,{},network_plan=remote)
        assert trace == [('1',0,1),('2',0,2),('1',3,2)], trace
        assert '2 张盘，共 3 档' in note and ui.confirm.call_count == 3
        assert ui.finish.call_count == 3 and page_sources == ['warehouse'] * 3
        batch = read(root/'dismantle-preview.json')
        assert batch['beforeCounts'] == {fingerprint(d):1 for d in bag.values()}
        assert batch['beforeUids'] == {k:uid_item(d) for k,d in bag.items()} and len(batch['upgradeMoves'])==3
        last = read(root/RECEIPT); upgrade.finalize(root, last, last['after'])
        from drive_disc_manager.trial_history import latest_trials, verified_trials
        history = latest_trials(root)
        assert [(step['before'], step['level']) for step in history] == [(0,3), (0,3), (3,6)]
        assert [step['change'] for step in history] == ['新增暴击伤害 4.8%', '新增暴击率 2.4%', '暴击伤害 4.8% → 9.6%']
        evidence = verified_trials(root)
        assert [step['uid'] for step in evidence] == ['1', '2', '1']
        assert [step['beforeFingerprint'] for step in evidence] == [fingerprint(one), fingerprint(two), fingerprint(evidence[0]['after'])]
        assert [(step['after']['level'], step['marked']) for step in evidence] == [(3,False), (3,False), (6,False)]
        # Old summaries remain readable but cannot be used to rebase inventory. A current
        # verified receipt replaces its archived copy without duplicating its evidence.
        archive = root/'upgrade-runs'/f"{last['runStartedNs']}.json"
        legacy = dict(history[0]); legacy.pop('evidence')
        save(archive, [legacy, *history[1:]])
        overlaid = latest_trials(root)
        assert 'evidence' not in overlaid[0] and overlaid[-1] == history[-1]
        assert verified_trials(root) == evidence[1:]
        assert '暴击伤害 4.8% → 9.6%' in last['note']
        assert read(root/'dismantle-preview.json') == batch
    print('PASS two trials, updated spare floors, three-tier budget, hand lock and replayable UID ledger')

    # A copy of a three-line +0 observed on CN. Other pieces and quotas are fixtures.
    from drive_disc_manager.potential import saved_comparison
    from drive_disc_manager.disc_trace import probe_trace
    fresh = piece('31', 0, {'def':1, 'def_':1, 'anomProf':1})
    expert = piece('32', 15, {'anomProf':6, 'crit_':1, 'hp':1, 'def':1})
    snapshot = stock([fresh, expert])
    trial_cfg = dict(cfg, reserve=0, autoUpgrade=True, inventorySource='ocr', trimRecommended=False,
                     reserve_rules=[dict(purpose='异常精通', stats=['anomProf'], count=1),
                                    dict(purpose='偏暴击', count=None)])
    trial_report = plan(snapshot, trial_cfg, rules, {})
    item = trial_report['discs'][0]
    assert item['decision'] == '保留' and not item.get('upgrade')
    read_only = plan(snapshot, dict(trial_cfg, autoUpgrade=False), rules, {})['discs'][0]
    assert read_only['decision'] == '保留' and not read_only.get('upgrade')
    save(root/'config.json', trial_cfg)
    probe = dict(status='verified', disc=dict(fresh, fingerprint=fingerprint(fresh)))
    result = run_trials(app, None, trial_report, snapshot, trial_cfg, {})
    assert result == '没有适合试强化的盘'
    # At +9 three useful rolls would normally qualify, but only two upgrades remain.
    developed = piece('31', 9, {'def':1, 'def_':1, 'anomProf':3, 'hp':2})
    assert after_advice(dict(item, upgradeFloor=[]), developed, trial_cfg, {})['target'] == 12
    assert after_advice(item, developed, trial_cfg, {}) is None
    save(root/'inventory.json', snapshot)
    save(root/'preview.json', dict(trial_report, generated=1_795_780_000))
    comparison = saved_comparison(root, trial_cfg, rules)
    notes = probe_trace(probe, trial_cfg, rules, {}, (), comparison=comparison)[0]['explanation']
    assert any('暂缓强化' in note for note in notes) and not any('建议试到' in note for note in notes)
    assert saved_comparison(root, trial_cfg, dict(rules, version='next')) is None
    assert saved_comparison(root, dict(trial_cfg, reserve=1), rules) is None
    tied = piece('32', 15, {'anomProf':5, 'crit_':1, 'hp':2, 'def':1})
    save(root/'inventory.json', stock([fresh, tied]))
    assert saved_comparison(root, trial_cfg, rules) is None
    picked = plan(stock([fresh, tied]), trial_cfg, rules, {})['discs'][0]
    assert picked['upgrade']['purpose'] == '异常精通' and picked['upgrade']['target'] == 3
    print('PASS split-purpose thresholds, retained without a spend, tied spare, stale comparison')

    # Same three raw substats as the saved 4-slot Dawn's Bloom. Compare
    # two possible fourth lines against one six-roll proficiency spare.
    fresh = dict(fresh, setKey="Dawn'sBloom")
    expert = dict(expert, setKey="Dawn'sBloom")
    rules = dict(version='sample', fields={"matrix/Dawn'sBloom/4":['atk_']})
    just_trials = dict(trial_cfg, trimRecommended=True,
                       reserve_rules=[dict(purpose='异常输出', stats=['anomProf', 'pen'], count=1),
                                      dict(purpose='偏暴击', count=None)])
    def test_fourth(stat):
        after = dict(piece('31', 3, {'def':1, 'def_':1, 'anomProf':1, stat:1}), setKey=fresh['setKey'])
        trial_row = plan(stock([fresh, expert]), just_trials, rules, {})['discs'][0]
        assert eligible(trial_row) and trial_row['upgrade']['target'] == 3
        receipt = dict(before=fresh, target=3, row=trial_row, limits=just_trials, names={}, label='拂晓生花 4号盘', previousMatches=[])
        finalize(root, receipt, after)
        result = read(root/RECEIPT)
        replanned = plan(stock([after,expert]), just_trials, rules, {})['discs'][0]
        return result, replanned
    missed, row = test_fourth('hp')
    assert missed['outgrown'] and '最多 5 档' in missed['note'] and row['decision'] == '弃置候选', missed['note']
    hit, row = test_fourth('crit_')
    assert not hit['outgrown'] and not hit['nextUpgrade'] and row['decision'] == '保留', hit['note']
    # A sole, unlimited crit quota still needs crit once all four lines are known.
    crit_only = dict(just_trials, reserve_rules=[dict(purpose='偏暴击', count=None)])
    miss = missed['after']
    only = plan(stock([miss]), crit_only, rules, {})['discs'][0]
    assert only['decision'] == '弃置候选' and '出不了' in only['explanation'][-1]
    general = plan(stock([miss]), dict(crit_only, reserve=1), rules, {})['discs'][0]
    assert general['decision'] == '保留' and '备用 · 通用' in general['reasons']
    print('PASS +3 without crit misses both spare uses; +3 with crit stays as a spare')

    from drive_disc_manager.disc_order import SCAN
    from drive_disc_manager.upgrade import select_disc
    save(root/SCAN, dict(account=root.name, status='complete', total=55, rows={'37':fresh}))
    target = dict(fp=fingerprint(fresh), observedValues=fresh['observedValues'])
    with (patch('drive_disc_manager.upgrade.read_at_position', return_value=fresh) as jump,
          patch('drive_disc_manager.disc_probe.read_selected', return_value=fresh),
          patch('drive_disc_manager.equip_targets.warehouse_observations') as traverse):
        assert select_disc(None, 55, lambda:None, {target['fp']:target}, root)[1] == fresh
        assert jump.call_args.args[-1] == 37
        traverse.assert_not_called()
        jump.return_value = tied
        traverse.side_effect = lambda *_, **__: (disc for disc in ())
        assert select_disc(None, 55, lambda:None, {target['fp']:target}, root) is None
        traverse.reset_mock()
        ranked_target = dict(target, exportUid='55')
        jump.return_value = fresh
        assert select_disc(None, 55, lambda:None, {target['fp']:ranked_target}, root,
                           uid_ranks={'55':37})[1] == fresh
        traverse.assert_not_called()
        jump.return_value = tied
        try:
            select_disc(None, 55, lambda:None, {target['fp']:ranked_target}, root, uid_ranks={'55':37})
        except ValueError as exc:
            assert '未进行全仓顺扫' in str(exc)
        else:
            raise AssertionError('ranked selection fell back after a mismatched target')
        traverse.assert_not_called()
    print('PASS acquisition position shortcut, mismatched disc rejection and ranked no-traversal failure')

    # A bad single-disc roll still continues when the updated whole-lineup trial wins.
    joint_before = piece('41', 0, {'crit_':1, 'hp':1, 'def':1})
    joint_after = piece('41', 3, {'crit_':1, 'hp':1, 'def':1, 'hp_':1})
    def joint_row(origin):
        return dict(fp=fingerprint(joint_before), pinKeys=[fingerprint(joint_before)], id='41', exportUid='41',
                    set='TestSet', slot='4', main='atk_', level=0, rolls=upgrade.rolls(joint_before),
                    observedValues=joint_before['observedValues'], ownerState='bag', location='', scannedLock='unlocked',
                    managedSpareLock=False, marked=False, ambiguous=False, manualUnlock=False, manualKeep=False,
                    decision='保留', qualityDecision='试强化', reasons=[], baseReasons=[], explanation=[], review=[],
                    ownedUses={}, upgrade={'target':3}, upgradeFloor=[dict(label='偏暴击', stats=['crit_'], minimum=6)],
                    lineupAssessed=True, lineupOrigin=origin, lineupSelected=[], lineupCeilings={})
    origin = dict(uid='41', level=0, rolls=upgrade.rolls(joint_before))
    def joint_receipt(row):
        return dict(before=joint_before, target=3, row=row, limits=cfg, names={}, label='测试盘 4号盘',
                    previousLines=[], previousMatches=[])
    def scene(*, selected=False, trial=False, legacy_hold=False):
        result = dict(lineupAssessed=True, lineupOrigin=dict(uid='41', level=3, rolls=upgrade.rolls(joint_after)),
                      lineupSelected=[[1,'Alpha']] if selected else [], lineupCeilings={'Alpha':10})
        if trial:
            result['lineupTrial'] = dict(scenario=1, agent='Alpha', ceiling=10)
        if legacy_hold:
            result['lineupReviewOnly'] = [dict(scenarios=[1], agent='Alpha', suit='PufferElectro', key='PufferElectro:4:0@1',
                                               name='终结技', reason='缺少动作价值模型，仅待核，不作负向弃置依据')]
        return result
    with patch('drive_disc_manager.upgrade.recheck_lineup', return_value=scene(trial=True)):
        finalize(root, joint_receipt(joint_row(origin)), joint_after, lineup={}, lineup_snapshot=stock([joint_after]))
    kept = read(root/RECEIPT)
    assert kept['nextUpgrade']['target'] == 6 and not kept['outgrown'] and kept['lineupReading']['decision'] == '保留'
    from drive_disc_manager.upgrade import apply_reading
    continued = joint_row(origin)
    apply_reading(continued, kept, cfg, {})
    assert eligible(continued) and continued['lineupOrigin']['level'] == 3
    with patch('drive_disc_manager.upgrade.recheck_lineup', return_value=scene()):
        finalize(root, joint_receipt(joint_row(origin)), joint_after, lineup={}, lineup_snapshot=stock([joint_after]))
    exhausted = read(root/RECEIPT)
    assert exhausted['outgrown'] and not exhausted['nextUpgrade']
    # A witness cached before unpriced set effects were scored normally no longer holds this disc.
    with patch('drive_disc_manager.upgrade.recheck_lineup', return_value=scene(legacy_hold=True)):
        finalize(root, joint_receipt(joint_row(origin)), joint_after, lineup={}, lineup_snapshot=stock([joint_after]))
    legacy = read(root/RECEIPT)
    assert legacy['outgrown'] == exhausted['outgrown'] and not legacy['nextUpgrade'] and not legacy['lineupPending']
    assert 'lineupReviewOnly' not in legacy['lineupReading']
    assert legacy['lineupReading']['decision'] == exhausted['lineupReading']['decision']
    assert not any(note.startswith('四件套收益待核') for note in legacy['lineupReading']['review'])
    stale_row = joint_row(dict(origin, level=1))
    with patch('drive_disc_manager.upgrade.recheck_lineup') as recheck:
        finalize(root, joint_receipt(stale_row), joint_after, lineup={}, lineup_snapshot=stock([joint_after]))
        recheck.assert_not_called()
    stale = read(root/RECEIPT)
    assert not stale['nextUpgrade'] and not stale['outgrown'] and stale['lineupPending']
    held = joint_row(origin)
    apply_reading(held, stale, cfg, {})
    assert held['decision'] == '待复核' and not eligible(held)
    mismatches = [dict(origin, uid='42'), dict(origin, level=1), dict(origin, rolls={'crit_':2, 'hp':1, 'def':1})]
    for bad_origin in mismatches:
        stale_row = joint_row(bad_origin)
        ui = Mock()
        try:
            execute(root, ui, stale_row, joint_before, stock([joint_before]), cfg, {}, lineup={})
        except ValueError as exc:
            assert '待复核' in str(exc)
        else:
            raise AssertionError('stale lineup evidence authorized another spend')
        ui.prepare.assert_not_called()
        ui.confirm.assert_not_called()
        assert stale_row['decision'] == '待复核' and not stale_row.get('upgrade')
    print('PASS lineup trial survives a single-disc miss, joint exhaustion discards, stale evidence stays inert')

    # A prior positive witness reuses its exact scene/window first; only a miss falls back to the exact full study.
    witness = dict(scenario=7, agent='Alpha', four='TestSet', two='Other', window={'key':'burst'})
    def witnessed_row():
        return dict(joint_row(origin), lineupTrial=witness)
    context = dict(cfg={'lineupSimulationMode':'exhaustive'}, rules={}, names={}, roster={}, panels={}, wiki={}, known_owned=())
    targeted = scene(trial=True)
    targeted['lineupTrial'].update(witness)
    with patch('drive_disc_manager.lineup_stock.simulate', return_value={'discs':{'41':targeted}}) as solve:
        finalize(root, joint_receipt(witnessed_row()), joint_after, lineup=context, lineup_snapshot=stock([joint_after]))
        assert solve.call_count == 1
        assert solve.call_args.kwargs['scenario_ids'] == {7} and solve.call_args.kwargs['window_keys'] == {'burst'}
    assert read(root/RECEIPT)['nextUpgrade']['target'] == 6
    fallback = scene(trial=True)
    fallback['lineupTrial'].update(scenario=8, window={'key':'OFF'})
    with patch('drive_disc_manager.lineup_stock.simulate',
               side_effect=[{'discs':{'41':scene()}}, {'discs':{'41':fallback}}]) as solve:
        finalize(root, joint_receipt(witnessed_row()), joint_after, lineup=context, lineup_snapshot=stock([joint_after]))
        assert solve.call_count == 2
        assert 'scenario_ids' not in solve.call_args.kwargs and 'window_keys' not in solve.call_args.kwargs
    assert read(root/RECEIPT)['nextUpgrade']['target'] == 6 and not read(root/RECEIPT)['outgrown']
    # Reaching +15 needs no hypothetical trial when the same scene selects the actual finished disc.
    finished_before = piece('41', 12, {'crit_':2, 'hp':2, 'def':2, 'hp_':1})
    finished_after = piece('41', 15, {'crit_':3, 'hp':2, 'def':2, 'hp_':1})
    finished_row = dict(witnessed_row(), fp=fingerprint(finished_before), pinKeys=[fingerprint(finished_before)],
                        level=12, rolls=upgrade.rolls(finished_before), observedValues=finished_before['observedValues'],
                        upgrade={'target':15}, lineupOrigin=dict(uid='41', level=12, rolls=upgrade.rolls(finished_before)))
    selected = scene(selected=True)
    selected['lineupOrigin'] = dict(uid='41', level=15, rolls=upgrade.rolls(finished_after))
    with patch('drive_disc_manager.lineup_stock.simulate', return_value={'discs':{'41':selected}}) as solve:
        receipt = dict(joint_receipt(finished_row), before=finished_before, target=15)
        finalize(root, receipt, finished_after, lineup=context, lineup_snapshot=stock([finished_after]))
        assert solve.call_count == 1
    finished = read(root/RECEIPT)
    assert not finished['nextUpgrade'] and not finished['outgrown'] and finished['lineupReading']['qualityDecision'] == '成品'
    print('PASS witnessed scene fast path, exact fallback and final +15 selected retention')

    # A daily recheck has no exhaustive fallback, even when a prior witness disappears. Independent
    # single-disc advice survives that miss; an independent failure remains actionable on its own.
    daily_context = dict(context, cfg={'lineupSimulationMode':'daily'})
    daily_miss = dict(scene(), lineupAssessed=False)
    def daily_row(minimum):
        return dict(joint_row(origin), lineupMode='daily', lineupAssessed=False, lineupTrial=witness,
                    upgradeFloor=[dict(label='偏暴击', stats=['crit_'], minimum=minimum)])
    with (patch('drive_disc_manager.lineup_daily.simulate_daily', return_value={'discs':{'41':daily_miss}}) as solve,
          patch('drive_disc_manager.lineup_stock.simulate') as full):
        finalize(root, joint_receipt(daily_row(1)), joint_after,
                 lineup=daily_context, lineup_snapshot=stock([joint_after]))
        assert solve.call_count == 1 and not full.call_count
        assert solve.call_args.kwargs['only_uid'] == '41' and solve.call_args.kwargs['witness'] == witness
        daily_card_cache = solve.call_args.kwargs['card_cache']
        assert daily_card_cache == {}
        assert not {'scenario_ids', 'window_keys', 'collect_all'} & solve.call_args.kwargs.keys()
    continued_daily = read(root/RECEIPT)
    assert continued_daily['nextUpgrade']['target'] == 6 and not continued_daily['outgrown']
    assert not continued_daily['lineupPending'] and continued_daily['lineupReading']['lineupMode'] == 'daily'
    applied_daily = daily_row(1)
    apply_reading(applied_daily, continued_daily, cfg, {})
    assert eligible(applied_daily)
    with (patch('drive_disc_manager.lineup_daily.simulate_daily', return_value={'discs':{'41':daily_miss}}) as solve,
          patch('drive_disc_manager.lineup_stock.simulate') as full):
        finalize(root, joint_receipt(daily_row(6)), joint_after,
                 lineup=daily_context, lineup_snapshot=stock([joint_after]))
        assert solve.call_count == 1 and not full.call_count
        assert solve.call_args.kwargs['card_cache'] is daily_card_cache
    exhausted_daily = read(root/RECEIPT)
    assert exhausted_daily['outgrown'] and not exhausted_daily['nextUpgrade'] and not exhausted_daily['lineupPending']
    print('PASS daily recheck never enumerates; single-disc continue/discard evidence survives a daily miss')
