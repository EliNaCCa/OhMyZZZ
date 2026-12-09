"""Rank completed discs by weighted substats, then compare a growing disc's +15 ceiling to those picks.

Scores are integer tenths (``disc_scoring``). Each agent weighs substats by its own subscription or manual rule,
else by its profession's default. A use's spare list takes +15 discs strictly above the quality floor while it has
free slots; once full, a newcomer has to strictly beat the lowest pick. A disc at the use's theoretical limit
always ties in, beyond the quota if need be.
"""
from collections import defaultdict

from .disc_scoring import QUALITY_FLOOR, ceiling, opening, perfect, score as weighted
from .reserve_policy import DEFAULT_STATS, SELECTORS, matching_rules, max_useful_rolls, usable_stats


EMBRYO = '备用 · 未强化胚子'
TRIAL = '试强化'
BLANKET = {'满级盘（+15）', '四词条双暴胚子'}
# A player's own purpose (偏暴击 and the like) lists its stats without ranking them: each counts as a top roll.
PURPOSE_WEIGHT = 10


def role_weights(role):
    """An ``ownedUses`` entry's weights. A report written before weights counts each listed stat as a top roll."""
    return role['weights'] if 'weights' in role else dict.fromkeys(role['stats'], PURPOSE_WEIGHT)


# Future uses of a suit whose main stat a suit rule recommends without naming an agent.
GENERIC_FUTURES = (('通用双暴', DEFAULT_STATS), ('通用异常', ('anomProf', 'atk_', 'pen')))


def use_weights(row, weights):
    """The weights this disc's main stat leaves possible as substats."""
    keys = set(usable_stats(row, weights))
    return {stat: weight for stat, weight in weights.items() if stat in keys and weight > 0}


def describe_stock(row, owned, all_sets):
    from .roster import agent_id, identifier
    agents = row.setdefault('ownedUses', {})
    by_key = {a['key']:a for a in owned}
    scoring = None
    for hint in row['recommendations']:
        if hint.startswith(('角色套装 · ', '角色攻略 · ')):
            key = agent_id(hint.split(' · ', 1)[1])
            if key in by_key:
                if scoring is None:
                    scoring = {entry[0].get('key'): entry[-1] for entries in all_sets.values() for entry in entries}
                found = scoring.get(key) or dict(weights={}, source=None)
                agents.setdefault(key, dict(label=by_key[key]['label'], stats=sorted(found['weights']),
                                            weights=dict(found['weights']), weightSource=found['source']))
    if not owned:
        row['review'].append('尚未读到已选代理人')
    if any(not use_weights(row, role_weights(role)) for role in agents.values()):
        row['review'].append('适用代理人的副词条规则待补齐')
    if agents or row['level'] != 0:
        return
    # A +0 disc nobody owned can use is kept only for a future use whose opening floor it reaches. The future uses
    # are the agents whose rules wear this suit, and the two generic builds when a suit rule recommends this main.
    fixed = row['slot'] in ('1', '2', '3')
    futures = [(item['label'], found['weights']) for item, _, slots, _, _, _, found in all_sets.get(identifier(row['set']), ())
               if fixed or any(row['main'] in stats for _, stats, _ in slots.get(row['slot'], ()))]
    if row['recommendations']:
        futures += [(label, dict.fromkeys(stats, PURPOSE_WEIGHT)) for label, stats in GENERIC_FUTURES]
    best = None
    for label, weights in futures:
        weights = use_weights(row, weights)
        if not weights:
            continue
        hits, points, min_hits, min_points = opening(row['rolls'], row['main'], row['slot'], weights, future=True)
        if hits >= min_hits and points >= min_points:
            candidate = (points - min_points, points, label, hits, min_hits, min_points)
            if best is None or candidate > best:
                best = candidate
    row['embryoScore'] = best[1] if best else 0
    if best:
        _, points, label, hits, min_hits, min_points = best
        row['embryoUse'] = dict(label=label, score=points, hits=hits, minimumHits=min_hits, minimumScore=min_points)
        row['explanation'].append(f'未来用途 · {label}起手 {hits} 条有效词条、{points/10:.1f} 分'
                                  f'（需要 {min_hits} 条、{min_points/10:.1f} 分）')


def stock_count(base, users):
    if not users:
        return 0
    return None if base is None else (base * (users + 1) + 1) // 2


def stable_key(row):
    return row['level'], tuple(sorted(row['rolls'].items())), row['id']


