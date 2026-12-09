"""Windows smoke: save a target, restart, allocate six demo discs, check exit."""
import argparse
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))     # the smokes' shared helpers (this folder)
import game_data_fixture
from drive_disc_manager.engine import NAME, VERSION, managed
from drive_disc_manager.optimizer import loopback_json, saved_targets, candidate_pool, select_candidate
from drive_disc_manager.planner import plan
from drive_disc_manager.service import preview
from drive_disc_manager.subscriptions import build_fields, with_set_rankings
from drive_disc_manager.team_sets import optimizer_requests, recommended_plan, validate_set_plans
from drive_disc_manager.store import defaults, save
from drive_disc_manager.allocation import assign_group


def smoke_subscription_plans():
    names = {'PolarMetal':'极地重金属', 'WoodpeckerElectro':'啄木鸟电音',
             'PufferElectro':'河豚电音', 'SwingJazz':'摇摆爵士'}
    header = 'Name,Disc 4,Disc 5,Disc 6,Substats,4pc_0,4pc_1,All 2pc_0,All 2pc_1\n'
    fields = build_fields(header + 'Ellen Joe,,,,,Polar Metal,Woodpecker Electro,Puffer Electro,Swing Jazz\n')
    item = dict(builds=['Ellen Joe'], guides=[])
    expected = dict(four='PolarMetal', two='PufferElectro', reserve=True)
    assert recommended_plan(item, fields, {}, names) == expected

    # Four- and two-piece columns are independent rankings. Skip only an illegal
    # equal-set pair; never treat equal column numbers as an upstream pairing.
    conflict = build_fields(header + 'Ellen Joe,,,,,Puffer Electro,Polar Metal,Puffer Electro,Swing Jazz\n')
    assert recommended_plan(item, conflict, {}, names) == dict(four='PufferElectro', two='SwingJazz', reserve=True)
    # Tied four-piece cells fall to guide support, then the canonical key; tied
    # two-piece cells stay one group searched at the same priority.
    tied = build_fields(header + 'Ellen Joe,,,,,"Polar Metal,Woodpecker Electro",,Puffer Electro,\n')
    assert recommended_plan(item, tied, {}, names) == dict(four='PolarMetal', two='PufferElectro', reserve=True)
    guided = dict(tied, **{'guide/Guide/sets4':['Woodpecker Electro']})
    assert recommended_plan(dict(item, guides=['Guide']), guided, {}, names) == dict(
        four='WoodpeckerElectro', two='PufferElectro', reserve=True)
    grouped = build_fields(header + 'Ellen Joe,,,,,Polar Metal,,"Swing Jazz,Puffer Electro",Woodpecker Electro\n')
    assert recommended_plan(item, grouped, {}, names) == dict(
        four='PolarMetal', twos=['PufferElectro', 'SwingJazz'], reserve=True)
    override = {'build/Ellen Joe/sets4':dict(mode='only', values=['Woodpecker Electro'])}
    assert recommended_plan(item, fields, override, names) == dict(
        four='WoodpeckerElectro', two='PufferElectro', reserve=True)
    manual = dict(item, discSetPlans=[dict(four='SwingJazz', two='PolarMetal', reserve=False)])
    assert recommended_plan(manual, fields, {}, names) == dict(four='SwingJazz', two='PolarMetal', reserve=True)
    legacy = {'build/Ellen Joe/sets4':['PolarMetal', 'WoodpeckerElectro'],
              'build/Ellen Joe/sets2':['PufferElectro', 'SwingJazz']}
    assert recommended_plan(item, legacy, {}, names) == dict(
        four='PolarMetal', twos=['PufferElectro', 'SwingJazz'], reserve=True)
    plans = [dict(four='PolarMetal', twos=['PufferElectro', 'SwingJazz']), dict(four='SwingJazz', two='PolarMetal')]
    validate_set_plans(dict(discSetPlans=plans))
    # Both sides are groups and may share a set: only its identical pair is skipped.
    # A later row may overlap an earlier one if it still adds a pair of its own.
    grouped_plans = [dict(fours=['PolarMetal', 'SwingJazz'], twos=['SwingJazz', 'PufferElectro']),
                     dict(fours=['SwingJazz', 'WoodpeckerElectro'], twos=['PufferElectro', 'PolarMetal'])]
    validate_set_plans(dict(discSetPlans=grouped_plans))
    validate_set_plans(dict(discSetPlans=[dict(four='PolarMetal', twos=['PolarMetal', 'SwingJazz'])]))
    for bad in ([dict(four='PolarMetal', two='PolarMetal')],
                [dict(fours=['PolarMetal'], twos=['PolarMetal'])],
                [dict(four='PolarMetal', twos=['SwingJazz'], two='SwingJazz')],
                [dict(four='PolarMetal', fours=['PolarMetal'], two='SwingJazz')],
                [dict(fours=['PolarMetal', 'PolarMetal'], two='SwingJazz')],
                [dict(fours=[], two='SwingJazz')],
                [plans[0], dict(four='PolarMetal', two='SwingJazz')],
                [grouped_plans[0], dict(fours=['PolarMetal', 'SwingJazz'], two='PufferElectro')]):
        try:
            validate_set_plans(dict(discSetPlans=bad))
        except ValueError:
            continue
        raise AssertionError(bad)
    searched = [(index, priority, args['required4Set'], args['required2Set'])
                for index, priority, args in optimizer_requests(dict(request={}, discSetPlans=[
                    *plans, dict(four='SwingJazz', two='WoodpeckerElectro')]))]
    assert searched == [(0, 0, 'PolarMetal', 'PufferElectro'), (0, 0, 'PolarMetal', 'SwingJazz'),
                        (1, 1, 'SwingJazz', 'PolarMetal'), (2, 2, 'SwingJazz', 'WoodpeckerElectro')]
    # Every legal pair of a grouped row shares its priority; an overlapping pair
    # of a later row is searched once, at the earlier priority.
    searched = [(index, priority, args['required4Set'], args['required2Set'])
                for index, priority, args in optimizer_requests(dict(request={}, discSetPlans=grouped_plans))]
    assert searched == [(0, 0, 'PolarMetal', 'SwingJazz'), (0, 0, 'PolarMetal', 'PufferElectro'),
                        (0, 0, 'SwingJazz', 'PufferElectro'), (1, 1, 'SwingJazz', 'PolarMetal'),
                        (1, 1, 'WoodpeckerElectro', 'PufferElectro'), (1, 1, 'WoodpeckerElectro', 'PolarMetal')]
    grouped_item = dict(item, discSetPlans=[dict(fours=['极地重金属', 'SwingJazz'], twos=['SwingJazz', '河豚电音'])])
    assert recommended_plan(grouped_item, fields, {}, names) == dict(
        fours=['PolarMetal', 'SwingJazz'], twos=['SwingJazz', 'PufferElectro'], reserve=True)
    assert recommended_plan(dict(item, discSetPlans=[dict(fours=['SwingJazz'], twos=['摇摆爵士'])]),
                            fields, {}, names) is None
    source_cells = {
        'build/Ellen Joe/sets4':{'Prydwen Builds':{'cells':[['F2','4pc_0','Polar Metal'],
                                                           ['G2','4pc_1','Woodpecker Electro']]}},
        'build/Ellen Joe/sets2':{'Prydwen Builds':{'cells':[['H2','All 2pc_0','Puffer Electro'],
                                                           ['I2','All 2pc_1','Swing Jazz']]}}}
    assert recommended_plan(item, with_set_rankings(legacy, source_cells), {}, names) == expected

    # The native profile inherits a copy at planning time. Its saved dictionary
    # stays target-only, and the allocation sees an ordinary primary set plan.
    profile = dict(name='默认队', nativeCreated=True, request=dict(characterName='Ellen Joe'))
    discs = []
    mains = [('hp',2200), ('atk',316), ('def',184), ('crit_',24), ('ice_dmg_',30), ('atk_',30)]
    for slot, (main, value) in enumerate(mains, 1):
        substats = [key for key in ('crit_dmg_', 'atk_', 'hp_', 'pen', 'anomProf') if key != main][:4]
        discs.append(dict(id=str(slot), setKey='PolarMetal' if slot <= 4 else 'PufferElectro',
                          slotKey=str(slot), level=15, rarity='S', mainStatKey=main, mainStatValue=value,
                          substats=[dict(key=key, upgrades=upgrade)
                                    for key, upgrade in zip(substats, (2,1,1,1))]))
    inventory = dict(format='ZOD', version=1, dbVersion=2, characters=[], wengines=[], discs=discs,
                     audit=dict(game_total=6, exported=6, delta=0))
    cfg = dict(defaults(), includeOwned=False, reserve=0, trimRecommended=False, profiles=[profile])
    seen = []
    def candidates(_url, planned, pool, _current):
        seen.append(planned)
        return [dict(ids=[d['id'] for d in sorted(pool, key=lambda d:d['slot'])], outputScore=100, critRate=100)]
    report = plan(inventory, cfg, dict(fields=fields), names, candidates)
    assert not report['issues'] and seen[0]['discSetPlans'] == [expected]
    assert 'discSetPlans' not in profile and 'discSetPlans' not in cfg['profiles'][0]
    print('PASS independent subscription ranks supply an unpersisted native 4+2 default')


