"""Read saved account files and print a dry-run weighted drive-disc plan as JSON."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import game_data
from drive_disc_manager.challenge import DAMAGE_ROLES
from drive_disc_manager.roster import agent_id, roster_catalog
from drive_disc_manager.store import config, equipment_names, equipment_keys, equipment_key, read
from scripts.stock_demo_scoring import ceiling, matrix_votes, opening_quality, profession_weights, role_rules, score


def solve(roles, finished, floor, votes):
    """Maximize filled eligible slots, then score, within one same-session lineup."""
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix

    costs, row_ids, col_ids, values, upper, lower = [], [], [], [], [], []
    edges = []

    chosen_layouts = {}

    def variable(cost=0):
        costs.append(cost)
        return len(costs) - 1

    def constraint(terms, hi, lo=-np.inf):
        for index, coefficient in terms:
            row_ids.append(len(upper))
            col_ids.append(index)
            values.append(coefficient)
        upper.append(hi)
        lower.append(lo)

    by_disc = defaultdict(list)
    score_weight = len(roles) * 6 * 99 + 1
    max_score = max((score(d, r['weights']) for d in finished for r in roles), default=0)
    coverage_weight = len(roles) * 6 * (score_weight * max_score + 99) + 1
    for role in roles:
        if not role['weights'] or any(not role['mains'].get(slot) for slot in '456'):
            continue
        sets4, sets2 = role['sets4'], role['sets2']
        if not sets4:
            continue
        pairs = [(four, two) for four in sets4 for two in sets2 if four != two]
        if not pairs:
            pairs = [(four, None) for four in sets4]
        layouts = chosen_layouts[role['name']] = {pair: variable() for pair in pairs}
        constraint(((i, 1) for i in layouts.values()), 1, 1)
        inventory = defaultdict(list)
        for disc in finished:
            strength = score(disc, role['weights'])
            if strength >= floor and main_ok(disc, role):
                inventory[disc['slotKey'], disc['setKey']].append((disc, strength))
        by_slot, by_set = defaultdict(list), defaultdict(list)
        # At most one role per slot can claim a disc. Keep enough ranked copies of each slot and set
        # that every eligible role could take one without sharing an ID.
        for (slot, suit), entries in inventory.items():
            entries.sort(key=lambda entry: (entry[1], votes.get(vote_key(entry[0]), 0), entry[0]['id']), reverse=True)
            for disc, strength in entries[:len(roles)]:
                vote = min(99, votes.get(vote_key(disc), 0))
                index = variable(-coverage_weight - strength * score_weight - vote)
                edges.append((index, role['name'], disc, strength))
                by_slot[slot].append((index, 1))
                by_set[suit].append((index, 1))
                by_disc[disc['id']].append((index, 1))
        for terms in by_slot.values():
            constraint(terms, 1)
        for (four, two), index in layouts.items():
            constraint([*by_set[four], (index, 2)], 6)
            other = [term for suit, terms in by_set.items() if suit != four for term in terms]
            constraint([*other, (index, 4)], 6)
            if two is not None:
                unrelated = [term for suit, terms in by_set.items() if suit not in (four, two) for term in terms]
                constraint([*unrelated, (index, 6)], 6)
    for terms in by_disc.values():
        constraint(terms, 1)
    if not costs:
        return {}, {}, True
    matrix = coo_matrix((values, (row_ids, col_ids)), shape=(len(lower), len(costs))).tocsc()
    result = milp(costs, integrality=np.ones(len(costs)), bounds=Bounds(0, 1),
                  constraints=LinearConstraint(matrix, lower, upper), options={'time_limit': 2.0})
    if result.x is None:
        raise ValueError(f'配装求解失败 · {result.message}')
    selected = {(name, disc['slotKey']): (disc, strength) for i, name, disc, strength in edges if result.x[i] > .5}
    assert len({disc['id'] for disc, _ in selected.values()}) == len(selected)
    layouts = {name: next(pair for pair, i in options.items() if result.x[i] > .5)
               for name, options in chosen_layouts.items()}
    return selected, layouts, result.success


def main_ok(disc, role):
    return disc['slotKey'] in '123' or disc['mainStatKey'] in role['mains'].get(disc['slotKey'], ())


def vote_key(disc):
    return disc['setKey'], disc['slotKey'], disc['mainStatKey']


def scenarios(saved, extra):
    if not saved:
        raise ValueError('需要已保存的队伍')
    teams = [tuple(team) for team in saved]
    if extra:
        teams.append(tuple(extra))
    for team in teams:
        if len(team) != 3 or len({agent_id(name) for name in team}) != 3:
            raise ValueError(f'队伍需有三名不同代理人 · {team}')
    groups = []
    for index, team in enumerate(teams[:-1] if extra else teams):
        groups.append((f'组合 {index+1}', (team, teams[-1]) if extra else (team,)))
    for _, group in groups:
        ids = [agent_id(name) for team in group for name in team]
        if len(ids) != len(set(ids)):
            raise ValueError('同场组合有重复代理人')
    return groups


def team_duties(teams, roles, main_cs):
    assignments = {}
    for index, name in main_cs:
        if not index.isdecimal() or not 1 <= int(index) <= len(teams):
            raise ValueError(f'主 C 队伍编号无效：{index}')
        number = int(index)
        matches = [member for member in teams[number - 1] if agent_id(member) == agent_id(name)]
        if not matches or number in assignments:
            raise ValueError(f'主 C 必须是该队成员，且每队只能指定一位：{index} {name}')
        assignments[number] = matches[0]
    duties = {}
    for index, team in enumerate(teams, 1):
        damage = [name for name in team if roles[name]['profession'] in DAMAGE_ROLES]
        main_c = assignments.get(index) or (damage[0] if len(damage) == 1 else None)
        duties[tuple(team)] = {name: '主 C' if name == main_c else roles[name]['profession'] or '通用'
                              for name in team}
    return duties


def _professions(root):
    parents = root.resolve().parents
    source = parents[2] / 'src' if len(parents) >= 3 else None
    if source is not None and (source / 'zzz_od' / 'game_data' / 'agent.py').is_file():
        sys.path.insert(0, str(source))
    try:
        from zzz_od.game_data.agent import AgentEnum
    except ModuleNotFoundError as exc:
        if exc.name != 'zzz_od':
            raise
        return {}
    return {agent_id(alias): (agent.agent_type.value, agent.agent_id)
            for item in AgentEnum for agent in (item.value,) if agent.agent_type.name != 'UNKNOWN'
            for alias in (agent.agent_id, agent.agent_name)}


def report(root, extra, floor, main_cs=()):
    game_data.attach(root)
    professions = _professions(root)
    cfg = config(root)
    rules = read(root/'rules.json')
    stock = read(root/'cn-inventory.json')
    entries = stock['discs']
    parsed = read(root/'challenge-preferences.json')
    groups = scenarios(parsed['parties'], extra)
    names = equipment_names({}) | cfg['aliases']
    reverse = equipment_keys(names)
    votes = matrix_votes(rules, names)
    discs = [dict(d, setKey=equipment_key(d['setKey'], names, reverse)) for d in entries if d['rarity'] == 'S']
    all_names = list(dict.fromkeys(name for _, group in groups for team in group for name in team))
    catalog = {}
    peers = defaultdict(dict)
    profiles = []
    for item in roster_catalog(stock, rules['fields'], cfg, {}, read(root/'owned-agents.json', [])):
        aliases = {agent_id(alias) for alias in (item['key'], item['label'], item['name'],
                                                game_data.agent_name_of(item['key'])) if alias}
        profession, identity = (professions.get(item['key']) or professions.get(agent_id(item['label']))
                                or (None, None))
        role = dict(role_rules(rules, cfg, names, item), profession=profession)
        catalog.update(dict.fromkeys(aliases, role))
        profiles.append(role)
        if profession:
            published = role_rules(rules, {}, names, item)['weights'] if cfg['overrides'] else role['weights']
            if published:
                sample = peers[profession].setdefault(identity, {})
                for stat, weight in published.items():
                    sample[stat] = max(weight, sample.get(stat, 0))
    defaults = {profession: profession_weights(tuple(samples.values())) for profession, samples in peers.items()}
    for role in profiles:
        default = defaults.get(role['profession'])
        if default and role['weightSource'] is None:
            role.update(weights=default, weightSource='职业默认')
    roles = {}
    for name in all_names:
        key = agent_id(name)
        if key in catalog:
            roles[name] = dict(catalog[key], name=name)
        else:
            profession, _ = professions.get(key, (None, None))
            default = defaults.get(profession, {})
            roles[name] = dict(role_rules(rules, cfg, names, {}), name=name, profession=profession,
                               weights=default, weightSource='职业默认' if default else None)
    teams = [*parsed['parties'], extra] if extra else parsed['parties']
    duties = team_duties(teams, roles, main_cs)
    group_duties = {label: {name: duty for team in group for name, duty in duties[team].items()}
                    for label, group in groups}
    future_by_suit = defaultdict(list)
    for role in profiles:
        if role['weights']:
            for suit in sorted(set(role['sets4']) | set(role['sets2'])):
                future_by_suit[suit].append(role)
    finished = [d for d in discs if d['level'] == 15 and not d['trash']]
    lookup = {}
    used = Counter()
    decisions = {}
    for label, group in groups:
        group_roles = [roles[name] for team in group for name in team]
        picked, layouts, optimal = solve(group_roles, finished, floor, votes)
        used.update(d['id'] for d, _ in picked.values())
        lookup[label] = picked, layouts
        decisions[label] = dict(teams=group, filled=len(picked), optimal=bool(optimal),
                                duties=group_duties[label],
                                layouts={name: [names.get(suit, suit) if suit else None for suit in pair]
                                         for name, pair in layouts.items()},
                                slots={name: {slot: dict(disc=d['id'], suit=names.get(d['setKey'], d['setKey']),
                                                         main=d['mainStatKey'], score=s/10)
                                              for (owner, slot), (d, s) in picked.items() if owner == name}
                                       for team in group for name in team},
                                missing={name: [s for s in '123456' if (name, s) not in picked]
                                         for team in group for name in team})
    # Candidate checks use the selected slot's set to keep the same set bonus. Empty slots are labelled candidates
    # and still need a full solve before an actual replacement decision.
    counts = Counter()
    locked_review = Counter()
    rows = []
    examples = defaultdict(list)
    for disc in discs:
        suit, slot, level = disc['setKey'], disc['slotKey'], disc['level']
        compatible = [r for r in roles.values() if r['weights'] and main_ok(disc, r)
                      and suit in (*r['sets4'], *r['sets2'])]
        checks = []
        for label, group in groups:
            picked, layouts = lookup[label]
            agents = {name for team in group for name in team}
            for role in compatible:
                if role['name'] not in agents:
                    continue
                current = picked.get((role['name'], slot))
                if current and (current[0]['setKey'] != suit or current[0]['id'] == disc['id']):
                    continue
                if current is None:
                    layout = layouts.get(role['name'])
                    if not layout or suit not in layout:
                        continue
                    taken = sum(d['setKey'] == suit for (name, _), (d, _) in picked.items() if name == role['name'])
                    if taken >= (4 if suit == layout[0] else 2):
                        continue
                line = max(floor, current[1] + 1) if current else floor
                maximum = ceiling(disc, role['weights'])
                duty = group_duties[label][role['name']]
                quality = opening_quality(disc, role['weights'], main_c=duty == '主 C') if level == 0 else None
                current_score = quality['score'] if quality else score(disc, role['weights'])
                margin = maximum - line
                opening_ok = quality is None or quality['passes']
                checks.append((margin >= 0 and opening_ok, margin, role['name'], current_score, maximum, line,
                               label, current[0]['id'] if current else None, quality))
        best = max(checks, default=None)
        future = None
        if not compatible and level == 0 and not disc['trash']:
            for role in future_by_suit[suit]:
                if not main_ok(disc, role):
                    continue
                quality = opening_quality(disc, role['weights'], future=True)
                if quality['passes']:
                    candidate = (quality['score'] - quality['requiredScore'], quality['score'], role['name'], quality)
                    if future is None or candidate[:3] > future[:3]:
                        future = candidate
        if disc['id'] in used:
            decision = '同场入选'
        elif disc['trash']:
            decision = '弃置记录待现场核对'
        elif level == 15:
            decision = '成品替补候选' if best and best[0] else '成品待复核'
        elif best and best[0]:
            decision = '试强化候选'
        elif best and best[1] >= 0:
            decision = '+0 起手未达该用途门槛'
        elif future:
            decision = '未来用途 +0 候选'
        elif best:
            decision = '所比盘位升满无望'
        else:
            decision = '未达演示门槛或待复核'
        lock_review = decision if disc['lock'] else None
        if lock_review:
            locked_review[lock_review] += 1
            if decision != '同场入选':
                decision = '上锁保护'
        counts[decision] += 1
        row = dict(id=disc['id'], suit=names.get(suit, suit), slot=slot, level=level, decision=decision,
                   main=disc['mainStatKey'], substats=disc['substats'], votes=votes.get(vote_key(disc), 0),
                   use=used[disc['id']])
        if lock_review:
            row.update(lockedReview=lock_review, ownerState=disc.get('ownerState', 'unknown'))
        if best:
            _, _, agent, current, maximum, required, label, replaced, quality = best
            row.update(person=agent, current=current/10, ceiling=maximum/10, required=required/10,
                       scenario=label, duty=group_duties[label][agent], comparedDisc=replaced,
                       usedInOtherScenario=bool(replaced and used[replaced] > 1))
            if quality:
                row.update(openingHits=quality['hits'], requiredOpeningHits=quality['requiredHits'],
                           requiredOpeningScore=quality['requiredScore']/10)
        if future:
            _, points, agent, quality = future
            row.update(futurePerson=agent, futureScore=points/10, openingHits=quality['hits'],
                       requiredOpeningHits=quality['requiredHits'], requiredOpeningScore=quality['requiredScore']/10)
        rows.append(row)
        if len(examples[decision]) < 3:
            examples[decision].append(row)
    missing_suits = Counter()
    for label, decision in decisions.items():
        for name, missing in decision['missing'].items():
            if not missing:
                continue
            picked, layouts = lookup[label]
            for suit, quota in zip(layouts.get(name, ()), (4, 2)):
                if suit:
                    have = sum(d['setKey'] == suit for (agent, _), (d, _) in picked.items() if agent == name)
                    if have < quota:
                        missing_suits[names.get(suit, suit)] += quota - have
    return dict(inventoryCount=len(entries), counts=dict(counts), knownMarked=sum(d['trash'] for d in discs),
                lockedReviewCounts=dict(locked_review),
                markedObserved=sum(d['markState'] == 'marked' for d in discs),
                sharedDiscs=sum(n>1 for n in used.values()), distinctAssigned=len(used),
                floor=floor/10, ruleVersion=rules['version'][:12],
                roleScoring={name: {k: role[k] for k in ('profession', 'weightSource', 'weights')}
                             for name, role in roles.items()},
                incompleteProfiles={name: {'missingSet': not role['sets4'],
                                           'missingMains': [slot for slot in '456' if not role['mains'].get(slot)]}
                                    for name, role in roles.items()
                                    if not role['sets4'] or any(not role['mains'].get(slot) for slot in '456')},
                professionRosterLoaded=bool(professions),
                professionDefaults=defaults, professionSamples={k: len(v) for k, v in peers.items()},
                ruleWarnings={name: role['warnings'] for name, role in roles.items() if role.get('warnings')},
                trialAtMissingSlot=sum(row['decision'] == '试强化候选' and not row.get('comparedDisc') for row in rows),
                wengines=len(stock.get('wengines', ())), scenarios=decisions, examples=examples,
                farmingDemand=missing_suits.most_common(8), rows=rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account', type=Path)
    parser.add_argument('--demo-team', nargs=3, help='three agents to pair with each saved team')
    parser.add_argument('--floor', type=int, default=20, help='provisional +15 floor in tenths')
    parser.add_argument('--main-c', action='append', nargs=2, default=[], metavar=('TEAM', 'AGENT'),
                        help='override the main DPS of a numbered saved team (demo team is last)')
    args = parser.parse_args()
    if args.floor < 0:
        parser.error('--floor must be non-negative')
    try:
        result = report(args.account, args.demo_team, args.floor, args.main_c)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
