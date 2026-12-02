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
 10. sync_later: returns at once, one download at a time, a failure raises nothing, the names change once it is done
 11. the stat names the plugin shows: the old ones with no store, the store's own with one, the keys never change
 12. an agent's name by the roster's identity key, for the agents the store names differently from the sheets

    python scripts/game_data_smoke.py <repo>
"""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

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


    def fetch_of(files):
        """A fetch that answers with the four files given."""
        def fake_fetch(url, maximum):
            downloads.append(url)
            name = url.rsplit('/', 1)[1]
            return json.dumps(files[name], ensure_ascii=False).encode('utf-8')
        return fake_fetch


    fake_fetch = fetch_of(store())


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

    # 10. the background download: what the settings page and the start of a calculation call
    import threading
    from time import monotonic, sleep
    game_data._data = None
    gate, began = threading.Event(), threading.Event()

    def slow_fetch(url, maximum):
        began.set()
        gate.wait(10)                                   # the download takes as long as this test holds it
        return fake_fetch(url, maximum)

    maintenance.fetch = slow_fetch
    downloads.clear()
    before = (reader/'game-data.json').read_bytes()      # what the previous download left; it must stay until this one is done
    began_at = monotonic()
    check('10 sync_later returns at once', game_data.sync_later() is True and monotonic() - began_at < 1 and began.wait(5))
    check('10 ... while the download is still running', not gate.is_set() and (reader/'game-data.json').read_bytes() == before)
    check('10 and a second call does not start a second download', game_data.sync_later() is False)
    gate.set()


    def download_done():
        """True once the background thread has let go of the lock, i.e. the download is over (the lock is taken and
        given straight back here, so that it is free again for what follows)."""
        deadline = monotonic() + 10
        while monotonic() < deadline:
            if game_data._refreshing.acquire(blocking=False):
                game_data._refreshing.release()
                return True
            sleep(.01)
        return False


    check('10 the download is over in the end and lets go of the lock', download_done())
    check('10 the download read the store once', downloads == [game_data.STORE + name for name in game_data.FILES], downloads)
    game_data._data = None
    check('10 ... and the names are there afterwards', game_data.set_name(34300) == '星之碑' and game_data.updated() is not None)

    maintenance.fetch = lambda url, maximum: (_ for _ in ()).throw(ValueError('offline'))       # noqa: E731
    check('10 a call while nothing is running starts one again', game_data.sync_later() is True and download_done())
    check('10 a download that fails raises nothing and leaves the file as it was', game_data.set_name(34300) == '星之碑')

    # 11. the stat names the plugin shows. stat_reading is imported directly. The two editors are windows: their
    # files start with "from PySide6 ...", which CI does not have, so the two UI packages are stood in for by
    # modules whose every name is a dummy class. What is read below is still the editors' own tables.
    from unittest.mock import MagicMock
    from drive_disc_manager import stat_reading
    with patch.dict(sys.modules, {'PySide6': MagicMock(), 'PySide6.QtCore': MagicMock(), 'PySide6.QtWidgets': MagicMock(),
                                  'qfluentwidgets': MagicMock()}):
        from drive_disc_manager import purpose_editor, reserve_presets
    (reader/'game-data.json').unlink()
    game_data._data = None
    old_main = {'hp_': '生命值百分比', 'atk_': '攻击力百分比', 'crit_': '暴击率', 'impact': '冲击力', 'fire_dmg_': '火属性伤害', 'wind_dmg_': '风属性伤害'}
    check('11 with no store: the names the plugin always showed', all(stat_reading.MAIN_STAT_NAMES[k] == v for k, v in old_main.items()),
          {k: stat_reading.MAIN_STAT_NAMES[k] for k in old_main})
    check('11 ... and format_stats the same', stat_reading.format_stats({'hp_': 24, 'atk': 19}) == '生命值百分比 24%、攻击力 19'
          and stat_reading.format_stats({'fire_dmg_': 10}, signed=True) == '火属性伤害 +10%')
    check('11 the keys offered to choose from do not depend on the store', list(stat_reading.MAIN_STAT_NAMES) == list(stat_reading.FALLBACK_STAT_KEYS)
          and list(purpose_editor.SUBSTAT_NAMES) == list(purpose_editor.SUBSTAT_KEYS))
    (reader/'game-data.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')      # the store: 4 stats, 2 agents
    game_data._data = None
    check('11 with the store: a stat it names is named as the store names it (wind)', stat_reading.MAIN_STAT_NAMES['wind_dmg_'] == '风属性伤害加成'
          and stat_reading.format_stats({'wind_dmg_': 30}) == '风属性伤害加成 30%')
    check('11 ... and one it does not name keeps the plugin\'s name', stat_reading.MAIN_STAT_NAMES['fire_dmg_'] == '火属性伤害'
          and stat_reading.MAIN_STAT_NAMES['lumiflux_dmg_'] == '流光伤害')
    check('11 the three tables name a spelling alike', all(stat_reading.MAIN_STAT_NAMES[k] == reserve_presets.STAT_NAMES[k] == purpose_editor.SUBSTAT_NAMES[k]
          for k in set(stat_reading.MAIN_STAT_NAMES) & set(reserve_presets.STAT_NAMES) & set(purpose_editor.SUBSTAT_NAMES)))
    check('11 an unknown spelling is shown as it is, never blank', stat_reading.MAIN_STAT_NAMES['no_such_stat'] == 'no_such_stat'
          and stat_reading.format_stats({'no_such_stat': 1}) == 'no_such_stat 1' and purpose_editor.SUBSTAT_NAMES.get('no_such_stat') == 'no_such_stat')
    check('11 the flat stats are not renamed by a store that has no name for them', reserve_presets.STAT_NAMES['atk'] == '攻击力'
          and purpose_editor.SUBSTAT_NAMES['pen'] == '穿透值', (reserve_presets.STAT_NAMES['atk'], purpose_editor.SUBSTAT_NAMES['pen']))

    # 12. an agent's name by the roster's identity key. The store files "Soldier 0 Anby"; the sheets write
    # "Anby: Soldier 0", and a player's saved lists hold the identity key of the latter.
    (reader/'game-data.json').unlink()
    forms = store(agents=[(1011, 'Avatar_Female_Size02_Anbi', 'Anby', '安比'), (1201, 'Avatar_Female_Soldier0', 'Soldier 0 Anby', '零号·安比'),
                          (1301, 'Avatar_Male_Starlight', 'Starlight Billy', '星徽·比利'), (1401, 'Avatar_Female_Jane', 'Jane', '简')])
    game_data._data = None
    maintenance.fetch = fetch_of(forms)
    downloads.clear()
    game_data.sync()
    check('12 the store does not have the sheets\' spelling of the alternate forms',
          game_data.agent_name('Anby: Soldier 0') is None and game_data.agent_name('Billy - Starlight') is None and game_data.agent_name('Jane Doe') is None)
    check('12 the identity key a player\'s list holds finds its agent', game_data.agent_name_of('anbysoldier0') == '零号·安比'
          and game_data.agent_name_of('billystarlight') == '星徽·比利' and game_data.agent_name_of('janedoe') == '简')
    check('12 ... and the roster gives exactly those keys for those sheets', roster.agent_id('Anby: Soldier 0') == 'anbysoldier0'
          and roster.agent_id('Billy - Starlight') == 'billystarlight' and roster.agent_id('Jane Doe') == 'janedoe')
    check('12 an agent the store files under the same name is found as itself', game_data.agent_name_of(roster.agent_id('Anby Demara')) == '安比')
    check('12 one the store does not have is None, not a wrong name', game_data.agent_name_of('severianlowell') is None
          and game_data.agent_name_of('nobody') is None)

    # 13. OneDragon's own roster spells one agent's name differently from the game ("星辉比利"; a player read
    # "星徽·比利" off the game screen). The keep list shows the game's name; the host's name stays what is looked
    # up in the host's roster and saved in teams. Both directions, and the list itself with the host named.
    HOST, GAME = '星辉比利', '星徽·比利'
    check('13 the game\'s name is shown for the host\'s, and only for that one',
          game_data.shown_agent_name(HOST) == GAME and game_data.shown_agent_name('安比') == '安比' and game_data.shown_agent_name('Nobody') == 'Nobody')
    check('13 ...and the host\'s name comes back from either spelling',
          game_data.host_agent_name(GAME) == HOST and game_data.host_agent_name(HOST) == HOST and game_data.host_agent_name('安比') == '安比')
    # A Chinese name becomes an identity only once the host's roster has said whose it is, which the list does
    # when it is built. Before that it is nobody's: it must not point at another agent.
    check('13 before the list is built, a Chinese spelling is not mistaken for another agent',
          roster.agent_id(GAME) in ('星徽比利', 'billystarlight') and roster.agent_id(HOST) in ('星辉比利', 'billystarlight'))
    fields = {'build/Billy - Starlight/sets4': ['SwingJazz'], 'build/Anby/sets4': ['SwingJazz']}
    cfg = dict(futureAgents=[], excludedAgents=[], includeOwned=True)
    # OneDragon is not on CI: stand in for its roster with the two agents, named as the host names them
    real_host = roster.host_guide_names
    roster.host_guide_names = lambda: (('星辉比利', 'starlight_billy_kid', 'Billy - Starlight'), ('安比', 'anby', 'Anby'))
    try:
        import copy
        wiki = {}
        # (a) no store on the machine: the correction holds anyway, it is not in the store
        (reader/'game-data.json').unlink()
        game_data._data = None
        bare = roster.roster_catalog({}, fields, cfg, wiki)
        by_key = {a['key']: a for a in bare}
        check('13 the list, with no store: the agent is shown as the game names it', by_key['billystarlight']['label'] == GAME, by_key.get('billystarlight'))
        check('13 ...under its own identity key, with its build', by_key['billystarlight']['builds'] == ['Billy - Starlight'] and by_key['billystarlight']['name'] == 'Billy - Starlight')
        check('13 ...and every other agent keeps the host\'s name', by_key['anby']['label'] == '安比' and len(bare) == 2, [(a['key'], a['label']) for a in bare])
        check('13 the game\'s spelling of the name finds the same agent in the list', roster.agent_id(GAME) == 'billystarlight')
        check('13 ...and no other Chinese name was made an identity (安比 is still nobody\'s key)',
              roster.agent_id('安比') == '安比' and roster.agent_id(HOST) == '星辉比利', (roster.agent_id('安比'), roster.agent_id(HOST)))
        # (b) with the store, which names him the same way: one name from both roads, nothing doubled
        maintenance.fetch = fetch_of(store(agents=[(1011, 'Avatar_Female_Size02_Anbi', 'Anby', '安比'), (1301, 'Avatar_Male_Starlight', 'Starlight Billy', GAME)]))
        downloads.clear()
        game_data.sync()
        with_store = {a['key']: a for a in roster.roster_catalog({}, fields, cfg, wiki)}
        check('13 the list, with the store: the same name, the same identity', with_store['billystarlight']['label'] == GAME and len(with_store) == 2
              and game_data.agent_name_of('billystarlight') == GAME, [(a['key'], a['label']) for a in with_store.values()])
        # (c) a choice saved under his identity key selects him, shown under the game's name
        picked = [a for a in roster.roster_catalog({}, fields, dict(cfg, futureAgents=['billystarlight']), wiki) if a['future'] and a['selected']]
        check('13 a choice saved under his identity key still selects him', [a['key'] for a in picked] == ['billystarlight'] and picked[0]['label'] == GAME, picked)
        # (d) with no correction at all the host's name would be shown: so the correction is what changes it
        saved_table = dict(game_data.HOST_AGENT_NAMES)
        game_data.HOST_AGENT_NAMES.clear(); game_data._BY_SHOWN.clear()
        raw = {a['key']: a['label'] for a in roster.roster_catalog({}, fields, cfg, wiki)}
        game_data.HOST_AGENT_NAMES.update(saved_table); game_data._BY_SHOWN.update({game_data.fold(s): h for h, s in saved_table.items()})
        check('13 without the correction the list shows the host\'s name (so this is what corrected it)', raw['billystarlight'] == HOST, raw)
    finally:
        roster.host_guide_names = real_host
    # the store on disk holds GAME for him now; leave the file as the earlier sections expect nothing more of it
    check('13 the bridge table holds the one confirmed name', game_data.HOST_AGENT_NAMES == {HOST: GAME} and game_data.host_agent_name(GAME) == HOST)

print('PASS game data')
