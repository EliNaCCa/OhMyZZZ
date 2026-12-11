"""Activated 4+2 suit benefits for lineup allocation and enhancement trials.

The official text remains the source of every row.  ``setScore`` is a utility
term in the same units as ``lineup_solver.quality``, not a damage forecast:
substats use their S-rank roll steps, while bonuses available only as main
stats use the solver's existing five-roll main-development scale.  A timed,
stacked, conditional or team-wide effect is never promoted to a constant
merely because its maximum value is known.
"""
from itertools import chain, product
from math import fsum
import re

from .optimizer import STATS
from .suit_effects import _data


SUIT_SCORE_REVISION = 'activated-4+2-windows-v4'
ALWAYS = '常驻'
UNKNOWN = '触发窗口'

_PANEL = {
    'CRIT_RATE': 'crit_', 'CRIT_DMG': 'crit_dmg_', 'ATK_PERCENT': 'atk_',
    'HP_PERCENT': 'hp_', 'DEF_PERCENT': 'def_', 'PEN_RATIO': 'pen_',
    'ANOMALY_PROFICIENCY': 'anomProf', 'ANOMALY_MASTERY': 'anomMas_',
    'IMPACT': 'impact', 'ENERGY_REGEN': 'energyRegen_',
}
_ELEMENTS = {'物理': 'PHYSICAL', '火': 'FIRE', '冰': 'ICE', '电': 'ELECTRIC',
             '以太': 'ETHER', '风': 'WIND', '流明': 'LUMIFLUX'}
_MAIN_SLOT = {'pen_': '5', 'impact': '6', 'energyRegen_': '6', 'anomMas_': '6'}


def _effect(stat, value, *, window=ALWAYS, coverage=None, scope='self', **extra):
    return dict(stat=stat, value=value, window=window,
                coverage=coverage or (ALWAYS if window == ALWAYS else UNKNOWN),
                scope=scope, **extra)


def _attack(value, attacks, *, window='对应招式', **extra):
    return _effect('ATTACK_DMG', value, window=window, coverage='attack', attacks=attacks, **extra)


