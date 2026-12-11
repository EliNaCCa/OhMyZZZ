"""The game's own names: which suit, stat and agent an id stands for, in official Simplified Chinese.

Names never change with a patch or a guide, so they have ONE source here: the public store of the game's data
(EnkaNetwork/API-docs, the same store the showcase reader uses), downloaded and used as it is. Nothing in this
module, or anywhere else in the plugin, writes out a name of a suit, a stat or an agent.

What is written here is only how OTHER parties spell or abbreviate those things, and which key a suit is filed
under, so that the rest of the plugin can always work with the game's ids and names:
  * the key a disc's suit is filed under (assets/suit_keys.json, then rules_style for a suit newer than it);
  * a name the host's roster spells wrong (HOST_AGENT_NAMES), read off the game screen by a player.
The rules subscription, the exporter and the scanner each keep their own spellings of a suit; suit_key turns
any of them into the key where they come in.

The interface:
    attach(account_folder)   tell this module where the player's files are (the shared folder next to the accounts
                            is where the game data lives). store.account_folder does it for every caller that
                            works out an account folder; a path that can run on its own without one (the live
                            listener, the reader's recovery) does it itself before it names anything.
    sync()                  download the store; with fetch_portraits, the only things here that read the network
    sync_later(if_stale=)   the same in the background, returning at once (what the plugin calls); if_stale for
                            the automatic calls: only when the last download is a day old, and not again for a
                            while after one failed
    set_name(suit_id)       the official Chinese name of a suit, or None when the store on this machine lacks it
    set_names()             {the key a suit is filed under: its Chinese name}, for every suit named here
    stat_name(stat_id)      the same for a stat, by the id the game sends
    stat_labels()           {the spelling the plugin uses for a stat: its Chinese name}
    stat_label(spelling)    the Chinese name of one stat, or the spelling itself when the store lacks it
    agent_name(english)     the same for an agent, by its English name as the store spells it ("Anby", "Soldier 11")
    agent_name_of(key)      the same by the roster's identity key (roster.agent_id of any of an agent's names)
    suit_spelling(suit_id)  the key a disc of the suit is filed under, or None
    spellings()             {suit id: that key} for every suit known on this machine, offline ones included
    suit_key(spelling)      the key for anyone's spelling of a suit ("MonumentoftheStar", "Branch & Blade Song"),
                            or the spelling itself when no suit is spelled that way
    updated()              when the store was last downloaded here, or None if never; it changes with every
                            successful download, in this process or another
    avatars()               {avatar id: {en, name, circle}} for every agent with a round portrait; {} for a file an
                            older release wrote (sync_later(if_stale=True) downloads again at once for it)
    portrait(circle)        the downloaded round portrait "IconRoleCircle62" on this machine, or None
    fetch_portraits_later(circles)  download the missing ones of those portraits in the background, a bounded
                            batch at a time; the Scanner OCR component (scanner_ocr.data, given this module as
                            its provider by scanner_data) decides which it needs and whether it trusts them

So a new suit, stat or agent is named for every player as soon as the store knows it, without a release of this
plugin. What the store does not have is not guessed: None comes back, a stat is shown as its spelling, a disc of
an unknown suit as Unknown, and the caller says so.

The file, in the shared reader folder (plugin_data/drive_disc_manager/_reader/game-data.json), is read again
whenever it changes on disk, so a download by another process is seen without a restart:
    suits      {suit id: official Chinese name}                                    the labels
    suits_en   {suit id: the key the suit is filed under}, every suit ever keyed     the identity
    stats      {stat id: official Chinese name}
    agents     {the store's English name folded to letters and digits: official Chinese name}
    avatars    {avatar id: {en, name, circle}}: absent in a file an older release wrote, which still names everything
    updated, source
The portraits themselves are files beside it (portraits/<circle>.png, as the store serves them), downloaded only
when asked for: the scanner ships most of them and needs only those of agents newer than its own set.

How the key of a suit is made, and the one other thing that is not copied from the store:

  * A suit's key is its identity, and it never changes: every saved inventory, order binding and fingerprint is
    filed under it. The keys of the suits this plugin was released with ship in assets/suit_keys.json, so a disc
    of any of them is keyed on a first start with no network, and they win over whatever a copy of the store
    downloaded earlier may say. A suit newer than that file is keyed once, when the store first names it, by its
    English name in rules_style, and keeps that key in the file from then on: through a rename in the store,
    and after the store stops listing it. A download that would give two suits keys that differ only in case
    or punctuation is refused whole: suit_key could not tell them apart.
  * The name a suit is shown under is a label, the store's, and is read separately from the key: a suit can
    be keyed with no name (shown as its key) and a renamed suit keeps its key.
  * The key an agent is filed under. The store's English names are given names ("Anby", "Nicole", "Soldier 11");
    the rules use full names ("Anby Demara", "Nicole Demara"). Turning one into the other is the rules' business
    (roster.agent_id does it with the rules' own alias table); this module only files each agent under its store
    name, folded the same way roster.identifier folds a name, so that agent_name(roster.agent_id(x)) works.
"""
import collections.abc
import json
import os
import re
import threading
import time
from pathlib import Path
from types import MappingProxyType

