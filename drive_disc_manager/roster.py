"""Join explicitly identified scanner characters, build sets and guide recommendations."""
import re
from collections import defaultdict
from functools import lru_cache

from .guide_sets import UNKNOWN as UNKNOWN_ICON
from .subscriptions import ELEMENTS, STATS, effective


def identifier(value):
    return ''.join(c for c in value.casefold() if c.isalnum())


# Sheet labels describe distinct agents, including alternate forms of Billy and Anby.
# Join only a whole known name or alias, never a first-name substring.
# The keys are the identity keys a player's saved lists hold (futureAgents / excludedAgents): they do not change.
_NAMES = {
    'Alice': ['Alice Thymefield'], 'Anby': ['Anby Demara'], 'Anby: Soldier 0': ['Soldier 0 - Anby'],
    'Anton': ['Anton Ivanov'], 'Ben': ['Ben Bigger'], 'Billy': ['Billy Kid'],
    'Billy - Starlight': ['Starlight - Billy Kid'], 'Burnice': ['Burnice White'],
    'Caesar': ['Caesar King'], 'Claret': ['Claret Flint'], 'Corin': ['Corin Wickes'],
    'Ellen': ['Ellen Joe'], 'Evelyn': ['Evelyn Chevalier'], 'Grace': ['Grace Howard'],
    'Harumasa': ['Asaba Harumasa'], 'Hugo': ['Hugo Vlad'], 'Jane Doe': ['Jane'],
    'Koleda': ['Koleda Belobog'], 'Lucia': ['Lucia Elowen'],
    'Lucy': ['Luciana Auxesis Theodoro de Montefio (Lucy)'], 'Lycaon': ['Von Lycaon'],
    'Manato': ['Komano Manato'], 'Miyabi': ['Hoshimi Miyabi'], 'Nekomata': ['Nekomiya Mana'],
    'Nicole': ['Nicole Demara'], 'Norma': ['Norma Hollowell'], 'Orphie & Magus': ['Orphie Magnusson & Magus'],
    'Phoenix': ['Phoenix Reffaella'], 'Piper': ['Piper Wheel'], 'Pulchra': ['Pulchra Fellini'],
    'Remielle': ['Remielle Dan'], 'Rina': ['Alexandrina Sebastiane (Rina)'], 'Roxy': ['Roxy Ifrita Pryce'],
    'Seed': ['Flora (Seed)'], 'Seth': ['Seth Lowell'], 'Sigrid': ["Sigrid de L'Azur"],
    'Soldier 11': ['Soldier 11 (Harin)'], 'Velina': ['Velina Airgid'], 'Vivian': ['Vivian Banshee'],
    'Yanagi': ['Tsukishiro Yanagi'], 'Yidhari': ['Yidhari Murphy'], 'Yuzuha': ['Ukinami Yuzuha'],
}
ALIASES = {identifier(alias): identifier(name) for name, aliases in _NAMES.items() for alias in aliases}

# The pinned optimizer's /data/characters.json supplies both names for these agents.
_FULL_NAMES = {'菲欧妮·蕾法爱菈':'菲欧妮', '洛克茜·伊芙莉塔·普莱斯':'洛克茜',
               '希格莉德·德拉叙尔':'希格莉德', '蕾米埃尔·丹':'蕾米埃尔', '维琳娜·艾嘉德':'维琳娜',
               '诺姆·霍洛维尔':'诺姆', '本·比格':'本', '克拉蕾·弗林特':'克拉蕾', '浅羽悠真':'悠真'}
ALIASES.update({identifier(full):identifier(short) for full, short in _FULL_NAMES.items()})


def agent_id(name):
    key = identifier(name)
    return ALIASES.get(key, key)


def scanner_agent_key(wiki, name):
    """Match a whole upstream name to the scanner's physical owner key."""
    requested = agent_id(name)
    if not requested:
        return ''
    matches = []
    for uid, agent in wiki.get('character', {}).items():
        aliases = (uid, agent.get('code'), agent.get('EN'), agent.get('CHS'))
        if any(isinstance(alias, str) and agent_id(alias) == requested for alias in aliases):
            key = agent.get('code') or (agent.get('EN') or '').replace(' ', '')
            matches.append(key)
    return matches[0] if len(matches) == 1 else ''


