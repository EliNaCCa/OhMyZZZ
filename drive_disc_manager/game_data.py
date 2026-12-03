"""The game's own names: which suit, stat and agent an id stands for, in official Simplified Chinese.

Names never change with a patch or a guide, so they have ONE source here: the public store of the game's data
(EnkaNetwork/API-docs, the same store the showcase reader uses), downloaded and used as it is. Nothing in this
module, or anywhere else in the plugin, writes out a name of a suit, a stat or an agent.

What is written here is only how OTHER parties spell or abbreviate those things, each as a small table that maps
their writing to the game's own id, so that the rest of the plugin can always work with the game's names:
  * the key a disc's suit is filed under (RULES_KEYS, rules_style): the published rules' spelling;
  * a name the host's roster spells wrong (HOST_AGENT_NAMES), read off the game screen by a player.
The rules subscription, the exporter and the scanner each keep their own abbreviations; those are translated
into the game's ids where they come in, and are not names.

The interface:
    attach(account_folder)   tell this module where the player's files are (the shared folder next to the accounts
                            is where the game data lives). store.account_folder does it for every caller that
                            works out an account folder; a path that can run on its own without one (the live
                            listener, the reader's recovery) does it itself before it names anything.
    sync()                  download the store; the only thing here that reads the network
    sync_later()            the same in the background, returning at once (what the plugin calls)
    set_name(suit_id)       the official Chinese name of a suit, or None when the store on this machine lacks it
    set_names()             {the key a suit is filed under: its Chinese name}, for every suit named here
    stat_name(stat_id)      the same for a stat, by the id the game sends
    stat_labels()           {the spelling the plugin uses for a stat: its Chinese name}
    stat_label(spelling)    the Chinese name of one stat, or the spelling itself when the store lacks it
    agent_name(english)     the same for an agent, by its English name as the store spells it ("Anby", "Soldier 11")
    agent_name_of(key)      the same by the roster's identity key (roster.agent_id of any of an agent's names)
    suit_spelling(suit_id)  the key a disc of the suit is filed under, or None
    spellings()             {suit id: that key} for every suit the store names on this machine
    updated()              when the store was last downloaded here, or None if never

So a new suit, stat or agent is named for every player as soon as the store knows it, without a release of this
plugin. What the store does not have is not guessed: None comes back, a stat is shown as its spelling, a disc of
an unknown suit as Unknown, and the caller says so.

The file, in the shared reader folder (plugin_data/drive_disc_manager/_reader/game-data.json):
    suits      {suit id: official Chinese name}
    suits_en   {suit id: the key the suit is filed under}
    stats      {stat id: official Chinese name}
    agents     {the store's English name folded to letters and digits: official Chinese name}
    updated, source

How the key of a suit is made, and the one other thing that is not copied from the store:

  * The key of a suit is its English name with every word capitalised and without spaces or punctuation
    (rules_style), which is how the published rules spell it. For six suits the rules keep a sign or write a
    small word in lower case ("KingoftheSummit"); those six are in RULES_KEYS. The key matters: every saved
    inventory, order binding and fingerprint is filed under it, so RULES_KEYS wins over whatever a copy of the
    store downloaded earlier may say. Measured on 2026-12-03: of 32 suits no two share a key.
  * The key an agent is filed under. The store's English names are given names ("Anby", "Nicole", "Soldier 11");
    the rules use full names ("Anby Demara", "Nicole Demara"). Turning one into the other is the rules' business
    (roster.agent_id does it with the rules' own alias table); this module only files each agent under its store
    name, folded the same way roster.identifier folds a name, so that agent_name(roster.agent_id(x)) works.
"""
import collections.abc
import json
import re
import threading
import time
from pathlib import Path

