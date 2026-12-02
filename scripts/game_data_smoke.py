"""The names of the game (game_data): which set, stat and agent an id is, in official Chinese.

No network and no account. The store's four files are built here with the SHAPE and the quirks of the real ones
(measured on the store of 2026-12-02): names are not in the files but behind keys in a text table; a name can
carry an invisible tail ("雪兔梦游仙境 "); the English name of a suit is not spelled the way the published rules
spell it; a stat that a revision of the store lacked (wind damage).

What must hold:

  1. the tables come out of four well-formed files: every id -> its Chinese name; the tail is gone
  2. the English spelling of the 26 suits the plugin always knew never changes, whatever the store does
  3. a suit the plugin did not know (and the rules name) is spelled the way the rules spell it
  4. a suit nobody names yet is still named in Chinese, and spelled, so it enters the inventory
  5. without a download: only the 26, exactly as before; set_name says None for the others
  6. a store that is not one, or is an old revision (no wind): refused whole, the file on disk untouched
  7. cn_equip.known_suits: the 26 with no download, the store's suits with one, the old spellings unchanged
  8. agents: filed by the name the store gives, found through roster.agent_id (a rule's full name)
  9. sync writes the file beside the tables and the schema file in the reader folder, and only there

    python scripts/game_data_smoke.py <repo>
"""
import json
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo = Path(sys.argv[1])
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_equip, game_data, maintenance, roster

PASSED = 0


def check(name, condition, detail=''):
    global PASSED
    if not condition:
        raise AssertionError(f'{name} {detail}')
    PASSED += 1
    print(f'PASS {name}')


# ---- the store, made here: (id, en name, zh-cn name); the zh-cn of 33700 carries a real trailing space
SUITS = [(31000, 'Woodpecker Electro', '啄木鸟电音'), (31600, 'Swing Jazz', '摇摆爵士'), (32700, 'Branch & Blade Song', '折枝剑歌'),
         (33000, "Phaethon's Melody", '法厄同之歌'), (33200, 'King of the Summit', '山大王'), (33300, "Dawn's Bloom", '拂晓生花'),
         (33400, 'Moonlight Lullaby', '月光骑士颂'), (33500, 'White Water Ballad', '沧浪行歌'), (33700, 'Bunny in Wonderland', '雪兔梦游仙境 '),
         (33800, 'Notes From the Chained', '囚徒手记'), (34100, 'Feathered Fate', '谶羽之誓'), (34300, 'Monument of the Star', '星之碑')]
STATS = [(11102, 'Percent HP', '生命值百分比'), (11103, 'HP', '生命值'), (20103, 'CRIT Rate', '暴击率'), (32303, 'Wind DMG Bonus', '风属性伤害加成')]
AGENTS = [(1011, 'Avatar_Female_Size02_Anbi', 'Anby', '安比'), (1041, 'Avatar_Female_Size02_Longinus', 'Soldier 11', '「11号」')]


def store(suits=SUITS, stats=STATS, agents=AGENTS, languages=('zh-cn', 'en')):
    """The four files of the store, as the store writes them: ids -> a key; the key -> the name, per language."""
    zh, en = {'': ''}, {'': ''}
    equipments = {'Items': {'31021': {'Rarity': 2, 'SuitId': 31000}}, 'Suits': {}}
    for sid, english, chinese in suits:
        key = f'EquipmentSuit_{sid}_name'
        equipments['Suits'][str(sid)] = {'Icon': f'/ui/zzz/Suit{sid}.png', 'Name': key}
        zh[key], en[key] = chinese, english
    properties = {'1': {'Name': '', 'Format': '{0:0}'}}
    for pid, english, chinese in stats:
        key = f'property_{pid}'
        properties[str(pid)] = {'Name': key, 'Format': '{0:0}'}
        zh[key], en[key] = chinese, english
    avatars = {}
    for aid, key, english, chinese in agents:
        avatars[str(aid)] = {'Name': key, 'Rarity': 4}
        zh[key], en[key] = chinese, english
    return {'equipments.json': equipments, 'property.json': properties, 'avatars.json': avatars,
            'locs.json': {'zh-cn': zh, 'en': en}}


