"""Weighted substat scoring shared by the owned-stock plan and the read-only demo.

Weights are integer tenths per roll, so every score is exact; a stat without a weight scores zero.
``rolls`` maps each visible substat of an S disc to its roll count, the opening roll included.
"""
from statistics import median_low


# A recommendation tier's weight. Tiers after the third share the lowest weight.
TIER_WEIGHTS = (10, 7, 4)
LOWEST_TIER_WEIGHT = 2
# The +15 quality line (2.0) a disc has to beat while a use still has free spare slots.
QUALITY_FLOOR = 20
# An S disc's enhancement events: +3, +6, +9, +12 and +15.
EVENTS = 5


def legal(weights, main):
    """Weights the main stat leaves possible as substats, best first."""
    return sorted((weight for stat, weight in weights.items() if stat != main and weight > 0), reverse=True)


def score(rolls, weights):
    return sum(weights.get(stat, 0) * count for stat, count in rolls.items())


def ceiling(level, rolls, main, weights):
    """The best weighted score this disc can still reach at +15.

    Every remaining event may hit the best visible weighted line. On a three-line disc the next event
    instead reveals the best missing weighted line (never the main stat or a visible line), and only
    later events can enhance it. An upper bound, not a predicted roll path.
    """
    current = score(rolls, weights)
    remaining = EVENTS - level // 3
    if remaining <= 0:
        return current
    visible_best = max((weights.get(stat, 0) for stat in rolls), default=0)
    if len(rolls) >= 4:
        return current + remaining * visible_best
    missing_best = max((weight for stat, weight in weights.items() if stat not in rolls and stat != main), default=0)
    return current + missing_best + (remaining - 1) * max(visible_best, missing_best)


def perfect(main, weights):
    """The theoretical +15 limit for this main stat: four lines, all five events on the best one."""
    best = legal(weights, main)
    return best[0] * (1 + EVENTS) + sum(best[1:4]) if best else 0


def _opening_values(rolls, main, slot, weights, future, main_c):
    """Numeric gate shared by the hot predicate and the deliberately richer display evidence."""
    legal_weights = {stat:weight for stat, weight in weights.items() if stat != main and weight > 0}
    ordered = sorted(legal_weights, key=lambda stat:(-legal_weights[stat], stat))
    best = [legal_weights[stat] for stat in ordered]
    highest = best[0] if best else 0
    priority_weight = (7 * highest + 9) // 10 if highest else 1
    priority_ok = any(stat in rolls for stat in ordered if 10 * legal_weights[stat] >= 7 * highest)
    visible = len(rolls)
    hits = sum(stat in legal_weights for stat in rolls)
    points = score(rolls, legal_weights)
    if visible not in (3, 4):
        return (points, hits, 1, 1, 1, 1, 1, 1, highest, priority_weight, False,
                legal_weights, ordered)
    if len(best) == 1:
        standard_hits, standard_score = 1, best[0]
    elif visible == 3 and slot in ('1', '2', '3'):
        standard_hits = 2
        standard_score = (17 * sum(best[:2]) + 19) // 20
    elif visible == 4 and slot in ('1', '2', '3'):
        standard_hits, standard_score = 2, sum(best[:2])
    elif visible == 3:
        standard_hits, standard_score = 1, highest
    else:
        standard_hits = 2
        standard_score = (17 * sum(best[:2]) + 19) // 20
    attainable = best[:visible]
    if main_c and not future and slot in ('1', '2', '3'):
        base_hits = max(1, min(2, len(attainable)))
        count = max(1, len(attainable))
        base_score = (sum(attainable) * base_hits + count - 1) // count
    elif main_c and not future:
        base_hits, base_score = 1, best[-1] if best else 1
    else:
        baseline = 2 if future or visible == 4 else 1
        base_hits = max(1, (len(attainable) * baseline + visible - 1) // visible)
        base_score = (sum(attainable) * baseline + visible - 1) // visible
    min_hits = max(1, standard_hits, base_hits)
    min_score = max(1, standard_score, base_score)
    passes = visible in (3, 4) and hits >= min_hits and points >= min_score and priority_ok
    return (points, hits, min_hits, min_score, standard_hits, standard_score, base_hits, base_score,
            highest, priority_weight, passes, legal_weights, ordered)


def opening_pass(rolls, main, slot, weights, *, future=False, main_c=False):
    """Allocation-light predicate for coverage and roll-search callers that need no display evidence."""
    return _opening_values(rolls, main, slot, weights, future, main_c)[10]


def opening_evidence(rolls, main, slot, weights, *, future=False, main_c=False):
    """The complete +0 gate for one use, with exact integer arithmetic and display evidence.

    A use's main stat is never a legal substat. At least one visible line must reach 70% of the
    highest remaining weight. Slots 1-3 ask for two lines and 85% of the best two weights on a
    three-liner, or the full best-two sum on a four-liner. Slots 4-6 ask for one line at the best
    weight on a three-liner, or two lines at 85% of the best-two sum on a four-liner. If only one
    weighted stat is legal, its actual one-roll value is the new requirement on either slot type.
    The previous profession/future-use floors still apply wherever they were higher: this gate only
    tightens an existing use, never reopens one that the old proportional rule would have rejected.
    """
    (points, hits, min_hits, min_score, standard_hits, standard_score, base_hits, base_score,
     highest, priority_weight, passes, legal_weights, ordered) = _opening_values(
        rolls, main, slot, weights, future, main_c)
    priority_stats = [stat for stat in ordered if 10 * legal_weights[stat] >= 7 * highest]
    priority_hits = [stat for stat in priority_stats if stat in rolls]
    stat_scores = [dict(stat=stat, rolls=count, weight=legal_weights.get(stat, 0),
                        score=legal_weights.get(stat, 0) * count) for stat, count in rolls.items()]
    return dict(score=points, requiredScore=min_score, hits=hits, requiredHits=min_hits,
                standardRequiredScore=standard_score, standardRequiredHits=standard_hits,
                baseRequiredScore=base_score, baseRequiredHits=base_hits,
                statScores=stat_scores, priorityStats=priority_stats, priorityHits=priority_hits,
                highestWeight=highest, priorityWeight=priority_weight,
                legalWeights={stat:legal_weights[stat] for stat in ordered}, passes=passes)


def opening(rolls, main, slot, weights, *, future=False, main_c=False):
    """Observed hits/score and their required values, for callers that only need the four numbers."""
    points, hits, min_hits, min_score = _opening_values(rolls, main, slot, weights, future, main_c)[:4]
    return hits, points, min_hits, min_score


def profession_weights(samples):
    """A profession default: stats a majority of at least two agents recommend, at their median weight."""
    by_stat = {}
    for weights in samples:
        for stat, weight in weights.items():
            by_stat.setdefault(stat, []).append(weight)
    return {stat: median_low(weights) for stat, weights in by_stat.items()
            if len(samples) >= 2 and 2 * len(weights) > len(samples)}
