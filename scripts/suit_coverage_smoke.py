"""Official-text coverage regressions for the nine previously un triggered four-piece suits."""
from math import isclose
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.lineup_stock import _legal_windows, simulate
from drive_disc_manager.suit_bonuses import SUIT_SCORE_REVISION, beneficiary_value, pair_bonuses, select_window


WEIGHTS = dict(crit_=10, crit_dmg_=10, atk_=10, hp_=10, anomProf=10,
               fire_dmg_=10, ice_dmg_=10, ether_dmg_=10, physical_dmg_=10)
MAINS = {'4': ['hp', 'crit_', 'crit_dmg_'],
         '5': ['hp', 'fire_dmg_', 'ice_dmg_', 'ether_dmg_', 'physical_dmg_', 'pen_'],
         '6': ['hp', 'impact', 'energyRegen_', 'anomMas_']}


def profile(name, role='ATTACK', element='FIRE', mates=()):
    return dict(request=dict(characterName=name, roleSystem=role, characterElement=element),
                squad=[dict(agent=mate, mindscape=0) for mate in mates])


def panels(*rows):
    return {name: dict(characterElement=element) for name, element in rows}


def coverage(suit, card, panel_rows):
    result = pair_bonuses(suit, '', card, WEIGHTS, MAINS)
    legal, unknown = _legal_windows(dict(suitBonuses=result), card, panel_rows)
    return result, legal, unknown


# 啄木鸟: three action-specific crit windows, not three repeatable stacks of one generic attack.
card = profile('11号')
party = panels(('11号', 'FIRE'))
wood, legal, unknown = coverage('WoodpeckerElectro', card, party)
rows = [row for row in wood['effects'] if row['pieces'] == 4]
assert [row['triggerActions'] for row in rows] == [('BASIC',), ('DODGE_COUNTER',), ('EX_SPECIAL',)]
assert all(row['hit'] and row['critical'] and row['value'] == 9 for row in rows)
assert legal == {f'WoodpeckerElectro:4:{index}@1' for index in range(3)} and not unknown
wood_all = select_window(wood, 'ALL', legal)
assert isclose(wood_all['ownScore'], sum(row['utilityScore'] for row in rows))

# 河豚: ultimate damage remains review-only without an action value model; the ATK window is comparable.
puffer, legal, unknown = coverage('PufferElectro', card, party)
rows = [row for row in puffer['effects'] if row['pieces'] == 4]
assert rows[0]['stat'] == 'ATTACK_DMG' and rows[0]['attacks'] == ('ULTIMATE',)
assert not rows[0]['quantifiable'] and rows[1]['triggerActions'] == ('ULTIMATE',)
assert legal == {'PufferElectro:4:1@1'}
assert unknown[0]['reviewOnly'] and '不作负向弃置依据' in unknown[0]['reason']
assert select_window(puffer, 'PufferElectro:4:0@1', legal)['key'] == 'OFF'

# 自由蓝调: buildup resistance is an enemy debuff, never an anomaly-damage bonus.
freedom, legal, unknown = coverage('FreedomBlues', card, party)
row = next(row for row in freedom['effects'] if row['pieces'] == 4)
assert row['stat'] == 'ANOMALY_BUILDUP_RES_DOWN' and row['stat'] != 'ANOMALY_DMG'
assert row['scope'] == 'enemy' and row['sameElement'] and row['nonStacking'] == 'same_element'
assert not legal and unknown[0]['reviewOnly']
assert select_window(freedom, 'ALL', legal)['key'] == 'OFF'

# 炎狱/獠牙: lineup elemental evidence is necessary; the buff still belongs to the wearer and named target.
ice_card = profile('雅', 'ANOMALY', 'ICE', ('猫又', '妮可'))
no_fire = panels(('雅', 'ICE'), ('猫又', 'PHYSICAL'), ('妮可', 'ETHER'))
inferno, legal, unknown = coverage('InfernoMetal', ice_card, no_fire)
assert not legal and unknown
fire_party = panels(('雅', 'ICE'), ('猫又', 'PHYSICAL'), ('11号', 'FIRE'))
fire_card = profile('雅', 'ANOMALY', 'ICE', ('猫又', '11号'))
_, legal, _ = coverage('InfernoMetal', fire_card, fire_party)
assert legal == {'InfernoMetal:4:0@1'}
row = next(row for row in inferno['effects'] if row['pieces'] == 4)
assert row['target'] == 'burning_enemy' and row['hit']
physical_card = profile('雅', 'ANOMALY', 'ICE', ('猫又', '妮可'))
fanged, legal, _ = coverage('FangedMetal', physical_card, no_fire)
assert legal == {'FangedMetal:4:0@1'}
no_physical = panels(('雅', 'ICE'), ('11号', 'FIRE'), ('妮可', 'ETHER'))
no_physical_card = profile('雅', 'ANOMALY', 'ICE', ('11号', '妮可'))
assert not coverage('FangedMetal', no_physical_card, no_physical)[1]
row = next(row for row in fanged['effects'] if row['pieces'] == 4)
assert row['stat'] == 'ALL_DMG' and row['target'] == 'assaulted_enemy'