def smoke_rina_priority():
    from copy import deepcopy
    from drive_disc_manager.roster import compile_roster, explain
    from drive_disc_manager.team_sets import plan_twos, primary_set_plan, team_plan_inputs

    names = {'PolarMetal':'极地重金属', 'PufferElectro':'河豚电音', 'SwingJazz':'摇摆爵士'}
    lead = dict(nativeTeamId='team', nativeSlot=0, request=dict(characterName='Ellen',
                slotAllowedMainStats={'5':['ICE_DMG'], '4':['CRIT_RATE']}),
                discSetPlans=[dict(four='PolarMetal', two='SwingJazz'),
                              dict(four='PolarMetal', twos=['河豚电音', 'WoodpeckerElectro']),
                              dict(four='SwingJazz', two='PufferElectro')])
    rina = dict(nativeTeamId='team', nativeSlot=2, request=dict(characterName='Alexandrina Sebastiane (Rina)'))
    actor = dict(name='Ellen', label='艾莲', key='ellen', builds=['Ellen'], guides=[], selected=True, owned=True)
    fields = {'build/Ellen/sets4':['PolarMetal'], 'build/Ellen/sets2':['SwingJazz'], 'build/Ellen/slot5':['Ice DMG']}

    def inputs(party, enabled=True, rules=fields):
        return team_plan_inputs(party, None, [actor], rules, {}, names, {}, rina=enabled)

    saved = deepcopy(lead)
    (other, effective), targets, pen = inputs([rina, lead])
    assert 'rinaPenPriority' not in other and effective['request']['slotAllowedMainStats'] == {
        '5':['PEN_RATIO', 'ICE_DMG'], '4':['CRIT_RATE']}
    assert [plan_twos(row) for row in effective['discSetPlans']] == [
        ('SwingJazz', 'PufferElectro'), ('WoodpeckerElectro',), ('PufferElectro',)]
    assert targets == pen == {'ellen': {'PolarMetal', 'SwingJazz', 'PufferElectro'}}
    assert lead == saved and 'rinaPenPriority' not in inputs([rina, lead], False)[0][1]
    assert 'rinaPenPriority' not in inputs([dict(rina, nativeTeamId='other'), lead])[0][1]

    target = dict(lead, discSetPlans=[], request=dict(characterName='Ellen', required4Set='极地重金属', required2Set='摇摆爵士'))
    pair = primary_set_plan(target, fields, {}, names, rina=True)
    assert pair == (dict(four='PolarMetal', twos=['SwingJazz', 'PufferElectro'], reserve=True), 'target')
    assert inputs([rina, target])[0][1]['discSetPlans'] == [pair[0]]
    inherited = dict(lead, discSetPlans=[])
    assert inputs([rina, inherited])[0][1]['discSetPlans'] == [pair[0]]
    assert not inputs([rina, inherited], rules={})[0][1]['discSetPlans']
    three_pairs = dict(inherited, request=dict(characterName='Ellen', setPattern='2+2+2'))
    assert not inputs([rina, three_pairs])[0][1]['discSetPlans']
    illegal = dict(lead, discSetPlans=[dict(four='河豚电音', two='SwingJazz')])
    assert inputs([rina, illegal])[0][1]['discSetPlans'] == illegal['discSetPlans']

    # A grouped primary four-piece choice takes Puffer as a two-piece choice for every
    # other four; Puffer/Puffer is skipped. A later row loses what the primary now covers
    # when the rest stays one row, and a partial overlap is searched once, at priority 0.
    multi = dict(lead, discSetPlans=[dict(fours=['PolarMetal', '河豚电音'], two='SwingJazz'),
                                     dict(fours=['PolarMetal', 'WoodpeckerElectro'], two='河豚电音')])
    (_, effective), targets, pen = inputs([rina, multi])
    assert effective['discSetPlans'] == [dict(fours=['PolarMetal', '河豚电音'], twos=['SwingJazz', 'PufferElectro']),
                                         dict(four='WoodpeckerElectro', two='河豚电音')]
    assert targets == pen == {'ellen': {'PolarMetal', 'SwingJazz', 'PufferElectro'}}
    def searched(profile):
        return [(index, priority, args['required4Set'], args['required2Set']) for index, priority, args
                in optimizer_requests(dict(profile, discSetNames=names))]
    assert searched(effective) == [(0, 0, '极地重金属', '摇摆爵士'), (0, 0, '极地重金属', '河豚电音'),
                                   (0, 0, '河豚电音', '摇摆爵士'), (1, 1, 'WoodpeckerElectro', '河豚电音')]
    assert primary_set_plan(dict(multi, discSetPlans=[dict(multi['discSetPlans'][0], reserve=False)]),
                            fields, {}, names, rina=True) == (dict(
        fours=['PolarMetal', 'PufferElectro'], twos=['SwingJazz', 'PufferElectro'], reserve=True), 'lineup')
    partial = dict(lead, discSetPlans=[dict(four='PolarMetal', two='SwingJazz'),
                                       dict(fours=['PolarMetal', 'HormonePunk'], twos=['河豚电音', 'ChaosJazz'])])
    effective = inputs([rina, partial])[0][1]
    assert effective['discSetPlans'][1] == partial['discSetPlans'][1]
    assert searched(effective) == [(0, 0, '极地重金属', '摇摆爵士'), (0, 0, '极地重金属', '河豚电音'),
                                   (1, 1, '极地重金属', 'ChaosJazz'), (1, 1, 'HormonePunk', '河豚电音'),
                                   (1, 1, 'HormonePunk', 'ChaosJazz')]
    puffer_only = dict(lead, discSetPlans=[dict(fours=['河豚电音'], twos=['SwingJazz', 'ChaosJazz'])])
    assert inputs([rina, puffer_only])[0][1]['discSetPlans'] == puffer_only['discSetPlans']

    # Benched Rina only affects the saved roster where she actually starts.
    variant = dict(roster=['Ellen', 'Rina', 'Lycaon'], members={'Ellen': target})
    bench = dict(lead, nativeCandidates=[['Ellen'], ['Lycaon'], ['Rina']], nativeVariants={'old': variant},
                 discSetPlans=[dict(four='HormonePunk', two='WoodpeckerElectro')])
    (current,), stock, pen = inputs([bench])
    assert 'rinaPenPriority' not in current and 'PufferElectro' in pen['ellen']
    compiled = compile_roster([actor], fields, {}, set_targets=stock, pen_targets=pen)
    def useful(suit, main):
        row = dict(set=suit, slot='5', main=main, recommendations=[], ruleUses=[], review=[], rolls={}, ownedUses={})
        explain(row, *compiled)
        return bool(row['ownedUses'])
    assert useful('PufferElectro', 'pen_') and not useful('HormonePunk', 'pen_')
    assert not inputs([dict(bench, nativeCandidates=[['Ellen','Lycaon'], ['Lycaon','Ellen'], ['Rina']])])[2]
    assert not inputs([dict(bench, nativeCandidates=[['Ellen'], ['Lycaon','Other'], ['Other','Rina']],
                            nativeLinkedSlots=True)])[2]
    print('PASS Rina priority follows the fielded native lead and only unambiguous saved lineups')


