"""Whether each agent's additional ability (额外能力) is on in a lineup, for the lineup a party fields now and for every
other lineup its slot candidates allow.

The facts come from assets/agent_traits.json (scripts/update_agent_traits.py writes it from the official wikis):
an agent's attribute, specialty, faction, whether it can parry-assist, and the trigger sentence of its ability,
"队伍中存在[击破]角色或与自身阵营相同的角色时触发". A sentence this module cannot read in full, an agent the table
does not have, or a teammate fact the table lacks make the answer unknown; nothing is guessed.
"""
from functools import lru_cache
from itertools import product
import json
from pathlib import Path
import re

from .roster import agent_id, identifier

TRAITS = Path(__file__).with_name('assets')/'agent_traits.json'
PROFESSIONS = ('强攻', '击破', '异常', '支援', '防护', '命破', '锋御')
ACTIVE, INACTIVE, MIXED, UNKNOWN = 'active', 'inactive', 'mixed', 'unknown'
STATE_TEXT = {ACTIVE: '额外能力生效', INACTIVE: '额外能力未生效', MIXED: '部分生效', UNKNOWN: '无法判断'}
_RANK = {ACTIVE: 0, MIXED: 1, UNKNOWN: 2, INACTIVE: 3}
_TRIGGER = re.compile(r'队伍中存在(.+)时触发')
_TOKEN = re.compile(r'\[([^\]]*)\]')
# Words of a trigger sentence that carry no condition of their own ("其他[锋御]" only means a teammate, and a
# condition is always checked against the teammates).
_FILLER = ('与自身', '可发动', '另一名', '其他', '相同', '角色', '属性', '阵营', '同', '的', '或', '、', ' ')
_LABEL = {'element': '同属性', 'faction': '同阵营', 'parry': '可招架支援'}


@lru_cache(maxsize=1)
def _shipped():
    return json.loads(TRAITS.read_text(encoding='utf-8'))


def parse_condition(sentence):
    """The clauses of a trigger sentence, any one of which turns the ability on, or None when the sentence says
    anything else. A clause is ('profession', '击破'), ('same', 'element'), ('same', 'faction') or ('parry',)."""
    match = _TRIGGER.fullmatch((sentence or '').strip().rstrip('：:'))
    if not match:
        return None
    body = match[1]
    clauses = []
    for token in _TOKEN.findall(body):
        if token in PROFESSIONS:
            clauses.append(('profession', token))
        elif token == '招架支援':
            clauses.append(('parry',))
        else:
            return None
    rest = _TOKEN.sub('', body)
    if '属性' in rest:
        clauses.append(('same', 'element'))
    if '阵营' in rest:
        clauses.append(('same', 'faction'))
    for word in _FILLER:
        rest = rest.replace(word, '')
    return list(dict.fromkeys(clauses)) if clauses and not rest else None


def _index(agents):
    keys = {}
    for key, entry in agents.items():
        for name in (key, *entry.get('names', ())):
            for alias in {identifier(name), agent_id(name)} - {''}:
                keys.setdefault(alias, set()).add(key)
    return {alias: next(iter(owners)) for alias, owners in keys.items() if len(owners) == 1}


@lru_cache(maxsize=1)
def _shipped_index():
    return _index(_shipped()['agents'])


def canonical_agent(name):
    """The table's key of an agent (OneDragon's own name, e.g. "雅", "星辉比利") from any of its names: Chinese short
    or full name with or without 「」 and ·, the game's spelling, English names. '' when the table does not know it."""
    name = name if isinstance(name, str) else ''
    index = _shipped_index()
    return index.get(agent_id(name)) or index.get(identifier(name)) or ''


def agent_traits(mys_rows=()):
    """{key: traits} of every agent in the shipped table, plus the attribute and specialty of an agent only the
    player's 米游社 roster (mys_roster.cached_roster) has. Such an agent has no faction, parry or condition: its
    own ability is unknown, and a teammate condition that needs those of it stays unknown."""
    traits = dict(_shipped()['agents'])
    for row in mys_rows:
        name = row.get('name') if isinstance(row, dict) else None
        if not isinstance(name, str) or canonical_agent(name):
            continue
        element, profession = row.get('element_cn'), row.get('profession_cn')
        traits[name] = dict(names=[name], element=element or None,
                            profession=profession if profession in PROFESSIONS else None, faction=None)
    return traits


