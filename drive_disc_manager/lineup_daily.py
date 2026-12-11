"""Read-only, bounded 4+2 allocation and positive enhancement evidence for daily stock."""
from collections import ChainMap, defaultdict
from dataclasses import dataclass
from itertools import combinations

from .disc_scoring import ceiling, opening_evidence, opening_pass, score
from .lineup_cards import DAILY_SCENARIO_REVISION, card_lineups, daily_scenarios
from .lineup_solver import PROGRESS, build_value, measures, quality, scene_value, team_benefits, total
from .lineup_stock import (_legal_windows, _replay_selections, _role_for, add_review_only_evidence,
                           pieces_for, resolve_shares)
from .lineup_trials import TRIAL_REVISION
from .optimizer import STATS
from .store import digest, observed_agents
from .suit_bonuses import SUIT_SCORE_REVISION, materialize_window, select_window

DAILY_REVISION = 'bounded-4+2-opening-weight-v4'
_TWO_SLOTS = tuple(combinations(range(6), 2))
_TRIALS_PER_SLOT = 3
_EPS = 1e-7


@dataclass
class _Prepared:
    roles: dict
    rankings: dict
    trials: dict
    unknown: list


def _build(pair, option, ids, pieces):
    picked = [pieces[i] for i in ids]
    thresholds = measures(option['requirements'], picked)
    if any(g['value'] + 1e-6 < g['target'] for g in thresholds):
        return None
    return dict(four=pair[0], two=pair[1], ids=list(ids), goals=measures(option['goals'], picked) + thresholds,
                setWindow=option['setWindow'])


def _potential(piece, weights, main_c, *, evidence=False):
    bound = ceiling(piece['level'], piece['rolls'], piece['main'], weights)
    points = score(piece['rolls'], weights)
    if piece['level'] > 0:
        return bound, points, True, None
    if evidence:
        detail = opening_evidence(piece['rolls'], piece['main'], piece['slot'], weights, main_c=main_c)
        return bound, points, detail['passes'], detail
    qualifies = opening_pass(piece['rolls'], piece['main'], piece['slot'], weights, main_c=main_c)
    return bound, points, qualifies, None


def _add_coverage(rows, cards, pieces, represented):
    """Inspect every legal native lineup's role/plan/main eligibility, without allocating its field.

    One agent can have both represented and unrepresented uses. Keep those sets independent.
    Merge equal scoring uses before touching the inventory, including across different teammates.
    """
    by_suit = defaultdict(dict)
    for card in cards:
        for team in card:
            for role in team:
                name = role['name']
                weights = role['weights']
                mains = tuple(frozenset(role['mains'][slot]) for slot in '456')
                key = name, tuple(sorted(weights.items())), role['mainC'], mains, id(role) in represented
                for pair, (_, reserve) in role['pairs'].items():
                    for suit in pair:
                        by_suit[suit][key] = reserve or by_suit[suit].get(key, False)
    uses = {suit:[(name, dict(weights), main_c, mains, covered, reserve)
                  for (name, weights, main_c, mains, covered), reserve in plans.items()]
            for suit, plans in by_suit.items()}
    for uid, piece in pieces.items():
        covered, omitted, potential = set(), set(), {}
        slot = int(piece['slot'])
        for name, weights, main_c, mains, in_field, reserve in uses.get(piece['set'], ()):
            if slot >= 4 and piece['main'] not in mains[slot-4]:
                continue
            (covered if in_field else omitted).add(name)
            if reserve:
                bound, _, qualifies, _ = _potential(piece, weights, main_c)
                if qualifies:
                    potential[name] = max(bound, potential.get(name, 0))
        rows[uid]['lineupCoverage'] = dict(set=piece['set'], agents=sorted(covered | omitted),
                                           represented=sorted(covered), unrepresented=sorted(omitted),
                                           potential=potential)