STORE = 'https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz/'
FILES = ('equipments.json', 'property.json', 'avatars.json', 'locs.json')
FILE = 'game-data.json'
LANGUAGE = 'zh-cn'
LIMIT = 4_000_000           # the largest file of the store is 315 KB
TABLES = ('suits', 'suits_en', 'stats', 'agents')
# The key a disc's suit is filed under is the suit's English name run through rules_style(). That gives the
# published rules' own spelling for every suit but these six, where the rules keep a sign ("&", "'") or write a
# small word in lower case; and it is the rules' spelling that every saved inventory, order binding and
# fingerprint has been filed under all along. So for these six the key is given here. Measured against the store
# on 2026-12-03: the rule gives the rules' spelling for the other 26 of the store's 32 suits; no two share a key.
RULES_KEYS = {32700: 'Branch&BladeSong', 33000: "Phaethon'sMelody", 33200: 'KingoftheSummit', 33300: "Dawn'sBloom",
              33700: 'BunnyinWonderland', 33800: 'NotesFromtheChained'}
WIND = 32303                 # the store's revision of 2026-10-21 had no wind damage; every later one has it

_folder = None               # the shared reader folder, set by attach
_data = None                 # the name tables read from it, or None when there are none yet


def fold(text):
    """A name as a key: lower case, letters and digits only. The same rule as roster.identifier."""
    return ''.join(c for c in str(text).casefold() if c.isalnum())


def _text(locs, key):
    """A name out of the store's text table, without the invisible tails it comes with ("雪兔梦游仙境 ")."""
    value = locs.get(key)
    return value.strip() if isinstance(value, str) else None


def rules_style(english):
    """The key of a suit from its English name: each word with a capital first letter, no spaces or punctuation
    ("White Water Ballad" -> WhiteWaterBallad). This is how the published rules spell a suit, for every suit but
    the six in RULES_KEYS.

    Measured on 2026-12-03 against the store: it gives the rules' spelling for 26 of the 32 suits, the 4 the rules
    name beyond the old ones included (WhiteWaterBallad, ShiningAria, FeatheredFate, ThornedRose). A suit the
    rules have not named yet (the 3.4 release: MonumentOfTheStar, BloodwingNocturne) is keyed this way, and if
    the rules spell it differently when they name it, it goes into RULES_KEYS: the key must not change.
    """
    return re.sub(r'[^A-Za-z0-9]', '', english.title())


def build(equipments, properties, avatars, locs):
    """The name tables out of the store's four files; every key a string, as it is once saved as JSON.

    Raises ValueError naming what the store lacks; nothing half-built is returned.
    """
    for name, document in (('equipments', equipments), ('property', properties), ('avatars', avatars), ('locs', locs)):
        if not isinstance(document, dict):
            raise ValueError(f'游戏数据里没有 {name}')
    if not isinstance(locs.get(LANGUAGE), dict) or not isinstance(locs.get('en'), dict):
        raise ValueError('游戏数据里没有简体中文')
    zh, en = locs[LANGUAGE], locs['en']
    suits, keys = {}, {}
    for sid, info in equipments.get('Suits', {}).items():
        name, english = _text(zh, info.get('Name')), _text(en, info.get('Name'))
        if name and english:
            suits[str(int(sid))] = name
            keys[str(int(sid))] = RULES_KEYS.get(int(sid)) or rules_style(english)
    if not suits:
        raise ValueError('游戏数据里没有套装')
    stats = {}
    for pid, info in properties.items():
        name = _text(zh, info.get('Name'))
        if name and info.get('Name'):
            stats[str(int(pid))] = name
    if str(WIND) not in stats:
        raise ValueError('游戏数据还是旧版本的：没有风属性伤害加成')
    agents = {}
    for info in avatars.values():
        name, english = _text(zh, info.get('Name')), _text(en, info.get('Name'))
        if name and english:
            agents[fold(english)] = name
    if not agents:
        raise ValueError('游戏数据里没有角色')
    return dict(suits=suits, suits_en=keys, stats=stats, agents=agents)


def attach(account_folder):
    """Say where the player's files are. The game data lives in the folder shared by every account:
    plugin_data/drive_disc_manager/_reader, the account folder's parent's _reader."""
    global _folder, _data
    _folder = Path(account_folder).parent/'_reader'
    _data = None


def _file():
    """The game data file, or None when nobody said where the player's files are: then nothing is named."""
    return _folder/FILE if _folder is not None else None


