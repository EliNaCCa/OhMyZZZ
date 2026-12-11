"""Panel goals of one agent in a three-agent lineup with a known 4+2, read from the official texts.

Every threshold comes from an official sentence: a core skill, additional ability, mindscape or W-Engine text in
assets/combat_texts.json (scripts/update_combat_texts.py, from HoYoWiki), or a drive-disc effect in
assets/suit_effects.json. A goal is linear in the six discs' stats:

    base + Σ weights[key] × the disc's value of key  ≥  target

keys as the scanner spells them ('crit_', 'atk_', 'atk', 'hp_', 'hp', 'pen_'), percentages in percent points. `base`
holds the official panel without discs (mys_panel.panel_target), the static two-piece bonuses of the 4+2 and the
buffs of the goal's combat window. A threshold whose sentence, level value, panel or trigger is missing is returned
with target None and `missing` naming what is lacking; nothing is guessed. Rows that only report a buff, an inactive
ability or a comparison that needs the enemy also have target None.

Each goal row: label, kind, member, base, target, weights, window, primary (exactly one row per label), cap (no gain
beyond target), buffs [{source, stat, value, member, condition, window, confirmed}], source (the official sentence),
and missing / note where they apply.
"""
from functools import lru_cache
from itertools import combinations
import json
from pathlib import Path
import re

from .agent_potentials import catalog as potential_catalog, potential_effects
from .combat_windows import DIRECT_ROLES, buff_evidence, window_requests
from .mys_roster import mindscape, potential
from .suit_effects import _data as _suit_data
from .team_core import ACTIVE, INACTIVE, agent_traits, canonical_agent, lineup_status

GOAL_REVISION = 'account-potential-windows'
TEXTS = Path(__file__).with_name('assets')/'combat_texts.json'
ALWAYS = '常驻'
ALL = '全部触发'
INITIAL = '初始面板'
FULL_CRIT = 100.0
_TWO = {'暴击率': ('CRIT_RATE', 'crit_'), '攻击力': ('ATK_PERCENT', 'atk_'), '生命值': ('HP_PERCENT', 'hp_'),
        '穿透率': ('PEN_RATIO', 'pen_')}
_TEAM = ('全队', '所有单位', '队伍中所有')
_CRIT_UP = re.compile(r'暴击率(?:提升|提高|增加)((?:[\d.]+%/?)+)')
_CRIT_GATE = re.compile(r'暴击率大于等于([\d.]+)%')
_CRIT_RAMP = re.compile(r'暴击率高于([\d.]+)%时，每超过([\d.]+)%暴击率.*?提升([\d.]+)%，最多提升([\d.]+)%')
_ATK_SHARE = re.compile(r'初始攻击力的([\d.]+)%，最高不超过([\d,]+)点')
_HP_FULL = re.compile(r'初始最大生命值达到([\d,]+)点时')
_PEN_SHARE = re.compile(r'等同于\S*?([\d.]+)%穿透率的\+([\d.]+)%，最高不超过([\d.]+)%')
_DEF_DOWN = re.compile(r'防御力降低([\d.]+)%')
_ELEMENT_UP = re.compile(r'造成的(\S{1,2})伤害额外提升([\d.]+)%')
_PROFESSION = re.compile(r'装备者为\[(\S+?)\]角色时')


