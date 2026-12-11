"""Calibrate a disc preview against the official equipped panel."""
from .optimizer import STATS, NoBuildCandidates, call, number
from .stat_reading import compact
from .store import equipment_key, equipment_keys
from .subscriptions import SLOT_MAIN
from . import game_data


_ROLES = dict(强攻='ATTACK', 击破='STUN', 异常='ANOMALY', 支援='SUPPORT', 防护='DEFENSE', 命破='RUPTURE')
_ELEMENTS = dict(zip((200, 201, 202, 203, 204, 205, 300),
                     ('PHYSICAL', 'FIRE', 'ICE', 'ELECTRIC', 'WIND', 'ETHER', 'LUMIFLUX')))
_FIXED = dict(hp='生命值', atk='攻击力', pen='穿透值')
_LINEAR = (
    ('生命值', 'baseHP', 'finalHp', 'HP_PERCENT', 'HP_FLAT'),
    ('攻击力', 'baseATK', 'finalAttack', 'ATK_PERCENT', 'ATK_FLAT'),
    ('防御力', 'baseDEF', 'finalDefense', 'DEF_PERCENT', 'DEF_FLAT'),
    ('异常掌控', 'baseAnomalyMastery', 'panelAnomalyMastery', 'ANOMALY_MASTERY', 'ANOMALY_MASTERY_FLAT'),
    ('冲击力', 'baseImpact', 'panelImpact', 'IMPACT', ''),
    ('能量自动回复', 'baseEnergyRegen', 'panelEnergyRegen', 'ENERGY_REGEN', ''),
)


def _stat(item, allowed, labels):
    text = item['value'].strip()
    label = compact(item['name_cn'])
    aliases = {'生命值': 'hp', '攻击力': 'atk', '防御力': 'def'}
    if label in aliases:
        key = aliases[label] + ('_' if text.endswith('%') else '')
        if key in allowed:
            return dict(type=STATS[key][0], value=float(number(text.rstrip('%'))))
    keys = [key for key in allowed if label == labels[key]]
    if len(keys) != 1:
        raise ValueError('无法识别米游社词条 '+item['name_cn'])
    return dict(type=STATS[keys[0]][0], value=float(number(text.rstrip('%'))))


# Enka property id -> the optimizer's base field or additive stat. The Format in property.json, not the last two
# digits of an id, decides whether an official value is a percentage. The 01 attack/defence/impact ids are fixed
# additions to their base fields; 02/03 ids are equipment bonuses.
_BASE_PROPERTIES = {
    '11101': 'baseHP', '12101': 'baseATK', '13101': 'baseDEF', '12201': 'baseImpact',
    '31401': 'baseAnomalyMastery', '30501': 'baseEnergyRegen',
    '20101': 'baseCritRate', '21101': 'baseCritDmg',
}
_EXTRA_PROPERTIES = {
    '11102': 'HP_PERCENT', '11103': 'HP_FLAT',
    '12102': 'ATK_PERCENT', '12103': 'ATK_FLAT',
    '13102': 'DEF_PERCENT', '13103': 'DEF_FLAT', '12202': 'IMPACT',
    '20103': 'CRIT_RATE', '21103': 'CRIT_DMG',
    '23101': 'PEN_RATIO', '23103': 'PEN_RATIO', '23201': 'PEN_FLAT', '23203': 'PEN_FLAT',
    '30502': 'ENERGY_REGEN', '31201': 'ANOMALY_PROFICIENCY', '31203': 'ANOMALY_PROFICIENCY',
    '31402': 'ANOMALY_MASTERY', '31403': 'ANOMALY_MASTERY_FLAT',
}


def _put_property(request, formats, pid, value, *, official=True):
    pid = str(pid)
    fmt = formats.get(pid)
    if fmt is None:
        raise ValueError('游戏数据缺少属性 '+pid+' 的格式，请更新规则')
    if official:
        value = value / 100 if '%' in fmt or pid == '30501' else value
    field, key = _BASE_PROPERTIES.get(pid), _EXTRA_PROPERTIES.get(pid)
    if field:
        request[field] = request.get(field, 0) + value
    elif key:
        extra = request['extraStats']
        extra[key] = extra.get(key, 0) + value
    elif value:
        raise ValueError('官方属性 '+pid+' 尚无面板模型')


def _weapon_property(request, formats, pid, item):
    text = item['value'].strip()
    if text.endswith('%') != ('%' in formats[pid]):
        raise ValueError('米游社音擎词条与官方属性格式不符 '+pid)
    _put_property(request, formats, pid, float(number(text.rstrip('%'))), official=False)