def smoke_role_targets(endpoint, pieces):
    current = {disc['id'] for disc in pieces}
    impact = dict(pieces[5], id='impact', mainStat=dict(type='IMPACT', value=18))
    request = dict(characterName='莱卡恩', roleSystem='STUN', mode='UTILITY_BALANCE',
                   baseImpact=100, baseEnergyRegen=1.2, baseATK=1000, targetImpact=110)

    def choose(**overrides):
        profile = dict(name='职业面板冒烟', request=dict(request, **overrides))
        return assign_group([(profile, current)], pieces+[impact], endpoint, candidate_pool)[0][1]

    chosen = choose()
    assert chosen['panelRows'][0] == ('冲击力', '面板下限', 110, 100, 118, 18, 8)
    assert chosen['ids'][-1] == 'impact'
    try:
        choose(targetImpact=140)
    except ValueError as exc:
        assert '当前装备 · 冲击力 100 / 目标 140' in str(exc), exc
    else:
        raise AssertionError('A diagnostic baseline became a selectable build')
    strict = choose(targetImpact=140, mode='STRICT_TARGETS', targetTypes={'IMPACT':'CAP'}, targetPriorities={'IMPACT':1})
    assert strict['panelRows'][0] == ('冲击力', '优先级 1 · 最低目标', 140, 100, 118, 18, -22)

    anomaly = dict(roleSystem='ANOMALY', mode='ANOMALY_AP', targetImpact=0,
                   extraStats={'ANOMALY_PROFICIENCY':90}, combatExtraStats={'ANOMALY_PROFICIENCY':30})
    raw = loopback_json(endpoint, '/api/optimize', dict(request, **dict(anomaly, discs=pieces)))['results'][0]
    assert choose(**anomaly)['panel']['ANOMALY_PROFICIENCY'] == raw['stats']['ANOMALY_PROFICIENCY'] == 120
    assert raw['combatStats']['ANOMALY_PROFICIENCY'] == 200
    print('PASS role targets: worn vs selected, hard vs strict, panel vs combat proficiency')

    # Utility slot 6 ties for the direct attacker. Both leave the stunner a legal
    # build under strict targets, but only one leaves enough impact.
    from copy import deepcopy
    ordinary = deepcopy(pieces[:5])
    boosted = [dict(d, id='boost-'+d['id'], subStats=[dict(type='CRIT_DMG', value=4.8)]) for d in ordinary]
    energy = dict(pieces[5], id='a-energy', mainStat=dict(type='ENERGY_REGEN', value=60))
    impact = dict(impact, id='z-impact')
    leader = dict(name='艾莲', request=dict(characterName='艾莲', roleSystem='ATTACK', baseATK=1250, baseCritRate=100))
    stunner = dict(name='莱卡恩', request=dict(request, mode='STRICT_TARGETS', targetImpact=118))
    discs = ordinary + boosted + [energy, impact]
    worn = {d['id'] for d in ordinary} | {energy['id']}
    (_, carry), (_, stun) = assign_group([(leader, set()), (stunner, worn)], discs, endpoint, candidate_pool)
    assert carry['ids'][-1] == 'a-energy' and stun['ids'][-1] == 'z-impact'
    assert set(carry['ids']).isdisjoint(stun['ids']) and '同分' in carry['reason']
    assert stun['currentPanel']['IMPACT'] == 100 and stun['panel']['IMPACT'] == 118
    print('PASS direct-output tie preserves 118 impact for the stunner; measured worn impact 100')


