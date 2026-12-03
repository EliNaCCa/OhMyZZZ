"""A small copy of the game's data for smokes that show names: put where the plugin downloads it, then attached.

Why: the names of suits, stats and agents have one source, the game's own data (drive_disc_manager/game_data.py),
and nothing is written out in the plugin. A smoke that builds the settings page in a temporary account therefore
sees every name as its spelling, unless the game's data is there first. This puts it there.

What it holds: the 20 stats the game's traffic carries and 14 suits, with their real names, in the shape of the
store; the keys of the suits come from game_data.build() exactly as for a real download (the shipped keys, all
14 of these being shipped). It is test data and nothing more: the installed plugin never reads it.

    from game_data_fixture import install          # in a smoke, once the temporary account exists
    install(account)

    python scripts/game_data_fixture.py [<account folder>]     # where the real store is on this machine:
                                                                # every name held here must be the real one
"""
import json
import sys
from pathlib import Path

# stat id -> official Chinese name (the store of 2026-12-02)
STATS = {
    11102: '生命值百分比', 11103: '生命值', 12102: '攻击力百分比', 12103: '攻击力', 12202: '冲击力',
    13102: '防御力百分比', 13103: '防御力', 20103: '暴击率', 21103: '暴击伤害', 23103: '穿透率', 23203: '穿透值',
    30502: '能量自动回复', 31203: '异常精通', 31402: '异常掌控', 31503: '物理伤害加成', 31603: '火属性伤害加成',
    31703: '冰属性伤害加成', 31803: '电属性伤害加成', 31903: '以太伤害加成', 32303: '风属性伤害加成',
}
# suit id -> (English name as the store spells it, official Chinese name). The English name is what the key of
# the suit is made from, so it is the store's, not a description of it.
SUITS = {
    31000: ('Woodpecker Electro', '啄木鸟电音'), 31600: ('Swing Jazz', '摇摆爵士'), 31800: ('Chaos Jazz', '混沌爵士'),
    32700: ('Branch & Blade Song', '折枝剑歌'), 33000: ("Phaethon's Melody", '法厄同之歌'), 33200: ('King of the Summit', '山大王'),
    33300: ("Dawn's Bloom", '拂晓生花'), 33700: ('Bunny in Wonderland', '雪兔梦游仙境'), 33800: ('Notes From the Chained', '囚徒手记'),
    33900: ('Wuthering Salon', '呼啸沙龙'), 34000: ('The Sky Ablaze', '拂晓行纪'), 34100: ('Feathered Fate', '谶羽之誓'),
    34200: ('Thorned Rose', '荆棘玫瑰'), 34300: ('Monument of the Star', '星之碑'),
}
AGENTS = {'Anby': '安比'}


def store():
    """The four files of the store, as the store writes them: ids -> a key; the key -> the name, per language."""
    zh, en = {'': ''}, {'': ''}
    properties = {'1': {'Name': '', 'Format': '{0:0}'}}
    for pid, chinese in STATS.items():
        key = f'property_{pid}'
        properties[str(pid)] = {'Name': key, 'Format': '{0:0}'}
        zh[key], en[key] = chinese, f'stat {pid}'
    equipments = {'Items': {}, 'Suits': {}}
    for sid, (english, chinese) in SUITS.items():
        key = f'EquipmentSuit_{sid}_name'
        equipments['Suits'][str(sid)] = {'Icon': f'/ui/zzz/Suit{sid}.png', 'Name': key}
        zh[key], en[key] = chinese, english
    avatars = {}
    for n, (english, chinese) in enumerate(AGENTS.items()):
        avatars[str(1001 + n)] = {'Name': f'avatar_{n}', 'Rarity': 4}
        zh[f'avatar_{n}'], en[f'avatar_{n}'] = chinese, english
    return {'equipments.json': equipments, 'property.json': properties, 'avatars.json': avatars,
            'locs.json': {'zh-cn': zh, 'en': en}}


def build():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from drive_disc_manager import game_data
    files = store()
    data = game_data.build(files['equipments.json'], files['property.json'], files['avatars.json'], files['locs.json'])
    # what sync() adds when it writes a real download: the module and the page read these to say when the data
    # was last updated, and whether it is there at all
    return game_data, dict(data, updated=1_700_000_000.0, source=game_data.STORE)


def install(account):
    """Write the copy where the plugin downloads the game's data for `account`, attach the module to it, and read
    it in at once: the module reads the file lazily, and the folder may be a temporary one that closes before
    the smoke names anything."""
    game_data, data = build()
    folder = Path(account).parent/'_reader'
    folder.mkdir(parents=True, exist_ok=True)
    (folder/game_data.FILE).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    game_data.attach(account)
    assert dict(game_data.spellings()) == {int(k): v for k, v in data['suits_en'].items()}, dict(game_data.spellings())
    return data


def agrees_with_the_store(account):
    """Where the real store has been downloaded for `account`, every name held here must be the real one.
    Returns how many names were compared, or None when that account has no real store."""
    game_data, data = build()
    path = Path(account).parent/'_reader'/game_data.FILE
    if not path.is_file():
        return None
    real = json.loads(path.read_text('utf-8'))
    if real.get('source') != game_data.STORE:
        return None
    wrong = [line for line in
             [(f'suit {sid}', name, real['suits'].get(str(sid))) for sid, (_, name) in SUITS.items() if real['suits'].get(str(sid)) != name]
             + [(f'stat {pid}', name, real['stats'].get(str(pid))) for pid, name in STATS.items() if real['stats'].get(str(pid)) != name]
             + [(f'agent {english}', name, real['agents'].get(game_data.fold(english))) for english, name in AGENTS.items()
                if real['agents'].get(game_data.fold(english)) != name]]
    assert not wrong, f'the fixture and the real store disagree: {wrong}'
    return len(SUITS) + len(STATS) + len(AGENTS)


if __name__ == '__main__':
    print('no real store for that account to compare with' if (n := agrees_with_the_store(Path(sys.argv[1]))) is None
          else f'the fixture agrees with the real store on {n} names')