def _lookup(name, traits):
    key = canonical_agent(name)
    if key in traits:
        return key, traits[key]
    if isinstance(name, str) and name in traits:
        return name, traits[name]
    return key or (name if isinstance(name, str) else ''), None


def _clause_holds(clause, own, mate):
    """True/False when the teammate fact is known, None when it is not."""
    if mate is None:
        return None
    if clause[0] == 'profession':
        value = mate.get('profession')
        return None if value is None else value == clause[1]
    if clause[0] == 'parry':
        return mate.get('parry')
    field = clause[1]
    if own.get(field) is None or mate.get(field) is None:
        return None
    return own[field] == mate[field]


def _clause_text(clause):
    return clause[1] if clause[0] == 'profession' else _LABEL[clause[-1]]


def _agent_status(index, names, entries, keys):
    name, own = names[index], entries[index]
    result = dict(name=name, agent=keys[index], state=UNKNOWN, ability=(own or {}).get('ability', ''),
                  condition=(own or {}).get('condition', ''), by=[], reason='')
    if own is None:
        result['reason'] = '没有这位代理人的资料'
        return result
    clauses = parse_condition(own.get('condition'))
    if clauses is None:
        result['reason'] = '没有收录额外能力的触发条件' if not own.get('condition') else '触发条件无法自动判断'
        return result
    mates = [i for i in range(len(names)) if i != index and keys[i] != keys[index]]
    unknown, met = [], {}
    for i in mates:
        for clause in clauses:
            held = _clause_holds(clause, own, entries[i])
            if held:
                met.setdefault(names[i], []).append(_clause_text(clause))
            elif held is None:
                unknown.append(name if clause[0] == 'same' and own.get(clause[1]) is None else names[i])
    if met:
        result.update(state=ACTIVE, by=list(met),
                      reason='；'.join(f'{mate}（{"、".join(dict.fromkeys(labels))}）' for mate, labels in met.items()))
    elif unknown:
        result['reason'] = f'缺少 {"、".join(dict.fromkeys(unknown))} 的资料'
    else:
        result.update(state=INACTIVE, reason='缺少' + '或'.join(_clause_text(clause) for clause in clauses) + '队友')
    return result


def lineup_status(names, traits=None):
    """Each agent's additional ability in this lineup, in the given slot order, and the lineup's summary.

    names: the agents of one lineup in slot order, any spelling canonical_agent knows.
    Returns {'state', 'counts': {state: n}, 'agents': [{'name' (as given), 'agent' (canonical key), 'state',
    'ability', 'condition', 'by' (teammates, as given, that turn it on), 'reason'}]}. The lineup is active when every
    agent is, inactive when none is, mixed when some are and some are not, else unknown.
    """
    traits = agent_traits() if traits is None else traits
    names = list(names)
    found = [_lookup(name, traits) for name in names]
    keys, entries = [key for key, _ in found], [entry for _, entry in found]
    agents = [_agent_status(i, names, entries, keys) for i in range(len(names))]
    counts = {state: sum(agent['state'] == state for agent in agents) for state in (ACTIVE, INACTIVE, UNKNOWN)}
    if counts[ACTIVE] and counts[INACTIVE]:
        state = MIXED
    elif counts[UNKNOWN] or not agents:
        state = UNKNOWN
    else:
        state = ACTIVE if counts[ACTIVE] else INACTIVE
    return dict(state=state, counts=counts, agents=agents)


def _same(first, second):
    return (canonical_agent(first) or first) == (canonical_agent(second) or second)


def lineup_options(candidates, current=(), traits=None):
    """Every lineup the slot candidates allow, one agent per slot and no agent twice, with its lineup_status.

    candidates: one list of agent names per slot; current: the fielded agents in slot order.
    Returns [{'names': [...] in slot order, 'current': bool, 'state', 'counts', 'agents'}], the current lineup first,
    then active, mixed, unknown, inactive, more active agents first, else in the candidates' order.
    """
    traits = agent_traits() if traits is None else traits
    current = list(current)
    options = []
    for order, names in enumerate(product(*candidates)):
        keys = [canonical_agent(name) or name for name in names]
        if len(set(keys)) != len(keys):
            continue
        is_current = len(current) == len(names) and all(_same(a, b) for a, b in zip(names, current))
        options.append((order, dict(names=list(names), current=is_current, **lineup_status(names, traits))))
    options.sort(key=lambda item: (not item[1]['current'], _RANK[item[1]['state']],
                                   -item[1]['counts'][ACTIVE], item[0]))
    return [option for _, option in options]
