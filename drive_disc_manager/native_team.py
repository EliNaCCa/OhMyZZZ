"""Create and edit player-defined parties using the existing per-agent profiles."""
from copy import deepcopy
from itertools import permutations, product
from uuid import uuid4

from .store import digest

# Equipment preferences that belong to one agent in one actual three-agent lineup.
LINEUP_FIELDS = ('discSetPlans', 'teamSlotMains', 'teamWEngines', 'windows', 'windowsEnabled', 'mainWindow')
# Fields that make a profile a member of one native party; a member leaving the party loses all of them.
PARTY_FIELDS = ('bangboo', 'nativeTeamId', 'nativeTeamName', 'nativeSlot', 'nativeCandidates',
                'nativeBangbooCandidates', 'nativeVariants', 'nativeLinkedSlots')
# Party-level fields: never copied from another party and never kept in an agent's saved preset.
TEAM_FIELDS = ('name', 'simultaneous', 'squad', 'lineupId', 'encounter', 'nativeCreated', *PARTY_FIELDS)


def profile_agent(profile):
    return (profile.get('request') or {}).get('characterName') or profile.get('agentKey') or ''


def roster_key(names):
    """Stable key of an actual lineup, independent of slot order."""
    return digest(sorted(names))


def team_slots(profiles, canonical):
    """Return the party's active profiles in slot order and each slot's candidate agents.

    When members were changed outside this editor, slots keep their candidates and gain the member now in them.
    """
    names = [canonical(profile_agent(profile)) for profile in profiles]
    saved = next((profile['nativeCandidates'] for profile in profiles if profile.get('nativeCandidates')), None)
    if not (isinstance(saved, list) and len(saved) == len(profiles) and all(isinstance(slot, list) for slot in saved)):
        return list(profiles), [[name] for name in names]
    candidates = [[canonical(name) for name in slot if isinstance(name, str)] for slot in saved]
    positions = [profile.get('nativeSlot') for profile in profiles]
    if all(type(slot) is int for slot in positions) and set(positions) == set(range(len(profiles))):
        ordered = sorted(zip(positions, profiles, names), key=lambda entry: entry[0])
        return [profile for _, profile, _ in ordered], [
            list(dict.fromkeys([*slot, name])) for slot, (_, _, name) in zip(candidates, ordered)]
    for order in permutations(range(len(profiles))):
        if all(names[i] in slot for i, slot in zip(order, candidates)):
            return [profiles[i] for i in order], candidates
    return list(profiles), [list(dict.fromkeys([*slot, name])) for slot, name in zip(candidates, names)]


def move_candidates(slots, source, start, target, end, *, linked=False):
    """Swap two portraits and resolve duplicate starters without modifying the supplied slots.

    Slots 0–2 hold agents. Slot 3, when supplied, holds Bangboo. Empty draft slots have no starter.
    """
    moved = [list(slot) for slot in slots]
    origin, destination = moved[source], moved[target]
    if destination:
        origin[start], destination[end] = destination[end], origin[start]
    else:
        destination.append(origin.pop(start))
    if source == target and linked and source in (1, 2):
        partner = moved[3 - source]
        if max(start, end) >= len(partner):
            raise ValueError('请先给二、三号位选相同数量的候选，再拖动配对')
        partner[start], partner[end] = partner[end], partner[start]
    if any(len(slot) != len(set(slot)) for slot in moved):
        raise ValueError('同一位置不能重复放入该代理人')

    agents = moved[:3]
    starters = [slot[0] for slot in agents if slot]
    if len(set(starters)) == len(starters) and not (
            linked and any(left == right for left, right in zip(agents[1], agents[2]))):
        return moved

    # When dropping onto a bench swaps its occupant into the source's first cell, that is the promotion.
    promoted = source if start == 0 and end != 0 else target
    choices = [(0,) if index == promoted or not slot else range(len(slot)) for index, slot in enumerate(agents)]
    best_score = best = None
    for picks in product(*choices):
        lineup = {slot[pick] for slot, pick in zip(agents, picks) if slot}
        if len(lineup) != len(starters):
            continue
        # Prefer a whole linked pair, then disturb the fewest other starters and use the nearest candidates.
        split_pair = linked and picks[1] != picks[2]
        score = (split_pair, sum(pick != 0 for pick in picks), sum(picks))
        if best_score is not None and score >= best_score:
            continue
        if linked and len(agents[1]) == len(agents[2]) == 2:
            # One remaining pair cannot be rearranged if both of its agents are the same.
            if agents[1][1 - picks[1]] == agents[2][1 - picks[2]]:
                continue
        best_score, best = score, picks
    if best is None:
        raise ValueError('首发或关联候选重复，无法补位，请先添加候选或调整候选配对')
    for slot, pick in zip(agents, best):
        if pick:
            slot[0], slot[pick] = slot[pick], slot[0]

    if linked:
        # Preserve the other linked rows. A matching bench row can swap with any other bench row:
        # names are unique within each slot, so neither row can then contain a duplicate.
        left, right = agents[1:3]
        bench = right if len(right) > len(left) or (len(left) == len(right) and promoted != 2) else left
        conflicts = [i for i in range(1, min(len(left), len(right))) if left[i] == right[i]]
        while conflicts:
            i = conflicts.pop()
            other = conflicts.pop() if conflicts else (2 if i == 1 else i - 1)
            bench[i], bench[other] = bench[other], bench[i]
    return moved