def same_agent(wiki, first, second):
    if _FULL_NAMES.get(first, first) == _FULL_NAMES.get(second, second):
        return True
    key = scanner_agent_key(wiki, first)
    return bool(key and key == scanner_agent_key(wiki, second))


def preview_bindings(profiles, wiki):
    """The request actor identifies whose current gear the optimizer may compare."""
    result = {}
    for profile in profiles:
        if profile.get('enabled', True):
            actor = (profile.get('request') or {}).get('characterName')
            result[profile['name']] = scanner_agent_key(wiki, actor) if isinstance(actor, str) else ''
    return result


@lru_cache(maxsize=1)
def _host_agents():
    try:
        from zzz_od.game_data.agent import AgentEnum
    except ModuleNotFoundError as exc:
        if exc.name != 'zzz_od':
            raise
        return ()
    return tuple(a.value for a in AgentEnum if a.value.agent_type.name != 'UNKNOWN')


# OneDragon includes the protagonist variant in this key. Both sheets use Pyrois.
_SHEET_NAMES = {'pyrois_wise': 'Pyrois'}


def host_guide_names():
    """The host updates its Chinese roster independently of the scanner dictionary."""
    return tuple((a.agent_name, a.agent_id, _SHEET_NAMES.get(a.agent_id, a.agent_id)) for a in _host_agents())


@lru_cache(maxsize=1)
def host_professions():
    """The host's profession and identity for each of its agents, by every name a roster entry may carry."""
    return {agent_id(alias): (a.agent_type.value, a.agent_id) for a in _host_agents()
            for alias in (a.agent_id, a.agent_name, _SHEET_NAMES.get(a.agent_id, a.agent_id))}


def roster_catalog(z, fields, cfg, wiki, known_owned=()):
    """A stable list for both settings and planning. Unknown identities remain visible."""
    entries = {}
    def entry(name):
        key = agent_id(name)
        return entries.setdefault(key, dict(key=key, name=name, label=name, guides=[], builds=[], owned=False))

    for field in sorted(fields.keys() | cfg.get('overrides', {}).keys()):
        parts = field.split('/')
        if len(parts) != 3 or parts[0] not in ('build', 'guide'):
            continue
        name = parts[1]
        item = entry(name)
        bucket = item['builds' if parts[0] == 'build' else 'guides']
        if name not in bucket:
            bucket.append(name)
        if parts[0] == 'build':
            item.update(name=name, label=name)

    scan_keys = {}
    for uid, agent in wiki.get('character', {}).items():
        name = agent.get('EN')
        if not isinstance(name,str) or not name:
            continue
        item = entry(name)
        item['label'] = agent.get('CHS') or item['name']
        for alias in (uid, name, agent.get('code'), agent.get('CHS')):
            if isinstance(alias,str) and alias:
                scan_keys[agent_id(alias)] = item['key']

    # Join host names only to a published role. Physical wearer IDs still come from the scanner.
    from . import game_data
    for label, code, sheet_name in host_guide_names():
        key = agent_id(sheet_name)
        item = entries.get(key)
        if not item or not (item['guides'] or item['builds']):
            continue
        # the game's own name for the agent too, where this plugin shows it instead of the host's
        shown = game_data.shown_agent_name(label)
        # agent_id is not used for the two Chinese names: folded straight, they are the same on every call
        aliases = {identifier(label), agent_id(code), key, identifier(shown)}
        if any(scan_keys.get(alias, key) != key for alias in aliases):
            continue
        if item['label'] == item['name']:
            item['label'] = label
        scan_keys.update(dict.fromkeys(aliases, key))
        # The game's spelling is this agent's identity as well. The host's own spelling of a Chinese name is not
        # made one: for every other agent agent_id keeps returning a Chinese name as it was.
        if shown != label:
            ALIASES.setdefault(identifier(shown), key)

    from .store import observed_agents
    for raw in [*known_owned, *observed_agents(z)]:
        if isinstance(raw,str) and raw.strip():
            resolved = scan_keys.get(agent_id(raw))
            item = entries[resolved] if resolved else entry(raw)
            item['owned'] = True

    def selection_keys(values):
        return {scan_keys.get(key, key) for key in map(agent_id, values)}

    future = selection_keys(cfg.get('futureAgents', []))
    excluded = selection_keys(cfg.get('excludedAgents', []))
    for key in future | excluded:
        if key not in entries:
            entry(key)
    # An agent the scanner's dictionary and the host's roster do not name in Chinese yet is still named by the
    # game's own data (a new agent on the day it ships). Only what is still shown in English is replaced: a
    # Chinese name from elsewhere is kept.
    for item in entries.values():
        if _has_chinese(item['label']):
            continue
        offered = game_data.agent_name_of(item['key'])
        if offered:
            item['label'] = offered
    # A name the host's roster spells differently from the game, and a player has read the game's own off the
    # screen (game_data.HOST_AGENT_NAMES), is shown as the game spells it. This is what is shown for the agent in
    # the keep lists; the host's spelling stays what is looked up in the host's roster and saved in teams.
    for item in entries.values():
        item['label'] = game_data.shown_agent_name(item['label'])
    for key, item in entries.items():
        item['future'] = key in future
        item['excluded'] = key in excluded
        item['selected'] = item['future'] or (cfg.get('includeOwned', True) and item['owned'] and key not in excluded)
    return sorted(entries.values(), key=lambda i:(not i['selected'], not i['owned'], i['name'].casefold()))