def _prepare(instance, card_id, roster, panels, by_suit, rows, only_uid):
    role = _role_for(instance, card_id, roster, panels)
    name = role['name']
    allowed_suits = {s for pair in role['pairs'] for s in pair}
    reserve_suits = {s for pair, opt in role['pairs'].items() if opt['reserve'] for s in pair}
    groups, trials = defaultdict(list), defaultdict(list)
    for suit in allowed_suits:
        for piece in by_suit[suit]:
            slot, main, uid = piece['slot'], piece['main'], piece['id']
            if slot in '456' and main not in role['mains'][slot]:
                continue
            groups[suit, slot].append(piece)
            if (suit not in reserve_suits or piece['level'] == 15 or
                    (only_uid is not None and only_uid != uid)):
                continue
            bound, points, qualifies, opening = _potential(piece, role['weights'], role['mainC'], evidence=True)
            bounds = rows[uid]['lineupCeilings']
            bounds[name] = max(bounds.get(name, 0), bound)
            if opening is not None:
                rows[uid].setdefault('lineupOpening', {})[name] = dict(
                    label=name, weightSource=role.get('weightSource') or '角色规则（未标注）', level=0,
                    initialRolls=dict(piece['rolls']), **opening)
            if qualifies:
                trials[suit, slot].append((bound, points, piece))
    for group, candidates in trials.items():
        candidates.sort(key=lambda item: (-item[0], -item[1], str(item[2]['id'])))
        trials[group] = [p for _, _, p in candidates]

    allowed_by_pair, missing = {}, {}
    for pair, option in role['pairs'].items():
        allowed, unknown = _legal_windows(option, instance['profile'], panels)
        allowed_by_pair[pair] = allowed
        for item in unknown:
            missing[pair[0], item['key']] = dict(item, suit=pair[0], agent=name, mains=role['mains'])
    variants = set().union(*allowed_by_pair.values())
    roles, rankings, by_axes = {'OFF':role}, {}, {}
    materialized, by_windows = {}, {}
    for variant in sorted(variants | {'ALL'}) if variants else ():
        options = {}
        for pair, option in role['pairs'].items():
            allowed = allowed_by_pair[pair]
            if not allowed or (variant != 'ALL' and variant not in allowed):
                options[pair] = option
                continue
            chosen = select_window(option['suitBonuses'], variant, allowed)
            key = pair, chosen['key']
            if key not in materialized:
                on = materialize_window(chosen, option['suitBonuses'], option['goals'], panels[name])
                if on['unknown']:
                    missing[pair[0], chosen['key']] = dict(key=chosen['key'], suit=pair[0], agent=name,
                        reason='；'.join(on['unknown']), reviewOnly=True)
                    materialized[key] = None
                else:
                    materialized[key] = dict(option, **on)
            if materialized[key] is not None:
                options[pair] = materialized[key]
        identity = tuple((pair, id(opt)) for pair, opt in options.items())
        if identity not in by_windows:
            by_windows[identity] = dict(role, pairs=options)
        roles[variant] = by_windows[identity]
    for key, member in roles.items():
        axes = {tuple(sorted(g['weights'].items())):g['target'] for opt in member['pairs'].values()
                for g in (*opt['goals'], *opt['requirements']) if g.get('target') and g['base'] is not None
                and (g.get('primary', True) or g['kind'] == 'suit_window')}
        identity = tuple(sorted(axes.items()))
        if identity not in by_axes:
            by_axes[identity] = _rank_groups(role, groups, axes)
        rankings[key] = by_axes[identity]
    return _Prepared(roles, rankings, trials, list(missing.values()))


def _rank_groups(role, groups, axes):
    # Two proposals per set/slot: raw utility and utility with progress toward the active panel gates.
    # The objective and hard thresholds are always evaluated on the complete six physical pieces.
    gradient = defaultdict(float)
    for axis, target in axes.items():
        for stat, weight in axis:
            gradient[stat] += PROGRESS * weight / (target * len(axes))
    ranked = {}
    for group, items in groups.items():
        scored = []
        for piece in items:
            q = quality(piece, role['utilityWeights']) + 20 * (role['rina'] and piece['slot'] == '5' and piece['main'] == 'pen_')
            scored.append((q, q + total(piece['stats'], gradient), piece['id']))
        ranked[group] = tuple([i for _, _, i in sorted(scored, key=lambda v: (-v[index], str(v[2])))]
                              for index in range(2 if axes else 1))
    return ranked