def _squad_names(profile, canonical):
    return {canonical(row['agent']) for row in profile.get('squad', []) if isinstance(row, dict) and row.get('agent')}


def team_library(profiles, canonical):
    """Group the profiles into whole parties: lists of profile indices, ordered by their first profile.

    A native party is every profile sharing its nativeTeamId and simultaneous group, as long as its agents are
    distinct. A legacy party without an id is accepted only where it is unambiguous: the three id-less profiles of
    a group whose squads name no outsider, or three profiles of a bigger group whose squads name each other.
    Every other profile is its own single-profile entry.
    """
    names = [canonical(profile_agent(profile)) for profile in profiles]
    teams = []
    assigned = set()
    native = {}
    legacy = {}
    for index, profile in enumerate(profiles):
        group = profile.get('simultaneous')
        if group and profile.get('nativeTeamId'):
            native.setdefault((profile['nativeTeamId'], group), []).append(index)
        elif group and names[index]:
            legacy.setdefault(group, []).append(index)
    for members in native.values():
        roster = {names[i] for i in members}
        if len(members) <= 3 and all(roster) and len(roster) == len(members):
            teams.append(members)
            assigned.update(members)
    for members in legacy.values():
        roster = {names[i] for i in members}
        if len(members) == 3 and len(roster) == 3 and all(
                _squad_names(profiles[i], canonical) <= roster - {names[i]} for i in members):
            teams.append(members)
            assigned.update(members)
            continue
        by_name = {}
        for i in members:
            by_name.setdefault(names[i], []).append(i)
        for i in members:
            roster = {names[i], *_squad_names(profiles[i], canonical)}
            if i in assigned or len(roster) != 3 or any(len(by_name.get(name, ())) != 1 for name in roster):
                continue
            team = sorted(by_name[name][0] for name in roster)
            if all(j not in assigned and {names[j], *_squad_names(profiles[j], canonical)} == roster for j in team):
                teams.append(team)
                assigned.update(team)
    teams.extend([index] for index in range(len(profiles)) if index not in assigned)
    teams.sort(key=min)
    return teams


def team_label(profiles, indices, canonical):
    """Library caption: party name and slot-ordered agents, or the profile name of a single profile."""
    members = [profiles[i] for i in indices]
    if len(members) == 1 and not members[0].get('nativeTeamId'):
        return members[0]['name']
    ordered, _ = team_slots(members, canonical)
    title = next((p['nativeTeamName'] for p in members if p.get('nativeTeamName')), '') or members[0].get('simultaneous', '')
    return f"{title} · {' / '.join(canonical(profile_agent(profile)) for profile in ordered)}"


def native_team_indices(profiles, index, canonical):
    """Return the profile indices of the party the selected profile belongs to."""
    if not 0 <= index < len(profiles):
        raise ValueError('请先选择要编辑的配队')
    selected = profiles[index]
    if not selected.get('simultaneous'):
        raise ValueError('单人方案没有整队分组，请用「新建配队」选择三位代理人')
    entry = next(team for team in team_library(profiles, canonical) if index in team)
    team_id = selected.get('nativeTeamId')
    if len(entry) == 1 and not (team_id and sum(p.get('nativeTeamId') == team_id for p in profiles) == 1):
        raise ValueError('无法从这一组识别所选的三人队伍，请先用「管理方案 → 队伍成员」核对成员')
    return entry


def _detach_profile(profile):
    detached = {field: value for field, value in profile.items() if field not in PARTY_FIELDS}
    detached.update(simultaneous='', squad=[])
    return detached