# Only unconditional own effects can contribute to setScore.  The remaining
# rows retain their exact value, trigger, stack cap and window for comparison
# and display; callers must not treat their ``utilityScore`` as always active.
_FOUR = {
    'WoodpeckerElectro': [
        _effect('ATK_PERCENT', 9, window='普通攻击暴击命中后6秒', label='普通攻击暴击', trigger='self',
                triggerActions=('BASIC',), hit=True, critical=True, refresh=True,
                note='三类招式各自一层并分别结算持续时间'),
        _effect('ATK_PERCENT', 9, window='闪避反击暴击命中后6秒', label='闪避反击暴击', trigger='self',
                triggerActions=('DODGE_COUNTER',), hit=True, critical=True, refresh=True,
                note='三类招式各自一层并分别结算持续时间'),
        _effect('ATK_PERCENT', 9, window='强化特殊技暴击命中后6秒', label='强化特殊技暴击', trigger='self',
                triggerActions=('EX_SPECIAL',), hit=True, critical=True, refresh=True,
                note='三类招式各自一层并分别结算持续时间')],
    'PufferElectro': [
        _attack(20, ('ULTIMATE',), window='终结技', trigger='self', triggerActions=('ULTIMATE',)),
        _effect('ATK_PERCENT', 15, window='发动终结技后12秒', label='终结技', trigger='self',
                triggerActions=('ULTIMATE',))],
    'ShockstarDisco': [
        _effect('ATTACK_DAZE', 20, window='普攻/冲刺攻击/闪避反击命中主要目标', coverage='attack',
                attacks=('BASIC', 'DASH', 'DODGE_COUNTER'))],
    'FreedomBlues': [
        _effect('ANOMALY_BUILDUP_RES_DOWN', 20, window='强化特殊技命中后8秒', label='对应属性异常积蓄抗性',
                trigger='self', triggerActions=('EX_SPECIAL',), hit=True, sameElement=True,
                scope='enemy', target='hit_enemy', nonStacking='same_element',
                note='降低异常积蓄抗性，不是异常伤害增幅；相同属性类型的效果不可叠加')],
    'HormonePunk': [
        _effect('ATK_PERCENT', 25, window='接战或换入前场后10秒', cooldown=20)],
    'SoulRock': [
        _effect('DMG_TAKEN_DOWN', 40, window='受击损失生命后2.5秒', cooldown=15)],
    'SwingJazz': [
        _effect('ELEMENT_DMG', 15, window='连携技或终结技后12秒', label='连携技/终结技', trigger='self',
                scope='team', unique=True)],
    'ChaosJazz': [
        _effect('ELEMENT_DMG', 15, elements=('FIRE', 'ELECTRIC')),
        _attack(20, ('EX_SPECIAL', 'SUPPORT'), window='后场及换入前场后5秒', cooldown=7.5)],
    'ProtoPunk': [
        _effect('ELEMENT_DMG', 15, window='队伍招架/回避支援后10秒', scope='team', unique=True)],
    'InfernoMetal': [
        _effect('CRIT_RATE', 28, window='命中灼烧敌人后8秒', label='命中灼烧敌人', trigger='burn',
                triggerActions=('ANY_ATTACK',), hit=True, target='burning_enemy')],
    'ChaoticMetal': [
        _effect('CRIT_DMG', 20),
        _effect('CRIT_DMG', 5.5, window='队伍触发侵蚀额外伤害后8秒', maxStacks=6)],
    'ThunderMetal': [
        _effect('ATK_PERCENT', 28, window='场上存在感电敌人')],
    'PolarMetal': [
        _attack(20, ('BASIC', 'DASH')),
        _attack(20, ('BASIC', 'DASH'), window='队伍冻结或碎冰后12秒')],
    'FangedMetal': [
        _effect('ALL_DMG', 35, window='队伍施加强击后对目标12秒', label='强击目标', trigger='assault',
                target='assaulted_enemy', note='只作用于被施加强击的目标，不是对其他敌人的常驻增伤')],
    'Branch&BladeSong': [
        _effect('CRIT_DMG', 30, window='异常掌控达到115', coverage='threshold', label='异常掌控115', trigger='threshold',
                threshold={'stat': 'ANOMALY_MASTERY', 'gte': 115}),
        _effect('CRIT_RATE', 12, window='队伍冻结或碎冰后15秒', label='冻结/碎冰', trigger='freeze')],
    'AstralVoice': [
        _effect('ALL_DMG', 8, window='快速支援入场后15秒', label='快速支援入场', trigger='quick_support',
                scope='team', maxStacks=3, unique=True, refresh=True, memberTrigger=True,
                beneficiaryTrigger='quick_support', note='每层只增益本次通过快速支援入场的实际角色；该效果全队唯一')],
    'ShadowHarmony': [
        _effect('ATK_PERCENT', 4, window='追加/冲刺攻击同属性命中后15秒', label='同属性追加/冲刺攻击',
                trigger='self', triggerActions=('AFTER_SHOCK', 'DASH'), hit=True, sameElement=True,
                oncePerMove=True, maxStacks=3, refresh=True,
                note='同一招式最多一次；攻击力与暴击率共用同一次触发所得的层数'),
        _effect('CRIT_RATE', 4, window='追加/冲刺攻击同属性命中后15秒', maxStacks=3, refresh=True,
                sameElement=True, requiresEffect=0, sameStacksAs=0)],
    "Phaethon'sMelody": [
        _effect('ANOMALY_PROFICIENCY', 45, unit='点', window='队伍发动强化特殊技后8秒'),
        _effect('ELEMENT_DMG', 25, window='队友发动强化特殊技', elements=('ETHER',))],
    'YunkuiTales': [
        _effect('CRIT_RATE', 4, window='强化特殊技/连携技/终结技后15秒', maxStacks=3),
        _effect('SHEER_DMG', 10, window='前述增益达到3层', coverage='threshold')],
    'KingoftheSummit': [
        _effect('CRIT_DMG', 15, window='击破装备者发动强化特殊技/连携技后15秒', label='强化特殊技/连携技', trigger='self',
                scope='team', professions=('STUN',), unique=True),
        _effect('CRIT_DMG', 15, window='前述触发且装备者暴击率达到50%', coverage='threshold', label='50暴追加', trigger='self',
                scope='team', professions=('STUN',), unique=True, requiresEffect=0,
                threshold={'stat': 'CRIT_RATE', 'gte': 50})],
    "Dawn'sBloom": [
        _attack(20, ('BASIC',)),
        _attack(20, ('BASIC',), window='强攻装备者发动强化特殊技/终结技后25秒', professions=('ATTACK',))],
    'MoonlightLullaby': [
        _effect('ELEMENT_DMG', 18, window='支援装备者发动强化特殊技/终结技后25秒', label='强化特殊技/终结技', trigger='self',
                scope='team', professions=('SUPPORT',), unique=True)],
    'WhiteWaterBallad': [
        _effect('CRIT_RATE', 10, window='以太帷幕中及离开后15秒'),
        _effect('CRIT_RATE', 10, window='强攻装备者开启/延长以太帷幕后10秒', professions=('ATTACK',)),
        _effect('ATK_PERCENT', 30, window='强攻装备者开启/延长以太帷幕后10秒', professions=('ATTACK',))],
    'ShiningAria': [
        _effect('ANOMALY_PROFICIENCY', 36, unit='点', window='普通攻击命中后8秒'),
        _effect('ELEMENT_DMG', 25, window='敌人进入失衡后18秒')],
    'BunnyinWonderland': [
        _effect('ELEMENT_DMG', 6, window='防护装备者强化特殊技/队友支援后25秒', label='团队增伤', trigger='self',
                scope='team', professions=('DEFENSE',), maxStacks=3, unique=True,
                note='层数逐层衰减，获得或衰减时刷新持续时间')],
    'NotesFromtheChained': [
        _effect('ANOMALY_PROFICIENCY', 48, unit='点', window='装备者触发异放后30秒', label='装备者异放',
                trigger='self', triggerActions=('ABERRATION',), refresh=True),
        _effect('ANOMALY_DMG', 16, window='装备者触发冻结后30秒', label='装备者冻结', trigger='self_freeze',
                triggerActions=('FREEZE',), elements=('ICE',), attacks=('ANOMALY', 'DISORDER'), refresh=True,
                note='所有属性异常伤害与紊乱伤害，不是异常积蓄效率或积蓄抗性')],
    'WutheringSalon': [
        _effect('ANOMALY_PROFICIENCY', 25, unit='点', window='装备者发动强化特殊技后40秒', maxStacks=2),
        _effect('ELEMENT_DMG', 18, window='装备者触发风化后40秒')],
    'TheSkyAblaze': [
        _effect('CRIT_DMG', 30, elements=('ETHER',)),
        _effect('ATK_PERCENT', 10, window='装备者发动强化特殊技/终结技后30秒', label='强化特殊技/终结技',
                trigger='self', triggerActions=('EX_SPECIAL', 'ULTIMATE'), refresh=True,
                note='30%暴伤仅限以太装备者；10%攻击窗口不按职业或元素排除其他装备者')],
    'FeatheredFate': [
        _effect('ANOMALY_PROFICIENCY', 50, unit='点', window='入场/切换为操作角色后15秒，或非操作角色期间'),
        _effect('ANOMALY_DMG', 15, window='前述流明装备者增益窗口', elements=('LUMIFLUX',))],
    'ThornedRose': [
        _effect('ELEMENT_DMG', 15),
        _effect('CRIT_RATE', 16, window='初始防御力达到1000/1800', coverage='threshold',
                thresholds=((1000, 8), (1800, 16)))],
    'MonumentOfTheStar': [
        _effect('CRIT_RATE', 12),
        _effect('DEF_IGNORE', 20, window='造成火属性锐化伤害', coverage='attack', elements=('FIRE',))],
    'BloodwingNocturne': [
        _effect('CRIT_DMG', 30),
        _effect('DAZE', 5),
        _effect('SHARP_DMG', 8, window='击破装备者强化特殊技/连携技且暴击率达到50%后25秒',
                coverage='threshold', scope='team', professions=('STUN',), unique=True,
                threshold={'stat': 'CRIT_RATE', 'gte': 50})],
}


