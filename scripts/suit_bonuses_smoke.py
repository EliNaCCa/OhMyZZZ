"""Offline checks for activated suit utility, team uniqueness and trial thresholds."""
from math import isclose
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.lineup_goals import lineup_goals
from drive_disc_manager.lineup_solver import Allocator
from drive_disc_manager.lineup_trials import Trials
from drive_disc_manager.suit_bonuses import pair_bonuses, team_effects
from drive_disc_manager.suit_effects import _data


PROFILE = dict(request=dict(characterName='测试', roleSystem='ATTACK', characterElement='FIRE'))
WEIGHTS = dict(crit_=10, crit_dmg_=10, atk_=10, hp_=10, anomProf=10)
MAINS = {'4': ['crit_', 'crit_dmg_'], '5': ['fire_dmg_', 'pen_'],
         '6': ['impact', 'energyRegen_', 'anomMas_']}


def only_two(key, profile=PROFILE, weights=WEIGHTS, mains=MAINS):
    result = pair_bonuses('', key, profile, weights, mains)
    assert len(result['effects']) == 1, (key, result)
    return result


# Every shipped two-piece is parsed, including values lineup_goals does not threshold.
for key, entry in _data()['suits'].items():
    result = pair_bonuses(key, '', PROFILE, WEIGHTS, MAINS)
    assert sum(e['pieces'] == 2 for e in result['effects']) == 1, key
    assert sum(e['pieces'] == 4 for e in result['effects']) >= 1, key
    assert all(e['stat'] is not None for e in result['effects']), key
    assert all(e['text'] == entry['two'] for e in result['effects'] if e['pieces'] == 2), key
expected = {
    'Branch&BladeSong': ('CRIT_DMG', 16), 'FreedomBlues': ('ANOMALY_PROFICIENCY', 30),
    "Phaethon'sMelody": ('ANOMALY_MASTERY', 8), 'ShockstarDisco': ('IMPACT', 6),
    'SwingJazz': ('ENERGY_REGEN', 20), 'SoulRock': ('DEF_PERCENT', 16),
    'InfernoMetal': ('ELEMENT_DMG', 10), 'ShadowHarmony': ('ATTACK_DMG', 15),
}
for key, (stat, value) in expected.items():
    effect = only_two(key)['effects'][0]
    assert (effect['stat'], effect['value']) == (stat, value), (key, effect)
assert only_two('Branch&BladeSong')['setScore'] == 33.333333
assert only_two('ShadowHarmony')['setScore'] == 0  # No invented basic/follow-up damage share.
assert only_two('InfernoMetal')['setScore'] == 16.666667
assert only_two('InfernoMetal', dict(request=dict(PROFILE['request'], characterElement='ICE')))['setScore'] == 0
same = pair_bonuses('Branch&BladeSong', 'Branch&BladeSong', PROFILE, WEIGHTS, MAINS)
assert sum(e['pieces'] == 2 for e in same['effects']) == 1
assert sum(e['pieces'] == 4 for e in same['effects']) == 2
print('PASS 32 套两件套逐项解析；四件自带二件只计一次；元素与攻击类型不猜适用范围')

# Guaranteed and triggered parts of one four-piece are separate windows.
chaos = pair_bonuses('ChaoticMetal', '', PROFILE, WEIGHTS, MAINS)
assert [e['value'] for e in chaos['effects'] if e['pieces'] == 4] == [20, 5.5]
assert [e['score'] for e in chaos['effects'] if e['pieces'] == 4] == [41.666667, 0]
inferno = pair_bonuses('InfernoMetal', '', PROFILE, WEIGHTS, MAINS)
four = next(e for e in inferno['effects'] if e['pieces'] == 4)
assert four['stat'] == 'CRIT_RATE' and four['value'] == 28 and four['score'] == 0
assert four['quantifiable'] and four['displayOnly'] and not four['confirmed']
print('PASS 常驻暴伤计分，灼烧/侵蚀等触发窗口不当常驻')


def agent_profile(name, role, element='ELECTRIC'):
    return dict(request=dict(characterName=name, roleSystem=role, characterElement=element))