def _has_chinese(text):
    return any('一' <= char <= '鿿' for char in str(text))


_MAIN = {identifier(key):value for key,value in STATS.items()}
_MAIN.update(cr='crit_', cd='crit_dmg_', cdmg='crit_dmg_', ap='anomProf', am='anomMas_', er='energyRegen_',
             pen='pen_', elec='electric_dmg_', phys='physical_dmg_')
_MAIN.update({e:e+'_dmg_' for e in ELEMENTS})


_SUB = {
    'cr':'crit_', 'critrate':'crit_', 'cd':'crit_dmg_', 'cdmg':'crit_dmg_', 'critdmg':'crit_dmg_',
    'ap':'anomProf', 'anomalyproficiency':'anomProf', 'anomalyprofiency':'anomProf',
    'pen':'pen', 'flatpen':'pen', 'atk':'atk', 'atk%':'atk_', 'flatatk':'atk',
    'hp':'hp', 'hp%':'hp_', 'flathp':'hp', 'def':'def', 'def%':'def_', 'flatdef':'def',
}
_FOOTNOTES = str.maketrans('', '', '¹²³⁴⁵')


def stat_parts(field, values):
    """Return the stats this role field accepts plus the exact unrecognized terms."""
    stats, unknown = set(), set()
    substats = field == 'subs'
    aliases = _SUB if substats else _MAIN
    for value in values:
        if substats:
            value = re.sub(r'^\s*(?:CRIT|Anomaly)\s*:\s*', '', value, flags=re.I)
        for part in re.split(r'[,><=/|\n]+', value):
            raw = part.strip()
            if not raw:
                continue
            if raw in aliases.values():
                stats.add(raw)
                continue
            token = raw.translate(_FOOTNOTES)
            if substats:
                token = re.sub(r'\([^()]*\)', '', token).casefold().replace(' ', '')
                stat = aliases.get(token) or aliases.get(token.rstrip('%'))
            else:
                stat = aliases.get(identifier(token))
            if stat:
                stats.add(stat)
            else:
                unknown.add(raw)
    return stats, unknown


def parse_main(values):
    stats, unknown = stat_parts('main', values)
    return stats, bool(unknown) or not stats


def parse_substats(values):
    return stat_parts('subs', values)[0]


# Both > and >= start a lower tier; =, comma, slash, pipe and a newline join recommendations at the same tier.
_SPLIT_PRIORITY = re.compile(r'(>=|>|=|[,/|\n])')