def _number(value):
    number = float(value)
    return int(number) if number.is_integer() else number


def _two(text):
    """Parse every shipped two-piece form; unsupported future text stays visible."""
    match = re.fullmatch(r'(暴击率|暴击伤害|攻击力|生命值|防御力|穿透率|冲击力|异常掌控|能量自动回复)(?:\+|提升)([\d.]+)(%|点)。?',
                         text)
    if match:
        stats = {'暴击率': 'CRIT_RATE', '暴击伤害': 'CRIT_DMG', '攻击力': 'ATK_PERCENT', '生命值': 'HP_PERCENT',
                 '防御力': 'DEF_PERCENT', '穿透率': 'PEN_RATIO', '冲击力': 'IMPACT',
                 '异常掌控': 'ANOMALY_MASTERY', '能量自动回复': 'ENERGY_REGEN'}
        return [_effect(stats[match[1]], _number(match[2]), unit=match[3])]
    match = re.fullmatch(r'异常精通(?:\+|提升)([\d.]+)点。?', text)
    if match:
        return [_effect('ANOMALY_PROFICIENCY', _number(match[1]), unit='点')]
    match = re.fullmatch(r'(物理|火|冰|电|以太|风)(?:属性)?伤害\+([\d.]+)%。?', text)
    if match:
        return [_effect('ELEMENT_DMG', _number(match[2]), elements=(_ELEMENTS[match[1]],))]
    match = re.fullmatch(r'攻击造成的失衡值提升([\d.]+)%。?', text)
    if match:
        return [_effect('DAZE', _number(match[1]))]
    match = re.fullmatch(r'施加的护盾值提升([\d.]+)%。?', text)
    if match:
        return [_effect('SHIELD', _number(match[1]))]
    match = re.fullmatch(r'\[追加攻击\]和\[冲刺攻击\]造成的伤害提升([\d.]+)%', text)
    if match:
        return [_attack(_number(match[1]), ('AFTER_SHOCK', 'DASH'))]
    match = re.fullmatch(r'\[普通攻击\]造成的伤害提升([\d.]+)%。?', text)
    if match:
        return [_attack(_number(match[1]), ('BASIC',))]
    return [_effect(None, None, window='未解析', coverage='unknown', reason='新两件套文字尚未量化，仅展示官方原文')]


