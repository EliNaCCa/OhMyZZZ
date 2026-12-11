"""Account-level potential effects from the CN 绳网情报站 role_talent growth tables."""
from functools import lru_cache
import json
from pathlib import Path
import re

CATALOG = Path(__file__).with_name('assets') / 'agent_potentials.json'


@lru_cache(maxsize=1)
def catalog():
    return json.loads(CATALOG.read_text(encoding='utf-8'))


def potential_effects(ctx, owner):
    """Effects reaching ctx.me, their conditional scope and the official page. Percentages are points.

    Dynamic team shares carry their input stat, per-point coefficient and cap. The receiving agent's own
    discs cannot supply the source's stat. The source member gets the matching goal on its own discs.
    """
    level = ctx.potential(owner)
    if not level:
        return [], None
    entry = catalog().get(owner, {})
    url = entry.get('url', '')
    text = (entry.get('levels') or {}).get(str(level))
    if not text:
        return [], f'{owner}潜能 {level} 级：图鉴缺少该档可核对的潜能数值 {url}'
    if ctx.core_level(owner) != 7:
        return [], f'{owner}潜能 {level} 级：已收录数据仅核对了满级核心技 {url}'
    label = f'{owner}潜能{level} · {entry["title"]}'
    effects = []

    def add(stat, value, window, **extra):
        effects.append(dict(source=label, member=owner, recipient=ctx.me, stat=stat, value=value,
                            condition=text, window=window, confirmed=True, sourceUrl=url, **extra))

    if owner == '丽娜':
        match = re.fullmatch(r'穿透率提升([\d.]+)%；.+?穿透率每1%，全队角色攻击力和防御力分别提升([\d.]+)点和([\d.]+)点，至多提升(\d+)点攻击力和(\d+)点防御力。', text)
        if match:
            pen, atk, defense, atk_cap, def_cap = map(float, match.groups())
            if ctx.me == owner:
                add('PEN_RATIO', pen, '常驻')
            for stat, factor, cap in [('ATK_FLAT', atk, atk_cap), ('DEF_FLAT', defense, def_cap)]:
                add(stat, None, '迷你毁灭拍档生效', inputStat='PEN_RATIO', perPoint=factor, cap=cap)
    elif owner == '珂蕾妲':
        match = re.fullmatch(r'队伍中的\[锋御\]代理人锐暴伤害提升([\d.]+)%，非\[锋御\]代理人暴击伤害提升([\d.]+)%。', text)
        if match:
            profession = ctx.trait(ctx.me, 'profession')
            if not profession:
                return [], f'{ctx.me}职业未知，无法核对{label} {url}'
            sharp = profession == '锋御'
            add('SHARP_CRIT_DMG' if sharp else 'CRIT_DMG', float(match[1 if sharp else 2]), '常驻')
    elif ctx.me != owner:
        return [], None
    elif owner == '11号':
        if ctx.ability[owner]['state'] == 'inactive':
            return [], None
        if ctx.ability[owner]['state'] != 'active':
            return [], f'11号额外能力触发条件未知 {url}'
        match = re.search(r'自身暴击伤害提升([\d.]+)%', text)
        if match:
            add('CRIT_DMG', float(match[1]), '燎原生效')
    elif owner == '猫又':
        match = re.fullmatch(r'猫又处于\[肉球突袭\]状态时，暴击伤害提升([\d.]+)%。', text)
        if match:
            add('CRIT_DMG', float(match[1]), '肉球突袭')
    elif owner == '莱卡恩':
        match = re.search(r'冲击力提升([\d.]+)%', text)
        if match:
            add('IMPACT', float(match[1]), '围猎中后场普攻、冲刺攻击或闪避反击')
    elif owner == '悠真':
        match = re.search(r'攻击力提升([\d.]+)%，\[冲刺攻击：飞弦·斩\]和\[逐雷\]无视目标([\d.]+)%的电属性伤害抗性，持续(\d+)秒', text)
        if match:
            window = f'强化特殊技、连携技或终结技后{match[3]}秒'
            add('ATK_PERCENT', float(match[1]), window)
            add('ELECTRIC_RES_IGNORE', float(match[2]), window+'的飞弦·斩及逐雷')
    return effects, None if effects else f'{label}数值或触发条件待核对 {url}'