STORE = 'https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz/'
FILES = ('equipments.json', 'property.json', 'avatars.json', 'locs.json')
SYNC_FILES = FILES + ('weapons.json',)
FILE = 'game-data.json'
LANGUAGE = 'zh-cn'
LIMIT = 4_000_000           # the largest file of the store is 315 KB
TABLES = ('suits', 'suits_en', 'stats', 'agents')
SUIT_KEYS = Path(__file__).with_name('assets')/'suit_keys.json'
UNKNOWN = 'Unknown'          # the set of a disc whose suit is not known (cn_equip.UNKNOWN_SET); never a suit's key
WIND = 32303                 # the store's revision of 2026-10-21 had no wind damage; every later one has it
STALE = 24*3600              # an automatic download is due when the last good one is a day old
RETRY = 15*60                # ...and not tried again sooner than this after it failed (monotonic seconds)

_folder = None               # the shared reader folder, set by attach
_data = None                 # the tables read from it: None not read yet, False none usable
_seen = None                 # (mtime_ns, size) of the file _data was read from
_shipped = None              # the keys of assets/suit_keys.json, read once
_index = None                # (the tables it was made for, {suit id: key}, {folded key: key})
_failed_at = None            # time.monotonic() of the last failed background download in this process


def fold(text):
    """A name as a key: lower case, letters and digits only. The same rule as roster.identifier."""
    return ''.join(c for c in str(text).casefold() if c.isalnum())


def _text(locs, key):
    """A name out of the store's text table, without the invisible tails it comes with ("雪兔梦游仙境 ")."""
    value = locs.get(key)
    return value.strip() if isinstance(value, str) else None


def rules_style(english):
    """The key of a suit from its English name: each word with a capital first letter, no spaces or punctuation
    ("White Water Ballad" -> WhiteWaterBallad). It keys a suit newer than assets/suit_keys.json, once; a suit in
    that file keeps the key given there (the rules keep a sign or a small word in lower case in six of them:
    "Branch&BladeSong", "KingoftheSummit"). Another party's spelling that differs only in case or punctuation
    ("MonumentoftheStar" for MonumentOfTheStar) is the same suit to suit_key.
    """
    return re.sub(r'[^A-Za-z0-9]', '', english.title())


def shipped_keys():
    """{suit id: key} of the suits this plugin was released with (assets/suit_keys.json), read once."""
    global _shipped
    if _shipped is None:
        _shipped = {int(sid): key for sid, key in json.loads(SUIT_KEYS.read_text('utf-8'))['keys'].items()}
    return _shipped


def _identity(saved):
    """{suit id: key}: the shipped keys, then each key `saved` gives a suit beyond them (a file's suits_en).
    A saved key that folds onto one already taken is left out: that suit is not keyed rather than keyed as
    another (only a file of an older release could hold one)."""
    keys = dict(shipped_keys())
    taken = {fold(key) for key in keys.values()}
    for sid, key in sorted(((int(s), k) for s, k in saved.items()), key=lambda item: item[0]):
        if sid not in keys and isinstance(key, str) and key and fold(key) not in taken:
            keys[sid] = key
            taken.add(fold(key))
    return keys