def _context(profile):
    request = profile.get('request') or {}
    role = str(request.get('roleSystem') or '').upper()
    role = {'STRONG': 'ATTACK'}.get(role, role)
    element = str(request.get('characterElement') or '').upper()
    return request.get('characterName') or '', role, {'LUMEN': 'LUMIFLUX'}.get(element, element)


def _utility(effect, weights, mains, element):
    """Return (weighted-roll score, equivalent rolls, reason), or (0, None, reason)."""
    stat = effect['stat']
    key = _PANEL.get(stat)
    if stat in ('ELEMENT_DMG', 'ALL_DMG'):
        if not element:
            return 0, None, '缺少代理人属性，属性/全属性增伤仅展示'
        # ALL_DMG keeps the official all-damage scope; the card's own elemental
        # weight supplies a utility scale, not an invented per-move damage share.
        key = element.lower() + '_dmg_'
    elif stat == 'DAZE':
        key = 'impact'
    if not key:
        return 0, None, '缺少招式占比、敌方状态或护盾/生存效用模型，仅展示'
    weight = weights.get(key, 0)
    step = STATS.get(key, (None, None, None))[1]
    maximum = STATS.get(key, (None, None, None))[2]
    if not weight and key in _MAIN_SLOT and key in (mains.get(_MAIN_SLOT[key]) or ()):
        weight = max(weights.values(), default=0)
    if not weight and key.endswith('_dmg_') and key in (mains.get('5') or ()):
        weight = max(weights.values(), default=0)
    if not weight:
        return 0, None, f'当前卡片没有 {key} 的有效词条/主词条权重，仅展示'
    if step:
        equivalent = effect['value'] / step
    elif maximum:
        equivalent = effect['value'] / maximum * 5
    else:
        return 0, None, '缺少官方词条数值尺度，仅展示'
    return weight * equivalent, equivalent, ''


