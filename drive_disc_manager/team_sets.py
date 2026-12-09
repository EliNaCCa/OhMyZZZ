"""Per-team equipment choices, shared by settings, allocation and stock rules."""
from itertools import permutations

from .guide_sets import UNKNOWN
from .store import equipment_key, equipment_keys
from .subscriptions import effective
from .native_team import profile_agent
from .team_core import canonical_agent


RINA_SLOT_MAINS = {'5': 'pen_'}
_PUFFER = 'PufferElectro'


def plan_twos(plan):
    """A plan's two-piece choices, all searched at the plan's own priority.

    A grouped plan lists them in `twos`; a legacy single-choice plan keeps `two`.
    """
    if 'twos' in plan:
        return tuple(plan['twos'])
    two = plan.get('two')
    return (two,) if two else ()


def _plan(four, twos, **extra):
    """The stored form: `two` for a single choice, `twos` for a group of equal choices."""
    return dict(four=four, **(dict(two=twos[0]) if len(twos) == 1 else dict(twos=list(twos))), **extra)


def validate_set_plans(profile):
    plans = profile.get('discSetPlans', [])
    if not isinstance(plans, list):
        raise ValueError('套装方案应为列表')
    pairs = set()
    for plan in plans:
        if not isinstance(plan, dict):
            raise ValueError('请为每个方案选择四件套和两件套')
        four, twos = plan.get('four'), plan['twos'] if 'twos' in plan else [plan.get('two')]
        if (not isinstance(four, str) or not four.strip() or ('twos' in plan and 'two' in plan)
                or not isinstance(twos, list) or not twos
                or any(not isinstance(two, str) or not two.strip() for two in twos)
                or type(plan.get('reserve', False)) is not bool):
            raise ValueError('请为每个方案选择四件套和两件套')
        if four in twos or len(set(twos)) != len(twos) or any((four, two) in pairs for two in twos):
            raise ValueError('四件套和两件套须不同，套装组合也不能重复')
        pairs.update((four, two) for two in twos)
    engines = profile.get('teamWEngines', [])
    if (not isinstance(engines, list)
            or any(not isinstance(value, str) or not value.strip() for value in engines)
            or len(set(engines)) != len(engines)):
        raise ValueError('可用音擎应为不重复的名称列表')


def _reserve_suits(plans, names, reverse):
    # A reserved row keeps every two-piece choice of its group in stock.
    return {equipment_key(key, names, reverse)
            for index, plan in enumerate(plans)
            if index == 0 or plan.get('reserve') for key in (plan['four'], *plan_twos(plan))}


def recommended_suits(item, fields, overrides, names):
    four, two = set(), set()
    reverse = equipment_keys(names)
    for source, bucket in (('build', 'builds'), ('guide', 'guides')):
        groups = (('sets4', four), ('sets2', two)) if source == 'build' else (('sets4', four),)
        for actor in item.get(bucket, ()):
            for suffix, target in groups:
                field = f'{source}/{actor}/{suffix}'
                target.update(equipment_key(suit, names, reverse)
                              for suit in effective(fields.get(field), overrides.get(field)) or ()
                              if suit != UNKNOWN)
    return four, two


def recommended_plans(item, fields, overrides, names):
    """Legal 4+2 pairs formed from each build's effective set recommendations.

    The source ranks four- and two-piece sets independently. These rows offer
    direct pair selection without claiming that the source published a ranking
    of every pair.
    """
    reverse = equipment_keys(names)
    plans = []
    seen = set()
    for actor in item.get('builds', ()):
        choices = {}
        for group in ('sets4', 'sets2'):
            field = f'build/{actor}/{group}'
            choices[group] = list(dict.fromkeys(
                key for value in effective(fields.get(field), overrides.get(field)) or ()
                if value != UNKNOWN and (key := equipment_key(value, names, reverse))))
        for four in choices['sets4']:
            for two in choices['sets2']:
                pair = four, two
                if four == two or pair in seen:
                    continue
                seen.add(pair)
                plans.append(dict(four=four, two=two))
    return plans


