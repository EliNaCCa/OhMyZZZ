"""Representative daily lineups retain core coverage, native order, and unique agents."""
from itertools import product
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.lineup_cards import daily_scenarios


def lineup(*names):
    return [dict(name=name) for name in names]


def native_card(*slots):
    return [lineup(*names) for names in product(*slots) if len(set(names)) == len(names)]


def shape(field):
    return tuple(tuple(role['name'] for role in team) for team in field)


def check_fields(fields, cards):
    owners = {id(team): index for index, card in enumerate(cards) for team in card}
    for field in fields:
        card_ids = [owners[id(team)] for team in field]
        assert len(set(card_ids)) == len(card_ids) and card_ids == sorted(card_ids)
        agents = [role['name'] for team in field for role in team]
        assert len(set(agents)) == len(agents)


# The current account's five native cards and candidate order. This smoke uses only these names,
# never the account configuration itself.
account_cards = [
    native_card(('普罗米娅',), ('莱卡恩', '扳机'), ('丽娜',)),
    native_card(('普罗米娅',), ('照', '莱卡恩'), ('妮可', '耀嘉音')),
    native_card(('11号',), ('扳机', '珂蕾妲'), ('丽娜', '耀嘉音', '妮可', '照')),
    native_card(('悠真',), ('扳机', '莱卡恩', '安比'), ('耀嘉音', '妮可', '照', '丽娜')),
    native_card(('猫又', '佩洛伊斯'), ('莱卡恩', '扳机', '珂蕾妲', '照'),
                ('耀嘉音', '照', '丽娜', '妮可')),
]
account = list(daily_scenarios(account_cards, dict(lineupPriorityAgents=['普罗米娅', '耀嘉音'])))
assert [len(field) for field in account] == [1, 1, 2, 2, 3, 3]
check_fields(account, account_cards)
single = [field for field in account if len(field) == 1]
assert shape(single[0]) == (('普罗米娅', '照', '耀嘉音'),)
assert shape(single[1]) == (('普罗米娅', '莱卡恩', '丽娜'),)
for field in account:
    if len(field) == 1:
        continue
    locations = {name: index for index, team in enumerate(field) for name in
                 ('普罗米娅', '耀嘉音') if any(role['name'] == name for role in team)}
    assert set(locations) == {'普罗米娅', '耀嘉音'} and locations['普罗米娅'] != locations['耀嘉音']

# With no configured core, or with every configured core absent, retain native card/candidate order.
fallback_cards = [
    native_card(('甲', '乙'), ('丙',), ('丁',)),
    native_card(('戊',), ('己',), ('庚',)),
]
plain = list(daily_scenarios(fallback_cards, {}))
absent = list(daily_scenarios(fallback_cards, dict(lineupPriorityAgents=['不在卡片中'])))
assert [shape(field) for field in plain] == [shape(field) for field in absent]
assert [shape(field) for field in plain] == [
    (('甲', '丙', '丁'),), (('乙', '丙', '丁'),),
    (('甲', '丙', '丁'), ('戊', '己', '庚')),
    (('乙', '丙', '丁'), ('戊', '己', '庚')),
]
check_fields(plain, fallback_cards)

# A one-team report keeps both the cores' shared lineup and the highest-priority core alone.
shared_cards = [
    [lineup('核心一', '队友一', '队友二')],
    [lineup('核心二', '队友三', '队友四'), lineup('核心一', '核心二', '队友五')],
    [lineup('核心一', '队友六', '队友七')],
]
shared = [field for field in daily_scenarios(
    shared_cards, dict(lineupPriorityAgents=['核心一', '核心二'])) if len(field) == 1]
assert len(shared) == 2 and shared[0][0] is shared_cards[1][1] and shared[1][0] is shared_cards[0][0]
check_fields(shared, shared_cards)

# Earlier co-located lineups cannot outrank split core teams in two- and three-team reports.
split_cards = [
    [lineup('核心一', '核心二', '同场队友'), lineup('核心一', '一甲', '一乙'),
     lineup('核心一', '一丙', '一丁')],
    [lineup('二甲', '二乙', '二丙')],
    [lineup('三甲', '三乙', '三丙')],
    [lineup('核心二', '四甲', '四乙'), lineup('核心二', '四丙', '四丁')],
]
split = list(daily_scenarios(split_cards, dict(lineupPriorityAgents=['核心一', '核心二'])))
for size in (2, 3):
    fields = [field for field in split if len(field) == size]
    assert len(fields) == 2
    for field in fields:
        locations = {role['name']: index for index, team in enumerate(field) for role in team
                     if role['name'] in ('核心一', '核心二')}
        assert set(locations) == {'核心一', '核心二'} and locations['核心一'] != locations['核心二']
check_fields(split, split_cards)

# A duplicate teammate invalidates the first candidate; the next legal team is the original object.
unique_cards = [
    [lineup('核心一', '重复队友', '甲')],
    [lineup('核心二', '重复队友', '乙'), lineup('核心二', '独特队友', '丙')],
]
unique = [field for field in daily_scenarios(
    unique_cards, dict(lineupPriorityAgents=['核心一', '核心二'])) if len(field) == 2]
assert len(unique) == 1 and unique[0][1] is unique_cards[1][1]
check_fields(unique, unique_cards)

print('PASS daily scenarios: actual account 2/2/2, core fallback/shared/split, unique agents')