trigger = agent_profile('扳机', 'STUN')
king = pair_bonuses('KingoftheSummit', 'WoodpeckerElectro', trigger,
                    dict(crit_=10, crit_dmg_=10), MAINS)
king_team = [e for e in king['effects'] if e['scope'] == 'team']
assert len(king_team) == 2 and all(e['active'] and e['score'] == 0 for e in king_team)
assert king_team[1]['threshold'] == {'stat': 'CRIT_RATE', 'gte': 50}
other_stun = pair_bonuses('KingoftheSummit', '', agent_profile('莱卡恩', 'STUN', 'ICE'), WEIGHTS, MAINS)
support = pair_bonuses('KingoftheSummit', '', agent_profile('妮可', 'SUPPORT', 'ETHER'), WEIGHTS, MAINS)
team = team_effects([king, other_stun, support])
assert len(team) == 2 and all(e['members'] == ['扳机', '莱卡恩'] for e in team), team
assert all(e['suppressed'] == ['山大王四件套'] for e in team)
# Different named sets are not incorrectly suppressed merely because both grant team damage.
swing = pair_bonuses('SwingJazz', '', agent_profile('丽娜', 'SUPPORT', 'ETHER'), WEIGHTS, MAINS)
moon = pair_bonuses('MoonlightLullaby', '', agent_profile('耀嘉音', 'SUPPORT', 'ETHER'), WEIGHTS, MAINS)
assert len(team_effects([swing, moon])) == 2
unknown = pair_bonuses('KingoftheSummit', '', agent_profile('未知职业', ''), WEIGHTS, MAINS)
assert all(e['active'] is None and e['score'] == 0 for e in unknown['effects'] if e['scope'] == 'team')
print('PASS 扳机击破条件与 50% 暴击门槛保留；山大王同名团队增益去重，妮可职业不符不激活')


def account_row(name):
    return dict(name=name, mindscape_level=0, rank=6,
                potentials=[dict(pos=i + 1, is_unlocked=i < 6) for i in range(6)],
                skills=[dict(type_code=5, level=7)])


def goals(me, mates, role, four, two, extra=None):
    profile = dict(request=dict(characterName=me), squad=[dict(agent=m, mindscape=0) for m in mates])
    panels = {me: dict(baseCritRate=5, baseCritDmg=50, baseHP=9117, baseATK=1428, baseDEF=700,
                       roleSystem=role, characterElement='ELECTRIC', extraStats=extra or {})}
    roster = {name: account_row(name) for name in (me, *mates)}
    return lineup_goals(profile, roster, panels, four, two)


rows = goals('扳机', ['照', '普罗米娅'], 'STUN', 'KingoftheSummit', 'WoodpeckerElectro')
gate = next(g for g in rows if g['kind'] == 'crit' and g['target'] == 50)
assert gate['base'] == 13 and gate['window'] == '初始面板'
rows = goals('照', ['普罗米娅', '莱卡恩'], 'DEFENSE', 'BunnyinWonderland', 'YunkuiTales',
             extra={'HP_PERCENT': 18})
hp = next(g for g in rows if g['kind'] == 'hp_initial')
assert hp['target'] == 27000 and isclose(hp['base'], 9117 * 1.38)
bunny = pair_bonuses('BunnyinWonderland', 'YunkuiTales', agent_profile('照', 'DEFENSE', 'ICE'),
                     dict(hp_=10), MAINS)
assert len([e for e in bunny['effects'] if e['pieces'] == 2 and e['stat'] == 'HP_PERCENT']) == 2
assert all(e['score'] == 0 for e in bunny['effects'] if e['scope'] == 'team')
print('PASS 扳机山大王 50% 门槛含啄木鸟 8%；照两份生命二件进入 27000 初始生命，团队窗口不常驻')


def disc(uid, suit, slot, level=15, rolls=None):
    return dict(id=uid, set=suit, slot=str(slot), main='hp', level=level,
                stats={}, rolls=rolls or {'hp': 1, 'atk': 1, 'def': 1, 'def_': 1})