def _best_pair(pair, option, role, pieces, fours, twos):
    winner, best = None, float('-inf')
    for positions in _TWO_SLOTS:
        slots = [twos[s] if s in positions else fours[s] for s in range(6)]
        if not all(slots):
            continue
        for ids in dict.fromkeys(zip(*slots)):
            if None in ids:
                continue
            candidate = _build(pair, option, ids, pieces)
            if candidate is not None and (value := build_value(role, candidate, pieces)) > best + _EPS:
                best, winner = value, candidate
    return best, winner


def _choose(name, roles, ranked, pieces, builds, occupied, pair_cache):
    role = roles[name]
    available = {group:tuple(next((i for i in order if i not in occupied), None) for order in orders)
                 for group, orders in ranked.items()}
    # Team passives depend on the set pair and actual party, not the six physical IDs within the pair.
    best_value, winner = float('-inf'), None
    team = {k:b for k, b in builds.items() if k != name and roles[k]['teamId'] == role['teamId']}
    for pair, option in role['pairs'].items():
        if pair[0] == pair[1]:
            continue
        fours, twos = (tuple(available.get((suit, slot), ()) for slot in '123456') for suit in pair)
        key = id(option), fours, twos
        if key not in pair_cache:
            pair_cache[key] = _best_pair(pair, option, role, pieces, fours, twos)
        value, candidate = pair_cache[key]
        if candidate is not None:
            team[name] = dict(four=pair[0], two=pair[1])
            value += sum(row['score'] for row in team_benefits(roles, team))
            if value > best_value + _EPS:
                best_value, winner = value, candidate
    return winner


def _allocate(roles, ranked, pieces, pair_cache):
    # Reserving first for a scarce role can free an entire build. Try both allocation orders.
    best_value, best = -1, {}
    order = sorted(roles, key=lambda name: (len(ranked[name]), len(roles[name]['pairs'])))
    for sequence in (order, reversed(order)):
        held, builds = set(), {}
        for name in sequence:
            b = _choose(name, roles, ranked[name], pieces, builds, held, pair_cache)
            if b:
                builds[name] = b
                held.update(b['ids'])
        value = scene_value(roles, builds, pieces)
        if value > best_value:
            best_value, best = value, builds
    # One local refit with the actual party present accounts for passive overlap/beneficiaries.
    held = {i for b in best.values() for i in b['ids']}
    for name in order:
        old = best.get(name)
        if old:
            held.difference_update(old['ids'])
        new = _choose(name, roles, ranked[name], pieces, best, held, pair_cache)
        if new:
            attempt = dict(best, **{name:new})
            value = scene_value(roles, attempt, pieces)
            if value > best_value + _EPS:
                best_value, best = value, attempt
        if name in best:
            held.update(best[name]['ids'])
    # Single-slot exchanges preserve both 4+2 plans. Recheck each wearer's mains and window threshold.
    for left, right in combinations(best, 2):
        for slot in range(6):
            a, b = best[left], best[right]
            i, j = a['ids'][slot], b['ids'][slot]
            if pieces[i]['set'] != pieces[j]['set']:
                continue
            if slot >= 3 and (pieces[i]['main'] not in roles[right]['mains'][str(slot+1)] or
                              pieces[j]['main'] not in roles[left]['mains'][str(slot+1)]):
                continue
            attempt = dict(best)
            for name, old, uid in ((left, a, j), (right, b, i)):
                ids = old['ids'].copy()
                ids[slot] = uid
                pair = old['four'], old['two']
                new = _build(pair, roles[name]['pairs'][pair], ids, pieces)
                if new is None:
                    break
                attempt[name] = new
            else:
                value = scene_value(roles, attempt, pieces)
                if value > best_value + _EPS:
                    best_value, best = value, attempt
    return best, best_value