def recommended_plan(item, fields, overrides, names):
    """Return the manual primary plan or the subscription default.

    Prydwen's numbered columns rank the four- and two-piece sets independently.
    Take the best ranked four-piece group that has a legal partner, then each
    four's best ranked legal two-piece group. Equally ranked two-piece sets stay
    one grouped choice (`twos`). Equally ranked four-piece sets are resolved by
    the number of builds offering them, their best partner rank, the number of
    guides recommending them, then the canonical key. A snapshot without source
    cells treats each set's effective values as one tied group.
    """
    reverse = equipment_keys(names)

    def canonical(value):
        return equipment_key(value, names, reverse)

    plans = item.get('discSetPlans') or ()
    if plans:
        primary = plans[0]
        four = canonical(primary.get('four', ''))
        twos = list(dict.fromkeys(canonical(two) for two in plan_twos(primary)))
        if not four or not twos or '' in twos or four in twos:
            return None
        return _plan(four, twos, reserve=True)

    def selected(field):
        values = {canonical(value) for value in effective(fields.get(field), overrides.get(field)) or ()
                  if value != UNKNOWN}
        values.discard('')
        return values

    def ranked_choices(actor, group):
        field = f'build/{actor}/{group}'
        chosen = selected(field)
        ranks = fields.get(field + '/ranks')
        choices = []
        for values in ranks or ():
            tied = sorted({key for value in values if value != UNKNOWN and (key := canonical(value)) in chosen})
            if tied:
                choices.append(tied)
        # Local additions have no source rank; then the effective values are one tie.
        if not choices and chosen:
            choices = [sorted(chosen)]
        return choices

    offers = {}
    for actor in item.get('builds', ()):
        twos = ranked_choices(actor, 'sets2')
        for four_group in ranked_choices(actor, 'sets4'):
            found = False
            for four in four_group:
                rank, partners = next(((rank, [two for two in group if two != four])
                                       for rank, group in enumerate(twos) if group != [four]), (None, ()))
                if rank is None:
                    continue
                found = True
                builds, best, group = offers.get(four, (0, rank, []))
                if rank < best:
                    best, group = rank, []
                if rank == best:
                    group = group + [two for two in partners if two not in group]
                offers[four] = builds + 1, best, group
            if found:
                break
    if not offers:
        return None
    guides = [selected(f'guide/{actor}/sets4') for actor in item.get('guides', ())]
    four = min(offers, key=lambda key: (-offers[key][0], offers[key][1],
                                        -sum(key in values for values in guides), key))
    return _plan(four, sorted(offers[four][2]), reserve=True)


def _catalog_actors(catalog, wiki):
    from .roster import agent_id, scanner_agent_key

    actors = {}
    for item in catalog:
        for name in (item['label'], item['name'], item['key']):
            actors[agent_id(name)] = item
            scanner = scanner_agent_key(wiki, name)
            if scanner:
                actors[agent_id(scanner)] = item
    return actors


def inherits_set_plan(profile):
    """A native lineup may inherit a subscription pair when it has no set target."""
    request = profile.get('request') or {}
    return (bool(profile.get('nativeCreated') or profile.get('nativeTeamId'))
            and not profile.get('discSetPlans')
            and not any(request.get(key) for key in ('required4Set', 'required2Set', 'required2Sets')))


def rina_pen_active(profile, profiles):
    """Active members retain their native slots when the group's allocation order changes."""
    team = profile.get('nativeTeamId')
    return bool(team and profile.get('nativeSlot') == 0 and any(
        member.get('nativeTeamId') == team and member.get('simultaneous') == profile.get('simultaneous')
        and canonical_agent(profile_agent(member)) == '丽娜' for member in profiles))


def _rina_plans(plans, names, reverse):
    """Promote Puffer alongside the primary two-piece choices for this four-piece set."""
    four = equipment_key(plans[0]['four'], names, reverse)
    if four == _PUFFER:
        return plans
    result = []
    for index, row in enumerate(plans):
        if equipment_key(row['four'], names, reverse) != four:
            result.append(row)
            continue
        twos = plan_twos(row)
        others = [two for two in twos if equipment_key(two, names, reverse) != _PUFFER]
        has_puffer = len(others) < len(twos)
        if index == 0 and not has_puffer:
            result.append(_plan(row['four'], [*twos, _PUFFER], reserve=row.get('reserve', False)))
        elif index and has_puffer:
            if others:
                result.append(_plan(row['four'], others, reserve=row.get('reserve', False)))
        else:
            result.append(row)
    return result


def _plain_pair(request):
    return (request.get('setPattern') in (None, '', '4+2') and not request.get('required2Sets')
            and request.get('required4Set') and request.get('required2Set'))


def primary_set_plan(item, fields, overrides, names, *, rina=False):
    """Return the displayed primary set plan and its source."""
    def displayed(plan, source):
        if rina and plan:
            plan = _rina_plans([plan], names, equipment_keys(names))[0]
        return plan, source

    if item.get('discSetPlans'):
        return displayed(recommended_plan(item, fields, overrides, names), 'lineup')
    request = item.get('request') or {}
    reverse = equipment_keys(names)
    four, two = (equipment_key(request[key], names, reverse) if request.get(key) else ''
                 for key in ('required4Set', 'required2Set'))
    if four or two:
        plan = dict(four=four, two=two, reserve=True)
        return displayed(plan, 'target') if _plain_pair(request) and four != two else (plan, 'target')
    if inherits_set_plan(item) and (not rina or request.get('setPattern') in (None, '', '4+2')):
        plan = recommended_plan(item, fields, overrides, names)
        if plan:
            return displayed(plan, 'subscription')
    return None, ''