# 如影: one matching-element hit gives both stats the same stack; split ATK/CRIT stacks are impossible.
shadow, legal, unknown = coverage('ShadowHarmony', card, party)
assert legal == {f'ShadowHarmony:4:0@{count}' for count in (1, 2, 3)} and not unknown
for count in (1, 2, 3):
    window = select_window(shadow, f'ShadowHarmony:4:0@{count}', legal)
    stacked = {row['stat']: row['stacks'] for row in window['effects'] if row.get('stacks')}
    assert stacked == {'ATK_PERCENT': count, 'CRIT_RATE': count}
    assert len(window['triggers']) == 1 and window['triggers'][0]['actions'] == ['AFTER_SHOCK', 'DASH']
blank_element = profile('11号', 'ATTACK', '')
assert not coverage('ShadowHarmony', blank_element, panels(('11号', '')))[1]

# 囚徒: wearer-only Aberration/Freeze; anomaly + disorder damage stays pending without a value model.
notes_card = profile('雅', 'ANOMALY', 'ICE')
notes, legal, unknown = coverage('NotesFromtheChained', notes_card, panels(('雅', 'ICE')))
rows = [row for row in notes['effects'] if row['pieces'] == 4]
assert rows[0]['triggerActions'] == ('ABERRATION',) and rows[0]['refresh']
assert rows[1]['stat'] == 'ANOMALY_DMG' and rows[1]['attacks'] == ('ANOMALY', 'DISORDER')
assert legal == {'NotesFromtheChained:4:0@1'}
assert [row['key'] for row in unknown] == ['NotesFromtheChained:4:1@1'] and unknown[0]['reviewOnly']
fire_notes = next(row for row in coverage('NotesFromtheChained', card, party)[0]['effects']
                  if row['effectKey'] == 'NotesFromtheChained:4:1')
assert fire_notes['active'] is False

# 拂晓行纪: only the static crit damage is element-locked; the EX/ultimate ATK window is not.
sky, legal, _ = coverage('TheSkyAblaze', card, party)
rows = [row for row in sky['effects'] if row['pieces'] == 4]
assert rows[0]['active'] is False and rows[1]['active'] is True
assert rows[1]['triggerActions'] == ('EX_SPECIAL', 'ULTIMATE')
assert legal == {'TheSkyAblaze:4:1@1'}
ether_sky = pair_bonuses('TheSkyAblaze', '', profile('薇薇安', 'ANOMALY', 'ETHER'), WEIGHTS, MAINS)
assert next(row for row in ether_sky['effects'] if row['effectKey'] == 'TheSkyAblaze:4:0')['active'] is True

# 静听: each atomic window names its actual quick-support entrant; nobody else receives the 8%/stack.
astral_card = profile('耀嘉音', 'SUPPORT', 'ETHER', ('11号', '猫又'))
astral_panels = panels(('耀嘉音', 'ETHER'), ('11号', 'FIRE'), ('猫又', 'PHYSICAL'))
astral, legal, unknown = coverage('AstralVoice', astral_card, astral_panels)
assert len(legal) == 9 and not unknown
key = 'AstralVoice:4:0:11号@3'
window = select_window(astral, key, legal)
assert len(window['teamEffects']) == 1 and window['teamEffects'][0]['value'] == 24
effect = window['teamEffects'][0]
assert beneficiary_value(effect, profile('11号', element='FIRE'), WEIGHTS, MAINS)['score'] == 40
for name, element in (('耀嘉音', 'ETHER'), ('猫又', 'PHYSICAL')):
    benefit = beneficiary_value(effect, profile(name, element=element), WEIGHTS, MAINS)
    assert benefit['score'] == 0 and benefit['applicable'] is False
assert len(select_window(astral, 'ALL', legal)['teamEffects']) == 1
print('PASS 9套官方条件：20个可比较原子窗口；河豚终结技伤/自由蓝调抗性/囚徒异常伤3项仅待核')
print('PASS 静听3层仅实际切入者获得40效用；如影攻暴1/2/3层严格绑定；缺模型窗口只能回到OFF')


def account(name):
    return dict(name=name, mindscape_level=0, rank=6,
                potentials=[dict(pos=i + 1, is_unlocked=i < 6) for i in range(6)],
                skills=[dict(type_code=5, level=7)])


