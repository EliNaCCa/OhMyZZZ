"""Compare this account's teams across the stages of a single rotation."""
from itertools import combinations
from typing import NamedTuple

from .optimizer import number


MODES = {'式舆防卫战': (3, 'S'), '危局强袭战': (2, '三星')}
DAMAGE_ROLES = {'强攻', '异常', '命破', '锋御'}


def team_candidates(owned):
    return combinations(sorted(set(owned)), 3)


def agent_labels(wiki):
    """{identity of any spelling of an agent's name: the host's own Chinese name for it}.

    The values are the host's names (zzz_od AgentEnum) and nothing else: they are what account_pool looks up in
    the host's roster for an agent's role, and what is saved in a player's teams. Where this plugin shows the
    game's own name for an agent instead of the host's (the host spells one of them wrong: see
    game_data.HOST_AGENT_NAMES), that spelling is a key here too, so that it resolves to the host's name.
    """
    from zzz_od.game_data.agent import AgentEnum
    from . import game_data
    from .roster import agent_id, identifier
    agents = [item.value for item in AgentEnum if item.value.agent_type.name != 'UNKNOWN']
    by_name = {agent_id(key): agent.agent_name for agent in agents for key in (agent.agent_id, agent.agent_name)}
    # folded straight from the name: whether the keep list has been built yet or not (after it has, agent_id
    # already answers this agent's identity key for it, which by_name holds as well)
    by_name.update({identifier(game_data.shown_agent_name(name)): name for name in game_data.HOST_AGENT_NAMES})
    for uid, row in wiki.get('character', {}).items():
        label = row.get('CHS')
        if label:
            label = by_name.get(agent_id(label), label)
            for key in (uid, row.get('EN'), row.get('code'), label):
                if key: by_name[agent_id(key)] = label
    return by_name


def account_pool(root, snapshot, wiki, *, labels=None):
    from zzz_od.game_data.agent import AgentEnum
    from .roster import agent_id
    from .store import config, known_agents, observed_agents, read, roster_showcase
    from .mys_roster import cached_roster, mindscape
    labels = agent_labels(wiki) if labels is None else labels
    agents = {item.value.agent_name:item.value for item in AgentEnum}
    declared = read(root/'challenge-preferences.json', {}).get('agents', {})
    cfg = config(root)
    show = roster_showcase(root, cfg)
    network = snapshot if snapshot.get('source') == 'ZZZ Packet Capture' else read(root/'network-inventory.json', {})
    pool = {}
    for name in sorted(observed_agents(snapshot) | observed_agents(network) | known_agents(root, showcase=show)):
        label = labels.get(agent_id(name), name)
        agent = agents.get(label)
        row = pool.setdefault(label, dict(role=agent.agent_type.value if agent else '',
                                          element=agent.dmg_type.value if agent else ''))
        row.update(declared.get(name, {}))
    def add_stat(name, stat, value, low, high):
        label = labels.get(agent_id(name), name)
        if label in pool and type(value) is int and low <= value <= high:
            pool[label][stat] = value

    def add_inventory(source):
        for field, attr, owner, stat, low, high in [
                ('characters', 'level', 'key', 'level', 1, 60),
                ('characters', 'mindscape', 'key', 'mindscape', 0, 6),
                ('wengines', 'modification', 'location', 'engineRank', 1, 5)]:
            for item in source.get(field, []):
                if isinstance(item, dict) and isinstance(item.get(owner), str):
                    add_stat(item[owner], stat, item.get(attr), low, high)

    def add_showcase():
        for actor, stats in show.get('training', {}).items():
            for stat, low, high in [('level', 1, 60), ('mindscape', 0, 6), ('engineRank', 1, 5)]:
                add_stat(actor, stat, stats.get(stat), low, high)

    if network is not snapshot and network.get('networkPreview'):
        add_inventory(network)
    add_showcase()
    add_inventory(snapshot)
    for row in cached_roster(root):
        add_stat(row['name'], 'level', row['level'], 1, 60)
        add_stat(row['name'], 'mindscape', mindscape(row), 0, 6)
        if row.get('weapon'):
            add_stat(row['name'], 'engineRank', row['weapon']['star'], 1, 5)
    return pool


class Lane(NamedTuple):
    fit: int
    surplus: int
    balance: int
    stunner_fit: int
    invested: int
    levels: int
    team: tuple
    mask: int
    weak: bool
    buff: bool
    resisted: bool

    def sort_key(self):
        return (-self.fit, self.surplus, -self.balance, -self.stunner_fit, -self.invested, -self.levels, self.team)


def relative_levels(pool):
    # Only compare levels inside a group of known, like-for-like alternatives.
    peers = {}
    for name, agent in pool.items():
        peers.setdefault((agent['role'], agent['element']), {})[name] = agent.get('level')
    result = dict.fromkeys(pool, 0)
    for group in peers.values():
        if all(type(level) is int and 1 <= level <= 60 for level in group.values()):
            highest = max(group.values())
            result.update({name:level-highest for name, level in group.items()})
    return result