def build(files):
    return game_data.build(files['equipments.json'], files['property.json'], files['avatars.json'], files['locs.json'])


print(f'a store made here: {len(SUITS)} suits, {len(STATS)} stats, {len(AGENTS)} agents')

# 1. (the store's own text of 33700 carries a tail: the module must give the name without it)
data = build(store())
wrong_suits = [(sid, data['suits'].get(str(sid)), zh.strip()) for sid, _, zh in SUITS if data['suits'].get(str(sid)) != zh.strip()]
wrong_stats = [(pid, data['stats'].get(str(pid)), zh) for pid, _, zh in STATS if data['stats'].get(str(pid)) != zh]
wrong_agents = [(en, data['agents'].get(game_data.fold(en)), zh) for _, _, en, zh in AGENTS if data['agents'].get(game_data.fold(en)) != zh]
check('1 every suit, stat and agent has its Chinese name', not (wrong_suits or wrong_stats or wrong_agents), (wrong_suits, wrong_stats, wrong_agents))
check('1 the invisible tail of a name is gone', data['suits']['33700'] == '雪兔梦游仙境' and not data['suits']['33700'].endswith(' '))
check('1 every key is a string (as it is once saved)', all(isinstance(k, str) for t in game_data.TABLES for k in data[t]))
check('1 hp% and flat hp are two names', data['stats']['11102'] == '生命值百分比' and data['stats']['11103'] == '生命值')

# 2. and 3.
known = {sid for sid, _, _ in SUITS} & set(game_data.RULES_SPELLING)
check(f'2 the {len(known)} suits the plugin always knew keep their spelling', all(data['suits_en'][str(sid)] == game_data.RULES_SPELLING[sid] for sid in known),
      [(sid, data['suits_en'][str(sid)], game_data.RULES_SPELLING[sid]) for sid in known if data['suits_en'][str(sid)] != game_data.RULES_SPELLING[sid]])
# the store's names of these would be folded differently without the fixed list: prove the list matters
check('2 ... which the store\'s own English names would not give', any(game_data.rules_style(en) != game_data.RULES_SPELLING[sid] for sid, en, _ in SUITS if sid in known))
check('3 a suit the rules name is spelled as they spell it', data['suits_en']['33500'] == 'WhiteWaterBallad' and data['suits_en']['34100'] == 'FeatheredFate')
# 4.
check('4 a suit nobody names yet is named in Chinese and spelled', data['suits']['34300'] == '星之碑' and data['suits_en']['34300'] == 'MonumentOfTheStar')

