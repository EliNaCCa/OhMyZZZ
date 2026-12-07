"""Offline scoring primitives for the inventory demonstration.

The demo passes the repository's ZOD disc mappings directly to ``score`` and
``ceiling``: an S disc's ``substats[*].upgrades`` is already its total roll
count.  This module deliberately does not choose a quality floor or make any
keep/discard decision.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from collections import defaultdict
from statistics import median_low
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drive_disc_manager.roster import stat_parts
from drive_disc_manager.store import equipment_key, equipment_keys
from drive_disc_manager.subscriptions import effective


# Integer tenths keep all scores exact.  Both > and >= start a lower tier;
# =, comma, slash, pipe and a newline join recommendations at the same tier.
TIER_WEIGHTS = (10, 7, 4)
LOWEST_TIER_WEIGHT = 2
_SPLIT_PRIORITY = re.compile(r'(>=|>|=|[,/|\n])')


def _canonical_suit(value: str, names: Mapping[str, str], reverse: Mapping[str, str]) -> str:
    return equipment_key(value, names, reverse)


def _priority_weights(values: list[str]) -> tuple[dict[str, int], set[str]]:
    weights: dict[str, int] = {}
    unknown: set[str] = set()
    for value in values:
        tier = 0
        for part in _SPLIT_PRIORITY.split(value):
            if not part.strip():
                continue
            if part in ('>', '>='):
                # An unknown recommendation still consumes its tier.  A known
                # token after it must not accidentally inherit a higher score.
                tier += 1
                continue
            if part == '=' or part in ',/|\n':
                continue
            stats, unrecognized = stat_parts('subs', [part])
            unknown.update(unrecognized)
            weight = TIER_WEIGHTS[tier] if tier < len(TIER_WEIGHTS) else LOWEST_TIER_WEIGHT
            for stat in stats:
                # Multiple build/guide rows are alternatives.  Preserve the
                # strongest explicit recommendation rather than averaging them.
                weights[stat] = max(weight, weights.get(stat, 0))
    return weights, unknown


def role_rules(rules: Mapping[str, Any], cfg: Mapping[str, Any], names: Mapping[str, str],
               agent: Mapping[str, Any]) -> dict[str, Any]:
    """Compile one roster entry into the demo's small, typed data contract.

    ``agent`` is a ``roster.roster_catalog``-style mapping with ``name`` (or
    ``label``), ``builds`` and ``guides``.  ``rules`` is the saved rules snapshot
    and ``names`` maps canonical suit keys to display names.  The result has:
      name: str
      sets4, sets2: tuples of canonical suit keys
      mains: {'4'|'5'|'6': set of main-stat keys}
      weights: {substat key: integer tenths}
      warnings: unrecognized source terms, present only when non-empty
    """
    fields = rules.get('fields', {})
    overrides = cfg.get('overrides', {})
    reverse = equipment_keys(names)
    sets4: set[str] = set()
    sets2: set[str] = set()
    mains = {slot: set() for slot in '456'}
    weights: dict[str, int] = {}
    warnings: list[str] = []
    explicit_substats = False

    roles = [('build', name) for name in agent.get('builds', ())]
    roles += [('guide', name) for name in agent.get('guides', ())]
    for source, role in roles:
        prefix = f'{source}/{role}/'
        groups = ('sets4', 'sets2') if source == 'build' else ('sets4',)
        for group in groups:
            key = prefix + group
            values = effective(fields.get(key), overrides.get(key)) or []
            accepted = {_canonical_suit(value, names, reverse) for value in values}
            (sets4 if group == 'sets4' else sets2).update(accepted)
        for slot in '456':
            key = prefix + 'slot' + slot
            values = effective(fields.get(key), overrides.get(key)) or []
            stats, unknown = stat_parts('slot' + slot, values)
            mains[slot].update(stats)
            for token in sorted(unknown):
                warnings.append(f'{key}: 未识别主词条 {token}')
        key = prefix + 'subs'
        override = overrides.get(key)
        explicit_substats |= bool(override and override['mode'] == 'only')
        values = effective(fields.get(key), override) or []
        ranked, unknown = _priority_weights(values)
        for stat, weight in ranked.items():
            weights[stat] = max(weight, weights.get(stat, 0))
        for token in sorted(unknown):
            warnings.append(f'{key}: 未识别副词条 {token}')

    result = dict(name=agent.get('name') or agent.get('label') or '',
                  sets4=tuple(sorted(sets4)), sets2=tuple(sorted(sets2)),
                  mains=mains, weights=weights,
                  weightSource='角色' if weights or explicit_substats else None)
    if warnings:
        result['warnings'] = warnings
    return result


def profession_weights(samples):
    """Only use stats supported by a majority of distinct agents with readable guides."""
    by_stat = defaultdict(list)
    for weights in samples:
        for stat, weight in weights.items():
            by_stat[stat].append(weight)
    return {stat: median_low(weights) for stat, weights in by_stat.items()
            if len(samples) >= 2 and 2 * len(weights) > len(samples)}


def opening_quality(disc, weights, *, future=False, main_c=False):
    """Return observed hits/score and their floors on an unenhanced S disc."""
    visible = len(disc['substats'])
    if visible not in (3, 4):
        return 0, 0, 1, 1
    legal = sorted((weight for stat, weight in weights.items()
                    if stat != disc['mainStatKey'] and weight > 0), reverse=True)
    attainable = legal[:visible]
    if main_c and not future and disc['slotKey'] in '123':
        min_hits = max(1, min(2, len(attainable)))
        count = max(1, len(attainable))
        min_score = max(1, (sum(attainable) * min_hits + count - 1) // count)
    elif main_c and not future:
        min_hits, min_score = 1, legal[-1] if legal else 1
    else:
        baseline = 2 if future or visible == 4 else 1
        min_hits = max(1, (len(attainable) * baseline + visible - 1) // visible)
        min_score = max(1, (sum(attainable) * baseline + visible - 1) // visible)
    hits = sum(weights.get(sub['key'], 0) > 0 for sub in disc['substats'])
    return hits, score(disc, weights), min_hits, min_score


def score(disc: Mapping[str, Any], weights: Mapping[str, int]) -> int:
    """Current weighted rolls, in tenths; unweighted stats contribute zero."""
    return sum(weights.get(sub['key'], 0) * sub['upgrades'] for sub in disc['substats'])


def ceiling(disc: Mapping[str, Any], weights: Mapping[str, int]) -> int:
    """Optimistic weighted score at +15, in tenths, for a valid S disc.

    Every remaining enhancement can hit the best visible weighted line.  On a
    three-line disc the first event instead reveals the best possible missing
    weighted line (never the main stat or an existing line), and only later
    events can enhance it.  This is an upper bound, not a predicted roll path.
    """
    current = score(disc, weights)
    remaining = 5 - disc['level'] // 3
    if remaining <= 0:
        return current
    substats = disc['substats']
    visible = {sub['key'] for sub in substats}
    visible_best = max((weights.get(stat, 0) for stat in visible), default=0)
    if len(substats) == 4:
        return current + remaining * visible_best

    # Actual S discs have three lines here.  The reveal consumes one event.
    missing_best = max((weight for stat, weight in weights.items()
                        if stat not in visible and stat != disc['mainStatKey']), default=0)
    return current + missing_best + (remaining - 1) * max(visible_best, missing_best)


def matrix_votes(rules: Mapping[str, Any], names: Mapping[str, str]) -> dict[tuple[str, str, str], int]:
    """Recover numeric Set+Main votes from saved source cells.

    Keys are ``(canonical suit, '4'|'5'|'6', main-stat key)``.  Numeric zeroes
    are retained; blank, malformed and unrecognized cells contribute nothing.
    """
    reverse = equipment_keys(names)
    votes: dict[tuple[str, str, str], int] = {}
    for key, sources in rules.get('sourceCells', {}).items():
        parts = key.split('/')
        if len(parts) != 3 or parts[0] != 'matrix' or parts[2] not in '456':
            continue
        suit = _canonical_suit(parts[1], names, reverse)
        slot = parts[2]
        for evidence in sources.values():
            for cell in evidence.get('cells', ()):
                if len(cell) != 3:
                    continue
                _, heading, raw = cell
                text = str(raw).strip()
                if not text.isdecimal():
                    continue
                stats, unknown = stat_parts('slot' + slot, [heading])
                if unknown or len(stats) != 1:
                    continue
                identity = (suit, slot, next(iter(stats)))
                votes[identity] = votes.get(identity, 0) + int(text)
    return votes