def build(equipments, properties, avatars, locs, saved=None, weapons=None):
    """The name tables out of the store's four files; every key a string, as it is once saved as JSON.

    `saved` is the identity of the file this replaces ({suit id: key}): every suit keeps its key, those the store
    no longer lists included. When `weapons` is supplied, the official numeric avatar/weapon tables and property
    Formats are saved beside the names for panel calculation. Raises ValueError naming what the store lacks, or
    the suit a new key would collide with; nothing half-built is returned.
    """
    for name, document in (('equipments', equipments), ('property', properties), ('avatars', avatars), ('locs', locs)):
        if not isinstance(document, dict):
            raise ValueError(f'游戏数据里没有 {name}')
    if weapons is not None and not isinstance(weapons, dict):
        raise ValueError('游戏数据里没有 weapons')
    if not isinstance(locs.get(LANGUAGE), dict) or not isinstance(locs.get('en'), dict):
        raise ValueError('游戏数据里没有简体中文')
    zh, en = locs[LANGUAGE], locs['en']
    keys = {str(sid): key for sid, key in _identity(saved or {}).items()}
    owners = {fold(key): sid for sid, key in keys.items()}
    suits = {}
    for sid, info in equipments.get('Suits', {}).items():
        sid = str(int(sid))
        name, english = _text(zh, info.get('Name')), _text(en, info.get('Name'))
        if name:
            suits[sid] = name
        if sid in keys or not english:
            continue
        key = rules_style(english)
        if not key or fold(key) == fold(UNKNOWN):
            raise ValueError(f'游戏数据里套装 {sid}（{english}）给不出存盘键')
        if fold(key) in owners:
            raise ValueError(f'游戏数据里套装 {sid}（{english}）的键 {key} 和套装 {owners[fold(key)]} 的分不开')
        keys[sid], owners[fold(key)] = key, sid
    if not suits:
        raise ValueError('游戏数据里没有套装')
    stats, formats = {}, {}
    for pid, info in properties.items():
        pid = str(int(pid))
        name = _text(zh, info.get('Name'))
        if name and info.get('Name'):
            stats[pid] = name
        if isinstance(info.get('Format'), str):
            formats[pid] = info['Format']
    if str(WIND) not in stats:
        raise ValueError('游戏数据还是旧版本的：没有风属性伤害加成')
    agents, portraits, agent_stats = {}, {}, {}
    for aid, info in avatars.items():
        aid = str(int(aid))
        name, english = _text(zh, info.get('Name')), _text(en, info.get('Name'))
        if name and english:
            agents[fold(english)] = name
        circle = re.fullmatch(r'/ui/zzz/(IconRoleCircle[0-9]+)[.]png', str(info.get('CircleIcon')))
        if english and circle:
            portraits[aid] = dict(en=english, name=name, circle=circle[1])
        if all(isinstance(info.get(key), dict) for key in ('BaseProps', 'GrowthProps')) and \
                all(isinstance(info.get(key), list) for key in ('PromotionProps', 'CoreEnhancementProps')):
            agent_stats[aid] = {key: info[key] for key in
                                ('BaseProps', 'GrowthProps', 'PromotionProps', 'CoreEnhancementProps')}
    if not agents:
        raise ValueError('游戏数据里没有角色')
    weapon_stats = {}
    for wid, info in (weapons or {}).items():
        main, sub = info.get('MainStat') or {}, info.get('SecondaryStat') or {}
        if 'PropertyId' in main and 'PropertyId' in sub:
            weapon_stats[str(int(wid))] = dict(MainStat=main, SecondaryStat=sub)
    return dict(suits=suits, suits_en=dict(sorted(keys.items(), key=lambda item: int(item[0]))), stats=stats, agents=agents,
                avatars=dict(sorted(portraits.items(), key=lambda item: int(item[0]))),
                agent_stats=agent_stats, weapon_stats=weapon_stats, property_formats=formats)


def attach(account_folder):
    """Say where the player's files are. The game data lives in the folder shared by every account:
    plugin_data/drive_disc_manager/_reader, the account folder's parent's _reader."""
    global _folder, _data
    _folder = Path(account_folder).parent/'_reader'
    _data = None


def _file():
    """The game data file, or None when nobody said where the player's files are: then nothing is named."""
    return _folder/FILE if _folder is not None else None