def priority_weights(values):
    """Substat weights in tenths from a role's ranked recommendations, plus the unrecognized terms."""
    from .disc_scoring import LOWEST_TIER_WEIGHT, TIER_WEIGHTS
    weights, unknown = {}, set()
    for value in values:
        tier = 0
        for part in _SPLIT_PRIORITY.split(value):
            if not part.strip() or part == '=' or part in ',/|\n':
                continue
            if part in ('>', '>='):
                # An unknown recommendation still consumes its tier, so a known one after it never inherits it.
                tier += 1
                continue
            stats, unrecognized = stat_parts('subs', [part])
            unknown.update(unrecognized)
            weight = TIER_WEIGHTS[tier] if tier < len(TIER_WEIGHTS) else LOWEST_TIER_WEIGHT
            for stat in stats:
                # Several build and guide rows are alternatives: keep the strongest explicit recommendation.
                weights[stat] = max(weight, weights.get(stat, 0))
    return weights, unknown


def _own_weights(item, fields, overrides):
    weights, explicit = {}, False
    for source, names in (('build', item.get('builds', ())), ('guide', item.get('guides', ()))):
        for name in names:
            key = f'{source}/{name}/subs'
            override = overrides.get(key)
            explicit |= bool(override and override.get('mode') == 'only')
            for stat, weight in priority_weights(effective(fields.get(key), override) or [])[0].items():
                weights[stat] = max(weight, weights.get(stat, 0))
    return weights, explicit


def role_weights(catalog, fields, overrides):
    """Each entry's substat weights and their source, in catalog order.

    An agent's own subscription or manual substat rule wins, even an explicitly emptied one. Without one,
    the agent takes its profession's default, drawn from the published rules of the other agents of that
    profession; without either it has no weights.
    """
    from .disc_scoring import profession_weights
    professions = host_professions()
    found, samples = [], defaultdict(dict)
    for item in catalog:
        weights, explicit = _own_weights(item, fields, overrides)
        profession, identity = (professions.get(item.get('key') or agent_id(item.get('label', '')))
                                or professions.get(agent_id(item.get('label', ''))) or (None, None))
        found.append((weights, explicit, profession))
        if profession:
            published = _own_weights(item, fields, {})[0] if overrides else weights
            sample = samples[profession].setdefault(identity, {}) if published else {}
            for stat, weight in published.items():
                sample[stat] = max(weight, sample.get(stat, 0))
    defaults = {profession: profession_weights(tuple(by_agent.values())) for profession, by_agent in samples.items()}
    result = []
    for weights, explicit, profession in found:
        if weights or explicit:
            result.append(dict(weights=weights, source='角色'))
        elif defaults.get(profession):
            result.append(dict(weights=defaults[profession], source='职业默认'))
        else:
            result.append(dict(weights={}, source=None))
    return result


def compile_roster(catalog, fields, overrides, set_aliases=None, *, set_targets=None, pen_targets=None):
    aliases = set_aliases or {}
    def set_id(name):
        return identifier(aliases.get(name, name))

    by_set, unresolved, excluded = defaultdict(list), [], defaultdict(list)
    for item, scoring in zip(catalog, role_weights(catalog, fields, overrides)):
        if not item['selected']:
            continue
        target = (set_targets or {}).get(item.get('key'))
        sets = defaultdict(list)
        slot_rules = defaultdict(list)
        preferred = set()
        sub_fields = []
        unknown_substats = {}
        all_set_fields_excluded = True
        has_set_fields = False
        unclear_fields = []
        for source, names in [('build',item['builds']), ('guide',item['guides'])]:
            for name in names:
                prefix = f'{source}/{name}/'
                sub_field = prefix+'subs'
                values = effective(fields.get(sub_field), overrides.get(sub_field)) or []
                substats, unknown = stat_parts('subs', values)
                if unknown:
                    unknown_substats[sub_field] = sorted(unknown)
                preferred.update(substats)
                if substats:
                    sub_fields.append(sub_field)
                groups = ('sets4','sets2') if source == 'build' else ('sets4',)
                if target is None and (source == 'build' or prefix+'sets4' in fields or prefix+'sets4' in overrides):
                    for group in groups:
                        has_set_fields = True
                        field = prefix+group
                        accepted = effective(fields.get(field), overrides.get(field)) or []
                        if source == 'guide' and UNKNOWN_ICON in accepted:
                            unclear_fields.append(field)
                            accepted = [v for v in accepted if v != UNKNOWN_ICON]
                        if overrides.get(field, {}).get('mode') != 'only' or accepted:
                            all_set_fields_excluded = False
                        accepted_ids = {set_id(value) for value in accepted}
                        for key in sorted(accepted_ids):
                            sets[key].append(field)
                        for removed in {set_id(v) for v in fields.get(field, [])} - accepted_ids:
                            excluded[removed].append((item['label'],field))
                for slot in '456':
                    field = prefix+'slot'+slot
                    values = effective(fields.get(field),overrides.get(field)) or []
                    stats, uncertain = parse_main(values)
                    if not values and overrides.get(field, {}).get('mode') == 'only':
                        uncertain = False
                    slot_rules[slot].append((field,stats,uncertain))
        if target is not None:
            sets.update((set_id(name), []) for name in sorted(target))
            has_set_fields = all_set_fields_excluded = True
        for field in unclear_fields:
            unresolved.append((item['label'], field))
        if not unclear_fields and not sets and not (has_set_fields and all_set_fields_excluded):
            unresolved.append(item['label'])
        pen_sets = {set_id(name) for name in (pen_targets or {}).get(item.get('key'), ())}
        for key, set_fields in sets.items():
            rules = slot_rules
            if key in pen_sets:
                rules = {**rules, '5': [*rules.get('5', ()), ('丽娜队优先穿透率', {'pen_'}, False)]}
            by_set[key].append((item,set_fields,rules,preferred,sub_fields,unknown_substats,scoring))
    return by_set, unresolved, excluded