def floors_and_picks(ready, uses, limit):
    """Give each agent a first pick when space permits, then fill shared slots by weighted score.

    ``uses`` maps a label to its weights. A +15 disc enters strictly above the quality floor, or at its use's
    theoretical limit. Every disc at a limit is kept even past the quota. Each use's floor is the score a growing
    disc has to strictly beat: the quality floor while slots are free, else the lowest pick.
    """
    if limit == 0 or not uses:
        return set(), []
    tops = {label: perfect('', weights) for label, weights in uses.items()}

    def points(row, label):
        return weighted(row['rolls'], uses[label])

    def qualifies(row, label):
        value = points(row, label)
        return value > QUALITY_FLOOR or value == tops[label] > 0

    picked = {}
    def pick(labels):
        candidates = [(max(points(row, label) for label in labels),
                       bool(row['reasons'] or row.get('managedSpareLock')), stable_key(row), row)
                      for row in ready if row['id'] not in picked and any(qualifies(row, label) for label in labels)]
        if not candidates:
            return False
        value, _, _, row = max(candidates, key=lambda item: item[:3])
        picked[row['id']] = value
        return True

    if limit is None:
        for row in ready:
            values = [points(row, label) for label in uses if qualifies(row, label)]
            if values:
                picked[row['id']] = max(values)
    else:
        if len(uses) <= limit:
            for label in sorted(uses):
                pick([label])
        while len(picked) < limit and pick(uses):
            pass
        for row in ready:
            limits = [points(row, label) for label in uses if points(row, label) == tops[label] > 0]
            if limits and row['id'] not in picked:
                picked[row['id']] = max(limits)
    full = limit is not None and len(picked) >= limit
    line = min(picked.values()) if full else QUALITY_FLOOR
    return set(picked), [dict(label=label, stats=sorted(weights), weights=weights, minimum=line,
                              perfect=tops[label], full=full) for label, weights in uses.items()]