def _activate(raw, suit, pieces, name, text, index, profile, weights, mains):
    member, role, element = _context(profile)
    effect = dict(raw, suit=suit, suitName=name, pieces=pieces, member=member,
                  source=f'{name}{"两" if pieces == 2 else "四"}件套', text=text,
                  effectKey=f'{suit}:{pieces}:{index}')
    if pieces == 4 and raw['scope'] == 'team':
        effect['teamKey'] = effect['effectKey']
    if raw.get('memberTrigger'):
        members = [member, *(row.get('agent') for row in profile.get('squad', []) if isinstance(row, dict))]
        effect['triggerMembers'] = tuple(sorted({name for name in members if name}))
    professions = raw.get('professions') or ()
    elements = raw.get('elements') or ()
    active = True
    for actual, accepted in ((role, professions), (element, elements)):
        if accepted and not actual:
            active = None
        elif accepted and actual not in accepted:
            active = False
            break
    if raw.get('sameElement') and not element and active is True:
        active = None
    effect['active'] = active
    effect['confirmed'] = active is True and raw['coverage'] == ALWAYS
    effect['score'] = 0
    effect['utilityScore'] = 0
    effect['equivalentRolls'] = None
    if not active:
        reason = ('职业/属性未核实，不能视为激活' if active is None else
                  '当前代理人的职业/属性不满足，收益不激活')
        effect.update(quantifiable=False, displayOnly=True, reason=reason)
        return effect
    if raw['stat'] is None:
        effect.update(quantifiable=False, displayOnly=True, reason=raw.get('reason') or '仅展示官方原文')
        return effect
    score, equivalent, reason = _utility(raw, weights, mains, element)
    effect['quantifiable'] = equivalent is not None
    effect['equivalentRolls'] = equivalent
    effect['utilityScore'] = round(score, 6)
    if equivalent is None:
        effect.update(displayOnly=True, reason=reason)
    elif raw['scope'] == 'team':
        effect.update(displayOnly=True, reason='团队同名增益按全队唯一及实际触发窗口展示，不进入个人常驻分')
    elif raw['coverage'] != ALWAYS:
        effect.update(displayOnly=True, reason='持续/触发/门槛窗口未确认覆盖，不计常驻分')
    else:
        effect.update(displayOnly=False, reason='常驻且适用于当前卡片，计入套装效用分')
        effect['score'] = round(score, 6)
    return effect


def _window_trigger(effect, count):
    row = dict(key=f"{effect['effectKey']}@{count}", kind=effect['trigger'],
               source=effect['source'], member=effect.get('triggerTarget') or effect['member'],
               wearer=effect['member'])
    if effect.get('triggerActions'):
        row['actions'] = list(effect['triggerActions'])
    if effect.get('target'):
        row['target'] = effect['target']
    if effect.get('beneficiaryMembers') is not None:
        row['beneficiaries'] = list(effect['beneficiaryMembers'])
    return row


def _member_windows(effect):
    """Bind a member-triggered event to the actual actor, never to the whole squad."""
    if not effect.get('memberTrigger'):
        return [effect]
    rows = []
    for member in effect.get('triggerMembers', ()):
        rows.append(dict(effect, baseEffectKey=effect['effectKey'],
                         effectKey=f"{effect['effectKey']}:{member}",
                         exclusiveGroup=effect['effectKey'], triggerTarget=member,
                         beneficiaryMembers=(member,), label=f'{member}快速支援入场'))
    return rows or [effect]


