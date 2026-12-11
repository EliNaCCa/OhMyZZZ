"""Exact +0 opening arithmetic and its preview, whole-lineup, manual and receipt entries."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drive_disc_manager.disc_scoring import opening, opening_evidence, opening_pass
from drive_disc_manager.lineup_daily import _potential
from drive_disc_manager.lineup_trials import Trials
from drive_disc_manager.owned_stock import describe_stock, opening_note, trial_result, use_opening
from drive_disc_manager.reserve_policy import DEFAULT_STATS, development, upgrade_advice

W = dict(crit_=10, crit_dmg_=7, atk_=4)
assert not opening_pass(dict(crit_=1, hp=1), 'atk', '1', W)


def check(rolls, main, slot, weights=W, *, future=False, main_c=False):
    evidence = opening_evidence(rolls, main, slot, weights, future=future, main_c=main_c)
    assert evidence['passes'] == opening_pass(rolls, main, slot, weights, future=future, main_c=main_c)
    assert opening(rolls, main, slot, weights, future=future, main_c=main_c) == (
        evidence['hits'], evidence['score'], evidence['requiredHits'], evidence['requiredScore'])
    assert evidence['requiredHits'] >= evidence['baseRequiredHits']
    assert evidence['requiredScore'] >= evidence['baseRequiredScore']
    assert evidence['requiredHits'] >= evidence['standardRequiredHits']
    assert evidence['requiredScore'] >= evidence['standardRequiredScore']
    assert sum(row['score'] for row in evidence['statScores']) == evidence['score']
    return evidence


# Fixed slots: three lines use ceil(85% of the best two); four use their full sum.
three = check(dict(crit_=1, crit_dmg_=1, def_=1), 'hp', '1', main_c=True)
assert (three['score'], three['requiredScore'], three['hits'], three['requiredHits']) == (17, 15, 2, 2)
assert three['standardRequiredScore'] == 15 and three['baseRequiredScore'] == 14 and three['passes']
assert not check(dict(crit_=1, atk_=1, def_=1), 'hp', '1', main_c=True)['passes']  # 14 < 15
four = check(dict(crit_=1, crit_dmg_=1, hp=1, def_=1), 'hp', '2', main_c=True)
assert (four['score'], four['requiredScore'], four['requiredHits']) == (17, 17, 2) and four['passes']
assert not check(dict(crit_=1, atk_=1, hp=1, def_=1), 'hp', '2', main_c=True)['passes']  # 14 < 17

# Slots 4-6 invert the three/four-line score rules, without relaxing the old profession floor.
assert check(dict(crit_=1, hp=1, def_=1), 'atk_', '4', main_c=True)['passes']
low_three = check(dict(crit_dmg_=1, hp=1, def_=1), 'atk_', '4', main_c=True)
assert (low_three['score'], low_three['requiredScore']) == (7, 10) and not low_three['passes']
assert check(dict(crit_=1, crit_dmg_=1, hp=1, def_=1), 'atk_', '5')['passes']
low_four = check(dict(crit_=1, atk_=1, hp=1, def_=1), 'anomProf', '5')
assert (low_four['score'], low_four['requiredScore']) == (14, 15) and not low_four['passes']

# Main-stat exclusion affects score, hit count, priority and the top-two weights themselves.
excluded = check(dict(crit_=1, crit_dmg_=1, hp=1, def_=1), 'crit_', '1')
assert excluded['legalWeights'] == {'crit_dmg_':7, 'atk_':4}
assert (excluded['score'], excluded['hits'], excluded['requiredScore']) == (7, 1, 11)
assert not excluded['passes'] and excluded['statScores'][0]['weight'] == 0
single = check(dict(crit_=1, hp=1, def_=1, atk=1), 'crit_dmg_', '4', dict(crit_=10, crit_dmg_=7))
assert single['legalWeights'] == {'crit_':10}
assert (single['requiredHits'], single['requiredScore']) == (1, 10) and single['passes']

# A four-liner can satisfy hits and score yet have no line at 70% of the best weight.
no_priority = check(dict(atk_=1, atk=1, pen=1, def_=1), 'hp', '1',
                    dict(crit_=10, atk_=6, atk=6, pen=6))
assert no_priority['hits'] == 3 and no_priority['score'] == 18 and no_priority['requiredScore'] == 16
assert no_priority['priorityStats'] == ['crit_'] and not no_priority['priorityHits'] and not no_priority['passes']

# Monotonic tightening: the previous support/future proportional floors remain when higher.
support = check(dict(crit_=1, crit_dmg_=1, hp=1, def_=1), 'anomProf', '6',
                dict.fromkeys(('crit_', 'crit_dmg_', 'atk_', 'pen'), 10))
assert support['standardRequiredScore'] == 17 and support['baseRequiredScore'] == 20
assert support['requiredScore'] == 20 and '原规 2.0 分/2 条高于新标 1.7 分/2 条' in opening_note('支援', support, '职业默认')
future = check(dict(crit_dmg_=1, atk_=1, def_=1), 'hp', '1', dict(crit_=10, crit_dmg_=9, atk_=9),
               future=True)
assert future['score'] == 18 and future['standardRequiredScore'] == 17
assert future['baseRequiredScore'] == future['requiredScore'] == 19
assert not future['passes'], 'the new 85% rule must not reopen a use rejected by the old future floor'

# The public owned-use helper emits only traceable +0 records, including every visible line's score.
row = dict(level=0, slot='1', main='hp', rolls=dict(crit_=1, crit_dmg_=1, def_=1))
role = dict(label='主C', stats=list(W), weights=W, weightSource='角色', mainC=True)
record = use_opening(row, role)
assert record['label'] == '主C' and record['weightSource'] == '角色'
assert record['level'] == 0 and record['initialRolls'] == row['rolls'] and record['statScores']
try:
    use_opening(dict(row, level=3), role)
except ValueError as exc:
    assert '+0' in str(exc)
else:
    raise AssertionError('reconstructed an opening from a developed disc')

# Independent scoring and later receipt tiers preserve, rather than fabricate, the initial evidence.
floor = [dict(label='主C', stats=list(W), weights=W, minimum=20, perfect=80, full=False,
              mainC=True, weightSource='角色')]
trial = dict(row, review=[], ownedUses={'a':role})
advice, reason = trial_result(trial, floor)
assert advice and not reason and trial['openingUses'][0]['score'] == 17
initial = trial['openingUses']
grown = dict(trial, level=3, upgrade=advice)
next_advice, _ = trial_result(grown, floor)
assert next_advice['target'] == 6 and grown['openingUses'] is initial and next_advice['opening'] == initial[0]
no_history = dict(grown)
no_history.pop('openingUses')
no_history['upgrade'] = {k:v for k, v in advice.items() if k != 'opening'}
next_advice, _ = trial_result(no_history, floor)
assert 'openingUses' not in no_history and 'opening' not in next_advice
# A developed disc is judged by its actual score/ceiling, never retroactively by the +0 gate.
developed = dict(trial, level=3, rolls=dict(crit_=1, atk_=1, hp=1, def_=1), upgrade={})
developed.pop('openingUses')
developed_advice, developed_reason = trial_result(developed, floor)
assert developed_advice and not developed_reason and 'openingUses' not in developed
legacy = dict(trial, openingUses=[])
advice, reason = trial_result(legacy, [dict(label='旧', stats=['crit_'], minimum=5)])
assert advice is None and not reason and '不作弃置依据' in legacy['review'][-1]

# The old manual entry cannot spend merely because two lines passed its former roll-count check.
def manual(rolls):
    return dict(level=0, slot='1', main='hp', rolls=rolls, development=development(0, rolls),
                marked=False, review=[], recommendations=['适合主C'], roleStats={'主C':list(W)},
                roleWeights={'主C':W}, roleWeightSources={'主C':'角色'})
limits = {'通用':(-1, 1, DEFAULT_STATS)}
assert upgrade_advice(manual(dict(crit_=1, atk_=1, hp=1, def_=1)), limits) is None
manual_advice = upgrade_advice(manual(dict(crit_=1, crit_dmg_=1, hp=1, def_=1)), limits)
assert manual_advice and manual_advice['opening']['passes'] and manual_advice['weightSource'] == '角色'

# Daily preview/coverage use the identical gate; exhaustive Trials rejects before any roll search.
piece = dict(id='x', set='A', slot='1', main='hp', level=0, rolls=dict(crit_=1, atk_=1, def_=1))
bound, points, qualifies, detail = _potential(piece, W, True, evidence=True)
assert not qualifies and detail['requiredScore'] == 15
assert _potential(piece, W, True)[2] is False
rows = {'x':dict(lineupCeilings={})}
roles = {'a':dict(name='主C', eligible=['x'], weights=W, weightSource='角色', mainC=True, rina=False,
                  pairs={('A','B'):dict(priority=0, reserve=True, goals=[])})}
trials = Trials({'x':piece}, roles, rows, only_uid='x')
assert not trials.options['a'] and rows['x']['lineupOpening']['主C']['requiredScore'] == 15
piece['rolls'] = dict(crit_=1, crit_dmg_=1, def_=1)
rows = {'x':dict(lineupCeilings={})}
trials = Trials({'x':piece}, roles, rows, only_uid='x')
assert trials.options['a'] == ['x'] and rows['x']['lineupOpening']['主C']['passes']

# Future-only protection produces its own evidence and never a material-spending upgrade.
future_row = dict(set='Common', slot='1', main='hp', level=0, rolls=dict(crit_=1, crit_dmg_=1, def_=1),
                  recommendations=[], review=[], explanation=[])
agent = dict(key='future', label='未来')
found = dict(weights=dict.fromkeys(('crit_', 'crit_dmg_'), 10), source='角色')
describe_stock(future_row, [], {'common':[(agent, None, {}, None, None, None, found)]})
assert future_row['embryoScore'] > 0 and future_row['futureOpeningUses'][0]['passes']
assert 'upgrade' not in future_row and 'openingUses' not in future_row

print('PASS opening: exact 3/4-line thresholds, main/priority/single-stat rules, monotonic old floors, '
      'traceable evidence, future protection, daily/exhaustive/manual/receipt gates')