def _weighted_chance(row, use):
    """(passes, margin, failure note, advice fields) for one weighted use."""
    weights, label, line = use['weights'], use['label'], use['minimum']
    top = ceiling(row['level'], row['rolls'], row['main'], weights)
    current = weighted(row['rolls'], weights)
    if not (top > line or top == use['perfect'] > 0):
        bar = f"同类末位 {line/10:.1f} 分" if use['full'] else f"质量下限 {line/10:.1f} 分"
        return False, top - line, f"{label}升满最高 {top/10:.1f} 分，需要超过{bar}", None
    if row['level'] == 0:
        hits, value, min_hits, min_points = opening(row['rolls'], row['main'], row['slot'], weights,
                                                    main_c=use.get('mainC', False))
        if hits < min_hits or value < min_points:
            return (False, min(hits - min_hits, value - min_points),
                    f"{label}起手 {hits} 条有效词条、{value/10:.1f} 分，需要 {min_hits} 条、{min_points/10:.1f} 分", None)
    target = (row['level'] // 3 + 1) * 3
    bar = '可并列理论满分' if top == use['perfect'] and top <= line else f"需超过 {line/10:.1f} 分"
    return True, top - line, '', dict(
        target=target, purpose=label, stats=use['stats'], score=current, ceiling=top,
        rolls=sum(count for stat, count in row['rolls'].items() if stat in weights),
        reason=f"{label}现有 {current/10:.1f} 分，升满最高 {top/10:.1f} 分，{bar}，试到 +{target}")


def _rolls_chance(row, use):
    """A floor from a receipt written before weights: one useful roll better than the incumbent."""
    maximum = max_useful_rolls(row['level'], row['rolls'], use['stats'])
    if maximum < use['minimum']:
        return False, maximum - use['minimum'], f"{use['label']}最多 {maximum} 档有效词条，入选需要 {use['minimum']} 档", None
    target = (row['level'] // 3 + 1) * 3
    good = sum(row['rolls'].get(stat, 0) for stat in use['stats'])
    return True, maximum - use['minimum'], '', dict(
        target=target, purpose=use['label'], stats=use['stats'], rolls=good, score=good,
        reason=f"{use['label']}最多 {maximum} 档，入选需要 {use['minimum']} 档，试到 +{target}")


def trial_result(row, floor):
    """Re-judge one disc against its plan's floors after any read: (advice for the next tier, or None; why not).

    Only this disc's score and +15 ceiling are recomputed; the floors stay those of the plan that started it.
    A +0 disc also has to reach its use's opening floor. A disc already at +15 needs no advice.
    """
    chances = [(_weighted_chance if 'weights' in use else _rolls_chance)(row, use) for use in floor]
    if not chances:
        return None, '这类盘没有备用名额'
    winning = [chance for chance in chances if chance[0]]
    if not winning:
        return None, max(chances, key=lambda chance: chance[1])[2]
    if row['level'] == 15:
        return None, ''
    return max(winning, key=lambda chance: (chance[3]['score'], chance[1]))[3], ''


def apply_stock(rows, cfg, *, stats_only=False):
    groups = defaultdict(list)
    embryos, coverage = [], []
    finished = 0
    for row in rows:
        if row['marked']:
            continue
        row['reasons'] = [r for r in row.get('baseReasons', row['reasons']) if r not in BLANKET]
        row['baseReasons'] = list(row['reasons'])
        for key in ('upgradeFloor', 'upgrade', 'outgrown', 'checkForDiscard'):
            row.pop(key, None)
        row.setdefault('baseExplanation', list(row['explanation']))
        row['explanation'] = list(row['baseExplanation'])
        row['keptBeforeReserves'] = bool(row['reasons'])
        row['decision'] = '保留' if row['reasons'] else '待复核' if row['review'] else '弃置候选'
        if row.get('managedSpareLock') and not cfg.get('rotateSpareLocks'):
            row['reasons'].append('插件备用锁')
            row['decision'] = '保留'
        groups[tuple(row[k] for k in SELECTORS)].append(row)
    for key, group in groups.items():
        criteria = dict(zip(SELECTORS, key))
        agents = group[0]['ownedUses']
        usable = [row for row in group if not row['review'] and row.get('development')]
        ready = [row for row in usable if row['level'] == 15]
        own = {role['label']: use_weights(group[0], role_weights(role)) for role in agents.values()}
        main_cs = {role['label'] for role in agents.values() if role.get('mainC')}
        picks, purposes, floors = defaultdict(list), [], []
        for purpose, (_, base, stats) in matching_rules(criteria, cfg)[0].items():
            count = stock_count(base, len(agents))
            if purpose == '通用' and stats is DEFAULT_STATS:
                uses = own
            else:
                uses = {purpose: use_weights(group[0], dict.fromkeys(stats, PURPOSE_WEIGHT))} if agents else {}
            chosen, thresholds = floors_and_picks(ready, {label: w for label, w in uses.items() if w}, count)
            if purpose == '通用' and stats is DEFAULT_STATS:
                for threshold in thresholds:
                    if threshold['label'] in main_cs:
                        threshold['mainC'] = True
            floors.extend(thresholds)
            for ident in chosen:
                picks[ident].append('备用 · '+purpose)
            purposes.append(dict(purpose=purpose, count=count, covered=len(chosen)))
        for row in usable:
            if row['id'] in picks:
                row['reasons'].extend(picks[row['id']]); row['decision'] = '保留'
            if row['level'] == 15:
                if agents and row['decision'] == '保留' and (row.get('location') or row['id'] in picks or
                        any(weighted(row['rolls'], weights) for weights in own.values())):
                    finished += 1
                elif not row['reasons']:
                    row['explanation'].append('超出同类成品名额' if agents else '当前代理人用不上')
                continue
            if row['baseReasons']:
                continue
            if agents:
                advice, reason = trial_result(row, floors)
                row['upgradeFloor'] = floors
                if advice:
                    row.update(decision='保留', upgrade=advice)
                    row['reasons'].append(TRIAL)
                    row['explanation'].append(advice['reason'])
                elif not row['reasons']:
                    row['outgrown'] = True
                    row['explanation'].append(reason)
            elif row['level'] == 0 and row.get('embryoScore', 0) > 0:
                embryos.append(row)
            elif not row['reasons']:
                row['explanation'].append('当前代理人用不上')
        coverage.append(dict(**criteria, agents=sorted(a['label'] for a in agents.values()), trimRecommended=True,
                             eligible=len(ready), kept=len(picks), fixedExtra=0, purposes=purposes,
                             shared=sum(len(v) > 1 for v in picks.values())))
    limit = finished // 3
    for index, row in enumerate(sorted(embryos, key=lambda r:(r['embryoScore'], len(r['rolls']),
                                        bool(r.get('managedSpareLock')), stable_key(r)), reverse=True)):
        if index < limit:
            row['decision'] = '保留'; row['reasons'].append(EMBRYO)
        row['explanation'].append(f'+0 胚子名额 {limit} 张（可用满级盘 {finished} 张）')
    if stats_only:
        for group in groups.values():
            for row in group:
                if row['decision'] == '弃置候选':
                    row.update(checkForDiscard=True, decision='待复核')
    return coverage