def _make_windows(effects):
    """Enumerate legal OFF/atomic/ALL values without merging incompatible dependencies."""
    candidates = [effect for effect in effects if effect['pieces'] == 4 and effect['active']
                  and effect['coverage'] != ALWAYS]

    def actionable(effect):
        return effect['quantifiable'] or effect['scope'] == 'team'

    # A shared stack is one event even when this card gives one of its stats a zero weight.
    # Keep the zero-valued stat in that event instead of inventing an independent review window.
    linked = set()
    for effect in candidates:
        parent = effect.get('sameStacksAs')
        if parent is None:
            continue
        group = [other for other in candidates
                 if other['effectKey'].endswith(f':{parent}') or other.get('sameStacksAs') == parent]
        if len(group) > 1 and any(actionable(other) for other in group):
            linked.update(other['effectKey'] for other in group)
    conditional = [row for effect in candidates if actionable(effect) or effect['effectKey'] in linked
                   for row in _member_windows(effect)]
    review = [effect for effect in candidates if not actionable(effect) and effect['effectKey'] not in linked]
    base = fsum(effect['score'] for effect in effects if effect['pieces'] == 4 and effect['score'])
    always = [effect for effect in effects if effect['pieces'] == 4 and effect['coverage'] == ALWAYS]
    windows = []

    def add_reviews():
        for effect in review:
            reasons = ['该效果难以按当前卡片的动作和目标量化，套装仍按推荐优先级及可计算收益评估']
            if not effect.get('trigger'):
                reasons.append('官方条件尚未映射为可核验触发事件')
            triggers = [_window_trigger(effect, 1)] if effect.get('trigger') else []
            windows.append(dict(key=f"{effect['effectKey']}@1", name=effect.get('label') or effect['window'],
                                ownScore=round(base, 6), teamEffects=[], requirements=[], conditions=[effect['window']],
                                triggers=triggers, atomic=True, full=False, unknown=True, reviewOnly=True,
                                unknownReasons=reasons, effects=[*always, dict(effect, stacks=1)]))

    if not conditional:
        windows.append(dict(key='OFF', name='未触发', ownScore=round(base, 6), teamEffects=[], requirements=[],
                            conditions=[], triggers=[], atomic=False, full=True, unknown=False, effects=always))
        add_reviews()
        return windows
    maximum = [effect.get('maxStacks', 1) for effect in conditional]

    def parent_index(effect, field):
        parent = effect.get(field)
        if parent is None:
            return None
        return next((i for i, other in enumerate(conditional)
                     if other.get('baseEffectKey', other['effectKey']).endswith(f':{parent}')), None)

    for stacks in product(*(range(0, cap + 1) for cap in maximum)):
        active, exclusive = [], set()
        legal = True
        for index, (effect, count) in enumerate(zip(conditional, stacks)):
            required = parent_index(effect, 'requiresEffect')
            if count and effect.get('requiresEffect') is not None and (required is None or not stacks[required]):
                legal = False
                break
            shared = parent_index(effect, 'sameStacksAs')
            if effect.get('sameStacksAs') is not None and (shared is None or count != stacks[shared]):
                legal = False
                break
            if count:
                group = effect.get('exclusiveGroup')
                if group and group in exclusive:
                    legal = False
                    break
                if group:
                    exclusive.add(group)
                active.append((index, effect, count))
        if not legal:
            continue
        own = base + fsum(effect['utilityScore'] * count for _, effect, count in active if effect['scope'] == 'self')
        team, requirements, conditions, triggers, unknown_reasons = [], [], [], [], []
        for index, effect, count in active:
            row = dict(effect, value=effect['value'] * count, stacks=count,
                       utilityScore=round(effect['utilityScore'] * count, 6))
            if row['scope'] == 'team':
                team.append(row)
            if effect.get('threshold'):
                requirements.append(dict(effect['threshold'], effectKey=effect['effectKey'], source=effect['source']))
            conditions.append(effect['window'])
            if effect.get('trigger'):
                triggers.append(_window_trigger(effect, count))
            elif effect.get('sameStacksAs') is None or not conditional[parent_index(effect, 'sameStacksAs')].get('trigger'):
                unknown_reasons.append(f"{effect['source']} 缺少真实触发事件")
            if effect.get('memberTrigger') and not effect.get('triggerTarget'):
                unknown_reasons.append(f"{effect['source']} 缺少实际触发/受益角色")
        independent = [(effect, count) for _, effect, count in active
                       if effect.get('requiresEffect') is None]
        atomic = len(independent) == 1
        full = True
        handled = set()
        for index, effect in enumerate(conditional):
            group = effect.get('exclusiveGroup')
            if not group:
                full = full and stacks[index] == maximum[index]
                continue
            if group in handled:
                continue
            handled.add(group)
            indices = [i for i, other in enumerate(conditional) if other.get('exclusiveGroup') == group]
            full = full and any(stacks[i] == maximum[i] and all(not stacks[j] for j in indices if j != i)
                                for i in indices)
        if not active:
            key, name = 'OFF', '未触发'
        elif atomic:
            _, effect, count = next((row for row in reversed(active)
                                     if row[1].get('requiresEffect') is not None and row[1].get('trigger')),
                                    (None, *independent[0]))
            key = f"{effect['effectKey']}@{count}"
            name = effect.get('label') or effect['window']
            if effect.get('maxStacks', 1) > 1:
                name += f'{count}层'
        else:
            key = 'ALL' if full else '+'.join(f"{effect['effectKey']}@{count}" for _, effect, count in active)
            name = '全部合法触发' if full else ' + '.join(conditions)
        windows.append(dict(key=key, name=name, ownScore=round(own, 6), teamEffects=team,
                            requirements=requirements, conditions=list(dict.fromkeys(conditions)), triggers=triggers,
                            atomic=atomic, full=full, unknown=bool(unknown_reasons), unknownReasons=unknown_reasons,
                            effects=[*always, *[dict(effect, stacks=count) for _, effect, count in active]]))
    add_reviews()
    return windows