def _grown(piece, weights):
    """One realizable +15 outcome: reveal one legal line first, then upgrade the strongest visible line."""
    rolls = piece['rolls'].copy()
    events = 5 - piece['level']//3
    if len(rolls) == 3:
        reveal = max((k for k, (_, step, _) in STATS.items() if step and k != piece['main'] and k not in rolls),
                     key=lambda k: weights.get(k, 0))
        rolls[reveal] = 1
        events -= 1
    rolls[max(rolls, key=lambda k: weights.get(k, 0))] += events
    stats = {k:round(STATS[k][1] * n, 6) for k, n in rolls.items()}
    stats[piece['main']] = STATS[piece['main']][2]
    return dict(piece, level=15, rolls=rolls, stats=stats)


def _witnesses(index, window, roles, builds, pools, pieces, rows, baseline, buffs, attempted):
    held = {i for b in builds.values() for i in b['ids']}
    for name, old in builds.items():
        pair = old['four'], old['two']
        role = roles[name]
        option = role['pairs'][pair]
        if not option['reserve']:
            continue
        for slot, incumbent in enumerate(old['ids']):
            group = pieces[incumbent]['set'], str(slot+1)
            count = 0
            for piece in pools[name].get(group, ()):
                uid = piece['id']
                if 'lineupTrial' in rows[uid] or (uid != incumbent and uid in held):
                    continue
                count += 1
                if count > _TRIALS_PER_SLOT:
                    break
                # An in-place change leaves team passives and the other agents' scores identical.
                signature = id(option), tuple(old['ids']), uid
                if signature in attempted:
                    continue
                attempted.add(signature)
                ids = old['ids'].copy()
                ids[slot] = uid
                grown = _grown(piece, role['weights'])
                projected = ChainMap({uid:grown}, pieces)
                after = _build(pair, option, ids, projected)
                if after is None:
                    continue
                assignment = builds | {name:after}
                value = scene_value(roles, assignment, projected)
                if value > baseline + _EPS:
                    opening = rows[uid].get('lineupOpening', {}).get(name) if piece['level'] == 0 else None
                    rows[uid]['lineupTrial'] = dict(after, scenario=index, agent=name, rolls=grown['rolls'],
                        ceiling=rows[uid]['lineupCeilings'][name], gain=value-baseline, window=window,
                        baselineValue=baseline, sceneValue=value, teamBuffs=buffs, replaces=incumbent,
                        assignment=assignment, **({'opening':opening} if opening is not None else {}))