def _reachable_leads(roster, candidates, linked):
    if len(roster) != 3 or len(candidates) != 3:
        return set()
    return {first for first, second, third in permutations(roster) if first in candidates[0]
            and ((second, third) in zip(candidates[1], candidates[2]) if linked else
                 second in candidates[1] and third in candidates[2])}


def _saved_members(profiles, rina):
    seen = set()
    for profile in profiles:
        yield profile, rina and rina_pen_active(profile, profiles)
        team = profile.get('nativeTeamId')
        for lineup, variant in (profile.get('nativeVariants') or {}).items():
            # Each active member carries the same saved actual lineups for this team.
            identity = profile.get('simultaneous'), team, lineup
            if identity not in seen:
                seen.add(identity)
                leads = _reachable_leads(variant['roster'], profile.get('nativeCandidates', ()),
                                         profile.get('nativeLinkedSlots'))
                if not leads:
                    continue
                use_pen = (rina and team and len(leads) == 1
                           and any(canonical_agent(name) == '丽娜' for name in variant['roster']))
                for name, member in variant['members'].items():
                    yield dict(member, nativeTeamId=team), use_pen and name in leads


def team_plan_inputs(profiles, reserve_profiles, catalog, fields, overrides, names, wiki, *, rina=False):
    """Resolve active allocation profiles and stock needs across saved actual lineups."""
    from .roster import agent_id

    if not profiles and not reserve_profiles:
        return profiles, {}, {}
    actors = _catalog_actors(catalog, wiki)
    defaults = {}
    reverse = equipment_keys(names)

    def actor_for(profile):
        return (actors.get(agent_id(profile['request'].get('characterName', '')))
                or actors.get(agent_id(profile.get('agentKey', ''))))

    def plans_for(profile, actor, use_pen):
        plans = profile.get('discSetPlans') or ()
        if plans:
            return _rina_plans(plans, names, reverse) if use_pen else plans
        if not inherits_set_plan(profile):
            if use_pen and _plain_pair(profile['request']):
                primary, _ = primary_set_plan(profile, fields, overrides, names, rina=True)
                if len(plan_twos(primary)) > 1:
                    return [primary]
            return ()
        if use_pen and profile['request'].get('setPattern') not in (None, '', '4+2'):
            return ()
        if not actor:
            return ()
        key = actor['key']
        if key not in defaults:
            plan = recommended_plan(actor, fields, overrides, names)
            defaults[key] = [plan] if plan else ()
        plans = defaults[key]
        return _rina_plans(plans, names, reverse) if plans and use_pen else plans

    active = []
    for profile in profiles:
        use_pen = rina and rina_pen_active(profile, profiles)
        if use_pen:
            request = profile['request']
            allowed = request.get('slotAllowedMainStats') or {}
            if allowed.get('5') and 'PEN_RATIO' not in allowed['5']:
                request = dict(request, slotAllowedMainStats={**allowed, '5': ['PEN_RATIO', *allowed['5']]})
            profile = dict(profile, request=request, rinaPenPriority=True)
        if (use_pen or inherits_set_plan(profile)) and (plans := plans_for(profile, actor_for(profile), use_pen)):
            profile = dict(profile, discSetPlans=plans)
        active.append(profile)

    targets, pen_targets = {}, {}
    for profile, use_pen in _saved_members(profiles if reserve_profiles is None else reserve_profiles, rina):
        if not profile.get('enabled', True) and not profile.get('needsTarget'):
            continue
        actor = actor_for(profile)
        if not actor:
            continue
        plans = plans_for(profile, actor, use_pen)
        if plans:
            suits = _reserve_suits(plans, names, reverse)
        else:
            # An inherited optimizer target may already specify a complete pair.
            # Its list of allowed two-piece alternatives is not a dedicated plan.
            request = profile['request']
            if request.get('required2Sets') or not (request.get('required4Set') and request.get('required2Set')):
                continue
            suits = {equipment_key(request[key], names, reverse) for key in ('required4Set', 'required2Set')}
            if len(suits) != 2:
                continue
        targets.setdefault(actor['key'], set()).update(suits)
        if use_pen:
            pen_targets.setdefault(actor['key'], set()).update(suits)
    return active, targets, pen_targets


def optimizer_requests(profile):
    """Yield (plan index, priority, request) per searched 4+2 pair.

    Every two-piece choice of a grouped plan is a separate search at its plan's index and priority.
    """
    request = profile['request']
    plans = profile.get('discSetPlans')
    if not plans:
        yield 0, 0, request
        return
    names = profile.get('discSetNames', {})
    for index, plan in enumerate(plans):
        four = names.get(plan['four'], plan['four'])
        for two in plan_twos(plan) or ('',):
            yield index, index, dict(request, setPattern='4+2', required4Set=four,
                                               required2Set=names.get(two, two),
                                               required2Sets=[], required2SetPriorities={})