def select_window(result, trigger, legal=None):
    """Select one atomic trigger, the largest legal ALL subset, or OFF."""
    windows = result['setWindows']
    off = next(window for window in windows if window['key'] == 'OFF')
    if trigger == 'OFF':
        return off
    if trigger == 'ALL' and legal is None:
        return next(window for window in windows if window['full'] and not window['unknown'])
    if trigger == 'ALL':
        def size(window):
            return (len(window['triggers']), sum(int(item['key'].rsplit('@', 1)[1]) for item in window['triggers']),
                    window['ownScore'])
        candidates = sorted((window for window in windows if not window['unknown']
                             and all(item['key'] in legal for item in window['triggers'])),
                            key=lambda window: window['key'])
        return max(candidates, key=size, default=off)
    return next((window for window in windows if window['atomic'] and not window['unknown']
                 and window['key'] == trigger and (legal is None or trigger in legal)), off)


def materialize_window(window, result, goals, panel):
    """Bind raw suit thresholds to the same linear disc-stat constraints as the solver."""
    requirements, unknown = [], []
    extra = (panel or {}).get('extraStats') or {}
    for raw in window['requirements']:
        stat, target = raw['stat'], raw['gte']
        goal = None
        if stat == 'CRIT_RATE':
            found = next((g for g in goals if g.get('kind') == 'crit' and g.get('target') == target
                          and g.get('window') == '初始面板' and g.get('base') is not None), None)
            if found:
                goal = dict(found, kind='suit_window', primary=False, label=raw['source'] + '窗口门槛')
        elif stat == 'ANOMALY_MASTERY' and panel and 'baseAnomalyMastery' in panel:
            base = panel['baseAnomalyMastery']
            static = sum(effect['value'] for effect in result['effects'] if effect['pieces'] == 2
                         and effect['active'] and effect['stat'] == stat)
            goal = dict(label=raw['source'] + '窗口门槛', kind='suit_window', member=raw['effectKey'],
                        base=base * (1 + (extra.get(stat, 0) + static) / 100) + extra.get(stat + '_FLAT', 0),
                        target=target, weights={'anomMas_': base / 100}, window=window['name'],
                        primary=False, cap=False, buffs=[], source=raw['source'])
        if goal is None:
            unknown.append(f'{raw["source"]} 缺少 {stat} 的实物面板门槛')
        else:
            requirements.append(goal)
    return dict(setScore=round(window['ownScore'] + result['twoScore'], 6),
                setWindow=dict(key=window['key'], name=window['name']),
                teamEffects=window['teamEffects'], requirements=requirements,
                windowConditions=window['conditions'], windowTriggers=window['triggers'], unknown=unknown)


