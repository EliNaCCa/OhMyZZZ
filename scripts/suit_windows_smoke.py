"""Small exact-solver regressions for conditional and team-wide four-piece benefits."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.lineup_solver import Allocator, scene_value, team_benefits
from drive_disc_manager.lineup_trials import Trials
from drive_disc_manager.suit_bonuses import SUIT_SCORE_REVISION, materialize_window, pair_bonuses, select_window


MAINS = {'4': ['crit_', 'crit_dmg_'], '5': ['fire_dmg_', 'electric_dmg_', 'ice_dmg_', 'ether_dmg_'],
         '6': ['impact', 'energyRegen_', 'anomMas_']}


def profile(name, role='ATTACK', element='FIRE'):
    return dict(request=dict(characterName=name, roleSystem=role, characterElement=element))


def disc(uid, suit, slot, *, level=15, developed=False, stats=None):
    return dict(id=uid, set=suit, slot=str(slot), main='hp', level=level, stats=stats or {},
                rolls={'crit_dmg_': 1, 'hp': 1, 'atk': 1, 'def': 1} if developed else
                      {'hp': 1, 'atk': 1, 'def': 1, 'def_': 1})


def add_suit(pieces, suit, *, developed=False, levels=None, stats=None):
    ids = []
    for slot in range(1, 7):
        uid = f'{suit}-{slot}'
        pieces[uid] = disc(uid, suit, slot, developed=developed, level=(levels or {}).get(slot, 15),
                           stats=(stats or {}).get(slot))
        ids.append(uid)
    return ids


def base_role(name, pairs, eligible, *, role='ATTACK', element='FIRE', team=0, weights=None, mains=None):
    return dict(name=name, profile=profile(name, role, element), teamId=team, mains=mains or MAINS,
                weights=weights or {'crit_dmg_': 10}, utilityWeights=weights or {'crit_dmg_': 10},
                pairs=pairs, eligible=eligible, rina=False, mainC=False)


def fixed_plan():
    return dict(priority=0, reserve=True, goals=[], setScore=0, setWindow=dict(key='OFF', name='未触发'),
                requirements=[], teamEffects=[], windowConditions=[], windowTriggers=[], suitEffects=[])


def conditional_plan(four, two, source_profile, scoring_weights, window_key, *, goals=None, panel=None):
    result = pair_bonuses(four, two, source_profile, scoring_weights, MAINS)
    window = select_window(result, window_key)
    active = materialize_window(window, result, goals or [], panel or {})
    assert not active['unknown'], active['unknown']
    return dict(priority=0, reserve=True, goals=[], suitBonuses=result, suitEffects=result['effects'], **active)


def allocate(pieces, roles):
    keys = tuple(roles)
    return Allocator(pieces, roles).allocate(keys, groups=[keys])


# 山大王: OFF / 触发15 / 50暴再15 are separate, and the whole team benefits once.
trigger = profile('扳机', 'STUN', 'ELECTRIC')
scoring = {'crit_': 10, 'crit_dmg_': 10, 'impact': 10}
crit_goal = dict(label='山大王50暴', kind='crit', member='扳机', base=13, target=50,
                 weights={'crit_': 1}, window='初始面板', primary=False, cap=True, buffs=[], source='测试')
king_base = 'KingoftheSummit:4:0@1'
king_extra = 'KingoftheSummit:4:1@1'


def king_case(window, crit):
    pieces = {}
    eligible = []
    for suit in ('KingoftheSummit', 'WoodpeckerElectro'):
        eligible += add_suit(pieces, suit)
    for suit in ('HormonePunk', 'Branch&BladeSong'):
        eligible += add_suit(pieces, suit, developed=True)
    # A is 60 quality points worse than B; 37 crit reaches 13+37=50 exactly.
    pieces['KingoftheSummit-1']['stats'] = {'crit_': crit}
    plans = {
        ('HormonePunk', 'Branch&BladeSong'): conditional_plan(
            'HormonePunk', 'Branch&BladeSong', trigger, scoring, window),
        ('KingoftheSummit', 'WoodpeckerElectro'): conditional_plan(
            'KingoftheSummit', 'WoodpeckerElectro', trigger, scoring, window,
            goals=[crit_goal], panel={'baseCritRate': 5, 'extraStats': {}}),
    }
    roles = {'扳机': base_role('扳机', plans, eligible, role='STUN', element='ELECTRIC', weights=scoring)}
    for name, four, two, element in (('11号', 'SoulRock', 'SwingJazz', 'FIRE'),
                                     ('猫又', 'ProtoPunk', 'FreedomBlues', 'PHYSICAL')):
        ids = add_suit(pieces, four) + add_suit(pieces, two)
        roles[name] = base_role(name, {(four, two): fixed_plan()}, ids, element=element)
    return pieces, roles


pieces, roles = king_case('OFF', 37)
off = allocate(pieces, roles)
assert off['扳机']['four'] == 'HormonePunk', off['扳机']
pieces, roles = king_case(king_base, 37)
on = allocate(pieces, roles)
assert on['扳机']['four'] == 'KingoftheSummit', on['扳机']
buffs = team_benefits(roles, on)
assert len(buffs) == 1 and buffs[0]['value'] == 15 and len(buffs[0]['beneficiaries']) == 3
assert buffs[0]['score'] == 93.75 and scene_value(roles, on, pieces) > scene_value(roles, off, pieces)
pieces, roles = king_case(king_extra, 37)
extra = allocate(pieces, roles)
assert extra['扳机']['four'] == 'KingoftheSummit'
assert sum(row['value'] for row in team_benefits(roles, extra)) == 30
pieces, roles = king_case(king_extra, 36)
below = allocate(pieces, roles)
assert below['扳机']['four'] == 'HormonePunk', below['扳机']
print('PASS 山大王佩戴者六盘差 60 分仍由团队15暴伤翻转；50暴精确达标再+15，36不足不混入')

# Two wearers of the same named passive do not double its team value.
pieces, roles = king_case(king_base, 37)
one = allocate(pieces, roles)
other_plan = conditional_plan('KingoftheSummit', 'WoodpeckerElectro', trigger, scoring, king_base,
                              goals=[crit_goal], panel={'baseCritRate': 5, 'extraStats': {}})
roles['11号']['pairs']['KingoftheSummit', 'WoodpeckerElectro'] = other_plan
one['11号'] = dict(one['11号'], four='KingoftheSummit', two='WoodpeckerElectro')
merged = team_benefits(roles, one)
assert len(merged) == 1 and len(merged[0]['members']) == 2 and merged[0]['score'] == 93.75
print('PASS 同队两名山大王来源只结算一次，受益成员与来源分别记录')

# A real +12 -> +15 crit roll crosses 50 only in the extra window; the trial is judged there.
pieces = {}
eligible = []
for suit in ('KingoftheSummit', 'WoodpeckerElectro'):
    eligible += add_suit(pieces, suit)
for suit in ('HormonePunk', 'Branch&BladeSong'):
    eligible += add_suit(pieces, suit, developed=True)
for uid in eligible:
    if uid.startswith(('KingoftheSummit-', 'WoodpeckerElectro-')):
        pieces[uid]['stats'] = {'crit_': 6.44}
trial_uid = 'WoodpeckerElectro-1'
del pieces['KingoftheSummit-1']
eligible.remove('KingoftheSummit-1')  # Every legal A build must use the trial in slot 1.
pieces[trial_uid].update(level=12, stats={'crit_': 2.4},
                         rolls={'crit_': 1, 'hp': 1, 'atk': 1, 'def': 1})
plans = {
    ('HormonePunk', 'Branch&BladeSong'): conditional_plan(
        'HormonePunk', 'Branch&BladeSong', trigger, scoring, king_extra),
    ('KingoftheSummit', 'WoodpeckerElectro'): conditional_plan(
        'KingoftheSummit', 'WoodpeckerElectro', trigger, scoring, king_extra,
        goals=[crit_goal], panel={'baseCritRate': 5, 'extraStats': {}}),
}
roles = {'扳机': base_role('扳机', plans, eligible, role='STUN', element='ELECTRIC', weights=scoring)}
for name, four, two, element in (('11号', 'SoulRock', 'SwingJazz', 'FIRE'),
                                 ('猫又', 'ProtoPunk', 'FreedomBlues', 'PHYSICAL')):
    ids = add_suit(pieces, four) + add_suit(pieces, two)
    roles[name] = base_role(name, {(four, two): fixed_plan()}, ids, element=element)
keys = tuple(roles)
allocator = Allocator(pieces, roles)
baseline = allocator.allocate(keys, groups=[keys])
assert baseline['扳机']['four'] == 'HormonePunk'
rows = {uid: dict(lineupCeilings={}) for uid in pieces}
trials = Trials(pieces, roles, rows, allocator=allocator, only_uid=trial_uid, collect_all=False)
window = dict(key=king_extra, name='山大王50暴追加', conditions=['强化特殊技/连携技且50暴'], triggers=[])
trials.assess(1, baseline, keys, groups=[keys], window=window)
witness = rows[trial_uid].get('lineupTrial')
assert witness and witness['assignment']['扳机']['four'] == 'KingoftheSummit', witness
assert witness['window']['key'] == king_extra and witness['gain'] > 0
assert witness['rolls']['crit_'] == 2 and sum(row['value'] for row in witness['teamBuffs']) == 30
print('PASS +12试强化仅多1条暴击后精确过50，同窗口整套团队见证严格胜出并保存条件')

# 雪兔: each of 1/2/3 stacks has its own value and 25-second condition.
bunny = pair_bonuses('BunnyinWonderland', '', profile('照', 'DEFENSE', 'ICE'), {'hp_': 10}, MAINS)
layers = [select_window(bunny, f'BunnyinWonderland:4:0@{count}') for count in (1, 2, 3)]
assert [[e['value'] for e in window['teamEffects']] for window in layers] == [[6], [12], [18]]
assert all('25秒' in window['conditions'][0] for window in layers)
assert select_window(bunny, 'ALL')['teamEffects'][0]['value'] == 18
print('PASS 雪兔团队增伤 6/12/18 对应1–3层，25秒与逐层衰减证据保留')

# 折枝: AM115 and freeze are independent; AM is a hard disc-stat constraint only in its own window.
ya = profile('雅', 'ANOMALY', 'ICE')
branch_am = 'Branch&BladeSong:4:0@1'
branch_freeze = 'Branch&BladeSong:4:1@1'
panel = {'baseAnomalyMastery': 96, 'extraStats': {}}


def branch_case(window, mastery):
    pieces = {}
    ids = add_suit(pieces, 'Branch&BladeSong') + add_suit(pieces, "Phaethon'sMelody")
    pieces['Branch&BladeSong-6']['stats'] = {'anomMas_': mastery}
    plan = conditional_plan('Branch&BladeSong', "Phaethon'sMelody", ya,
                            {'anomMas_': 10, 'crit_': 10, 'crit_dmg_': 10}, window, panel=panel)
    roles = {'雅': base_role('雅', {('Branch&BladeSong', "Phaethon'sMelody"): plan}, ids,
                           role='ANOMALY', element='ICE',
                           weights={'anomMas_': 10, 'crit_': 10, 'crit_dmg_': 10})}
    return Allocator(pieces, roles).allocate(('雅',))


assert not branch_case(branch_am, 11)
assert branch_case(branch_am, 12)['雅']['setWindow']['key'] == branch_am
assert branch_case(branch_freeze, 0)['雅']['setWindow']['key'] == branch_freeze
branch = pair_bonuses('Branch&BladeSong', "Phaethon'sMelody", ya,
                      {'anomMas_': 10, 'crit_': 10, 'crit_dmg_': 10}, MAINS)
freeze_only = select_window(branch, 'ALL', {branch_freeze})
assert freeze_only['key'] == branch_freeze and not freeze_only['requirements']
both = select_window(branch, 'ALL', {branch_am, branch_freeze})
assert both['key'] == 'ALL' and both['ownScore'] == 112.5 and len(both['requirements']) == 1
print('PASS 折枝掌控115门槛11/12临界、冻结12暴击独立；ALL不合并未达标掌控')

# 月光与摇摆爵士: equal two-piece utility, a slightly worse Moonlight inventory wins only with its ON18 team buff.
def support_case(window):
    pieces = {}
    swing = add_suit(pieces, 'SwingJazz')
    moon = add_suit(pieces, 'MoonlightLullaby')
    astral = add_suit(pieces, 'AstralVoice')[:2]
    # Fixed two-piece slots make one slightly worse Moonlight disc unavoidable.
    pieces['MoonlightLullaby-3']['level'] = 14
    support = profile('耀嘉音', 'SUPPORT', 'ETHER')
    weights = {'atk_': 10, 'crit_dmg_': 10}
    plans = {
        ('SwingJazz', 'AstralVoice'): conditional_plan('SwingJazz', 'AstralVoice', support, weights, window),
        ('MoonlightLullaby', 'AstralVoice'): conditional_plan('MoonlightLullaby', 'AstralVoice', support, weights, window),
    }
    roles = {'耀嘉音': base_role('耀嘉音', plans, swing + moon + astral, role='SUPPORT', element='ETHER',
                              weights=weights)}
    for name, four, two, element in (('11号', 'SoulRock', 'FreedomBlues', 'FIRE'),
                                     ('猫又', 'ProtoPunk', 'ShockstarDisco', 'PHYSICAL')):
        ids = add_suit(pieces, four) + add_suit(pieces, two)
        roles[name] = base_role(name, {(four, two): fixed_plan()}, ids, element=element)
    return pieces, roles


pieces, roles = support_case('OFF')
support_off = allocate(pieces, roles)
assert support_off['耀嘉音']['four'] == 'SwingJazz', support_off['耀嘉音']
pieces, roles = support_case('ALL')
support_on = allocate(pieces, roles)
assert support_on['耀嘉音']['four'] == 'MoonlightLullaby', support_on['耀嘉音']
moon_buff = team_benefits(roles, support_on)[0]
assert moon_buff['value'] == 18
roles['11号']['pairs']['MoonlightLullaby', 'AstralVoice'] = conditional_plan(
    'MoonlightLullaby', 'AstralVoice', profile('11号'), {'atk_': 10, 'crit_dmg_': 10}, 'ALL')
support_on['11号'] = dict(support_on['11号'], four='MoonlightLullaby', two='AstralVoice')
merged_moon = team_benefits(roles, support_on)
assert len(merged_moon) == 1 and merged_moon[0]['score'] == moon_buff['score']
print('PASS 支援月光四件ON18使略差实物翻过摇摆ON15，OFF仍选摇摆；二件能量收益不重复')
print('PASS 两名月光来源的同名团队增益仍只结算一次')

# Public simulate(): same scenario id carries OFF, two King windows and ALL with实物/团队证据.
def account(name):
    return dict(name=name, mindscape_level=0, rank=6,
                potentials=[dict(pos=i + 1, is_unlocked=i < 6) for i in range(6)],
                skills=[dict(type_code=5, level=7)])


mains = {'4': ['hp', 'crit_'], '5': ['hp', 'fire_dmg_', 'electric_dmg_', 'physical_dmg_'],
         '6': ['hp', 'impact', 'energyRegen_', 'anomMas_']}
instances = []
for name, role_name, element in (('扳机', 'STUN', 'ELECTRIC'), ('11号', 'ATTACK', 'FIRE'),
                                 ('猫又', 'ATTACK', 'PHYSICAL')):
    mates = [mate for mate in ('扳机', '11号', '猫又') if mate != name]
    p = profile(name, role_name, element)
    p['squad'] = [dict(agent=mate, mindscape=0) for mate in mates]
    pair_choices = {('SoulRock', 'SwingJazz'): (0, True)} if name == '11号' else {
        ('ProtoPunk', 'FreedomBlues'): (0, True)}
    if name == '扳机':
        pair_choices = {('HormonePunk', 'Branch&BladeSong'): (0, True),
                        ('KingoftheSummit', 'WoodpeckerElectro'): (0, True)}
    instances.append(dict(name=name, profile=p, pairs=pair_choices, weights=scoring,
                          mains=mains, mainC=name == '11号'))
cards = [[instances]]
pieces, _ = king_case('OFF', 37)
# king_case has exactly the source/fixed suits this public scenario needs.
roster = {name: account(name) for name in ('扳机', '11号', '猫又')}
panels = {name: dict(baseCritRate=5, baseCritDmg=50, baseHP=9117, baseATK=1428, baseDEF=700,
                     baseAnomalyMastery=96, baseImpact=100, baseEnergyRegen=1.2,
                     roleSystem=instance['profile']['request']['roleSystem'],
                     characterElement=instance['profile']['request']['characterElement'], extraStats={})
          for name, instance in zip(('扳机', '11号', '猫又'), instances)}
z = dict(discs=[dict(id=uid) for uid in pieces])
with patch('drive_disc_manager.lineup_stock.card_lineups', return_value=cards), \
     patch('drive_disc_manager.lineup_stock.pieces_for', return_value=pieces):
    from drive_disc_manager.lineup_stock import simulate
    evidence = simulate(z, {'profiles': []}, {}, {}, roster, panels, wiki=None, known_owned=[])
assert len(evidence['scenarios']) == 1
scene = evidence['scenarios'][0]
keys = {row['window']['key'] for row in scene['suitWindows']}
assert {'OFF', king_base, king_extra, 'ALL'} <= keys, keys
for key in (king_base, king_extra):
    row = next(row for row in scene['suitWindows'] if row['window']['key'] == key)
    assert row['builds']['扳机']['four'] == 'KingoftheSummit'
    assert row['teamBuffs'] and row['sceneValue'] == row['baselineValue']
assert evidence['suitScoreRevision'] == SUIT_SCORE_REVISION
assert any(row['agent'] == '扳机' for uid in evidence['discs'].values()
           for row in uid['lineupWindowSelected'])
print('PASS simulate 同场景输出 OFF/山大王两层/ALL、团队受益证据及逐盘条件窗口索引')

# Real saved requests may omit combat identity; official panels fill it without mutating the cards.
blank_cards = [[]]
for instance in instances:
    blank = dict(instance)
    blank['profile'] = dict(instance['profile'], request=dict(
        instance['profile']['request'], roleSystem='', characterElement=''))
    blank_cards[0].append(blank)
with patch('drive_disc_manager.lineup_stock.card_lineups', return_value=[[blank_cards[0]]]), \
     patch('drive_disc_manager.lineup_stock.pieces_for', return_value=pieces):
    blank_evidence = simulate(z, {'profiles': []}, {}, {}, roster, panels, wiki=None, known_owned=[])
blank_scene = blank_evidence['scenarios'][0]
blank_on = next(row for row in blank_scene['suitWindows'] if row['window']['key'] == king_base)
assert blank_on['builds']['扳机']['four'] == 'KingoftheSummit'
assert all(instance['profile']['request']['roleSystem'] == '' for instance in blank_cards[0])
print('PASS 空 roleSystem/characterElement 由官方面板补齐，山大王佩戴者条件不漏算且不改存档')