with tempfile.TemporaryDirectory() as tmp:
    account = Path(tmp)/'plugin_data'/'drive_disc_manager'/'1'
    account.mkdir(parents=True)
    reader = account.parent/'_reader'
    reader.mkdir()

    # 5. no download
    game_data.attach(account)
    game_data._data = None
    check('5 with no download: only the suits the plugin always knew', game_data.spellings() == game_data.RULES_SPELLING)
    check('5 ... and no Chinese name', game_data.set_name(33800) is None and game_data.stat_name(32303) is None and game_data.agent_name('Anby') is None)
    check('5 a suit that was never known has no spelling either', game_data.suit_spelling(34300) is None)

    # 6. a store that is refused whole. Each case is the good store with one thing wrong.
    def attempt(broken, label):
        files = store()
        files.update(broken)
        try:
            build(files)
            raised = ''
        except ValueError as exc:
            raised = str(exc)
        check(f'6 refused: {label}', bool(raised), raised)
        return raised

    attempt({'equipments.json': []}, 'a file that is not a table')
    old = store(stats=STATS[:3])                         # the revision of 2026-10-21: no wind damage
    message = attempt({'property.json': old['property.json'], 'locs.json': old['locs.json']}, 'a revision without the wind stat')
    check('6 ... and it says it is an old revision', '旧版本' in message, message)
    no_zh = store()
    no_zh['locs.json'] = {'en': no_zh['locs.json']['en']}
    attempt({'locs.json': no_zh['locs.json']}, 'a store with no Simplified Chinese')
    # the file on disk is not touched by a failed download
    maintenance.fetch = lambda url, maximum: (_ for _ in ()).throw(ValueError('offline'))       # noqa: E731, any failure will do
    try:
        game_data.sync()
        raised = ''
    except ValueError as exc:
        raised = str(exc)
    check('6 a download that fails raises and writes nothing', raised == 'offline' and not list(reader.iterdir()), sorted(p.name for p in reader.iterdir()))

    # a real download, from a fetch that answers with the store made here
    downloads = []


    def fake_fetch(url, maximum):
        downloads.append(url)
        name = url.rsplit('/', 1)[1]
        return json.dumps(store()[name], ensure_ascii=False).encode('utf-8')


    maintenance.fetch = fake_fetch
    try:
        game_data._data = None
        (reader/'wire_schemas.download.json').write_text('{}', encoding='utf-8')        # the other subscription's file
        held = game_data.sync()
    finally:
        pass
    check('9 sync reads the four files of the store', [u.rsplit('/', 1)[1] for u in downloads] == list(game_data.FILES) and all(u.startswith(game_data.STORE) for u in downloads))
    check('9 ... and writes one file beside the schema file, leaving that file as it was',
          sorted(p.name for p in reader.iterdir()) == ['apply.lock', 'game-data.json', 'wire_schemas.download.json']
          and (reader/'wire_schemas.download.json').read_text('utf-8') == '{}' and not list(reader.glob('*.part')),
          sorted(p.name for p in reader.iterdir()))
    check('9 it reports what it holds', held == (len(SUITS), len(STATS), len(AGENTS)), held)
    check('9 the names are read back from the file', game_data.set_name(34300) == '星之碑' and game_data.stat_name(32303) == '风属性伤害加成' and game_data.updated() is not None)

    # 7. the plugin's own use of it
    suits = cn_equip.known_suits()
    check('7 with the store: the plugin knows the suits it always knew and the suits the store names',
          set(suits) == set(game_data.RULES_SPELLING) | {sid for sid, _, _ in SUITS},
          sorted(set(suits) ^ (set(game_data.RULES_SPELLING) | {sid for sid, _, _ in SUITS})))
    check('7 ... and the suits it always knew are spelled as before', all(suits[sid] == spelling for sid, spelling in game_data.RULES_SPELLING.items() if sid in suits))
    record = dict(uid=501, id=34301, suit_id=34300, rarity=4, slot=1, level=0, lock=False, star=0,
                  main_property=dict(key=11103, base_value=550, count=1), sub_properties=[])
    disc = cn_equip.to_zood(dict(equip_list=[record]))['discs'][0]
    check('7 a disc of a suit new to the plugin enters the inventory under its name, not as Unknown', disc['setKey'] == 'MonumentOfTheStar' and 'suitId' not in disc, disc)
    (reader/'game-data.json').unlink()
    game_data._data = None
    disc = cn_equip.to_zood(dict(equip_list=[record]))['discs'][0]
    check('7 without the store the same disc is Unknown and keeps its suit id', disc['setKey'] == cn_equip.UNKNOWN_SET and disc.get('suitId') == '34300', disc)

    # 8. agents
    game_data._data = None
    (reader/'game-data.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    check('8 an agent is found by its store name', game_data.agent_name('Soldier 11') == '「11号」')
    check('8 ... and through the rules\' own aliases', game_data.agent_name(roster.agent_id('Anby Demara')) == '安比' and game_data.agent_name(roster.agent_id('Soldier 11 (Harin)')) == '「11号」')
    check('8 an agent nobody knows is None', game_data.agent_name('Nobody') is None)

print('PASS game data')
