"""Offline checks for one disc's +15 potential in a whole simultaneous lineup. No game window or account required."""
from collections import Counter
from itertools import combinations_with_replacement
from math import isclose
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.lineup_solver import Allocator, scene_value
from drive_disc_manager.lineup_trials import Trials, roll_paths
from drive_disc_manager.optimizer import STATS

MAINS = {'1': 'hp', '2': 'atk', '3': 'def', '4': 'anomProf', '5': 'pen_', '6': 'impact'}


def disc(uid, slot, suit, rolls, level=15):
    main = MAINS[str(slot)]
    return dict(id=uid, slot=str(slot), main=main, level=level, rolls=dict(rolls), set=suit,
                stats={main: STATS[main][2], **{k: STATS[k][1] * n for k, n in rolls.items()}})


def plan(**extra):
    return dict(dict(priority=0, reserve=True, goals=[]), **extra)


def role(name, pieces, weights, pairs, **extra):
    return dict(dict(name=name, eligible=[p['id'] for p in pieces], weights=weights, mainC=False, rina=False,
                     pairs={pair: plan(**option) for pair, option in pairs.items()}), **extra)


def assess(pieces, roles, target, expected, scenarios=(17, 18)):
    """`expected`: the strict gain the target must reach in every scenario, or 0 when it can never enter."""
    pool = {p['id']: p for p in pieces}
    keys = tuple(roles)
    allocator = Allocator(pool, roles)
    builds = allocator.allocate(keys)
    rows = {uid: dict(lineupCeilings={}) for uid in pool}
    trials = Trials(pool, roles, rows, allocator=allocator, only_uid=target)
    for index in scenarios:
        trials.assess(index, builds, keys)
    trial = rows[target].get('lineupTrial')
    assert bool(trial) == bool(expected), (expected, builds, trial)
    if not trial:
        return
    assert [case['scenarios'] for case in rows[target]['lineupTrialCases']] == [list(scenarios)]
    assert isclose(trial['gain'], expected), trial
    assert isclose(trial['sceneValue'] - trial['baselineValue'], trial['gain'])
    ids = [uid for build in trial['assignment'].values() for uid in build['ids']]
    assert len(set(ids)) == len(ids) and ids.count(target) == 1
    for build in trial['assignment'].values():
        assert Counter(pool[uid]['set'] for uid in build['ids']) == {build['four']: 4, build['two']: 2}
        assert [pool[uid]['slot'] for uid in build['ids']] == list('123456')
    return trial


NORMAL = dict(crit_=2, atk_=2, def_=3, crit_dmg_=2)

# Only another 4+2 lets the disc in: its set must become the two-piece, and the four-piece moves one slot.
pieces = [disc(str(slot), slot, 'A' if slot <= 4 else 'B', NORMAL) for slot in range(1, 7)]
pieces += [disc('c1', 1, 'C', dict(crit_=1, atk_=1, def_=1, crit_dmg_=1), 0), disc('a5', 5, 'A', NORMAL),
           disc('c6', 6, 'C', NORMAL)]
roles = {'a': role('a', pieces, {'crit_': 10}, {('A', 'B'): {}, ('A', 'C'): {}})}
trial = assess(pieces, roles, 'c1', 40)
assert roles['a']['pairs'][('A', 'B')] and trial['two'] == 'C' and 'a5' in trial['ids']
print('PASS 只有改换 4+2 套装并挪动四件套孔位才能入选的盘入选，整场价值严格提高 40')

# Only an exchange with a teammate lets the disc in: the teammate takes the disc the trial displaces.
pieces = [disc(f'{slot}{name}', slot, 'A' if slot <= 3 else 'B', NORMAL) for name in 'pq' for slot in (1, 2, 3, 5, 6)]
pieces += [disc('alpha', 4, 'A', dict(crit_=4, atk_=3, def_=1, hp_=1)),
           disc('beta', 4, 'A', dict(crit_dmg_=3, atk_=1, def_=4, hp_=1)),
           disc('trial', 4, 'A', {'crit_': 1, 'def_': 2, 'hp_': 3, 'def': 1}, 9)]
shared = {'p': ('trial', {'crit_': 10}), 'q': ('beta', {'atk_': 10})}
roles = {name: role(name, [p for p in pieces if p['id'].endswith(name) or p['id'] in ('alpha', other)],
                    weights, {('A', 'B'): {}}) for name, (other, weights) in shared.items()}
