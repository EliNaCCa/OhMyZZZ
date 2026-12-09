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


def opening(rolls, main, slot, weights, *, future=False, main_c=False):
    """Observed (hits, score) on an unenhanced S disc and the (hits, score) it needs to open a trial.

    The old opening baseline is one useful line of three or two of four, and two for a future use.
    It is scaled to how many weighted lines this use can show at all and rounded up. A main DPS needs
    two useful lines on slots 1-3 (one when only one can appear) and one line of the lowest weight on
    slots 4-6. A use with nothing to hit never opens: at least one useful line is always required.
    """
    visible = len(rolls)
    if visible not in (3, 4):
        return 0, 0, 1, 1
    best = legal(weights, main)
    attainable = best[:visible]
    if main_c and not future and slot in ('1', '2', '3'):
        min_hits = max(1, min(2, len(attainable)))
        count = max(1, len(attainable))
        min_score = max(1, (sum(attainable) * min_hits + count - 1) // count)
    elif main_c and not future:
        min_hits, min_score = 1, best[-1] if best else 1
    else:
        baseline = 2 if future or visible == 4 else 1
        min_hits = max(1, (len(attainable) * baseline + visible - 1) // visible)
        min_score = max(1, (sum(attainable) * baseline + visible - 1) // visible)
    hits = sum(weights.get(stat, 0) > 0 for stat in rolls)
    return hits, score(rolls, weights), min_hits, min_score


def profession_weights(samples):
    """A profession default: stats a majority of at least two agents recommend, at their median weight."""
    by_stat = {}
    for weights in samples:
        for stat, weight in weights.items():
            by_stat.setdefault(stat, []).append(weight)
    return {stat: median_low(weights) for stat, weights in by_stat.items()
            if len(samples) >= 2 and 2 * len(weights) > len(samples)}
