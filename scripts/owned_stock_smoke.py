"""Small simulated inventory through the CN plan, bag verification, and one tier receipt."""
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(sys.argv[1])/'src')]
from drive_disc_manager.cn_export import normalize, normalize_disc
from drive_disc_manager.inventory_comparison import execution_plan, verify_cn_inventory
from drive_disc_manager.owned_stock import EMBRYO, floors_and_picks, stock_count, trial_result
from drive_disc_manager.planner import plan
from drive_disc_manager.reserve_policy import max_useful_rolls, quota_impact
from drive_disc_manager.store import config, digest, read
from drive_disc_manager.upgrade import RECEIPT, eligible, execute


def disc(uid, level, stats, suit='Common'):
    return dict(id=str(uid), setKey=suit, slotKey='4', mainStatKey='atk_', rarity='S', level=level,
                substats=[dict(key=k, upgrades=v) for k, v in stats.items()], lock=False, trash=False, location='')


def sample(d):
    return dict(d, ownerState='bag', markState='unmarked', lockState='unlocked', observedGrade='S', trash=False)


with TemporaryDirectory() as temp:
    root = Path(temp)/'1'
    # Freezing round-start +15 discs is the live guard's job; this fixture ranks the finished ladder itself.
    cfg = dict(config(root), reserve=2, futureAgents=['Future'], rotateSpareLocks=True, autoUpgrade=True,
               protect15=False, protectNaturalCrit=False)
    fields = {'matrix/'+s+'/4':['atk_'] for s in ('Common', 'Spare')}
    for suit in ('Common', 'Spare'):
        fields.update({f'matrix/{suit}/5':['fire_dmg_'], f'matrix/{suit}/5/known':['fire_dmg_']})
    for who in ('Alpha', 'Bravo', 'Future'):
        fields.update({f'build/{who}/sets4':['Common'], f'build/{who}/slot4':['ATK%'], f'build/{who}/subs':['CR, CD']})
    fields['build/Future/slot5'] = ['Wind DMG% = Lumiflux DMG%']
    rules = dict(version='local', fields=fields)
    # Robin is owned but no rule names a suit for her: she is no use of any disc, and holds none for review.
    owned = ['Alpha', 'Bravo', 'Alpha', 'Robin']
    assert [stock_count(2,n) for n in (1,2,3)] == [2,3,4] and stock_count(1,2)==2
    assert max_useful_rolls(0, dict(crit_=1,hp=1,def_=1), ['crit_']) == 5
    assert max_useful_rolls(0, dict(crit_=1,hp=1,def_=1), ['crit_', 'crit_dmg_']) == 6
    assert max_useful_rolls(9, dict(crit_=2,crit_dmg_=1,hp=2,def_=2), ['crit_', 'crit_dmg_']) == 5
    crit = dict(crit_=10, crit_dmg_=10)
    limit = [dict(id=i, level=15, rolls=dict(crit_=6,crit_dmg_=1,hp=1,def_=1), reasons=[]) for i in 'ab']
    picked, top = floors_and_picks(limit, dict(A=crit), 1)
    assert picked == {'a','b'} and top[0]['minimum'] == top[0]['perfect'] == 70 and top[0]['full']
    growing = dict(level=0, main='atk_', slot='4', rolls=dict(crit_=1,crit_dmg_=1,hp=1,def_=1))
    assert trial_result(growing, top)[0]['target'] == 3, 'a disc that can reach the limit ties a full list of limits'
    assert trial_result(dict(growing, rolls=dict(crit_=1,hp=1,def_=1,atk=1)), top)[0] is None
    _, empty = floors_and_picks([], dict(A=crit), 2)
    assert empty[0]['minimum'] == 20 and not empty[0]['full']
    advice, why = trial_result(dict(growing, rolls=dict(hp=1,def_=1,atk=1)), empty)
    assert advice is None and '有效 0/' in why and '优先词条' in why, 'a +0 disc with no useful line never opens a trial'
    items = [disc(i, 15, dict(crit_=cr,crit_dmg_=cd,hp=hp,def_=d))
             for i, (cr,cd,hp,d) in enumerate([(4,3,1,1),(3,3,1,2),(3,2,2,2),(2,2,2,3)],1)]
    items += [disc(5,0,dict(crit_=1,hp=1,def_=1)), disc(6,0,dict(hp=1,def_=1,pen=1,atk=1)),
              disc(7,0,dict(crit_=1,crit_dmg_=1,def_=1,hp=1),'Spare'),
              disc(8,0,dict(crit_=1,crit_dmg_=1,hp=1),'Spare'),
              disc(9,3,dict(crit_=1,crit_dmg_=1,hp=1,def_=1),'Spare')]
    z = normalize(dict(format='ZOOD',version=1,source='zzz-drive-exporter',discs=items))
    remote = plan(z,cfg,rules,{},known_owned=owned)
    def by_id(report): return {r['id']:r for r in report['discs']}
    rs = by_id(remote)
    assert not any(r['review'] for r in remote['discs'] if not r['marked']), [r['review'] for r in remote['discs']]
    assert rs['4']['checkForDiscard'] and [rs[str(i)]['decision'] for i in (1,2,3)] == ['保留']*3
    assert rs['7']['reasons'] == [EMBRYO] and not rs['7'].get('upgrade')
    assert all(rs[i]['checkForDiscard'] for i in ('6','8','9'))
    assert set(rs['5']['ownedUses']) == {'alpha','bravo'} and rs['5']['upgrade']['target'] == 3
    # Legacy snapshots have no column for a newly added element. They still know the main-stat rule,
    # while the character guide alone decides whether the new element is a future use.
    elemental = [dict(disc(20+i, 0, dict(crit_=1,crit_dmg_=1,hp=1,def_=1), suit),
                      slotKey='5', mainStatKey=main)
                 for i, (suit, main) in enumerate((('Common','wind_dmg_'), ('Common','lumiflux_dmg_'),
                                                  ('Spare','wind_dmg_'), ('Spare','lumiflux_dmg_')))]
    elemental_rows = by_id(plan(normalize(dict(format='ZOOD',version=1,source='zzz-drive-exporter',discs=elemental)),
                                cfg,rules,{},known_owned=owned))
    for i in ('20','21'):
        row = elemental_rows[i]
        assert '缺少明确规则' not in row['review'] and row['embryoScore'] > 0
        assert '适合Future' in row['recommendations'] and 'Future' in row['roleHits']
        assert ('matrix/Common/5', '', '主属性不符') in row['ruleUses']
    for i in ('22','23'):
        row = elemental_rows[i]
        assert '缺少明确规则' not in row['review'] and not row.get('embryoScore')
        assert not row['recommendations'] and row['qualityDecision'] == '弃置' and row['checkForDiscard']
    # A non-matching six-slot HP% disc has its own protection even with zero normal embryo budget.
    puffer = dict(disc(24, 0, dict(crit_=1, crit_dmg_=1, pen=1, anomProf=1), 'PufferElectro'),
                  slotKey='6', mainStatKey='hp_', markKnown=True, trash=True)
    puffer_rules = dict(rules, fields=dict(fields, **{'matrix/PufferElectro/6':['atk_'],
                                                       'matrix/PufferElectro/6/known':['atk_', 'hp_']}))
    puffer_bag = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[puffer]))
    protected = by_id(plan(puffer_bag, dict(cfg, protectNaturalCrit=True), puffer_rules, {}, known_owned=owned))['24']
    ordinary = by_id(plan(puffer_bag, cfg, puffer_rules, {}, known_owned=owned))['24']
    assert protected['qualityDecision'] == EMBRYO and protected['decision'] == '保留'
    assert protected['reasons'] == ['四词条双暴胚子'] and protected['markConflict']
    assert not protected.get('upgrade') and not protected.get('embryoScore') and not protected['ownedUses']
    assert ordinary['decision'] == '已弃置' and not ordinary.get('markConflict')
    purple = dict(puffer, id='25', rarity='A', trash=False)
    mixed = dict(puffer_bag, discs=[*puffer_bag['discs'], normalize_disc(purple)])
    purple_row = by_id(plan(mixed, dict(cfg, protectNaturalCrit=True), puffer_rules, {}, known_owned=owned))['25']
    assert purple_row['decision'] == '交由内置拆解' and not purple_row['review']
    assert not purple_row.get('checkForDiscard') and not purple_row.get('upgrade')
    state = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[
        dict(d, lock=d['id'] in ('5','6'), trash=d['id'] in ('1','3','9'), markKnown=True) for d in items]))
    frozen_cfg = dict(cfg, protect15=True, pins=['cn-uid/8'], lineupSimulationMode='exhaustive')
    replanned = plan(state, frozen_cfg, rules, {}, known_owned=owned, fifteen_at_start={'1'})
    evidence = dict(inventory=digest(state), config=digest([]), rules=digest(rules), mode='exhaustive', discs={
        d['id']:dict(lineupAssessed=True, lineupSelected=[[1,'Alpha']] if d['id']=='4' else [],
                     lineupWindowSelected=[dict(scenario=2, agent='Bravo',window='失衡')]
                     if d['id']=='9' else []) for d in items})
    scene = by_id(plan(state, frozen_cfg, rules, {}, known_owned=owned, lineup_stock=evidence, fifteen_at_start={'1'}))
    assert scene['4']['decision'] == '保留' and scene['4']['qualityDecision']=='成品' and not scene['4'].get('checkForDiscard')
    assert scene['1']['frozenFifteen'] and not scene['1'].get('upgrade')
    assert scene['9']['markConflict'] and scene['9']['decision'] != '已弃置' and not scene['9'].get('checkForDiscard')
    checked = by_id(replanned)
    assert checked['5']['upgrade']['target'] == 3 and checked['6']['checkForDiscard']
    assert checked['8']['qualityDecision'] == '弃置' and checked['8']['reasons'] == ['手动保护']
    assert checked['1']['marked'] and checked['1']['frozenFifteen'] and checked['1']['markConflict']
    assert checked['3']['marked'] and checked['3']['markConflict'] and checked['3']['qualityDecision'] == '成品'
    assert checked['9']['decision'] == '已弃置' and not checked['9'].get('markConflict')
    # Representative daily scenes are positive-only evidence. A miss preserves the independent ladder
    # and holds only an above-floor discard for review.
    daily_rows = {uid:dict(row, lineupAssessed=False, lineupSelected=[], lineupWindowSelected=[])
                  for uid, row in evidence['discs'].items()}
    daily_rows['4']['lineupSelected'] = [[1, 'Alpha']]
    daily_rows['5']['lineupCoverage'] = dict(set='Common', agents=['Alpha'], represented=[],
                                               unrepresented=['Alpha'], potential={'Alpha':49})
    daily_rows['9']['lineupCoverage'] = dict(set='Spare', agents=['Alpha'], represented=[],
                                               unrepresented=['Alpha'], potential={'Alpha':49})
    daily_evidence = dict(evidence, mode='daily', discs=daily_rows)
    daily = by_id(plan(state, dict(frozen_cfg, lineupSimulationMode='daily'), rules, {},
                       known_owned=owned, lineup_stock=daily_evidence, fifteen_at_start={'1'}))
    assert daily['4']['decision'] == '保留' and not daily['4'].get('checkForDiscard')
    assert daily['5']['upgrade'] == checked['5']['upgrade'] and daily['5']['decision'] == checked['5']['decision'] == '保留'
    assert daily['5']['qualityDecision'] == checked['5']['qualityDecision'] == '试强化'
    assert daily['2']['decision'] == checked['2']['decision'] and daily['2']['qualityDecision'] == checked['2']['qualityDecision']
    assert daily['6']['checkForDiscard'] and daily['6']['qualityDecision'] == checked['6']['qualityDecision'] == '弃置'
    assert daily['9']['decision'] == '待复核' and not daily['9'].get('checkForDiscard')
    assert any(note.startswith('日常代表场景未覆盖 · Alpha') for note in daily['9']['review'])
    # A report cached before unpriced set effects were scored normally may carry a per-disc hold.
    # Neither mode honors it: every disc reads exactly as the same evidence without it.
    legacy_use = dict(scenarios=[1], agent='Alpha', suit='Common', key='Common:4:test',
                      name='未量化用途', reason='缺少价值模型，不作负向弃置依据')
    for mode, source, reference in (('exhaustive', evidence, scene), ('daily', daily_evidence, daily)):
        held = {uid:dict(row, lineupReviewOnly=[legacy_use]) for uid, row in source['discs'].items()}
        legacy = by_id(plan(state, dict(frozen_cfg, lineupSimulationMode=mode), rules, {}, known_owned=owned,
                            lineup_stock=dict(source, discs=held), fifteen_at_start={'1'}))
        for uid, row in legacy.items():
            assert 'lineupReviewOnly' not in row, (mode, uid)
            assert not any(note.startswith('四件套收益待核') for note in row['review']), (mode, uid)
            for key in ('decision', 'qualityDecision', 'checkForDiscard', 'upgrade', 'review'):
                assert row.get(key) == reference[uid].get(key), (mode, uid, key)
    assert scene['6']['checkForDiscard'] and daily['6']['checkForDiscard']
    observed = [dict(sample(d), trash=d['trash'], markState=d['markState'], lockState='locked' if d['lock'] else 'unlocked')
                for d in state['discs']]
    verified = verify_cn_inventory(state, dict(source='Zenless Optimizer', audit=dict(game_total=len(items))), observed, {})
    current = plan(verified, frozen_cfg, rules, {}, known_owned=owned)
    translated = by_id(execution_plan(replanned, current, verified, cfg=frozen_cfg, names={}))
    assert translated['1']['frozenFifteen'] and translated['1']['marked']
    assert translated['3']['markConflict'] and not translated['3'].get('frozenFifteen')
    assert translated['4']['decision'] == '弃置候选' and not translated['4'].get('frozenFifteen')
    # Inspect just one trial. The untouched finished ladder still sets its price, including marked peers.
    from drive_disc_manager.inventory_comparison import bind_observations
    partial = dict(verified, audit=dict(verified['audit'], incremental=True, verifiedUids=['5']),
                   discs=[d if d['id'] == '5' else bind_observations(d, (), 1, 1) for d in verified['discs']])
    preview_only = plan(partial, frozen_cfg, rules, {}, known_owned=owned, fifteen_at_start={'1'})
    selected = by_id(execution_plan(replanned, preview_only, partial, cfg=frozen_cfg, names={}))
    assert selected['5']['upgradeFloor'] == checked['5']['upgradeFloor'] and selected['5']['upgrade']['target'] == 3
    assert selected['3']['markConflict'] and selected['3']['decision'] == '待复核' and selected['3']['review']
    plans = [dict(four='Common', two='Other', reserve=True), dict(four='Spare', two='Extra', reserve=False)]
    profile = dict(name='Alpha 配队', request=dict(characterName='Alpha'), discSetPlans=plans)
    borrowing = by_id(plan(z, cfg, rules, {}, known_owned=owned, reserve_profiles=[profile]))
    assert not borrowing['7']['ownedUses'] and not borrowing['7'].get('upgrade')
    dedicated = dict(profile, discSetPlans=[plans[0], dict(plans[1], reserve=True)])
    reserving = by_id(plan(z, cfg, rules, {}, known_owned=owned, reserve_profiles=[dedicated]))
    assert set(reserving['7']['ownedUses']) == {'alpha'} and reserving['7']['upgrade']['target'] == 3
    assert reserving['5']['ownedUses'] == borrowing['5']['ownedUses']
    # The daily path sees the saved card through reserve_profiles, even with no allocation profiles.
    card = dict(dedicated, nativeTeamId='card', nativeCandidates=[['Alpha'], ['Robin'], ['Candidate']],
                nativeVariants={'old': dict(roster=['Alpha', 'Robin', 'Bravo'], members={'Bravo': profile})})
    card_rules = dict(rules, fields={**fields, 'build/Candidate/sets4':['Common'],
                                   'build/Candidate/slot4':['ATK%'], 'build/Candidate/subs':['CR, CD']})
    scoped = by_id(plan(z, cfg, card_rules, {}, known_owned=owned, reserve_profiles=[card]))
    assert set(scoped['5']['ownedUses']) == {'alpha', 'candidate'}
    assert scoped['5']['upgrade']['target'] == 3 and set(scoped['7']['ownedUses']) == {'alpha'}
    linked = dict(card, nativeLinkedSlots=True,
                  nativeCandidates=[['Alpha'], ['Robin', 'Bravo'], ['Candidate', 'Alpha']])
    scoped = by_id(plan(z, cfg, card_rules, {}, known_owned=owned, reserve_profiles=[linked]))
    assert set(scoped['5']['ownedUses']) == {'alpha', 'candidate'}
    impact = quota_impact(remote, {'set':'Spare'}, dict(cfg, reserve=1), {})
    assert impact['before'] == 1 and impact['after'] == 0
    samples = [sample(d) for d in z['discs']]
    samples[-1].update(trash=True, markState='marked')
    view = verify_cn_inventory(z, dict(source='Zenless Optimizer',audit=dict(game_total=len(items))), samples, {})
    inspected = plan(view,dict(cfg,reserve=0),rules,{},known_owned=owned)
    inspected['configuration'] = digest(cfg)
    local = execution_plan(remote, inspected, view, cfg=cfg, names={})
    rows = by_id(local)
    assert rows['4']['decision'] == '弃置候选' and rows['7']['reasons'] == [EMBRYO] and rows['9']['decision'] == '已弃置'
    assert eligible(rows['5']) and rows['5']['upgrade']['target'] == 3
    from drive_disc_manager.live import Marker
    marker = Marker.__new__(Marker)
    marker.rows = {r['fp']:r for r in rows.values()}
    marker.seen_counts = Counter(r['fp'] for r in rows.values())
    assert set(marker.phase_targets('mark')) == {rows[k]['fp'] for k in ('4','6','8')}
    assert rows['7']['fp'] in marker.phase_targets('lock')
    for new, keep in [('crit_dmg_', True), ('atk', False)]:
        ui = Mock(); ui.preview.return_value = (0,3)
        ui.confirm.side_effect = lambda current, goal, before_click: before_click()
        ui.read_after.return_value = sample(normalize_disc(disc(5,3,dict(crit_=1,hp=1,def_=1,**{new:1}))))
        execute(root,ui,rows['5'],samples[4],view,cfg,{})
        receipt = read(root/RECEIPT)
        assert bool(receipt['nextUpgrade']) == keep and bool(receipt['outgrown']) != keep, receipt['note']

    # Wearing the same low-quality +15 neither protects it nor makes it a finished pick.
    game = dict(source='Zenless Optimizer', audit=dict(game_total=len(items)))
    bag_view = verify_cn_inventory(z, game, [sample(d) for d in z['discs']], {})
    worn_z = dict(z, discs=[dict(d, location='Alpha', ownerState='worn') if d['id'] == '4' else d
                            for d in z['discs']])
    worn_samples = [dict(sample(d), location='Alpha', ownerState='worn') if d['id'] == '4' else sample(d)
                    for d in worn_z['discs']]
    worn_view = verify_cn_inventory(worn_z, game, worn_samples, {})
    bag_report = plan(bag_view, cfg, rules, {}, known_owned=owned)
    worn_report = plan(worn_view, cfg, rules, {}, known_owned=owned)
    bag_low, worn_low = by_id(bag_report)['4'], by_id(worn_report)['4']
    for row in (bag_low, worn_low):
        assert row['decision'] == '弃置候选' and row['qualityDecision'] == '弃置'
        assert not row['reasons'] and not any(r.startswith(('已装备 · ', '角色展柜 · ')) for r in row['reasons'])
    assert bag_report['unequipBeforeSalvage'] == []
    assert worn_report['unequipBeforeSalvage'] == ['4'] and worn_low['needsUnequip']
    print('PASS owned roster quotas, weighted floors and limit ties, opening floor, one-third +0 pool, '
          'unruled owned agent, CN bag plan, +3 continue/discard, worn quality parity')