trial = assess(pieces, roles, 'trial', 10)
assert trial['agent'] == 'p' and trial['ids'][3] == 'trial'
assert trial['assignment']['q']['ids'][3] == 'alpha' and trial['replaces'] == 'alpha'
print('PASS 只有把换下的实物让给同场队友才能入选的盘入选，见证含队友改后的六盘，整场价值严格提高 10')

# A disc whose best +15 roll is still below the equipped one, for its owner and for every teammate, never enters.
pieces = [disc(f'{slot}p', slot, 'A' if slot <= 3 else 'B', NORMAL) for slot in (1, 2, 3, 5, 6)]
pieces += [disc(f'{slot}q', slot, 'A' if slot <= 3 else 'B', NORMAL) for slot in (1, 2, 3, 5, 6)]
pieces += [disc('perfect', 4, 'A', dict(crit_=6, atk_=1, def_=1, hp_=1)), disc('solid', 4, 'A', dict(atk_=6, crit_=1, def_=1, hp_=1)),
           disc('weak', 4, 'A', dict(hp_=1, def_=1, atk_=1), 0)]
roles = {'p': role('p', [p for p in pieces if p['id'].endswith('p') or p['id'] in ('perfect', 'weak')], {'crit_': 10}, {('A', 'B'): {}}),
         'q': role('q', [p for p in pieces if p['id'].endswith('q') or p['id'] in ('perfect', 'solid', 'weak')], {'atk_': 10}, {('A', 'B'): {}})}
rows = {p['id']: dict(lineupCeilings={}) for p in pieces}
pool = {p['id']: p for p in pieces}
allocator = Allocator(pool, roles)
builds = allocator.allocate(tuple(roles))
assert builds['p']['ids'][3] == 'perfect' and builds['q']['ids'][3] == 'solid'
Trials(pool, roles, rows, allocator=allocator, only_uid='weak').assess(17, builds, tuple(roles))
assert rows['weak']['lineupCeilings'] == {'p': 50, 'q': 50} and 'lineupTrial' not in rows['weak']
print('PASS 升满上界仍低于现用盘、让给队友也不如其现用盘的盘不入选')
# Reaching exactly the teammate's equipped score is not a strict win either.
pieces.append(disc('twin', 4, 'A', dict(crit_=1, atk_=5, def_=1, hp_=1), 12))
roles['p']['eligible'].append('twin')
roles['q']['eligible'].append('twin')
assess(pieces, roles, 'twin', 0)
print('PASS 升满只能追平队友现用盘的盘不入选')

# Every realizable +15 outcome is covered by a kept path on the utility axis and on every panel axis.
weights, goal = {'atk_': 10}, dict(primary=True, target=60, weights={'crit_': 1, 'crit_dmg_': 0.1})
disc_ = dict(id='trial', set='A', slot='1', main='hp', level=0, rolls=dict(crit_=1, def_=1, atk_=1))
paths = list(roll_paths(disc_, weights, [goal]))
front = [(sum(n * weights.get(k, 0) for k, n in p['rolls'].items()),
          sum(p['stats'].get(k, 0) * w for k, w in goal['weights'].items())) for p in paths]
assert all(len(p['rolls']) == 4 and sum(p['rolls'].values()) == 8 and set(disc_['rolls']) <= set(p['rolls']) for p in paths)
checked = 0
for reveal, (_, step, _) in STATS.items():
    if not step or reveal in disc_['rolls'] or reveal == disc_['main']:
        continue
    start = dict(disc_['rolls'], **{reveal: 1})
    for upgrades in combinations_with_replacement(start, 4):
        count = start.copy()
        for stat in upgrades:
            count[stat] += 1
        utility = sum(n * weights.get(k, 0) for k, n in count.items())
        panel = sum(count.get(k, 0) * STATS[k][1] * w for k, w in goal['weights'].items())
        assert any(q >= utility and v + 1e-10 >= panel for q, v in front)
        checked += 1
print(f'PASS 三词条胚子的 {checked} 种合法升满结果，在单盘分和面板轴上都被保留路径覆盖')