def _read(path):
    """The tables in a game data file, or None when there is none or it is not one (unreadable, cut short, or
    missing a table). Such a file names nothing; the shipped keys still key every suit they hold."""
    try:
        data = json.loads(path.read_text('utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and all(isinstance(data.get(k), dict) for k in TABLES) else None


def _tables():
    """The name tables on disk; None when there are none (never attached, never downloaded, or not readable).
    Read again only when the file changed (one stat per call), so a download by another process is seen."""
    global _data, _seen
    path = _file()
    if path is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        _data, _seen = None, None
        return None
    seen = (stat.st_mtime_ns, stat.st_size)
    if _data is None or seen != _seen:
        _data, _seen = _read(path) or False, seen
    return _data or None


def _keys():
    """({suit id: key}, {folded key: key}) for the tables on disk now, made once per version of the file."""
    global _index
    data = _tables()
    if _index is None or _index[0] is not data:
        keys = _identity(data['suits_en'] if data else {})
        _index = (data, MappingProxyType(keys), {fold(key): key for key in keys.values()})
    return _index[1], _index[2]


def spellings():
    """{suit id: the key a disc of the suit is filed under} for every suit known on this machine: the shipped keys,
    with no network, and every suit the downloaded store has keyed since. Read-only."""
    return _keys()[0]


def suit_spelling(suit_id):
    """The key a disc of the suit is filed under, or None when the suit is not known on this machine."""
    return spellings().get(suit_id)


def suit_key(spelling):
    """The key of the suit another party spells this way, or `spelling` itself when no known suit is.

    The rules, the exporter and the scanner write a suit's English name their own way ("MonumentoftheStar",
    "BranchBladeSong", "Branch & Blade Song"); all of them fold (case and punctuation aside) onto the key, and
    no two keys fold alike. "Unknown" stays "Unknown"."""
    return _keys()[1].get(fold(spelling), spelling)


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
    stat, a new suit whose key another suit's folds onto) is refused whole. The identity is carried over under
    the lock from the file on disk at that moment, so two processes downloading at once lose no suit's key.
    """
    from . import maintenance
    from .maintenance import exclusive
    global _data, _failed_at
    documents = {}
    for name in SYNC_FILES:
        documents[name] = json.loads(maintenance.fetch(STORE + name, LIMIT).decode('utf-8-sig'))
    target = _file().parent
    with exclusive(target):
        saved = _read(target/FILE)
        data = build(documents['equipments.json'], documents['property.json'], documents['avatars.json'], documents['locs.json'],
                     saved['suits_en'] if saved else None, weapons=documents['weapons.json'])
        data.update(updated=time.time(), source=STORE)
        target.mkdir(parents=True, exist_ok=True)
        temporary = target/(FILE + '.part')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(target/FILE)
    _data, _failed_at = None, None                      # read back on the next call, with the file's own stamp
    return len(data['suits']), len(data['stats']), len(data['agents'])


_refreshing = threading.Lock()


def sync_later(*, if_stale=False):
    """Download the store in the background and return at once: True when this call started a download, False when
    it did not (one is already running, or if_stale and none is due).

    if_stale is for the calls the plugin makes on its own: a download is due only when the last good one is
    STALE old (or never happened, or is stamped in the future, or was written by a release that kept no avatars
    table), and not within RETRY of one that failed in this process. A player's own click passes nothing and
    always starts one.

    The store is four files and takes seconds (measured 2026-12-02: 7.7 s on a fair line). Every suit the plugin
    was released with is keyed without it (assets/suit_keys.json), so it must not hold up updating the rules or
    starting a calculation: whatever is on disk is used meanwhile, and what it brings (names, a newer suit) is seen
    by every process once it is written. A failure is not reported: a later call tries again.
    """
    from threading import Thread
    if if_stale:
        stamp = updated()
        data = _tables()
        current = data and all(isinstance(data.get(key), dict) for key in
                               ('avatars', 'agent_stats', 'weapon_stats', 'property_formats'))
        if isinstance(stamp, (int, float)) and 0 <= time.time() - stamp < STALE and current:
            return False
        if _failed_at is not None and time.monotonic() - _failed_at < RETRY:
            return False
    if not _refreshing.acquire(blocking=False):
        return False

    def run():
        global _failed_at
        try:
            sync()
        except Exception:
            _failed_at = time.monotonic()
        finally:
            _refreshing.release()
    Thread(target=run, name='OhMyZZZ game data', daemon=True).start()
    return True


def avatars():
    """{avatar id: {en, name, circle}} for every agent the store has a portrait for: its English name as the store
    spells it (the scanner files a wearer under it), its official Chinese name (or None) and the file name of its
    round portrait ("IconRoleCircle62"). {} while the file on disk predates the table: sync_later(if_stale=True)
    downloads again then, and every caller keeps what it had meanwhile."""
    data = _tables()
    table = data.get('avatars') if data else None
    return table if isinstance(table, dict) else {}


def agent_stats(agent_id):
    """Enka BaseProps/GrowthProps/PromotionProps/CoreEnhancementProps for one agent, or None in an older file."""
    data = _tables()
    table = data.get('agent_stats') if data else None
    return table.get(str(int(agent_id))) if isinstance(table, dict) else None


def weapon_stats(weapon_id):
    """Enka MainStat/SecondaryStat for one weapon, or None in an older file.

    PropertyValue is the level-1 value. The store has no weapon level/promotion growth table, so a caller needing
    the grown value must obtain it from the equipped weapon's observed main/sub rather than scale this base value.
    """
    data = _tables()
    table = data.get('weapon_stats') if data else None
    return table.get(str(int(weapon_id))) if isinstance(table, dict) else None


def property_formats():
    """{Enka property id: Format}; a '%' in Format marks an official percentage value stored in hundredths."""
    data = _tables()
    table = data.get('property_formats') if data else None
    return table if isinstance(table, dict) else {}


PORTRAITS = 'portraits'      # the store's round portraits, in the shared reader folder: <circle>.png as downloaded
PORTRAIT_STORE = 'https://enka.network/ui/zzz/'   # where the store's CircleIcon paths (/ui/zzz/<circle>.png) are served
PORTRAIT_LIMIT = 512_000     # one portrait is 142×142, about 40 KB (measured 2026-12-07)
PORTRAIT_BATCH = 24          # at most this many downloaded by one background run (65 took 89 s on 2026-12-07)
CIRCLE = re.compile(r'IconRoleCircle[0-9]+')
_PNG = b'\x89PNG\r\n\x1a\n'
_fetching = threading.Lock()
_portraits_failed_at = None  # time.monotonic() of the last failed portrait download in this process


def portrait(circle):
    """The downloaded portrait `circle` ("IconRoleCircle62") on this machine, or None when it is not there."""
    if _folder is None or not CIRCLE.fullmatch(circle):
        return None
    path = _folder/PORTRAITS/(circle + '.png')
    return path if path.is_file() else None


def fetch_portraits(circles):
    """Download the portraits named in `circles` that are not on this machine yet, PORTRAIT_BATCH at most, into the
    shared reader folder. Returns how many were written. A file that is not a PNG, or a failed request, stops the
    batch and raises; what was written before it stays. Nothing else is touched."""
    from . import maintenance
    folder = _folder/PORTRAITS
    written = 0
    for circle in [c for c in dict.fromkeys(circles) if CIRCLE.fullmatch(c) and portrait(c) is None][:PORTRAIT_BATCH]:
        data = maintenance.fetch(PORTRAIT_STORE + circle + '.png', PORTRAIT_LIMIT)
        if not data.startswith(_PNG):
            raise ValueError(f'头像 {circle} 不是 PNG')
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder/f'{circle}.{os.getpid()}.part'
        temporary.write_bytes(data)
        temporary.replace(folder/(circle + '.png'))
        written += 1
    return written


def fetch_portraits_later(circles):
    """fetch_portraits in the background, returning at once: True when this call started a download. Nothing is
    started when every portrait asked for is here, nobody said where the player's files are, one is already
    running, or one failed in this process within RETRY. A failure is not reported: a later call tries again."""
    from threading import Thread
    wanted = [c for c in dict.fromkeys(circles) if CIRCLE.fullmatch(c) and portrait(c) is None]
    if not wanted or _folder is None:
        return False
    if _portraits_failed_at is not None and time.monotonic() - _portraits_failed_at < RETRY:
        return False
    if not _fetching.acquire(blocking=False):
        return False

    def run():
        global _portraits_failed_at
        try:
            fetch_portraits(wanted)
        except Exception:
            _portraits_failed_at = time.monotonic()
        finally:
            _fetching.release()
    Thread(target=run, name='OhMyZZZ portraits', daemon=True).start()
    return True