def explain(row, by_set, unresolved, excluded):
    fixed = {'1':'hp','2':'atk','3':'def'}.get(row['slot']) == row['main']
    rules = row['ruleUses']
    key = identifier(row['set'])
    for label, field in excluded.get(key, ()):
        rules.append((field, label, '个人规则排除了这套盘'))
    for item, set_fields, slots, preferred, sub_fields, unknown_substats, scoring in by_set.get(key, ()):
        label = item['label']
        matched = [field for field, stats, _ in slots.get(row['slot'], ()) if row['main'] in stats]
        rules.extend((field, label, '角色使用此套装') for field in set_fields)
        for field, stats, uncertain in slots.get(row['slot'], ()):
            outcome = '主属性符合' if row['main'] in stats else ('主属性待核' if uncertain else '主属性不符')
            rules.append((field, label, outcome))
        if fixed or matched:
            row.setdefault('roleWeights', {})[label] = dict(scoring['weights'])
            row.setdefault('roleWeightSources', {})[label] = scoring['source']
            if 'ownedUses' in row and item['owned'] and not item.get('excluded'):
                row['ownedUses'][item['key']] = dict(label=label, stats=sorted(scoring['weights']),
                                                    weights=dict(scoring['weights']), weightSource=scoring['source'],
                                                    mainC=item.get('mainC', False))
            row['recommendations'].append('适合'+label)
            for field, terms in unknown_substats.items():
                note = '角色副词条待核 · '+label+' · '+'、'.join(terms)
                row['review'].append(note)
                rules.append((field, label, note))
            if preferred:
                rolls = sum(row['rolls'].get(stat,0) for stat in preferred)
                row.setdefault('roleRolls',{})[label] = rolls
                row.setdefault('roleStats',{})[label] = sorted(preferred)
                row.setdefault('roleHits',{})[label] = len(preferred.intersection(row['rolls']))
                from .stat_reading import format_stats
                matched_values = {k:v for k,v in ((row.get('observedValues') or {}).get('subs') or {}).items() if k in preferred}
                details = format_stats(matched_values)
                row['explanation'].append(f'{label}可用副词条 · {details}' if details else f'{label}可用副词条 {rolls} 档')
                rules.extend((field, label, '用于备用盘副词条排序') for field in sub_fields)
        elif any(unknown for _, _, unknown in slots.get(row['slot'], ())):
            row['review'].append('角色主词条待核 · '+label)
    for item in unresolved:
        if isinstance(item, tuple):
            label, field = item
            message = label+'的四件套图标待核对'
            rules.append((field, label, message))
        elif 'ownedUses' in row:
            # Owned stock only weighs agents a rule ties to this disc. An agent with no suit rule at all ties to
            # none, so it neither holds every disc for review nor counts as a use here.
            continue
        else:
            message = '角色套装待核 · '+item
        row['review'].append(message)