def plan(four, two):
    bonus = pair_bonuses(four, two, PROFILE, {'crit_dmg_': 10}, MAINS)
    return dict(priority=0, reserve=True, goals=[], setScore=bonus['setScore'], suitEffects=bonus['effects'])


def role(pieces, scored=True):
    pairs = {('HormonePunk', 'SoulRock'): plan('HormonePunk', 'SoulRock'),
             ('HormonePunk', 'Branch&BladeSong'): plan('HormonePunk', 'Branch&BladeSong')}
    if not scored:
        pairs = {pair: dict(value, setScore=0) for pair, value in pairs.items()}
    return dict(name='测试', weights={'crit_dmg_': 10}, utilityWeights={'crit_dmg_': 10},
                rina=False, mainC=False, eligible=list(pieces), pairs=pairs)


def chosen(pieces, scored):
    roles = {'role': role(pieces, scored)}
    return Allocator(pieces, roles).allocate(('role',))['role']


# Identical physical quality: only Branch & Blade's activated crit-damage two-piece breaks the tie.
pieces = {}
for suit in ('HormonePunk', 'Branch&BladeSong', 'SoulRock'):
    for slot in range(1, 7):
        uid = f'{suit}-{slot}'
        pieces[uid] = disc(uid, suit, slot, rolls={'crit_dmg_': 4, 'hp': 1, 'atk': 1, 'def': 1})
assert chosen(pieces, False)['two'] == 'SoulRock'
assert chosen(pieces, True)['two'] == 'Branch&BladeSong'
print('PASS 同一库存、同优先级、同盘质量，仅套装贡献使求解从防御二件改选暴伤二件')

# The joint MILP uses the same term, and two wearers still receive distinct physical copies.
joint = {}
for copy in ('a', 'b'):
    for slot in range(3, 7):
        uid = f'{copy}-common-{slot}'
        joint[uid] = disc(uid, 'HormonePunk', slot)
    for suit in ('Branch&BladeSong', 'SoulRock'):
        for slot in (1, 2):
            uid = f'{copy}-{suit}-{slot}'
            joint[uid] = disc(uid, suit, slot)
roles = {key: dict(role(joint), name=key) for key in ('甲', '乙')}
builds = Allocator(joint, roles).allocate(('甲', '乙'))
assert all(build['two'] == 'Branch&BladeSong' for build in builds.values())
assert len({uid for build in builds.values() for uid in build['ids']}) == 12
print('PASS 双人联合 MILP 同样选择暴伤二件，且实物不重复')


def trial_result(scored):
    stock = {}
    for slot in range(3, 7):
        uid = f'common-{slot}'
        stock[uid] = disc(uid, 'HormonePunk', slot)
    stock['trial'] = disc('trial', 'Branch&BladeSong', 1, level=12,
                          rolls={'crit_dmg_': 1, 'hp': 1, 'atk': 1, 'def': 1})
    stock['branch-2'] = disc('branch-2', 'Branch&BladeSong', 2, level=0,
                             rolls={'hp': 1, 'atk': 1, 'def': 1})
    for slot in (1, 2):
        uid = f'soul-{slot}'
        stock[uid] = disc(uid, 'SoulRock', slot)
    roles = {'role': role(stock, scored)}
    allocator = Allocator(stock, roles)
    builds = allocator.allocate(('role',))
    assert builds['role']['two'] == 'SoulRock'
    rows = {uid: dict(lineupCeilings={}) for uid in stock}
    trials = Trials(stock, roles, rows, allocator=allocator, only_uid='trial', collect_all=False)
    trials.assess(1, builds, ('role',))
    return rows['trial'].get('lineupTrial')


without = trial_result(False)
scored_trial = trial_result(True)
assert without is None, without
assert (scored_trial is not None and scored_trial['two'] == 'Branch&BladeSong'
        and isclose(scored_trial['gain'], 10 / 3, abs_tol=1e-5)), scored_trial
print('PASS 同一 +12 胚子无套装分达不到严格提升，计入暴伤二件后跨试强化门槛（增益 3.333333）')