def official_target(row):
    """Return the agent's official static target without reading equipped discs or the observed panel.

    Enka's weapons.json currently has MainStat/SecondaryStat base values but no level/promotion growth table.
    Their property ids and Formats still type the weapon stats; the actual grown values come from MiYouShe's
    weapon.main/sub. Everything on the agent herself (base, growth, promotion and selected core level) is Enka's.
    This function needs neither an optimizer nor an endpoint, so retention and lineup simulation can use it
    without making the agent's currently equipped discs an input.
    """
    role = _ROLES.get(row['profession_cn'])
    element = _ELEMENTS.get(row['element_type'])
    if not role or not element:
        raise ValueError('职业或属性缺少面板模型')
    official = game_data.agent_stats(row['id'])
    formats = game_data.property_formats()
    if not official or not formats:
        raise ValueError('游戏数据缺少官方角色数值，请更新规则')
    request = dict(characterName=row['name'], roleSystem=role, characterElement=element, extraStats={})
    level = int(row['level'])
    promotions = official['PromotionProps']
    if not 1 <= level <= 60 or not promotions:
        raise ValueError('官方角色等级或突破数值无效')
    for pid, value in official['BaseProps'].items():
        _put_property(request, formats, pid, value)
    for pid, value in official['GrowthProps'].items():
        _put_property(request, formats, pid, value * (level - 1) / 10000)
    for pid, value in promotions[min(level // 10, len(promotions) - 1)].items():
        _put_property(request, formats, pid, value)
    core_skills = [skill for skill in row.get('skills') or [] if skill.get('type_code') == 5]
    if len(core_skills) != 1:
        raise ValueError('米游社养成缺少核心技等级')
    core_level = int(core_skills[0]['level'])
    cores = official['CoreEnhancementProps']
    if not 1 <= core_level <= len(cores):
        raise ValueError('米游社核心技等级超出官方数值表')
    for pid, value in cores[core_level - 1].items():
        _put_property(request, formats, pid, value)

    weapon = row.get('weapon')
    if weapon:
        official_weapon = game_data.weapon_stats(weapon['id'])
        if not official_weapon:
            raise ValueError('游戏数据缺少官方音擎数值，请更新规则')
        for mine, theirs in (('main', 'MainStat'), ('sub', 'SecondaryStat')):
            _weapon_property(request, formats, str(official_weapon[theirs]['PropertyId']), weapon[mine])

    # The game truncates the grown base before applying equipment percentages (MiYouShe's base fields show the
    # same integer), rather than rounding the final total or keeping the growth fraction.
    for field in ('baseHP', 'baseATK', 'baseDEF'):
        request[field] = int(request[field])
    return request


def panel_target(endpoint, row, names):
    """Use official_target, then optionally reconcile it with MiYouShe's currently equipped panel."""
    request = dict(official_target(row), topN=1)
    element = request['characterElement']
    panel = {p['name_cn']: p for p in row['properties']}

    def observed(label):
        value = panel.get(label, {}).get('final')
        if not value:
            raise ValueError('缺少米游社面板 '+label)
        return float(number(value.strip().rstrip('%')))

    labels = {key: compact(game_data.stat_label(key)) for key in STATS}
    labels.update((key, compact(label)) for key, label in _FIXED.items())
    reverse = equipment_keys(names)
    sub_keys = [key for key, (_, step, _) in STATS.items() if step]
    worn = []
    for d in row['discs']:
        slot = d['pos']
        suit = equipment_key(d['set_name'], names, reverse)
        if str(slot) not in SLOT_MAIN or suit not in names:
            raise ValueError('原装备缺少可识别的号位或套装')
        worn.append(dict(id=str(slot), setName=names[suit], slot=slot, rarity=d['rarity'], level=d['level'],
                         mainStat=_stat(d['main'], SLOT_MAIN[str(slot)], labels),
                         subStats=[_stat(s, sub_keys, labels) for s in d['subs']]))
    if len({d['slot'] for d in worn}) != len(worn):
        raise ValueError('原配装号位重复')
    request['discs'] = worn

    if 0 < len(worn) < 6:
        # The optimizer requires six candidates. The official target is complete nevertheless; only the optional
        # observed-panel reconciliation is unavailable.
        request.pop('discs')
        request.pop('topN')
        request['panelNote'] = '面板未核对：穿戴不完整'
        return request

    if worn:
        report = call(endpoint, request)['results']
        if len(report) != 1:
            raise NoBuildCandidates('配装器无法复算当前穿戴')
        result = report[0]
        calculated = {output: result[output] for _, _, output, _, _ in _LINEAR}
        stats = result['stats']
        calculated.update(panelCritRate=request['baseCritRate'] + stats.get('CRIT_RATE', 0),
                          panelCritDmg=result['panelCritDmg'])
    else:
        extra = request['extraStats']
        calculated = {output: request[field] * (1 + extra.get(percent, 0) / 100) + extra.get(flat, 0)
                      for _, field, output, percent, flat in _LINEAR}
        calculated.update(panelCritRate=request['baseCritRate'] + extra.get('CRIT_RATE', 0),
                          panelCritDmg=request['baseCritDmg'] + extra.get('CRIT_DMG', 0))
        stats = extra
    checks = [(label, calculated[output], .011 if output == 'panelEnergyRegen' else 1)
              for label, _, output, _, _ in _LINEAR]
    checks += [('暴击率', calculated['panelCritRate'], .051), ('暴击伤害', calculated['panelCritDmg'], .051)]
    for label, key in (('异常精通', 'ANOMALY_PROFICIENCY'), ('穿透值', 'PEN_FLAT'), ('穿透率', 'PEN_RATIO'),
                       (f'{row["element_cn"].removesuffix("属性")}属性伤害加成', element+'_DMG')):
        if label in panel:
            checks.append((label, stats.get(key, 0), .051 if key == 'PEN_RATIO' or key.endswith('_DMG') else 1))
    differences = []
    for label, value, tolerance in checks:
        actual = observed(label)
        if abs(value - actual) > tolerance:
            differences.append(f'{label} 复算 {value:.4f}，米游社 {actual:.4f}，差值 {value - actual:+.4f}')
    if differences:
        raise ValueError('复算面板不符：'+'；'.join(differences))
    request.pop('discs')
    request.pop('topN')
    return request