def smoke_contested_shortlist(endpoint, pieces):
    # 216 combinations, with every one of the attacker's top 24 using the only impact disc.
    pool = [dict(disc, id=f'{slot}-{variant}', subStats=[dict(type='PEN_FLAT', value=9*variant)] if variant else [])
            for slot, disc in enumerate(pieces[:5], 1) for variant in range(3 if slot <= 3 else 2)]
    pool.extend([dict(pieces[5], id='impact', mainStat=dict(type='IMPACT', value=18),
                      subStats=[dict(type='CRIT_DMG', value=19.2)]),
                 dict(pieces[5], id='energy', mainStat=dict(type='ENERGY_REGEN', value=60), subStats=[])])
    attacker = dict(name='艾莲', request=dict(characterName='艾莲', roleSystem='ATTACK', baseATK=1250,
                                              baseCritRate=100, baseCritDmg=100, characterElement='ICE'))
    stunner = dict(name='莱卡恩', request=dict(characterName='莱卡恩', roleSystem='STUN', mode='UTILITY_BALANCE',
                                              baseImpact=100, baseEnergyRegen=1.2, baseATK=1000, targetImpact=118))
    (_, carry), (_, stun) = assign_group([(attacker, set()), (stunner, set())], pool, endpoint, candidate_pool)
    assert carry['search']['reservationAttempts'] and carry['search']['candidateBuilds'] == 24
    assert carry['ids'][-1] == 'energy' and stun['ids'][-1] == 'impact' and stun['panel']['IMPACT'] == 118
    assert set(carry['ids']).isdisjoint(stun['ids']) and '6 号位' in carry['reason']


