"""The game's own names: which set, stat and agent an id stands for, in official Simplified Chinese.

One place for a fact that was written down in a dozen places and none of them complete: "suit 33800 is 囚徒手记".
An id is what the game sends (the inventory on the wire holds a suit's id and a stat's id, no words), so what is
kept here is id -> name. The names are not this plugin's opinion: they are downloaded from a public store of the
game's data (EnkaNetwork/API-docs, the same store the showcase reader already uses) and used as they are.

The interface:
    attach(account_folder)   tell this module where the player's files are (once per process; the shared folder
                            next to the accounts is where the game data lives)
    sync()                  download the store; the only thing here that reads the network
    sync_later()            the same in the background, returning at once (what the plugin calls)
    set_name(suit_id)       the official Chinese name of a suit, or None when the store on this machine lacks it
    stat_name(stat_id)      the same for a stat
    agent_name(english)     the same for an agent, by its English name as the store spells it ("Anby", "Soldier 11")
    agent_name_of(key)      the same by the roster's identity key (roster.agent_id of any of an agent's names)
    suit_spelling(suit_id)  the English spelling of a suit the way the published rules spell it, or None
    spellings()             {suit id: that spelling} for every suit named on this machine
    updated()              when the store was last downloaded here, or None if never

So a new suit or stat is named for every player as soon as the store knows it, without a release of this plugin.
What the store does not have is not guessed: None comes back and the caller says so.

The file, in the shared reader folder (plugin_data/drive_disc_manager/_reader/game-data.json):
    suits      {suit id: official Chinese name}
    suits_en   {suit id: English spelling as the published rules spell it}
    stats      {stat id: official Chinese name}
    agents     {the store's English name folded to letters and digits: official Chinese name}
    updated, source

Two things here are not simply copied from the store, and why:

  * The English spelling of a suit. The store writes "Phaethon's Melody"; the published rules write
    "Phaethon'sMelody"; this plugin has always used the rules' spelling and every table in it keys on that. The 26
    suits the plugin knew before this module are spelled from a fixed list, so a player's spelling never changes
    whatever the store does. A suit newer than that list is spelled from the store's English name without spaces,
    case and punctuation. Measured on 2026-12-02: for all 26 that rule gives the rules' spelling; and all 30 set
    names in a rule snapshot match a store name that way.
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
# The suits the plugin spelled before it read the store (2026-11-30, each checked against the game), spelled as the
# published rules spell them. A suit not in this list is spelled from the store's English name.
RULES_SPELLING = {31000: 'WoodpeckerElectro', 31100: 'PufferElectro', 31200: 'ShockstarDisco', 31300: 'FreedomBlues',
                  31400: 'HormonePunk', 31500: 'SoulRock', 31600: 'SwingJazz', 31800: 'ChaosJazz', 31900: 'ProtoPunk',
                  32200: 'InfernoMetal', 32300: 'ChaoticMetal', 32400: 'ThunderMetal', 32500: 'PolarMetal',
                  32600: 'FangedMetal', 32700: 'BranchBladeSong', 32800: 'AstralVoice', 32900: 'ShadowHarmony',
                  33000: "Phaethon'sMelody", 33100: 'YunkuiTales', 33200: 'KingoftheSummit', 33300: "Dawn'sBloom",
                  33400: 'MoonlightLullaby', 33700: 'BunnyinWonderland', 33800: 'NotesFromtheChained',
                  33900: 'WutheringSalon', 34000: 'TheSkyAblaze'}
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
    """The spelling the published rules use, as far as it can be made from the store's English name: each word
    with a capital first letter, no spaces or punctuation ("White Water Ballad" -> WhiteWaterBallad).

    Measured on 2026-12-02: this gives the rules' own spelling for the 4 suits the rules name and this module's
    fixed list does not (WhiteWaterBallad, ShiningAria, FeatheredFate, ThornedRose). It would NOT give it for 6
    of the older suits (the rules write Branch&BladeSong, Phaethon'sMelody, KingoftheSummit, Dawn'sBloom,
    BunnyinWonderland, NotesFromtheChained), which is why those are in the fixed list. A suit the rules have not
    named yet (star of the 3.4 release: MonumentOfTheStar, BloodwingNocturne) is spelled this way and finds no
    rule until the rules name it; how they will spell it then is for the rules' translator to line up.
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
    suits, spellings = {}, {}
    for sid, info in equipments.get('Suits', {}).items():
        name, english = _text(zh, info.get('Name')), _text(en, info.get('Name'))
        if name and english:
            known = RULES_SPELLING.get(int(sid))
            suits[str(int(sid))] = name
            spellings[str(int(sid))] = known or rules_style(english)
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
    return dict(suits=suits, suits_en=spellings, stats=stats, agents=agents)