# Windows are compared against their own optimum: a threshold met only by one roll keeps that roll even at zero weight.
def window_case(key, active):
    pieces = [disc(str(slot), slot, 'A' if slot < 5 else 'B', dict(atk_=3, def_=2, hp_=2, crit_dmg_=2)) for slot in range(1, 7)]
    pieces.append(disc('t', 2, 'A', dict(crit_=1, def_=3, hp_=2, crit_dmg_=2), 12))
    threshold = dict(kind='suit_window', label='暴击', base=0, target=4.8, weights={'crit_': 1}, primary=False)
    roles = {'w': role('w', pieces, {'atk_': 10}, {('A', 'B'): dict(
        requirements=[threshold] if active else [], setScore=30 if active else 0, setWindow=dict(key=key, name=key))})}
    rows = {p['id']: dict(lineupCeilings={}) for p in pieces}
    pool = {p['id']: p for p in pieces}
    allocator = Allocator(pool, roles)
    builds = allocator.allocate(('w',))
    Trials(pool, roles, rows, allocator=allocator, only_uid='t').assess(17, builds, ('w',), window=dict(key=key, name=key))
    return rows['t'].get('lineupTrial')


assert window_case('OFF', False) is None
trial = window_case('stun', True)
assert trial['setWindow']['key'] == 'stun' and trial['rolls']['crit_'] == 2 and trial['goals'][-1]['value'] == 4.8
assert trial['window']['key'] == 'stun' and trial['gain'] > 0
print('PASS 未触发窗口不入选、同一触发窗口内严格胜出的盘入选，零权重词条为窗口门槛保留')


# Team passives: the wearer under the threshold is neither source nor beneficiary; once the trial meets it, both gain.
def stock(tag, slots, crit):
    return [disc(f'{tag}{slot}{suit}', slot, suit, dict(atk_=2, hp_=1, def_=1, **({'crit_': crit} if crit else {})))
            for suit in 'AB' for slot in slots]


def wearer(name, pieces, passive, requirements=()):
    weights = {'atk_': 10, 'hp_': 10}
    return dict(name=name, profile=dict(request=dict(characterName=name, roleSystem='ATTACK', characterElement='FIRE')),
                mains={slot: [MAINS[slot]] for slot in '123456'}, teamId='T', weights=weights, utilityWeights=weights,
                mainC=False, rina=False, eligible=[p['id'] for p in pieces],
                pairs={('A', 'B'): plan(requirements=list(requirements), teamEffects=[
                    dict(effectKey='up', teamKey='atk', source='A', member=name, stat='ATK_PERCENT', value=passive,
                         unit='%', window='w', scope='team')] if passive else [])})


threshold = dict(label='暴击', kind='suit_window', member='a', base=0, target=4.8, weights={'crit_': 1},
                 window='w', primary=False, cap=False, buffs=[], source='A')
pieces = stock('a', (1, 3, 4, 5, 6), 0) + stock('b', (1, 2, 3, 4, 5, 6), 1)
pieces.append(disc('t', 2, 'A', dict(crit_=1, atk_=1, hp_=1, def_=1), 12))
pool = {p['id']: p for p in pieces}
for members, expected in ((('a', 'b'), 80), (('a',), 40)):
    roles = {}
    for name in members:
        owned = [p for p in pieces if p['id'].startswith(name) or p['id'] == 't']
        roles[name] = wearer(name, owned, 12 if name == 'a' else 6, [threshold] if name == 'a' else ())
    allocator = Allocator(pool, roles)
    builds = allocator.allocate(tuple(roles))
    rows = {uid: dict(lineupCeilings={}) for uid in pool}
    Trials(pool, roles, rows, allocator=allocator, only_uid='t').assess(17, builds, tuple(roles))
    trial = rows['t']['lineupTrial']
    buff = trial['teamBuffs'][0]
    assert buff['value'] == 12 and buff['score'] == expected
    assert sorted(row['member'] for row in buff['beneficiaries']) == sorted(members)
    assert isclose(trial['gain'], trial['sceneValue'] - trial['baselineValue']) and trial['gain'] > 0
    grown = dict(pool['t'], level=15, rolls=trial['rolls'])
    grown['stats'] = dict(grown['stats'], crit_=4.8)
    after = dict(pool)
    after['t'] = grown
    assert isclose(scene_value(roles, trial['assignment'], after), trial['sceneValue'])
print('PASS 窗口门槛未达的佩戴者不是套装收益来源；试强化达标后按同队实际受益人计入，整场价值与见证一致')