def _team_lineups(by_agent):
    variants = {}
    for profile in by_agent.values():
        variants.update(profile.get('nativeVariants') or {})
    if len(by_agent) == 3:
        key = roster_key(by_agent)
        # A freshly saved active lineup is also the most recent source for returning candidates.
        variants.pop(key, None)
        variants[key] = dict(roster=sorted(by_agent), members={
            name: {field: value for field, value in profile.items() if field not in TEAM_FIELDS}
            for name, profile in by_agent.items()})
    return variants


def archive_team_lineups(profiles, indices, history, canonical):
    """Archive the deleted team's actual lineups, replacing older snapshots of the same roster."""
    by_agent = {canonical(profile_agent(profiles[i])): profiles[i] for i in indices}
    return {**(history or {}), **deepcopy(_team_lineups(by_agent))}


def remove_team(profiles, indices):
    """Delete the selected library entry, keeping adopted profiles as independent presets.

    Return the remaining profiles and the names of profiles actually deleted, in library order.
    """
    selected = set(indices)
    if not selected or any(not 0 <= i < len(profiles) for i in selected):
        raise ValueError('原配队已变化，请重新选择要删除的配队')
    remaining, removed = [], []
    for index, profile in enumerate(profiles):
        if index not in selected:
            remaining.append(profile)
        elif profile.get('nativeTeamId') and not profile.get('nativeCreated'):
            remaining.append(_detach_profile(profile))
        else:
            removed.append(profile['name'])
    return remaining, removed


def _unique_name(names, group, agent):
    stem = f'{group} · {agent}'
    name = stem
    serial = 2
    while name in names:
        name = f'{stem}（{serial}）'
        serial += 1
    return name