def attach(account_folder):
    """Say where the player's files are. The game data lives in the folder shared by every account:
    plugin_data/drive_disc_manager/_reader, the account folder's parent's _reader."""
    global _folder, _data
    _folder = Path(account_folder).parent/'_reader'
    _data = None


def _file():
    """The game data file, or None when nobody said where the player's files are: then the names are only the ones
    this module carries (RULES_SPELLING), which is what the plugin had before there was a store at all."""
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
    """{suit id: the English spelling as the published rules spell it} for every suit named on this machine."""
    data = _tables()
    return {int(k): v for k, v in data['suits_en'].items() if v} if data else dict(RULES_SPELLING)


def suit_spelling(suit_id):
    """The English spelling of a suit the way the published rules spell it, or None when unknown."""
    return spellings().get(suit_id)


def set_name(suit_id):
    """The official Chinese name of a suit, or None when the store on this machine does not have it."""
    data = _tables()
    return data['suits'].get(str(suit_id)) if data else None


def stat_name(stat_id):
    """The official Chinese name of a stat by the id the game sends, or None."""
    data = _tables()
    return data['stats'].get(str(int(stat_id))) if data else None


# The stat names shown in the plugin when the store has not been downloaded: what it showed before this module
# existed. Thirteen of them are the official names already; the six elemental bonuses were shown short
# ("火属性伤害", where the game says "火属性伤害加成"). Lumiflux the store does not have at all (2026-12-02).
# "pen" (a sub stat) and the flat hp / atk / def were shown by the editors' own tables, under these names.
FALLBACK_STAT_NAMES = {'hp_': '生命值百分比', 'atk_': '攻击力百分比', 'def_': '防御力百分比',
                       'crit_': '暴击率', 'crit_dmg_': '暴击伤害', 'anomProf': '异常精通', 'pen_': '穿透率', 'pen': '穿透值',
                       'impact': '冲击力', 'energyRegen_': '能量自动回复', 'anomMas_': '异常掌控',
                       'physical_dmg_': '物理伤害', 'fire_dmg_': '火属性伤害', 'ice_dmg_': '冰属性伤害',
                       'electric_dmg_': '电属性伤害', 'ether_dmg_': '以太伤害', 'wind_dmg_': '风属性伤害',
                       'lumiflux_dmg_': '流光伤害',
                       'hp': '生命值', 'atk': '攻击力', 'def': '防御力'}


def stat_labels():
    """{the spelling the plugin uses for a stat ("crit_", "fire_dmg_"): its Chinese name}, for every spelling
    the game's traffic carries and the store names; the spellings the store does not name keep the name the
    plugin has always shown. With no store on this machine: exactly the names the plugin showed before."""
    labels = dict(FALLBACK_STAT_NAMES)
    data = _tables()
    if data:
        from . import cn_wire
        for stat_id, spelling in cn_wire.PROPERTIES.items():
            name = data['stats'].get(str(stat_id))
            if name:
                labels[spelling] = name
    return labels


def stat_label(key):
    """The Chinese name of a stat for showing, by the spelling the plugin uses ("crit_", "fire_dmg_").
    A spelling nothing names comes back as it is, so that it is never shown as blank."""
    return stat_labels().get(key, key)


class StatNames(collections.abc.Mapping):
    """A read-only table of stat names that asks for them when read, with a few fixed names added.

    It reads like the dict it stands in for (.get, [key], in, items), and names what its `keys` name and no
    more: the keys are fixed so that whatever is offered to choose from does not change with the store, only
    the names shown for them. (In the plugin, such a table is both looked up for a name and iterated to offer
    a choice.) A key that is not one of its keys is named by the store if the store names its spelling, else
    by itself.
    """

    def __init__(self, fixed=None, keys=None):
        self._fixed = dict(fixed or {})
        self._keys = None if keys is None else tuple(keys)

    def _merged(self):
        names = dict(self._fixed)
        if self._keys is None:
            names.update(stat_labels())
            return names
        # the order of the keys given, so that a list built from it keeps its order
        return {key: self._fixed.get(key) or stat_labels().get(key, key) for key in self._keys}

    def __getitem__(self, key):
        if key in self._fixed:
            return self._fixed[key]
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