def disc(uid, suit, slot):
    return dict(id=uid, set=suit, slot=str(slot), main='hp', level=15, stats={'crit_': 2.4},
                rolls={'crit_': 1, 'hp': 1, 'atk': 1, 'def_': 1})


# A complete saved-card-shaped public simulate() run: real three-agent identities, official panels,
# physical six-slot inventories, joint allocation, team beneficiaries and per-disc window witnesses.
instances = []
specs = [('耀嘉音', 'SUPPORT', 'ETHER', 'AstralVoice', 'SwingJazz'),
         ('11号', 'ATTACK', 'FIRE', 'ShadowHarmony', 'WoodpeckerElectro'),
         ('猫又', 'ATTACK', 'PHYSICAL', 'FangedMetal', 'HormonePunk')]
names = [row[0] for row in specs]
for name, role, element, four, two in specs:
    card = profile(name, role, element, [mate for mate in names if mate != name])
    instances.append(dict(name=name, profile=card, pairs={(four, two): (0, True)},
                          weights=WEIGHTS, mains=MAINS, mainC=name == '11号'))
pieces = {f'{suit}-{slot}': disc(f'{suit}-{slot}', suit, slot)
          for _, _, _, four, two in specs for suit in (four, two) for slot in range(1, 7)}
roster = {name: account(name) for name in names}
full_panels = {name: dict(baseCritRate=5, baseCritDmg=50, baseHP=9117, baseATK=1428, baseDEF=700,
                          baseAnomalyMastery=96, baseImpact=100, baseEnergyRegen=1.2,
                          roleSystem=role, characterElement=element, extraStats={})
               for name, role, element, _, _ in specs}
z = dict(discs=[dict(id=uid) for uid in pieces])
with patch('drive_disc_manager.lineup_stock.card_lineups', return_value=[[instances]]), \
     patch('drive_disc_manager.lineup_stock.pieces_for', return_value=pieces):
    evidence = simulate(z, {'profiles': []}, {}, {}, roster, full_panels, wiki=None, known_owned=[])
assert evidence['suitScoreRevision'] == SUIT_SCORE_REVISION and len(evidence['scenarios']) == 1
scene = evidence['scenarios'][0]
off = next(row for row in scene['suitWindows'] if row['window']['key'] == 'OFF')
combined = next(row for row in scene['suitWindows'] if row['window']['key'] == 'ALL')
assert combined['builds']['耀嘉音']['setWindow']['key'] == 'AstralVoice:4:0:11号@3'
assert combined['builds']['11号']['setWindow']['key'] == 'ShadowHarmony:4:0@3'
assert combined['builds']['猫又']['setWindow']['key'] == 'FangedMetal:4:0@1'
buff = next(row for row in combined['teamBuffs'] if row['teamKey'] == 'AstralVoice:4:0')
assert buff['value'] == 24 and buff['members'] == ['耀嘉音']
positive = [row for row in buff['beneficiaries'] if row['score'] > 0]
assert len(positive) == 1 and positive[0]['member'] == '11号' and positive[0]['score'] == 40
assert combined['sceneValue'] > off['sceneValue']
assert all(any(row['setWindow']['key'] == 'ShadowHarmony:4:0@3'
               for row in evidence['discs'][uid]['lineupWindowSelected'])
           for uid in combined['builds']['11号']['ids'])
print(f"PASS 公开simulate真实卡片：ALL比OFF高{combined['sceneValue'] - off['sceneValue']:.6f}，静听团队分仅11号40，逐盘条件见证已写入")

# An old v4 cache (no wearer metadata) still gets a post-solve UID guard.  A real configured
# Puffer use cannot be discarded merely because ultimate damage has no action-value model;
# a different suit and a window disproved by this lineup remain actionable.
from drive_disc_manager.planner import plan
from drive_disc_manager.salvage_audit import ProtectedDismantle, prepare_batch
from drive_disc_manager.store import defaults, digest, fingerprint


def guard_disc(uid, suit, marked=False):
    from drive_disc_manager.optimizer import STATS
    substats = [dict(key=key, upgrades=count, value=STATS[key][1] * count)
                for key, count in (('hp', 2), ('def', 2), ('pen', 2), ('atk', 3))]
    return dict(id=uid, setKey=suit, slotKey='4', mainStatKey='atk_', mainStatValue=STATS['atk_'][2],
                rarity='S', observedGrade='S', level=15, substats=substats,
                observedValues=dict(main={'atk_': STATS['atk_'][2]},
                                    subs={s['key']: s['value'] for s in substats}),
                lock=False, lockState='unlocked', trash=marked, markState='marked' if marked else 'unmarked',
                location='', ownerState='bag')


