"""Per-team drive-disc choices, shared by settings, allocation and stock rules."""
from .guide_sets import UNKNOWN
from .store import equipment_key, equipment_keys
from .subscriptions import effective


def validate_set_plans(profile):
    plans = profile.get('discSetPlans', [])
    if not isinstance(plans, list):
        raise ValueError('套装方案应为列表')
    pairs = set()
    for plan in plans:
        if (not isinstance(plan, dict) or any(not isinstance(plan.get(k), str) or not plan[k].strip()
                                              for k in ('four', 'two'))
                or type(plan.get('reserve', False)) is not bool):
            raise ValueError('请为每个方案选择四件套和两件套')
        pair = plan['four'], plan['two']
        if pair[0] == pair[1] or pair in pairs:
            raise ValueError('四件套和两件套须不同，套装组合也不能重复')
        pairs.add(pair)


def reserve_suits(profile, names):
    reverse = equipment_keys(names)
    return {equipment_key(plan[key], names, reverse)
            for index, plan in enumerate(profile.get('discSetPlans', ()))
            if index == 0 or plan.get('reserve') for key in ('four', 'two')}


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


def reserve_targets(profiles, catalog, names, wiki):
    from .roster import agent_id, scanner_agent_key

    actors = {}
    for item in catalog:
        for name in (item['label'], item['name'], item['key']):
            actors[agent_id(name)] = item['key']
            scanner = scanner_agent_key(wiki, name)
            if scanner:
                actors[agent_id(scanner)] = item['key']
    targets = {}
    for profile in profiles:
        if not profile.get('enabled', True) or not profile.get('discSetPlans'):
            continue
        actor = profile['request'].get('characterName', '')
        key = actors.get(agent_id(actor)) or actors.get(agent_id(profile.get('agentKey', '')))
        if key:
            targets.setdefault(key, set()).update(reserve_suits(profile, names))
    return targets


def optimizer_requests(profile):
    request = profile['request']
    plans = profile.get('discSetPlans')
    if not plans:
        yield 0, request
        return
    names = profile.get('discSetNames', {})
    for index, plan in enumerate(plans):
        four, two = (names.get(plan[key], plan[key]) for key in ('four', 'two'))
        yield int(index != 0), dict(request, setPattern='4+2', required4Set=four, required2Set=two,
                                   required2Sets=[], required2SetPriorities={})