def smoke(source):
    smoke_subscription_plans()
    smoke_rina_priority()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)/'1'
        game_data_fixture.install(root)          # the names the plan shows are the game's own data
        if source:
            cached = root.parent/'_optimizer'/VERSION/NAME
            cached.parent.mkdir(parents=True)
            shutil.copyfile(source, cached)
        target = dict(characterName='艾莲', roleSystem='ATTACK', characterElement='ICE',
                      baseCritRate=65, baseCritDmg=50, baseATK=1250)
        with managed(root) as endpoint:
            first = endpoint.proc
            loopback_json(endpoint, '/api/character-targets', dict(plans=[dict(
                id='smoke', characterName='艾莲', request=target)]))
        assert not first.is_running()
        with managed(root) as endpoint:
            second = endpoint.proc
            saved, = saved_targets(endpoint)
            assert saved['sourceId'] == 'smoke' and not saved['requiresClaimMapping']
            # Two legal slot-3 alternatives. The pinned server displays identical
            # output when the only difference is a CD roll at a tiny crit rate.
            mains = [('HP_FLAT',2200),('ATK_FLAT',316),('DEF_FLAT',184),
                     ('HP_PERCENT',30),('ICE_DMG',30),('ATK_PERCENT',30)]
            pieces = [dict(id=str(slot),slot=slot,level=15,rarity='S',setName='谶羽之誓',
                           mainStat=dict(type=stat,value=value),subStats=[])
                      for slot,(stat,value) in enumerate(mains,1)]
            alternate = [dict(d, id='alt-'+d['id'], setName='啄木鸟电音') if d['slot'] <= 4 else d
                         for d in pieces]
            borrowed = [dict(d, id='borrow-'+d['id'], setName='摇摆爵士') if d['slot'] >= 5 else d
                        for d in alternate]
            set_profile = dict(request=target, discSetPlans=[
                dict(four='谶羽之誓', two='摇摆爵士'), dict(four='啄木鸟电音', two='摇摆爵士')])
            fallback = select_candidate(candidate_pool(endpoint, set_profile, borrowed, set()), set_profile, set())
            assert fallback['setPlan']['index'] == 1 and set(fallback['ids']) == {d['id'] for d in borrowed}
            available = pieces[:4] + borrowed
            primary = select_candidate(candidate_pool(endpoint, set_profile, available, set()), set_profile, set())
            assert primary['setPlan']['index'] == 0
            assert set(primary['ids']) == {d['id'] for d in pieces[:4] + borrowed[4:]}
            # One grouped row: every legal pair is primary; the set on both sides never pairs with itself.
            grouped = dict(request=target, discSetPlans=[
                dict(fours=['谶羽之誓', '啄木鸟电音'], twos=['摇摆爵士', '谶羽之誓'])])
            for pool, two in ((borrowed, '摇摆爵士'), (alternate, '谶羽之誓')):
                choice = select_candidate(candidate_pool(endpoint, grouped, pool, set()), grouped, set())
                assert set(choice['ids']) == {d['id'] for d in pool}
                assert choice['setPlan'] == dict(index=0, priority=0, four='啄木鸟电音', two=two), choice['setPlan']
            pen5 = dict(borrowed[4], id='preferred-pen5', mainStat=dict(type='PEN_RATIO', value=24))
            preferred = dict(set_profile, teamSlotMains={'5':'pen_'})
            choice = select_candidate(candidate_pool(endpoint, preferred, available+[pen5], set()), preferred, set())
            assert choice['ids'][4] == pen5['id'] and choice['setPlan']['index'] == 0
            choice = select_candidate(candidate_pool(endpoint, preferred, available, set()), preferred, set())
            assert choice['ids'][4] == borrowed[4]['id'] and choice['setPlan']['index'] == 0
            fixed_ice = dict(preferred, request=dict(target, slotAllowedMainStats={'5':['ICE_DMG']}))
            choice = select_candidate(candidate_pool(endpoint, fixed_ice, available+[pen5], set()), fixed_ice, set())
            assert choice['ids'][4] == borrowed[4]['id']
            # Puffer can only complete the PEN pair if slots 4 and 6 both give up their preferred main.
            puffer4 = dict(pieces[3], id='puffer4', setName='河豚电音', mainStat={'type':'ATK_PERCENT', 'value':30})
            puffer5 = dict(pen5, id='puffer5', setName='河豚电音')
            four6 = dict(pieces[5], id='four6', mainStat={'type':'ENERGY_REGEN', 'value':60})
            competing = pieces[:4] + borrowed[4:] + [puffer4, puffer5, four6]
            jazz = dict(four='谶羽之誓', two='摇摆爵士')
            enabled = dict(request=target, rinaPenPriority=True, teamSlotMains={'4':'hp_', '6':'atk_'},
                           discSetPlans=[dict(four='谶羽之誓', twos=['摇摆爵士','河豚电音'])])
            choice = select_candidate(candidate_pool(endpoint, enabled, competing, set()), enabled, set())
            assert choice['ids'][3:] == ['puffer4', 'puffer5', 'four6']
            ranked = dict(enabled, discSetPlans=[jazz, dict(four='谶羽之誓', two='河豚电音')])
            choice = select_candidate(candidate_pool(endpoint, ranked, competing, set()), ranked, set())
            assert choice['ids'][4:] == [d['id'] for d in borrowed[4:]] and choice['matchedSlotMains'] == 2
            other = dict(pieces[2],id='cd',subStats=[dict(type='CRIT_DMG',value=4.8)])
            weak = dict(target, baseCritRate=0.00001)
            result = loopback_json(endpoint,'/api/optimize',dict(weak,discs=pieces+[other]))
            assert len(result['results'])==2 and len({r['outputScore'] for r in result['results']})==1
            current = {d['id'] for d in pieces}
            profile = dict(request=weak, tolerancePct=0)
            pool = candidate_pool(endpoint,profile,pieces+[other],current)
            winner = select_candidate(pool,profile,current)
            assert winner['ids'][2]=='cd' and len({r['rawOutput'] for r in pool})==2
            assert winner['wornOutput'] == next(r['rawOutput'] for r in pool if set(r['ids']) == current)
            assert winner['optimizerScope']==dict(submitted=7, calls=2, evaluated=4, atReturnLimit=False)
            threshold = dict(request=dict(target,baseCritRate=97.59999), tolerancePct=.5)
            chosen = select_candidate(candidate_pool(endpoint,threshold,pieces,set()),threshold,set())
            assert chosen['bestFullOutput'] is None and chosen['critRate']==97.59999
            capped = dict(request=dict(target,baseCritRate=100), tolerancePct=.5)
            over = dict(pieces[2], id='over', subStats=[dict(type='CRIT_RATE',value=9.6)])
            tied = select_candidate(candidate_pool(endpoint,capped,pieces+[over],current),capped,current)
            assert tied['ids'][2]=='3' and tied['overflowCritRate']==0
            over['subStats'].append(dict(type='ATK_FLAT',value=19))
            stronger = select_candidate(candidate_pool(endpoint,capped,pieces+[over],current),capped,current)
            assert stronger['ids'][2]=='over' and stronger['critRate']==100
            assert stronger['uncappedCritRate']==109.6 and stronger['overflowCritRate']==9.6
            assert stronger['outputScore'] > tied['outputScore']
            # Current slot 4 is HP. Require crit damage to exclude it from the
            # candidate pool, then measure the worn set under the same two windows.
            cd4 = dict(pieces[3], id='cd4', mainStat=dict(type='CRIT_DMG', value=48))
            constrained = dict(request=dict(target, slotAllowedMainStats={'4':['CRIT_DMG']}), mainWindow='爆发',
                               windows=[dict(name='常态',weight=1,buffs=[]), dict(name='爆发',weight=2,
                                   buffs=[dict(source='窗口加成',stat='CRIT_RATE',value=15,mode='additional')])])
            new, = candidate_pool(endpoint,constrained,pieces+[cd4],current)
            reference, = candidate_pool(endpoint,dict(constrained,request=target),pieces,set())
            assert new['ids'][3]=='cd4' and new['wornOutput']==reference['rawOutput']
            rupture = dict(request=dict(target,roleSystem='RUPTURE',baseHP=7000),tolerancePct=.5)
            chosen = select_candidate(candidate_pool(endpoint,rupture,pieces,set()),rupture,set())
            assert chosen['metric']=='贯穿力' and chosen['metricValue']>0
            print('PASS equal API scores distinguished, raw crit threshold respected, rupture index verified')
            smoke_role_targets(endpoint, pieces)
            smoke_contested_shortlist(endpoint, pieces)
        assert not second.is_running()
        cfg = defaults()
        cfg['profiles'] = [dict(name='演示队', agentKey='Ellen', request=saved['request'])]
        save(root/'config.json', cfg)
        discs = []
        for i, main in enumerate(('hp','atk','def','crit_','ice_dmg_','atk_'), 1):
            subs = [dict(key=k, upgrades=u) for k,u in zip(('crit_dmg_', 'pen', 'hp_' , 'anomProf'), (2,1,1,1))]
            discs.append(dict(id=str(i),setKey='FeatheredFate',slotKey=str(i),level=15,rarity='S',
                              mainStatKey=main,substats=subs,lock=False,trash=False,location=''))
        # Recorded +3 slot 5 among five demo +15 pieces (this fixture uses zero-based upgrades).
        subs = {'atk':19, 'crit_':2.4, 'def_':4.8, 'hp':112}
        discs[4].update(level=3, mainStatKey='atk_', substats=[dict(key=k,upgrades=0) for k in subs],
                        observedValues={'main':{'atk_':12}, 'subs':subs})
        save(root/'inventory.json', dict(format='ZOD', dbVersion=2, version=1, discs=discs,
             characters=[], wengines=[], audit=dict(game_total=6,exported=6,delta=0)))
        wiki = root/'wiki.json'
        save(wiki, {'character': {'1':dict(code='Ellen', EN='Ellen Joe', CHS='艾莲')}})
        report = preview(root, wiki, refresh=False)
        result = report['assignments']['演示队']
        assert len(set(result.get('ids', ()))) == 6 and result['outputScore'] > 0, (result, report['issues'])
        cfg['reserve_rules'] = [dict(set='FeatheredFate', purpose='备用精通', stats=['anomProf'], count=2)]
        save(root/'config.json', cfg)
        with patch('drive_disc_manager.engine.managed', side_effect=AssertionError('unexpected optimizer launch')) as launch:
            adjusted = preview(root, wiki, refresh=False, reuse_allocations=True)
            launch.assert_not_called()
        assert adjusted['reusedAssignments'] and adjusted['assignments'] == report['assignments']
        assert adjusted['configuration'] != report['configuration']
        assert all(row['decision'] == '保留' and not any(r.startswith('备用 · ') for r in row['reasons'])
                   for row in adjusted['discs'])
        # The same six IDs under a different team buff still need a new allocation.
        cfg['profiles'][0]['request']['combatExtraStats'] = {'CRIT_RATE': 15}
        save(root/'config.json', cfg)
        updated = preview(root, wiki, refresh=False, reuse_allocations=True)
        assert not updated['reusedAssignments'] and updated['allocationKey'] != adjusted['allocationKey'] and not updated['issues']
        print('PASS saved target survived restart; preview allocated six demo slots; managed processes exited')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--exe', type=Path, help='locally cached original release executable')
    smoke(parser.parse_args().exe)