def beneficiary_value(effect, profile, weights, mains):
    """The actual utility of one source effect to one particular team member."""
    member, _, element = _context(profile)
    members = effect.get('beneficiaryMembers')
    if effect.get('beneficiaryTrigger') or members is not None:
        if not members or member not in members:
            reason = ('缺少实际快速支援入场角色，仅待核' if not members else
                      f"仅 {', '.join(members)} 通过快速支援入场时受益")
            return dict(member=member, stat=effect['stat'], value=effect['value'], score=0,
                        equivalentRolls=None, quantifiable=False, applicable=False, reason=reason)
    score, equivalent, reason = _utility(effect, weights or {}, mains or {}, element)
    return dict(member=member, stat=effect['stat'], value=effect['value'],
                score=round(score, 6), equivalentRolls=equivalent,
                quantifiable=equivalent is not None, reason=reason)


def pair_bonuses(four, two, profile, weights, mains):
    """Evaluate the activated two-piece bonuses and one four-piece bonus.

    The four-piece suit's own two-piece bonus is included exactly once.  A
    same-suit pair is not legal input to the allocator, but even when passed
    here its two-piece text is still never doubled.
    """
    weights = weights or {}
    mains = mains or {}
    catalog = _data()['suits']
    effects = []
    seen_two = set()
    for suit, pieces in ((four, 4), (two, 2)):
        if not suit or (pieces == 2 and suit in seen_two):
            continue
        entry = catalog.get(suit) or {}
        name = entry.get('name') or suit
        kinds = (2, 4) if pieces == 4 else (2,)
        for count in kinds:
            if count == 2:
                seen_two.add(suit)
            text = entry.get('two' if count == 2 else 'four') or ''
            if count == 2:
                rules = _two(text)
            else:
                rules = _FOUR.get(suit) or [
                    _effect(None, None, window='未解析', coverage='unknown',
                            reason='新四件套文字尚未量化，仅展示官方原文')]
            effects.extend(_activate(raw, suit, count, name, text, index, profile, weights, mains)
                           for index, raw in enumerate(rules))
    windows = _make_windows(effects)
    off = next(window for window in windows if window['key'] == 'OFF')
    two_score = fsum(effect['score'] for effect in effects if effect['pieces'] == 2)
    return dict(setScore=round(off['ownScore'] + two_score, 6), twoScore=round(two_score, 6),
                effects=effects, displayOnly=[effect for effect in effects if effect['displayOnly']],
                setWindows=windows, revision=SUIT_SCORE_REVISION)


def team_effects(results):
    """Deduplicate one named team passive across wearers, retaining all sources.

    Distinct suits are deliberately distinct keys: ``同名被动``/``全队唯一``
    suppresses copies of the same suit effect, not unrelated set passives.
    """
    unique = {}
    for effect in chain.from_iterable(result.get('effects', ()) for result in results):
        if effect.get('scope') != 'team' or not effect.get('active'):
            continue
        key = effect.get('teamKey') or effect['effectKey']
        if key not in unique:
            row = dict(effect, members=[effect['member']], suppressed=[])
            unique[key] = row
        else:
            row = unique[key]
            row['members'].append(effect['member'])
            row['suppressed'].append(effect['source'])
            row['confirmed'] = row['confirmed'] and effect['confirmed']
    return list(unique.values())
