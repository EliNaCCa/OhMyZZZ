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


def panel_target(endpoint, row, names):
    """Return a static target only after reproducing the current panel in the engine."""
    role = _ROLES.get(row['profession_cn'])
    element = _ELEMENTS.get(row['element_type'])
    if not role or not element:
        raise ValueError('职业或属性缺少面板模型')
    panel = {p['name_cn']: p for p in row['properties']}

    def observed(label, key='final'):
        value = panel.get(label, {}).get(key)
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
    if worn and ({d['slot'] for d in worn} != set(range(1, 7)) or len(worn) != 6):
        raise ValueError('原配装需有完整六盘或不穿驱动盘')
    request = dict(characterName=row['name'], roleSystem=role, characterElement=element,
                   baseCritRate=5, baseCritDmg=50, topN=1, discs=worn)
    for label, field, _, _, _ in _LINEAR:
        request[field] = observed(label, 'base') if panel.get(label, {}).get('base') else observed(label)
    stats = {}
    if worn:
        report = call(endpoint, request)['results']
        if len(report) != 1:
            raise NoBuildCandidates('配装器无法复算当前穿戴')
        stats = report[0]['stats']
    extra = {}
    advanced = (row.get('weapon') or {}).get('sub')
    for label, field, _, percent, flat in _LINEAR:
        final = observed(label)
        weapon_percent = weapon_flat = 0
        if advanced and compact(advanced['name_cn']) == compact(label):
            quantity = float(number(advanced['value'].strip().rstrip('%')))
            if advanced['value'].strip().endswith('%'):
                extra[percent] = weapon_percent = quantity
            elif flat:
                extra[flat] = weapon_flat = quantity
            else:
                raise ValueError('无法识别音擎词条 '+label)
        factor = 1 + (stats.get(percent, 0) + weapon_percent) / 100
        addition = stats.get(flat, 0) + weapon_flat
        if panel[label].get('base'):
            tolerance = .011 if field == 'baseEnergyRegen' else 1
            if abs(request[field] * factor + addition - final) > tolerance:
                raise ValueError('原配装面板有未识别的属性加成 '+label)
        else:
            request[field] = (final - addition) / factor
    for label, field, key in (('暴击率', 'baseCritRate', 'CRIT_RATE'), ('暴击伤害', 'baseCritDmg', 'CRIT_DMG')):
        value = observed(label)
        if field == 'baseCritRate' and value >= 100:
            raise ValueError('原面板暴击率已封顶，无法反推基础值')
        request[field] = value - stats.get(key, 0)
    for label, key in (('异常精通', 'ANOMALY_PROFICIENCY'), ('穿透值', 'PEN_FLAT'), ('穿透率', 'PEN_RATIO'),
                       (f'{row["element_cn"].removesuffix("属性")}属性伤害加成', element+'_DMG')):
        if label in panel:
            extra[key] = observed(label) - stats.get(key, 0)
    request['extraStats'] = dict(extra)
    if not worn:
        return {key: value for key, value in request.items() if key not in ('discs', 'topN')}
    result, = call(endpoint, request)['results']
    checks = [(label, output, .011 if output == 'panelEnergyRegen' else 1) for label, _, output, _, _ in _LINEAR]
    checks += [('暴击率', 'panelCritRate', .051), ('暴击伤害', 'panelCritDmg', .051)]
    for label, output, tolerance in checks:
        if abs(result[output] - observed(label)) > tolerance:
            raise ValueError('复算面板不符 '+label)
    request.pop('discs')
    request.pop('topN')
    return request