def apply_native_team(profiles, original_indices, values, *, canonical, agent_key=None, history=None, ranks=None):
    """Atomically update one party, retaining each unchanged member's complete profile.

    Native-created profiles for removed members are deleted. An imported profile is only detached, so adopting
    an old party never destroys its target, output windows, or set plans. Each slot keeps its candidate agents.
    Before the lineup changes, every member's profile is saved under the old lineup; a member of a lineup seen
    before gets that lineup's equipment preferences back. A lineup seen for the first time starts from the
    staying members' current settings, an entering candidate's last saved profile in this party, or a complete
    target from another party; otherwise the new member stays disabled until the player chooses a real target.
    """
    if len(set(original_indices)) != len(original_indices) or any(not 0 <= i < len(profiles) for i in original_indices):
        raise ValueError('原配队已变化，请重新打开整队编辑')
    members = values.get('members', [])
    if len(members) != 3:
        raise ValueError('每队需要三位代理人')
    group = values.get('simultaneous', '').strip()
    if not group:
        raise ValueError('请填写同时出场组名称')
    team_name = values.get('name', '').strip() or group
    bangboo = values.get('bangboo', '').strip()
    bangboos = []
    for entry in [bangboo, *(values.get('bangbooCandidates') or ())]:
        entry = entry.strip() if isinstance(entry, str) else ''
        if entry and all(entry.casefold() != known.casefold() for known in bangboos):
            bangboos.append(entry)
    member_names = []
    member_ranks = {}
    for member in members:
        name = canonical(member.get('agent', '').strip())
        if not name:
            raise ValueError('请选择三位代理人')
        if name in member_names:
            raise ValueError('同一队伍不能重复选择代理人')
        rank = (ranks or {}).get(name, member.get('mindscape', 0))
        if type(rank) is not int or not 0 <= rank <= 6:
            raise ValueError('影画可选 0 到 6 影')
        member_names.append(name)
        member_ranks[name] = rank
    slots = values.get('candidates') or [[] for _ in member_names]
    if len(slots) != len(member_names):
        raise ValueError('每个位置需要一组候选代理人')
    candidates = [list(dict.fromkeys([name, *(canonical(other.strip()) for other in slot
                                             if isinstance(other, str) and other.strip())]))
                  for name, slot in zip(member_names, slots)]
    linked = values.get('linked') is True
    if linked:
        if len(candidates[1]) != len(candidates[2]):
            raise ValueError('二、三号位已连接，请为两边选择相同数量的候选')
        if any(left == right for left, right in zip(candidates[1], candidates[2])):
            raise ValueError('二、三号位连接的同一组候选不能是同一位代理人')

    originals = [profiles[i] for i in original_indices]
    original_by_agent = {}
    for profile in originals:
        key = canonical(profile_agent(profile))
        if not key or key in original_by_agent:
            raise ValueError('原配队有重复或无法识别的代理人，请先核对队伍成员')
        original_by_agent[key] = profile

    original_set = set(original_indices)
    other_members = 0
    for index, profile in enumerate(profiles):
        if index in original_set or profile.get('simultaneous') != group:
            continue
        other_members += 1
        actor = canonical(profile_agent(profile))
        if actor in member_names:
            raise ValueError(f'同时出场组「{group}」已经有{actor}，请选择其他分组')
        if bangboo and profile.get('bangboo', '').strip().casefold() == bangboo.casefold():
            raise ValueError(f'同时出场组「{group}」已经使用邦布「{bangboo}」')
    if other_members + len(member_names) > 9:
        raise ValueError(f'同时出场组「{group}」最多容纳三队')
    team_ids = {profile.get('nativeTeamId') for profile in originals}
    team_id = next(iter(team_ids)) if len(team_ids) == 1 else None
    if not team_id or any(profile.get('nativeTeamId') == team_id and profile.get('simultaneous') == group
                          for index, profile in enumerate(profiles) if index not in original_set):
        team_id = uuid4().hex

    variants = _team_lineups(original_by_agent)
    new_key = roster_key(member_names)
    # Existing teams own their preferences. Only new teams consult deletion history, by exact roster.
    source = variants if originals else (history or {})
    stored = (source.get(new_key) or {}).get('members', {})
    taken = {profile['name'] for index, profile in enumerate(profiles) if index not in original_set}
    taken.update(profile['name'] for name, profile in original_by_agent.items()
                 if name in member_names or not profile.get('nativeCreated'))

    current = {}
    for slot, name in enumerate(member_names):
        old = original_by_agent.get(name)
        saved = stored.get(name)
        if old is not None:
            profile = dict(old)
            if saved is not None:
                for field in LINEUP_FIELDS:
                    if field in saved:
                        profile[field] = deepcopy(saved[field])
                    else:
                        profile.pop(field, None)
        else:
            seed = saved or next((entry['members'][name] for entry in reversed(variants.values())
                                  if name in entry.get('members', {})), None)
            donor = None if seed is not None else next(
                (profile for i, profile in enumerate(profiles)
                 if i not in original_set and canonical(profile_agent(profile)) == name
                 and profile.get('enabled', True) and not profile.get('needsTarget')
                 and (profile.get('request') or {}).get('characterName')), None)
            if seed is not None or donor is not None:
                profile = {key: deepcopy(value) for key, value in (seed or donor).items() if key not in TEAM_FIELDS}
            else:
                profile = dict(request=dict(characterName=name), enabled=False, needsTarget=True)
                key = agent_key(name) if agent_key is not None else None
                if key:
                    profile['agentKey'] = key
            profile.update(name=_unique_name(taken, team_name, name), nativeCreated=True)
            taken.add(profile['name'])
        profile.update(simultaneous=group, mindscape=member_ranks[name], nativeTeamId=team_id, nativeTeamName=team_name)
        profile['nativeSlot'] = slot
        if bangboo:
            profile['bangboo'] = bangboo
        else:
            profile.pop('bangboo', None)
        if bangboos:
            profile['nativeBangbooCandidates'] = bangboos
        else:
            profile.pop('nativeBangbooCandidates', None)
        current[name] = profile

    # The active lineup lives in the profiles themselves. Keep the rest even if a candidate was removed.
    variants.pop(new_key, None)
    for name, profile in current.items():
        previous = {canonical(row.get('agent', '')): row for row in profile.get('squad', []) if isinstance(row, dict)}
        squad = []
        for other in member_names:
            if other == name:
                continue
            row = dict(previous.get(other, {}))
            row.update(agent=other, mindscape=member_ranks[other])
            squad.append(row)
        profile['squad'] = squad
        profile['nativeCandidates'] = candidates
        if linked:
            profile['nativeLinkedSlots'] = True
        else:
            profile.pop('nativeLinkedSlots', None)
        if variants:
            profile['nativeVariants'] = variants
        else:
            profile.pop('nativeVariants', None)

    updated = list(profiles)
    remaining = dict(current)
    removed = []
    for index, old in zip(original_indices, originals):
        key = canonical(profile_agent(old))
        if key in remaining:
            updated[index] = remaining.pop(key)
        elif old.get('nativeCreated'):
            updated[index] = None
            removed.append(old['name'])
        else:
            updated[index] = _detach_profile(old)
    updated = [profile for profile in updated if profile is not None]
    updated.extend(remaining[name] for name in member_names if name in remaining)

    from .allocation import group_conflict
    conflict = group_conflict(profile for profile in updated if profile.get('simultaneous') == group)
    if conflict:
        raise ValueError(conflict)
    return updated, removed, current[member_names[0]]['name']