guard_z = dict(format='ZOD', version=1, dbVersion=2, source='Zenless Optimizer', exportInventory='old-v4-cache',
               discs=[guard_disc('wrong', 'PufferElectro'), guard_disc('marked', 'PufferElectro', True),
                      guard_disc('unrelated', 'PolarMetal'), guard_disc('no-trigger', 'FreedomBlues')],
               characters=[], wengines=[], audit=dict(game_total=4, exported=4, delta=0))
guard_rules = dict(version='guard', fields={
    'build/11号/sets4': ['PufferElectro'], 'build/11号/slot4': ['ATK%'], 'build/11号/subs': ['CR, CD'],
    **{f'matrix/{suit}/4': ['atk_'] for suit in ('PufferElectro', 'PolarMetal', 'FreedomBlues')},
    **{f'matrix/{suit}/4/known': ['atk_'] for suit in ('PufferElectro', 'PolarMetal', 'FreedomBlues')}})
guard_cfg = dict(defaults(), reserve=0, protect15=False, lineupSimulationMode='exhaustive')
guard_evidence = dict(inventory='old-v4-cache', config=digest([]), rules=digest(guard_rules), mode='exhaustive',
                      discs={d['id']: dict(lineupAssessed=True, lineupSelected=[], lineupWindowSelected=[],
                                           lineupCeilings={}) for d in guard_z['discs']},
                      scenarios=[dict(id=1, teams=[['11号']], builds={}, unknownWindows=[
                          dict(key='PufferElectro:4:0@1', name='终结技', reviewOnly=True,
                               reason='缺少适用于该卡片动作/目标的价值模型，仅待核，不作负向弃置依据'),
                          dict(key='FreedomBlues:4:0@1', name='对应属性异常积蓄抗性', reviewOnly=True,
                               reason='阵容缺少可触发该窗口的 FIRE 属性实物证据')])])
guard_report = plan(guard_z, guard_cfg, guard_rules, {}, known_owned=['11号'], lineup_stock=guard_evidence)
guard_rows = {row['id']: row for row in guard_report['discs']}
assert guard_rows['wrong']['decision'] == '待复核' and not guard_rows['wrong'].get('checkForDiscard')
assert not guard_rows['wrong'].get('outgrown')
assert any('11号 · PufferElectro · 终结技' in note for note in guard_rows['wrong']['review'])
assert guard_rows['marked']['marked'] and guard_rows['marked']['decision'] == '待复核'
assert guard_rows['unrelated']['decision'] == '弃置候选' and not guard_rows['unrelated']['review'], guard_rows['unrelated']
assert guard_rows['no-trigger']['decision'] == '弃置候选', '单场缺触发证据不是全仓保留理由'
try:
    prepare_batch(guard_z, guard_report, {}, 'A及以下')
except ProtectedDismantle as exc:
    assert '停止拆解交接' in str(exc)
else:
    raise AssertionError('缺收益模型的已标盘进入了拆解交接')
unmarked_z = dict(guard_z, discs=[d for d in guard_z['discs'] if d['id'] != 'marked'],
                  audit=dict(game_total=3, exported=3, delta=0))
unmarked_report = dict(guard_report, inventory=digest(unmarked_z),
                       discs=[row for row in guard_report['discs'] if row['id'] != 'marked'])
handoff = prepare_batch(unmarked_z, unmarked_report, {}, 'A及以下', before_marking=True)
assert fingerprint(guard_z['discs'][0]) not in handoff['markCandidates']
assert fingerprint(guard_z['discs'][2]) in handoff['markCandidates']
assert fingerprint(guard_z['discs'][3]) in handoff['markCandidates']
print('PASS 旧v4缓存求解后防护：错误弃置/已标盘转待核并阻断交接；无关盘与无触发盘仍可处理')

# Fresh metadata restricts the guard to a main stat this wearer can actually use.  The same
# agent in a second card may allow another main; union those inputs instead of dropping one.
from drive_disc_manager.lineup_stock import add_review_only_evidence
fresh_rows = [dict(id='usable', set='PufferElectro', slot='4', main='atk_'),
              dict(id='not-main', set='PufferElectro', slot='4', main='hp_')]
fresh_scenes = [dict(id=scene, teams=[['11号']], unknownWindows=[dict(
    key='PufferElectro:4:0@1', name='终结技', suit='PufferElectro', agent='11号', mains={'4': [main]},
    reviewOnly=True, reason='缺少动作价值模型，仅待核，不作负向弃置依据')])
                for scene, main in ((1, 'crit_'), (2, 'atk_'))]
add_review_only_evidence(fresh_rows, fresh_scenes)
assert fresh_rows[0]['lineupReviewOnly'][0]['scenarios'] == [1, 2]
assert 'lineupReviewOnly' not in fresh_rows[1]
print('PASS fresh场景按角色主词条保守关联；不同卡片允许的主词条取并集')