def _tables():
    """The name tables on disk, read once per process; None when there are none (never attached, never
    downloaded, or the file cannot be read). A file that is there but is not game data is an error: it is named
    like one and would be trusted like one."""
    global _data
    if _data is None:
        path = _file()
        if path is None:
            return None
        try:
            data = json.loads(path.read_text('utf-8'))
        except (OSError, ValueError):
            return None
        if not (isinstance(data, dict) and all(isinstance(data.get(k), dict) for k in TABLES)):
            raise ValueError(f'{FILE} 读不出来：不是一份游戏数据')
        _data = data
    return _data


def spellings():
    """{suit id: the key a disc of the suit is filed under} for every suit the game's data names on this machine.

    The key is the suit's English name run through rules_style, with RULES_KEYS for the six suits the rules spell
    another way. RULES_KEYS comes first, always: the key is what a player's saved inventories are filed under, so
    a copy of the store downloaded before a key was put right must not bring the old one back.
    """
    data = _tables()
    suits = {int(k): v for k, v in data['suits_en'].items() if v} if data else {}
    suits.update(RULES_KEYS)
    return suits


def suit_spelling(suit_id):
    """The key a disc of the suit is filed under, or None when the game's data on this machine lacks the suit."""
    return spellings().get(suit_id)


def set_name(suit_id):
    """The official Chinese name of a suit, or None when the game's data on this machine lacks it."""
    data = _tables()
    return data['suits'].get(str(suit_id)) if data else None


def set_names():
    """{the key a suit is filed under: its official Chinese name} for every suit named on this machine."""
    data = _tables()
    if not data:
        return {}
    return {key: data['suits'][str(sid)] for sid, key in spellings().items() if str(sid) in data['suits']}


def stat_name(stat_id):
    """The official Chinese name of a stat by the id the game sends, or None."""
    data = _tables()
    return data['stats'].get(str(int(stat_id))) if data else None


def stat_labels():
    """{the spelling the plugin uses for a stat ("crit_", "fire_dmg_"): its official Chinese name}, for every
    stat the game's traffic carries an id for and the game's data names. The game's data is the only source of
    these names; nothing is written out here. With no store on this machine, or for a spelling it does not name
    (lumiflux, which the store lacked on 2026-12-02), the table has no entry."""
    data = _tables()
    if not data:
        return {}
    from . import cn_wire
    return {spelling: data['stats'][str(stat_id)] for stat_id, spelling in cn_wire.PROPERTIES.items()
            if data['stats'].get(str(stat_id))}


def stat_label(key):
    """The official Chinese name of a stat for showing, by the spelling the plugin uses ("crit_", "fire_dmg_").
    A spelling the game's data on this machine does not name comes back as it is: shown as the spelling, never
    as a name made up here."""
    return stat_labels().get(key, key)


class StatNames(collections.abc.Mapping):
    """A read-only table of stat names that asks for each name when it is read.

    It reads like the dict it stands in for (.get, [key], in, items). Given `keys`, it holds those and only
    those, in that order: what is offered to choose from does not change with the store, only the names shown
    for them (in the plugin, such a table is both looked up for a name and iterated to offer a choice). Every
    name, for a key or for any other spelling asked about, comes from stat_label: the game's own name where
    the store on this machine has it, else the one the plugin has always shown, else the spelling itself.
    """

    def __init__(self, keys=None):
        self._keys = None if keys is None else tuple(keys)

    def _merged(self):
        if self._keys is None:
            return stat_labels()
        return {key: stat_label(key) for key in self._keys}       # the order of the keys given

    def __getitem__(self, key):
        return stat_label(key)

    def __iter__(self):
        return iter(self._merged())

    def __len__(self):
        return len(self._merged())

    def __contains__(self, key):
        return key in self._merged()

    def keys(self):
        return self._merged().keys()

    def items(self):
        return self._merged().items()

    def values(self):
        return self._merged().values()


def agent_name(english):
    """The official Chinese name of an agent by its English name as the store spells it ("Anby", "Soldier 11"),
    or None. A rule's full name ("Anby Demara") is the rules' business: pass it through roster.agent_id first."""
    data = _tables()
    return data['agents'].get(fold(english)) if data else None


