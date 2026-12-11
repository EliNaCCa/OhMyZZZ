"""Official panel targets remain usable when the equipped set is incomplete."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import mys_panel


def disc(slot, name, value):
    return dict(pos=slot, set_name='啄木鸟电音', rarity='S', level=15,
                main=dict(name_cn=name, value=value), subs=[])


row = dict(id=1, name='测试', level=60, profession_cn='击破', element_type=203, element_cn='电',
           skills=[dict(type_code=5, level=7)] + [dict(type_code=code, level=99) for code in range(4)],
           weapon=dict(id=2, main=dict(name_cn='基础攻击力', value='594'),
                       sub=dict(name_cn='冲击力', value='15%')),
           discs=[disc(1, '生命值', '2200'), disc(2, '攻击力', '316'), disc(3, '防御力', '184'),
                  disc(4, '暴击率', '24%'), disc(5, '攻击力', '30%')], properties=[])
official = dict(
    BaseProps={'11101': 600, '12101': 100, '13101': 50, '12201': 100, '31401': 90,
               '30501': 120, '20101': 500, '21101': 5000},
    GrowthProps={'11101': 10000, '12101': 10000, '13101': 10000},
    PromotionProps=[{}] * 6,
    CoreEnhancementProps=[{}] * 6 + [{'12101': 75, '12201': 18, '20101': 1440}],
)
formats = {'11101': '{0:0}', '12101': '{0:0.#}', '13101': '{0:0.#}', '12201': '{0:0.#}',
           '31401': '{0:0.#}', '30501': '{0:0.##}', '20101': '{0:0.#%}', '21101': '{0:0.#%}',
           '12202': '{0:0.#%}'}
weapon = dict(MainStat=dict(PropertyId=12101), SecondaryStat=dict(PropertyId=12202))
with patch.object(mys_panel.game_data, 'agent_stats', return_value=official), \
        patch.object(mys_panel.game_data, 'weapon_stats', return_value=weapon), \
        patch.object(mys_panel.game_data, 'property_formats', return_value=formats), \
        patch.object(mys_panel.game_data, 'stat_label', side_effect=lambda key: {'crit_': '暴击率'}.get(key, key)), \
        patch.object(mys_panel, 'call', side_effect=AssertionError('official target must not call the optimizer')):
    bare = dict(row)
    bare.pop('discs')
    bare.pop('properties')
    expected = mys_panel.official_target(bare)
    variants = [dict(bare, discs=[], properties=[]),
                dict(bare, discs=None, properties=[dict(name_cn='乱填', final='99999')]),
                dict(bare, discs=[object(), object()], properties=None), row]
    assert all(mys_panel.official_target(variant) == expected for variant in variants)
    assert all(key not in expected for key in ('discs', 'topN', 'panelNote'))
    request = mys_panel.panel_target(None, row, {'WoodpeckerElectro': '啄木鸟电音'})
assert request['panelNote'] == '面板未核对：穿戴不完整'
assert request | {'panelNote': None} == expected | {'panelNote': None}
assert request['baseHP'] == 659 and request['baseATK'] == 828 and request['baseDEF'] == 109
assert request['baseImpact'] == 118 and request['baseEnergyRegen'] == 1.2
assert request['baseCritRate'] == 19.4 and request['baseCritDmg'] == 50
assert request['extraStats']['IMPACT'] == 15
print('PASS mys_panel: official target ignores discs/panel; core uses type_code; incomplete reconciliation is optional')