@lru_cache(maxsize=1)
def _texts():
    return json.loads(TEXTS.read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _weapon_names():
    return {alias: name for name, entry in _texts()['weapons'].items() for alias in (name, entry.get('en')) if alias}


def _number(text):
    try:
        return float(str(text).replace(',', '').replace('+', '').replace('%', '').replace('点', '').strip())
    except ValueError:
        return None


def _sentences(text):
    return [part.strip() for part in re.split(r'[；。]', (text or '').replace('\n', '')) if part.strip()]


def _level_value(entry, level, row_names):
    """Read the named stat and exact level column, including six-column A–F tables."""
    letter = 'ABCDEF'[level - 2] if 2 <= level <= 7 else None
    for table in (entry.get('levels') or {}, entry.get('levels_en') or {}):
        rows = list(table.values())
        if not rows:
            continue
        header = [label.replace(' ', '') for label in rows[0]]
        column = next((i for i, label in enumerate(header) if label.startswith(f'Lv.{level}(') or label == f'Lv.{level}'
                       or (letter and (label == letter or f'({letter})' in label))), None)
        if column is None:
            continue
        for name in row_names:
            values = table.get(name, ())
            if column < len(values):
                return _number(values[column])
    return None


def _goal(label, kind, member, *, base=None, target=None, weights=None, window=INITIAL, primary=True, cap=False,
          buffs=(), source='', **extra):
    return dict(label=label, kind=kind, member=member, base=base, target=target, weights=dict(weights or {}),
                window=window, primary=primary, cap=cap, buffs=list(buffs), source=source, **extra)


class _Lineup:
    """What one member's goals are computed from: names, traits, ranks, the panel and the texts."""

    def __init__(self, profile, roster, panels, four, two):
        texts = _texts()
        self.agents, self.weapons = texts.get('agents', {}), texts.get('weapons', {})
        self.weapon_index = _weapon_names()
        self.me = self.key(profile['request']['characterName'])
        squad = profile.get('squad') or []
        self.mates = [self.key(row['agent']) for row in squad]
        self.names = [self.me, *self.mates]
        self.saved = {self.me: profile.get('mindscape'), **{self.key(row['agent']): row.get('mindscape') for row in squad}}
        self.roster = roster
        self.panel = panels.get(self.me)
        self.four, self.two = four, two
        self.traits = agent_traits(roster.values())
        status = lineup_status(self.names, self.traits)['agents']
        self.ability = {self.names[i]: row for i, row in enumerate(status)}
        self.main_window = profile.get('mainWindow')
        self.profile = profile

    @staticmethod
    def key(name):
        return canonical_agent(name) or name

    def trait(self, name, field):
        return (self.traits.get(name) or {}).get(field)

    def mindscape(self, name):
        """Account data is authoritative; a saved profile is only a fallback for an agent absent from it."""
        row = self.roster.get(name)
        return mindscape(row) if row is not None else self.saved.get(name)

    def potential(self, name):
        row = self.roster.get(name)
        return potential(row) if row is not None else None

    def rank(self, name, need):
        value = self.mindscape(name)
        return (value >= need if isinstance(value, int) else None), f'影画 {value} 层'

    def core_level(self, name):
        skills = (self.roster.get(name) or {}).get('skills') or []
        return next((skill['level'] for skill in skills if skill.get('type_code') == 5
                     and type(skill.get('level')) is int and 1 <= skill['level'] <= 7), None)

    def suit(self, key, kind):
        entry = _suit_data()['suits'].get(key) or {}
        return entry.get('name') or key, entry.get(kind, '')


def _crit_values(sentence, star):
    """The crit-rate increase a sentence grants at refinement `star` (one value, or five refinement values),
    times its stacks; None when the sentence grants none, False when the refinement value cannot be read."""
    match = _CRIT_UP.search(sentence)
    if not match:
        return None
    values = [float(v) for v in re.findall(r'([\d.]+)%', match[1])]
    if len(values) == 1:
        value = values[0]
    elif star and 1 <= star <= len(values):
        value = values[star - 1]
    else:
        return False
    stacks = re.search(r'最多叠加(\d+)层', sentence)
    return value * (int(stacks[1]) if stacks else 1)


def _conditional_crit(ctx, notes):
    """Conditional crit-rate buffs that reach ctx.me: its own four-piece and W-Engine, teammates' team-wide
    W-Engines, and the team-wide or own mindscapes and additional abilities of the lineup."""
    buffs = []
    profession = ctx.trait(ctx.me, 'profession')

    def add(source, member, sentence, value, confirmed=True):
        condition = sentence.split('，')[0]
        buffs.append(dict(source=source, stat='CRIT_RATE', value=value, member=member, condition=condition,
                          window=f'{source}：{condition}', confirmed=confirmed, text=sentence))

    if ctx.four:
        name, text = ctx.suit(ctx.four, 'four')
        gate = _PROFESSION.search(text)
        if not gate or gate[1] == profession:
            for sentence in _sentences(text):
                value = _crit_values(sentence, None)
                if value and not any(word in sentence for word in _TEAM):
                    add(f'{name}四件套', ctx.me, sentence, value)
    for member in ctx.names:
        weapon = (ctx.roster.get(member) or {}).get('weapon')
        if not weapon:
            continue
        key = ctx.weapon_index.get(weapon.get('name'))
        if key is None:
            notes.append(f'缺少音擎 {weapon.get("name")} 的官方效果文字（{member}）')
            continue
        entry = ctx.weapons[key]
        if entry.get('profession') and entry['profession'] != ctx.trait(member, 'profession'):
            continue
        for sentence in _sentences(entry['text']):
            team = any(word in sentence for word in _TEAM)
            if member != ctx.me and not team:
                continue
            value = _crit_values(sentence, weapon.get('star'))
            if value is False:
                notes.append(f'音擎 {key} 的暴击率效果读不出 {weapon.get("star")} 叠影的数值')
            elif value:
                add(f'音擎·{key}', member, sentence, value)
    for member in ctx.names:
        entry = ctx.agents.get(member) or {}
        for need, scene in enumerate(entry.get('mindscapes') or [], 1):
            for sentence in _sentences(scene.get('text')):
                team = any(word in sentence for word in _TEAM)
                value = _crit_values(sentence, None)
                if not value or (member != ctx.me and not team):
                    continue
                held, evidence = ctx.rank(member, need)
                if held is None:
                    notes.append(f'{member}的影画未核实，{scene["title"]}未计入')
                if not held:
                    continue
                add(f'{member}{need}影·{scene.get("title", "")}', member, sentence, value, confirmed=held is True)
                buffs[-1]['evidence'] = evidence
        ability = (entry.get('ability') or {}).get('text', '')
        for sentence in _sentences(ability):
            value = _crit_values(sentence, None)
            team = any(word in sentence for word in _TEAM)
            if not value or (member != ctx.me and not team):
                continue
            state = ctx.ability[member]['state']
            if state == ACTIVE:
                add(f'{member}额外能力', member, sentence, value)
            elif state != INACTIVE:
                notes.append(f'{member}额外能力是否生效待核对')
    if ctx.me == '悠真':
        entry = ctx.agents.get(ctx.me, {})
        level = ctx.core_level(ctx.me)
        value = _level_value(entry, level, ('[冲刺攻击：飞弦 · 斩]暴击率提升',)) if level else None
        if value is None:
            notes.append('悠真缺少当前核心技的飞弦·斩暴击率')
        else:
            scope = '[冲刺攻击：飞弦·斩]'
            entry = potential_catalog().get(ctx.me, {})
            enhanced = entry.get('skills', {}).get('核心被动：破晓', '')
            if str(ctx.potential(ctx.me)) in entry.get('levels', {}) and '、[逐雷]、[终结技]的暴击率提升' in enhanced:
                scope = '[冲刺攻击：飞弦·斩]、[逐雷]或[终结技]'
            add('悠真核心技', ctx.me, scope, value)
    return buffs


def _windows(ctx, conditional):
    """[(window, buffs)] for the crit goals and the primary window. With no conditional buff only 常驻; with one,
    常驻 and its own window; with more, 常驻, each alone and 全部触发 (coverage unknown: with and without each)."""
    if ctx.profile.get('windows') and ctx.profile.get('windowsEnabled') is not False:
        # Explicit windows already declare which buffs are included or external. Replay that accounting once.
        profile = dict(ctx.profile, request={**ctx.panel, **ctx.profile['request']},
                       mindscape=ctx.mindscape(ctx.me) or 0,
                       squad=[dict(row, mindscape=ctx.mindscape(ctx.key(row['agent'])) or 0)
                              for row in ctx.profile.get('squad', [])])
        evidence = buff_evidence(profile)
        result = []
        for name, weight, request in window_requests(profile):
            value = (request.get('combatExtraStats') or {}).get('CRIT_RATE', 0)
            result.append((name, [dict(source='配置的实战窗口', stat='CRIT_RATE', value=value, member=ctx.me,
                                       condition=name, window=name, confirmed=True, weight=weight,
                                       contributions=evidence[name])]))
        return result, ctx.main_window
    # A bare W-Engine passive such as Sol Exuvia's CRIT rate needs no trigger after entering combat.
    always = [b for b in conditional if _CRIT_UP.fullmatch(b['text'])]
    switchable = [b for b in conditional if b not in always]
    windows = [(ALWAYS, always)]
    for size in range(1, len(switchable) + 1):
        for active in combinations(switchable, size):
            window = (ALL if size == len(switchable) and size > 1 else ' + '.join(b['window'] for b in active))
            windows.append((window, [*always, *active]))
    names = [name for name, _ in windows]
    main = ctx.main_window if ctx.main_window in names else ALWAYS
    return windows, main


def _initial(panel, field, percent, flat):
    extra = panel.get('extraStats') or {}
    return panel[field] * (1 + extra.get(percent, 0) / 100) + extra.get(flat, 0)


def lineup_goals(profile, roster, panels, four, two):
    """The goals of the agent `profile` describes in its lineup, wearing `four` four-piece and `two` two-piece.

    profile: request.characterName, squad [{agent, mindscape}], mindscape, optional mainWindow.
    roster: {agent: 米游社 row} of the account; panels: {agent: mys_panel.panel_target output}.
    Account mindscape and potential values win over the saved profile's legacy mindscape fields.
    """
    ctx = _Lineup(profile, roster, panels, four, two)
    me, panel = ctx.me, ctx.panel
    if panel is None:
        return [_goal('官方面板', 'panel', me, missing=f'缺少 {me} 的官方面板')]
    extra = panel.get('extraStats') or {}
    goals, notes = [], []

    static = []
    for key in dict.fromkeys(suit for suit in (four, two) if suit):
        name, text = ctx.suit(key, 'two')
        if not text:
            return [_goal('套装资料', 'missing', me, missing=f'缺少 {key} 的官方两件套文字')]
        match = re.match(r'(暴击率|攻击力|生命值|穿透率)\+([\d.]+)%', text)
        if match:
            static.append(dict(source=f'{name}两件套', stat=_TWO[match[1]][0], value=float(match[2]), member=me,
                               condition='', window=ALWAYS, confirmed=True, text=text))

    def static_sum(stat):
        return sum(buff['value'] for buff in static if buff['stat'] == stat)

    crit_base = panel['baseCritRate'] + extra.get('CRIT_RATE', 0) + static_sum('CRIT_RATE')
    direct = str(panel.get('roleSystem', '')).upper() in DIRECT_ROLES
    conditional = _conditional_crit(ctx, notes) if direct else []
    windows, main = _windows(ctx, conditional) if direct else ([], None)
    crit_static = [buff for buff in static if buff['stat'] == 'CRIT_RATE']

    def crit_goals(label, target, source, *, own_panel=False, **more):
        applicable, primary = ([(INITIAL, [])], INITIAL) if own_panel else (windows, main)
        for window, buffs in applicable:
            goals.append(_goal(label, 'crit', me, base=crit_base + sum(b['value'] for b in buffs), target=target,
                               weights={'crit_': 1.0}, window=window, primary=window == primary, cap=True,
                               buffs=crit_static + buffs, source=source, **more))

    if str(panel.get('roleSystem', '')).upper() in DIRECT_ROLES:
        crit_goals('满暴', FULL_CRIT, '暴击率超过 100% 不再提高暴击收益')

    if four:
        name, text = ctx.suit(four, 'four')
        gate, threshold = _PROFESSION.search(text), _CRIT_GATE.search(text)
        if threshold and (not gate or gate[1] == ctx.trait(me, 'profession')):
            crit_goals(f'{name}四件套暴击门槛', float(threshold[1]), text, own_panel=True)
        if four == 'PufferElectro':
            for sentence, stat in zip(_sentences(text), ('ULTIMATE_DMG', 'ATK_PERCENT')):
                value = re.search(r'提升([\d.]+)%', sentence)
                if value:
                    window = '[终结技]' if stat == 'ULTIMATE_DMG' else '发动终结技后12秒'
                    buff = dict(member=me, source=f'{name}四件套', condition=sentence, window=window, stat=stat,
                                value=float(value[1]), confirmed=True)
                    goals.append(_goal(f'{name}·{window}', 'effect', me, window=window, buffs=[buff], source=sentence,
                                       note='此窗口外计入 0；覆盖时间占比未知'))

    entry = ctx.agents.get(me)
    if entry is None:
        notes.append(f'官方文字资料里没有 {me}')
        entry = {}
    potential_shares = []
    for member in ctx.names:
        effects, missing = potential_effects(ctx, member)
        if missing:
            notes.append(missing)
        for effect in effects:
            if effect['stat'] == 'PEN_RATIO' and member == me:
                static.append(effect)
            if 'inputStat' in effect and member == me:
                potential_shares.append(effect)
            goals.append(_goal(f'{effect["source"]} · {effect["stat"]}', 'potential', me, window=effect['window'],
                               buffs=[effect], source=effect['condition'], sourceUrl=effect['sourceUrl']))
    ability, core = (entry.get('ability') or {}).get('text', ''), (entry.get('core') or {}).get('text', '')
    state = ctx.ability[me]

    def gated(label, kind, sentence, add):
        """Call add() when the additional ability is on in this lineup, else report why there is no target."""
        if state['state'] == ACTIVE:
            add()
        elif state['state'] == INACTIVE:
            goals.append(_goal(label, kind, me, source=sentence, note=f'额外能力未生效：{state["reason"]}'))
        else:
            goals.append(_goal(label, kind, me, source=sentence, missing=f'额外能力是否生效无法判断：{state["reason"]}'))

    ramp = _CRIT_RAMP.search(ability)
    if ramp:
        low, step, per, most = (float(v) for v in ramp.groups())
        label = f'{me}额外能力暴击上限'
        gated(label, 'crit', ramp[0], lambda: crit_goals(label, low + most / per * step, ramp[0], own_panel=True, floor=low))

    share = _ATK_SHARE.search(core)
    if share:
        level = ctx.core_level(me)
        ratio = _level_value(entry, level, ("Increased ATK by Astra's ATK Scaling %",)) if level else None
        label = f'{me}核心技初始攻击力上限'
        if ratio is None:
            goals.append(_goal(label, 'atk_initial', me, source=share[0],
                               missing=f'官方核心技表缺少第 {level} 级的攻击力比例' if level else '米游社养成缺少核心技等级'))
        else:
            cap = _number(share[2])
            goals.append(_goal(label, 'atk_initial', me, base=_initial(panel, 'baseATK', 'ATK_PERCENT', 'ATK_FLAT')
                               + panel['baseATK'] * static_sum('ATK_PERCENT') / 100, target=cap / ratio * 100,
                               weights={'atk_': panel['baseATK'] / 100, 'atk': 1.0}, cap=True, source=share[0],
                               buffs=[b for b in static if b['stat'] == 'ATK_PERCENT'],
                               note=f'核心技 {level} 级比例 {ratio:g}%，增益上限 {cap:g} 点'))

    full = _HP_FULL.search(ability)
    if full:
        label = f'{me}额外能力初始生命值上限'
        gated(label, 'hp_initial', full[0], lambda: goals.append(_goal(
            label, 'hp_initial', me, base=_initial(panel, 'baseHP', 'HP_PERCENT', 'HP_FLAT')
            + panel['baseHP'] * static_sum('HP_PERCENT') / 100, target=_number(full[1]),
            weights={'hp_': panel['baseHP'] / 100, 'hp': 1.0}, cap=True, source=full[0],
            buffs=[b for b in static if b['stat'] == 'HP_PERCENT'])))

    pen = _PEN_SHARE.search(core)
    if pen:
        level = ctx.core_level(me)
        portion, shown, most = float(pen[1]), float(pen[2]), float(pen[3])
        constant = _level_value(entry, level, ('核心被动：迷你毁灭拍档穿透率',)) if level else None
        label = f'{me}核心技穿透率上限'
        if constant is None:
            goals.append(_goal(label, 'pen', me, source=pen[0], missing=f'官方核心技表缺少第 {level} 级的穿透率常数'))
        else:
            goals.append(_goal(label, 'pen', me, base=extra.get('PEN_RATIO', 0) + static_sum('PEN_RATIO'),
                               target=(most - constant) / portion * 100, weights={'pen_': 1.0}, window=ALWAYS, cap=True,
                               buffs=[b for b in static if b['stat'] == 'PEN_RATIO'], source=pen[0],
                               note=f'队友穿透率 = 自身 {portion:g}% + {constant:g}%（核心技 {level} 级），最高 {most:g}%'))
            for share in potential_shares:
                target = share['cap'] / share['perPoint']
                # The same penetration threshold can cap both the dolls' share and the two potential buffs.
                if any(g['kind'] == 'pen' and g['target'] == target for g in goals):
                    continue
                goals.append(_goal(f'{share["source"]} · {share["stat"]}封顶', 'pen', me,
                                   base=extra.get('PEN_RATIO', 0) + static_sum('PEN_RATIO'), target=target,
                                   weights={'pen_': 1.0}, window=share['window'], cap=True, source=share['condition'],
                                   buffs=[b for b in static if b['stat'] == 'PEN_RATIO'], sourceUrl=share['sourceUrl']))

    # Buffs of the lineup that are compared, not thresholded: enemy defence down, element damage, penetration.
    shred, pens = [], [b for b in static if b['stat'] == 'PEN_RATIO']
    for member in ctx.names:
        other = ctx.agents.get(member) or {}
        core_text = (other.get('core') or {}).get('text', '')
        down = _DEF_DOWN.search(core_text)
        if down:
            level = ctx.core_level(member)
            value = _level_value(other, level, ('目标防御力降低', "Target's DEF reduced")) if level else None
            shred.append(dict(source=f'{member}核心技', stat='DEF_DOWN', value=value, member=member,
                              condition=next(s for s in _sentences(core_text) if down[0] in s),
                              window=f'{member}减防', confirmed=value is not None))
        weapon = (roster.get(member) or {}).get('weapon') or {}
        weapon_name = ctx.weapon_index.get(weapon.get('name'))
        weapon_skill = ctx.weapons.get(weapon_name, {})
        if weapon_skill.get('profession') == ctx.trait(member, 'profession'):
            for sentence in _sentences(weapon_skill.get('text', '')):
                rates = re.search(r'目标的防御力降低((?:[\d.]+%/?)+)', sentence)
                if not rates:
                    continue
                values = [float(v) for v in re.findall(r'([\d.]+)%', rates[1])]
                star = weapon.get('star')
                value = values[star - 1] if type(star) is int and 1 <= star <= len(values) else None
                shred.append(dict(source=f'{weapon_name} · 叠影{star}', stat='DEF_DOWN', value=value, member=member,
                                  condition=sentence, window=f'{weapon_name}减防', confirmed=value is not None))
        if member != me and _PEN_SHARE.search(core_text):
            pens.append(dict(source=f'{member}核心技', stat='PEN_RATIO', value=None, member=member,
                             condition=_PEN_SHARE.search(core_text)[0], window=f'{member}穿透', confirmed=True))
        element = _ELEMENT_UP.search((other.get('ability') or {}).get('text', ''))
        if element and ctx.ability[member]['state'] != INACTIVE:
            own = ctx.trait(me, 'element') or ''
            if own and own.startswith(element[1]):
                goals.append(_goal(f'{member}额外能力{element[1]}伤害', 'buff', me, window=f'{member}额外能力',
                                   buffs=[dict(source=f'{member}额外能力', stat=f'{element[1]}伤害', value=float(element[2]),
                                               member=member, condition=element[0], window=f'{member}额外能力',
                                               confirmed=ctx.ability[member]['state'] == ACTIVE)],
                                   source=element[0], note='只计入同属性的输出'))
    for effect in shred:
        window = effect['window']
        goals.append(_goal('减防', 'buff', me, window=window, primary=effect is shred[0], buffs=[effect],
                           source=effect['condition'], note='只计入该减防生效窗口'))
        if str(panel.get('roleSystem', '')).upper() in DIRECT_ROLES:
            value = effect['value']
            goals.append(_goal('穿透稀释', 'pen_dilution', me, window=window, primary=effect is shred[0],
                               buffs=[effect, *pens], source=effect['condition'],
                               penDefenseFraction=None if value is None else 1 - value / 100,
                               missing='缺少敌人防御力，无法折算伤害收益'))
    if pens:
        for buff in pens:
            goals.append(_goal(buff['source'] + '穿透率', 'buff', me, window=buff['window'], buffs=[buff],
                               source=buff.get('text') or buff['condition']))
    for note in notes:
        goals.append(_goal('缺资料', 'missing', me, missing=note))
    if not any(row['target'] is not None or row.get('missing') or row.get('kind') == 'crit' for row in goals):
        goals.append(_goal('面板门槛', 'panel', me, note='当前阵容与套装暂无已量化面板门槛'))
    return goals


def lineup_targets(lineup, roster, panels, plans):
    """Return each member's goals against the two teammates actually fielded in this lineup."""
    members = {_Lineup.key(p['request']['characterName']): p for p in lineup}
    if len(members) != 3 or len(lineup) != 3:
        raise ValueError('阵容需有三位不同的代理人')
    result = {}
    for name, profile in members.items():
        squad = [dict(agent=mate, mindscape=p.get('mindscape', 0)) for mate, p in members.items() if mate != name]
        four, two = plans[name]
        result[name] = lineup_goals(dict(profile, squad=squad), roster, panels, four, two)
    return result