# The store files an agent under its own English name; the roster files it under the name a sheet uses, which is
# not always the same word. These are the ones where they differ, measured against the store of 2026-12-02:
# identity key in the roster -> every English name the store may have for that agent (the newest first).
AGENT_STORE_NAMES = {
    'anbysoldier0': ('Soldier 0 Anby', 'Anby: Soldier 0', 'Soldier 0 - Anby'),
    'billystarlight': ('Starlight Billy', 'Billy - Starlight', 'Starlight - Billy Kid'),
    'janedoe': ('Jane', 'Jane Doe'),
    'severian': ('Severian Lowell', 'Severian'),
    'severianlowell': ('Severian Lowell', 'Severian'),
}


def agent_name_of(key):
    """The official Chinese name of an agent by the roster's identity key (roster.agent_id of any of its names),
    or None when the store on this machine does not have it."""
    for english in AGENT_STORE_NAMES.get(fold(key), (key,)):
        name = agent_name(english)
        if name:
            return name
    return None


# What OneDragon's own roster (zzz_od AgentEnum) calls a few agents is not what the game calls them. Only the
# ones a player has read off the game screen are here, with the game's own name, so that this holds with no
# store on the machine. For all the others the host's name is used as it is.
#   host's name -> the game's name
HOST_AGENT_NAMES = {'星辉比利': '星徽·比利'}


def shown_agent_name(name):
    """The name to show for an agent that OneDragon's roster calls `name`: the game's own where it is known here
    (see HOST_AGENT_NAMES), else `name`."""
    return HOST_AGENT_NAMES.get(name, name)


def host_agent_name(name):
    """OneDragon's own name for an agent, given either that name or the game's name as shown by this plugin.
    This is the name that is looked up in the host's roster and saved in a player's teams: it never changes.
    A name that is neither comes back as it is."""
    return _BY_SHOWN.get(fold(name), name)


_BY_SHOWN = {fold(shown): host for host, shown in HOST_AGENT_NAMES.items()}


def updated():
    """When the store was last downloaded to this machine, or None if never."""
    data = _tables()
    return data.get('updated') if data else None


def missing_note():
    """What to tell the player while the store has not been downloaded on this machine (or cannot be read): then
    the plugin has no name of its own for anything. Stats are shown as their English keys, and so is a suit the
    scanner's dictionary does not know. '' once the store is there."""
    return '' if updated() else '游戏数据还没下载：词条暂时显示英文，点「更新规则」或等它自动更新'


def when():
    """When the store was last downloaded, as text for the page, or '' if never."""
    stamp = updated()
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(stamp)) if stamp else ''


def sync():
    """Download the store into the shared reader folder. Returns (suits, stats, agents) as counts.

    Same rule as the rules subscription: fetch outside the lock, and a download that fails leaves what is on
    disk alone. A store that cannot be read whole (a file missing, no Chinese, a revision older than the wind
    stat) is refused whole.
    """
    from . import maintenance
    from .maintenance import exclusive
    documents = {}
    for name in FILES:
        documents[name] = json.loads(maintenance.fetch(STORE + name, LIMIT).decode('utf-8-sig'))
    data = build(documents['equipments.json'], documents['property.json'], documents['avatars.json'], documents['locs.json'])
    data.update(updated=time.time(), source=STORE)
    target = _file().parent
    with exclusive(target):
        target.mkdir(parents=True, exist_ok=True)
        temporary = target/(FILE + '.part')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(target/FILE)
    global _data
    _data = data
    return len(data['suits']), len(data['stats']), len(data['agents'])


_refreshing = threading.Lock()


def sync_later():
    """Download the store in the background and return at once: True when this call started a download, False when
    one was already running.

    The store is four files and takes seconds (measured 2026-12-02: 7.7 s on a fair line); nothing a player does
    right now depends on having the newest of it, so it must not hold up updating the rules or starting a
    calculation. Whatever is on disk is used meanwhile. A failure is not reported: the next update tries again.
    """
    from threading import Thread
    if not _refreshing.acquire(blocking=False):
        return False

    def run():
        try:
            sync()
        except Exception:
            pass
        finally:
            _refreshing.release()
    Thread(target=run, name='OhMyZZZ game data', daemon=True).start()
    return True
