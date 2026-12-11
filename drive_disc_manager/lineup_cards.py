"""Resolve every ordered native card lineup against its own saved equipment preferences."""
from collections import defaultdict
from itertools import combinations, product

from .challenge import DAMAGE_ROLES
from .mys_roster import mindscape
from .native_team import apply_native_team, profile_agent, team_slots
from .roster import agent_id, parse_main, role_weights, roster_catalog
from .store import equipment_key, equipment_keys
from .subscriptions import effective, with_set_rankings
from .team_core import canonical_agent
from .team_sets import _catalog_actors, plan_pairs, team_plan_inputs


def canonical(name):
    return canonical_agent(name) or name


def card_lineups(cfg, inventory, rules, names, roster, wiki, known_owned):
    fields = with_set_rankings(rules.get('fields', {}), rules.get('sourceCells', {}))
    overrides = cfg['overrides']
    catalog = roster_catalog(inventory, fields, cfg, wiki, known_owned)
    actors = _catalog_actors(catalog, wiki)
    scoring = {item['key']:entry for item, entry in zip(catalog, role_weights(catalog, fields, overrides))}
    weights = {key:entry['weights'] for key, entry in scoring.items()}
    reverse = equipment_keys(names)
    def suit(value):
        return equipment_key(value, names, reverse)

    cards = defaultdict(list)
    profiles = cfg['profiles']
    for index, profile in enumerate(profiles):
        if team := profile.get('nativeTeamId'):
            cards[team].append(index)
    result = []
    for team, indices in cards.items():
        saved, slots = team_slots([profiles[i] for i in indices], canonical)
        head = saved[0]
        linked = head.get('nativeLinkedSlots') is True
        pairs = zip(slots[1], slots[2]) if linked else product(slots[1], slots[2])
        options = []
        for first, (second, third) in product(slots[0], pairs):
            members = (first, second, third)
            if len(set(members)) != 3:
                continue
            if tuple(canonical(profile_agent(p)) for p in saved) == members:
                active = saved
            else:
                account_ranks = {name: mindscape(roster[name]) for name in members}
                switched, _, _ = apply_native_team(profiles, indices, dict(
                    name=head['nativeTeamName'], simultaneous=head['simultaneous'], candidates=slots,
                    linked=linked, members=[dict(agent=name, mindscape=account_ranks[name]) for name in members]),
                    canonical=canonical, ranks=account_ranks)
                active = [p for p in switched if p.get('nativeTeamId') == team]
            resolved, _, _ = team_plan_inputs(active, [], catalog, fields, overrides, names, wiki,
                                                rina=cfg.get('rinaPenPriority'))
            roles = []
            damage = [member for member in members if roster[member].get('profession_cn') in DAMAGE_ROLES]
            for p in sorted(resolved, key=lambda item: item['nativeSlot']):
                name = canonical(profile_agent(p))
                actor = actors.get(agent_id(name)) or actors.get(agent_id(p.get('agentKey', '')))
                if not actor:
                    raise ValueError(f'{name} 缺少角色攻略身份')
                plans = p.get('discSetPlans') or [dict(four=p['request'].get('required4Set'),
                                                       two=p['request'].get('required2Set'))]
                choices = {}
                for priority, plan in enumerate(plans):
                    for pair in plan_pairs(plan, suit):
                        choices.setdefault(tuple(map(suit, pair)), (priority, priority == 0 or plan.get('reserve', False)))
                mains = {}
                for slot in '456':
                    allowed = set()
                    for kind, group in [('build', actor['builds']), ('guide', actor['guides'])]:
                        for label in group:
                            key = f'{kind}/{label}/slot{slot}'
                            allowed.update(parse_main(effective(fields.get(key), overrides.get(key)) or [])[0])
                    manual = (p.get('teamSlotMains') or {}).get(slot)
                    if manual:
                        allowed = {manual} if isinstance(manual, str) else set(manual)
                    if slot == '5' and p.get('rinaPenPriority'):
                        allowed.add('pen_')
                    mains[slot] = sorted(allowed)
                roles.append(dict(name=name, profile=p, pairs=choices, mains=mains,
                                  weights=weights[actor['key']], weightSource=scoring[actor['key']]['source'],
                                  mainC=damage == [name]))
            options.append(roles)
        result.append(options)
    return result


DAILY_SCENARIO_REVISION = 1


def _sized_scenarios(cards, size):
    for active in combinations(cards, size):
        for lineups in product(*active):
            agents = [role['name'] for team in lineups for role in team]
            if len(set(agents)) == len(agents):
                yield lineups


def scenarios(cards):
    for size in range(1, min(3, len(cards)) + 1):
        yield from _sized_scenarios(cards, size)


def daily_scenarios(cards, cfg):
    """Pick up to two fields per team count; native order breaks ties without authoritative training."""
    priority = list(dict.fromkeys(canonical(name) for name in cfg.get('lineupPriorityAgents', [])
                                  if isinstance(name, str)))
    available = {role['name'] for card in cards for team in card for role in team}
    priority = [name for name in priority if name in available]
    ideal = (tuple(False for _ in priority), False)
    for size in range(1, min(3, len(cards)) + 1):
        best = []
        together = None
        singles = {}
        for order, field in enumerate(_sized_scenarios(cards, size)):
            core_teams = [{role['name'] for role in team if role['name'] in priority} for team in field]
            present = set().union(*core_teams)
            coverage = tuple(name not in present for name in priority)
            separated = all(len(cores) <= 1 for cores in core_teams)
            key = (coverage, not separated, order)
            best.append((key, field))
            best.sort(key=lambda item: item[0])
            del best[2:]
            if size == 1 and priority:
                cores = core_teams[0]
                if len(cores) == len(priority) and together is None:
                    together = field
                if len(cores) == 1:
                    singles.setdefault(next(iter(cores)), field)
            if len(best) == 2 and best[-1][0][:2] == ideal:
                break
        if size != 1 or not priority:
            for _, field in best:
                yield field
            continue
        chosen = []

        def choose(field):
            if field is not None and len(chosen) < 2 and all(field is not old for old in chosen):
                chosen.append(field)

        choose(together)
        for name in priority:
            choose(singles.get(name))
        for _, field in best:
            choose(field)
        yield from chosen
