"""Small, offline checks of the lineup thresholds used by the whole-stock solver."""
from math import isclose
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.lineup_goals import lineup_goals


def account_row(name, rank=6, potential=0):
    return dict(name=name, mindscape_level=potential, rank=rank,
                potentials=[dict(pos=index + 1, is_unlocked=index < rank) for index in range(6)],
                skills=[dict(type_code=5, level=7)])


def goals(me, mates, four, two, *, role='ATTACK', core=7, weapon=None, ranks=None, potential_levels=None, extra=None):
    profile = dict(request=dict(characterName=me), squad=[dict(agent=mate, mindscape=0) for mate in mates])
    panels = {me: dict(baseCritRate=5, baseHP=9117, baseATK=1428, roleSystem=role, extraStats=extra or {})}
    roster = {name: account_row(name, (ranks or {}).get(name, 6), (potential_levels or {}).get(name, 0))
              for name in [me, *mates]}
    roster[me].update(skills=[dict(type_code=5, level=core)] if core else [], weapon=weapon)
    return lineup_goals(profile, roster, panels, four, two)


rows = goals('11号', ['妮可', '扳机'], 'InfernoMetal', 'PufferElectro')
crit = [r for r in rows if r['kind'] == 'crit']
assert {r['base'] for r in crit} == {5, 20, 33, 48}, crit
assert all(r['target'] == 100 and r['weights'] == {'crit_': 1} for r in crit)
assert sum(r['primary'] for r in crit) == 1
shred = next(r for r in rows if r['label'] == '减防')
assert shred['buffs'][0]['value'] == 40
assert any(r['kind'] == 'pen_dilution' and r.get('missing') for r in rows)
assert not any('以太伤害' in r['label'] for r in rows)
rows = goals('11号', ['妮可', '扳机'], 'PufferElectro', 'InfernoMetal', ranks={'妮可': 0})
assert [r['base'] for r in rows if r['kind'] == 'crit'] == [5]
assert {(b['stat'], b['value']) for r in rows if r['kind'] == 'effect' for b in r['buffs']} == {('ULTIMATE_DMG', 20), ('ATK_PERCENT', 15)}
print('PASS 妮可六影、炎狱四件套独立暴击窗口；减防与穿透；河豚终结技与攻击窗口')

rows = goals('扳机', ['11号', '妮可'], 'KingoftheSummit', 'WoodpeckerElectro', role='STUN')
assert {(r['target'], r['base']) for r in rows if r['kind'] == 'crit'} == {(50, 13), (90, 13)}
rows = goals('扳机', ['照', '普罗米娅'], 'KingoftheSummit', 'ShockstarDisco', role='STUN')
assert {r['target'] for r in rows if r['kind'] == 'crit'} == {50, None}
rows = goals('妮可', ['扳机', '照'], 'KingoftheSummit', 'ShockstarDisco', role='SUPPORT')
assert not any(r['target'] == 50 for r in rows)
print('PASS 山大王只看击破装备者，扳机额外能力按队友判断，自身面板排除敌人暴击减益')

for level, ratio in [(1, 22), (4, 28), (7, 35)]:
    rows = goals('耀嘉音', ['照', '扳机'], 'MoonlightLullaby', 'AstralVoice', role='SUPPORT', core=level,
                 extra={'ATK_PERCENT': 30})
    r = next(r for r in rows if r['kind'] == 'atk_initial')
    assert isclose(r['target'], 120000 / ratio) and isclose(r['base'], 1428 * 1.4)
    assert r['weights'] == {'atk_': 14.28, 'atk': 1}
rows = goals('耀嘉音', ['照', '猫又'], 'MoonlightLullaby', 'AstralVoice', role='SUPPORT', core=None)
r = next(r for r in rows if r['kind'] == 'atk_initial')
assert r['target'] is None and '核心技等级' in r['missing']
rows = goals('照', ['普罗米娅', '莱卡恩'], 'BunnyinWonderland', 'YunkuiTales', role='DEFENSE', extra={'HP_PERCENT': 18})
r = next(r for r in rows if r['kind'] == 'hp_initial')
assert r['target'] == 27000 and isclose(r['base'], 9117 * 1.38) and r['weights'] == {'hp_': 91.17, 'hp': 1}
print('PASS 耀嘉音三档核心技初始攻击，缺核心技等级不给门槛，照 27000 初始生命')

rows = goals('扳机', ['猫又', '丽娜'], 'KingoftheSummit', 'ShockstarDisco', role='STUN',
             weapon={'name': '索魂影眸', 'star': 3})
assert next(r for r in rows if r['label'] == '减防')['buffs'][0]['value'] == 32.5
profile = dict(request=dict(characterName='猫又', combatExtraStats={'CRIT_RATE': 15}), squad=[dict(agent='妮可')],
               mainWindow='能量场', windows=[dict(name='能量场', weight=1, buffs=[dict(source='侵蚀能量场', member='妮可',
               requiredMindscape=6, mode='included', value=15, stat='CRIT_RATE')])])
rows = lineup_goals(profile, {'妮可': account_row('妮可')},
                    {'猫又': dict(baseCritRate=19.4, roleSystem='ATTACK')}, 'PufferElectro', 'WoodpeckerElectro')
r = next(r for r in rows if r['label'] == '满暴')
assert r['window'] == '能量场' and r['primary'] and isclose(r['base'], 42.4)
print('PASS 音擎叠影三级取对应减防值，已导入的妮可增益在自定义窗口计入一次')

rows = goals('丽娜', ['11号', '妮可'], 'SwingJazz', 'PufferElectro', role='SUPPORT', potential_levels={'丽娜': 6})
pen = next(r for r in rows if r['kind'] == 'pen')
assert pen['target'] == 72 and isclose(pen['base'], 9.6)
shares = [b for r in rows if r['kind'] == 'potential' for b in r['buffs'] if b.get('inputStat') == 'PEN_RATIO']
assert {(b['perPoint'], b['cap']) for b in shares} == {(8, 576), (6.5, 468)}
rows = goals('猫又', ['珂蕾妲', '悠真'], 'PufferElectro', 'SwingJazz', potential_levels={'猫又': 4, '珂蕾妲': 6, '悠真': 6})
buffs = [b for r in rows if r['kind'] == 'potential' for b in r['buffs']]
assert {(b['member'], b['stat'], b['value']) for b in buffs} == {('珂蕾妲', 'CRIT_DMG', 35), ('猫又', 'CRIT_DMG', 40)}
rows = goals('丽娜', ['11号', '妮可'], 'SwingJazz', 'PufferElectro', role='SUPPORT', potential_levels={'丽娜': 1})
assert any('图鉴缺少该档' in r.get('missing', '') and '/316/detail' in r['missing'] for r in rows)
print('PASS 潜能等级、攻防封顶与穿透率，按作用对象核对暴伤，缺档保留官方出处')