def encounter_shortlist(pool, stages, needed, *, budget=25000):
    """Rank by explicit stage conditions until a score or clear time is available."""
    if not 1 <= needed <= len(stages) <= 3:
        raise ValueError('请核对本期关卡数量')
    # A party may use more than one damage dealer. A main matching the enemy's
    # weakness and a character able to use the selected buff are separate facts.
    levels = relative_levels(pool)
    parties = []
    bits = {name:1 << i for i, name in enumerate(sorted(pool))}
    for team in team_candidates(pool):
        elements = {pool[a]['element'] for a in team if pool[a]['role'] in DAMAGE_ROLES}
        if elements:
            roles = {pool[a]['role'] for a in team}
            investment = sum(pool[a].get('mindscape') == 6 and pool[a].get('engineRank') == 5 for a in team)
            parties.append((team, sum(bits[a] for a in team), elements, roles, investment,
                            sum(levels[a] for a in team)))
    options = []
    for stage in stages:
        rows = []
        for team, mask, elements, roles, investment, training in parties:
            if not stage.get('weak') and not stage.get('resist') and not stage.get('buffRole'):
                continue
            weak = bool(stage.get('weak')) and stage['weak'] in elements
            resisted = bool(stage.get('resist')) and elements == {stage['resist']}
            buff = bool(stage.get('buffRole')) and stage['buffRole'] in roles
            quality = int(weak) + int(buff) - int(resisted)
            # Among equal fits prefer covering more lanes with distinct carries.
            # Triple carries are still available if the player's roster requires it.
            surplus = sum(pool[a]['role'] in DAMAGE_ROLES for a in team) - 1
            balance = int('击破' in roles) + int('支援' in roles)
            stunner_elements = {pool[a]['element'] for a in team if pool[a]['role'] == '击破'}
            stunner_fit = int(stage.get('weak') in stunner_elements) - int(stage.get('resist') in stunner_elements)
            rows.append(Lane(quality, surplus, balance, stunner_fit, investment, training,
                             team, mask, weak, buff, resisted))
        options.append(sorted(rows, key=Lane.sort_key))
    best = None
    selected = []
    clipped = False
    groups = list(combinations([i for i, rows in enumerate(options) if rows], needed))
    for position, indexes in enumerate(groups):
        allowance = budget // (len(groups) - position)
        spent = 0
        tops = [options[i][0] for i in indexes]
        def rank(rows):
            return (tuple(sorted(row.fit for row in rows)), -sum(row.surplus for row in rows),
                    sum(row.balance for row in rows), sum(row.stunner_fit for row in rows),
                    tuple(sorted(row.invested for row in rows)),
                    sum(row.levels for row in rows))
        def visit(rows, mask):
            nonlocal best, selected, spent, clipped
            depth = len(rows)
            if best is not None and rank(rows + tops[depth:]) <= best:
                return
            if depth == needed:
                best, selected = rank(rows), list(zip(indexes, rows))
                return
            for row in options[indexes[depth]]:
                if spent >= allowance:
                    clipped = True
                    return
                spent += 1
                # Replacing this lane by any later row can only lower the rank.
                # Ignore collisions in the remaining lanes for an optimistic bound.
                branch = [*rows, row]
                if best is not None and rank(branch + tops[depth+1:]) <= best:
                    break
                if mask & row.mask:
                    continue
                visit(branch, mask | row.mask)
                if depth + 1 == needed or rank(rows + tops[depth:]) == best:
                    return
        visit([], 0)
        budget -= spent
    return [dict(stage=i, team=row.team, weak=row.weak, buff=row.buff, resisted=row.resisted) for i,row in selected], clipped


def reward_lineup(rotation, owned, *, labels=None):
    """Compare per-encounter results in game units. Never reuse a score across buffs or bosses."""
    default_needed, rating = MODES[rotation['mode']]
    needed = rotation.get('needed', default_needed)
    stages = rotation['stages']
    if type(needed) is not int or not 1 <= needed <= len(stages) <= 3:
        raise ValueError('请核对本期关卡数量')
    if not rotation.get('period') or any(not s.get('name') for s in stages) or len({s['name'] for s in stages}) != len(stages):
        raise ValueError('需要期数和各路关卡名称')
    owned = set(owned)
    from .roster import agent_id
    labels = labels or {}
    choices = []
    for stage in stages:
        target = number(stage['target'])
        if target <= 0 or stage['unit'] not in ('分', '秒'):
            raise ValueError('请填写本关的目标分数或通关时限')
        rows = []
        for record in stage.get('results', []):
            actors = [labels.get(agent_id(name), name) for name in record['team']]
            team = frozenset(actors)
            if len(team) != 3 or len(actors) != 3 or not team <= owned:
                continue
            value = number(record['value'])
            if value < 0 or (value == 0 and stage['unit'] == '秒'):
                raise ValueError('请核对关卡成绩')
            progress = target / value if stage['unit'] == '秒' else value / target
            resources = frozenset(('agent', agent) for agent in team)
            resources |= frozenset(('equipment', item) for item in record.get('gear', []))
            rows.append((resources, progress, dict(record, team=actors)))
        choices.append(rows)

    best_key = best = None
    for indexes in combinations(range(len(stages)), needed):
        def visit(offset, used, picked):
            nonlocal best_key, best
            if offset == needed:
                scores = sorted(row[1] for row in picked)
                # Reward comes first. Next improve the weakest required clear's margin.
                key = (sum(score >= 1 for score in scores), *scores)
                if best_key is None or key > best_key:
                    best_key = key
                    best = [dict(stage=stages[i]['name'], team=row[2]['team'], value=row[2]['value'],
                                 unit=stages[i]['unit'], target=stages[i]['target'], passed=row[1]>=1)
                            for i, row in zip(indexes, picked, strict=True)]
                return
            for row in choices[indexes[offset]]:
                if used.isdisjoint(row[0]):
                    visit(offset+1, used | row[0], [*picked, row])
        visit(0, frozenset(), [])
    return dict(needed=needed, rating=rating, cleared=best_key[0] if best_key else 0, lineup=best or [])
