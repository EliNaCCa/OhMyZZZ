"""Offline scoring for the inventory demonstration, over the plugin's own weighted scoring.

The demo passes the repository's ZOD disc mappings directly to ``score`` and
``ceiling``: an S disc's ``substats[*].upgrades`` is already its total roll
count.  The arithmetic is ``drive_disc_manager.disc_scoring``'s, shared with the
owned-stock plan.  This module deliberately does not choose a quality floor or
make any keep/discard decision.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drive_disc_manager import disc_scoring
from drive_disc_manager.disc_scoring import profession_weights
from drive_disc_manager.roster import priority_weights, stat_parts
from drive_disc_manager.store import equipment_key, equipment_keys
from drive_disc_manager.subscriptions import effective


def _canonical_suit(value: str, names: Mapping[str, str], reverse: Mapping[str, str]) -> str:
    return equipment_key(value, names, reverse)


def _rolls(disc: Mapping[str, Any]) -> dict[str, int]:
    return {sub['key']: sub['upgrades'] for sub in disc['substats']}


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
        ranked, unknown = priority_weights(values)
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


def opening_quality(disc, weights, *, future=False, main_c=False):
    """Return the shared gate's complete evidence on an unenhanced S disc."""
    return disc_scoring.opening_evidence(_rolls(disc), disc['mainStatKey'], str(disc['slotKey']), weights,
                                         future=future, main_c=main_c)


def score(disc: Mapping[str, Any], weights: Mapping[str, int]) -> int:
    """Current weighted rolls, in tenths; unweighted stats contribute zero."""
    return disc_scoring.score(_rolls(disc), weights)


def ceiling(disc: Mapping[str, Any], weights: Mapping[str, int]) -> int:
    """Optimistic weighted score at +15, in tenths, for a valid S disc."""
    return disc_scoring.ceiling(disc['level'], _rolls(disc), disc['mainStatKey'], weights)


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