def simulate_daily(z, cfg, rules, names, roster, panels, *, wiki, known_owned, only_uid=None,
                   witness=None, card_cache=None):
    if card_cache is None:
        cards = card_lineups(cfg, z, rules, names, roster, wiki, known_owned)
    else:
        # Reuse only card inputs across enhancement tiers. Rankings and scores use the new inventory.
        signature = digest([cfg, rules, names, roster, wiki, sorted(known_owned), sorted(observed_agents(z))])
        if card_cache.get('signature') != signature:
            cards = card_lineups(cfg, z, rules, names, roster, wiki, known_owned)
            card_cache.update(signature=signature, cards=cards)
        else:
            cards = card_cache['cards']
    pieces = pieces_for(z, names)
    by_suit = defaultdict(list)
    rows = {d['id']:dict(lineupSelected=[], lineupWindowSelected=[], lineupCeilings={},
                         lineupAssessed=False, lineupMode='daily')
            for d in z['discs']}
    for uid, piece in pieces.items():
        rows[uid]['lineupOrigin'] = dict(uid=uid, level=piece['level'], rolls=piece['rolls'])
        by_suit[piece['set']].append(piece)
    card_ids = {id(team):index for index, card in enumerate(cards) for team in card}
    prepared, scenes, pair_cache, attempted = {}, [], {}, set()
    fields = list(enumerate(daily_scenarios(cards, cfg), 1))
    hint = witness if only_uid is not None and witness else {}
    if hint:
        fields.sort(key=lambda item:item[0] != hint.get('scenario'))
    for index, field in fields:
        data = {}
        for team in field:
            for instance in team:
                key = id(instance)
                if key not in prepared:
                    prepared[key] = _prepare(instance, card_ids[id(team)], roster, panels, by_suit, rows, only_uid)
                data[instance['name']] = prepared[key]
        unknown = [w for entry in data.values() for w in entry.unknown]
        pools = {name:entry.trials for name, entry in data.items()}
        windows = []
        variants = sorted(set().union(*(entry.roles for entry in data.values())),
                          key=lambda k: (k != 'OFF', k != 'ALL', k))
        if index == hint.get('scenario'):
            first = (hint.get('window') or {}).get('key')
            variants.sort(key=lambda key:key != first)
        baselines = {}
        for variant in variants:
            roles = {name:entry.roles.get(variant, entry.roles['OFF']) for name, entry in data.items()}
            rankings = {name:entry.rankings.get(variant, entry.rankings['OFF']) for name, entry in data.items()}
            identity = tuple(id(role) for role in roles.values())
            if identity not in baselines:
                baselines[identity] = _allocate(roles, rankings, pieces, pair_cache)
            builds, score = baselines[identity]
            buffs = team_benefits(roles, builds)
            named, conditions, triggers = {}, [], []
            for name, b in builds.items():
                opt = roles[name]['pairs'][b['four'], b['two']]
                named[name] = dict(b, goals=[dict(g) for g in b['goals']],
                    setScore=opt['setScore'], suitEffects=opt['suitEffects'], teamEffects=opt['teamEffects'],
                    windowConditions=opt['windowConditions'], windowTriggers=opt['windowTriggers'],
                    requirements=[g for g in b['goals'] if g['kind'] == 'suit_window'],
                    teamBuffs=[r for r in buffs if name in r['members']])
                conditions.extend(opt['windowConditions'])
                triggers.extend(opt['windowTriggers'])
            resolve_shares(named)
            window = dict(key=variant, name={'OFF':'未触发', 'ALL':'全部合法同时触发'}.get(variant, variant),
                          conditions=list(dict.fromkeys(conditions)), triggers=triggers)
            windows.append(dict(window=window, builds=named, teamBuffs=buffs, baselineValue=score, sceneValue=score))
            _witnesses(index, window, roles, builds, pools, pieces, rows, score, buffs, attempted)
            if only_uid is not None and ('lineupTrial' in rows[only_uid] or
                    (pieces.get(only_uid, {}).get('level') == 15 and any(only_uid in b['ids'] for b in builds.values()))):
                break
        off = next((w for w in windows if w['window']['key'] == 'OFF'), windows[0])
        scene = dict(id=index, teams=[[i['name'] for i in team] for team in field], builds=off['builds'],
                     suitWindows=windows, unknownWindows=unknown)
        scenes.append(scene)
        _replay_selections(rows, scene)
        if only_uid is not None and (rows[only_uid].get('lineupTrial') or
                (pieces.get(only_uid, {}).get('level') == 15 and rows[only_uid]['lineupSelected'])):
            break
    represented = {id(role) for _, field in fields for team in field for role in team}
    coverage_pieces = pieces if only_uid is None else {uid:pieces[uid] for uid in (only_uid,) if uid in pieces}
    _add_coverage(rows, cards, coverage_pieces, represented)
    for disc in z['discs']:
        if disc['id'] not in pieces:
            rows[disc['id']]['lineupCoverage'] = dict(set=disc['setKey'], agents=[], represented=[],
                                                     unrepresented=[], potential={})
    add_review_only_evidence(rows, scenes, pieces=pieces)
    return dict(mode='daily', partial=only_uid is not None, dailyRevision=DAILY_REVISION, scenarioRevision=DAILY_SCENARIO_REVISION,
                inventory=digest(z), config=digest(cfg['profiles']), rules=digest(rules),
                suitScoreRevision=SUIT_SCORE_REVISION, trialRevision=TRIAL_REVISION, discs=rows, scenarios=scenes)
