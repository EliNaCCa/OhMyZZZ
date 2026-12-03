"""Keep a live inventory of the drive discs from the game's traffic. Nothing here plays the game.

The exporter (zzz-drive-exporter) captures and reassembles the game's messages and writes each one into its
capture folder the moment it is complete. This module builds on what it writes:

  * at login the server sends the whole inventory. It is found by its shape, not by its command id, which every
    game version changes (cn_wire.sniff), and read with the schema of its version (cn_wire.SCHEMAS).
  * one capture folder is one login's start. The key changes with every login, but opens every message of that
    login (seen: 91% of 4765 messages). The exporter recovers the key of a login it knows and leaves it in the
    folder. For a version it does not know (3.4 since 2026-12-02) it finds nothing, and the key is recovered here
    from the folder's own messages (cn_pad).
  * afterwards, each time a disc is upgraded, marked or unmarked, the client reports that disc's whole record,
    and cn_wire reads it (where the schema of that version knows the report's command: 3.4 does not yet).

So the live inventory is the login inventory with every later disc report applied on top. It is written as the
ZOOD file the plugin already reads (cn_equip.to_zood), so nothing downstream changes.

What it does not know: who wears a disc. These messages carry no wearer; that stays with the showcase and the
warehouse reading.
"""
import json
import struct
import time
from pathlib import Path

from . import cn_pad, cn_wire
from .maintenance import exclusive
from .store import read, save


STATE = 'cn-live-state.json'       # which login the listener follows and how far it has read
EVENTS = 'cn-live-events.jsonl'    # one line per disc report, oldest first
UNKNOWN = 'cn-unknown-version.json'   # a login of a game version that has no table yet: left for the table to be made


def reader_folder(root):
    """The folder shared by every account: where the exporter's program and state live, and where a table put in
    later goes. It is the account folder's PARENT (plugin_data/drive_disc_manager/_reader)."""
    return Path(root).parent/'_reader'


def table_files(root):
    """The schema files outside the plugin, in the order they are applied: the one the plugin downloaded from its own
    repository, then the one the player put in the reader folder by hand. Later ones replace the versions they name,
    so what the player put there always wins over a download."""
    folder = reader_folder(root)
    return folder/cn_wire.DOWNLOADED, folder/cn_wire.SCHEMA_FILE


_loaded = {}       # reader folder -> what every schema file and the shipped file were when the tables were last loaded


def _stamp(path):
    """A file's modification time and size, or None when there is no such file."""
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


SHIPPED_ONLY = False   # True: read with the tables this code ships with and no others (judges and tools set it)


def load_tables(root):
    """Make the tables of every game version current: the shipped ones, the downloaded ones, the player's own.

    Three places hold tables, applied in this order, each replacing the versions it names:
      1. the file the plugin was released with (drive_disc_manager/assets/wire_schemas.json);
      2. the one it downloads from the plugin's own repository (sync_tables), which holds every table committed
         there since: so a game version is added for every player without a new release of the plugin;
      3. the one the player put in the reader folder by hand, which nothing ever overwrites.
    All of them are in plugin_data/drive_disc_manager/_reader/, shared by every account.

    The files are looked at every time a login is read (by modification time and size, so that files that did not
    change are not read again), which has two consequences: a table that arrives is used at once, without
    restarting anything; and every reader of a login sees the same tables, the listener, the judges and the tools
    alike. (At first only the listener loaded this folder, at its start: a judge run with the table already in
    place then found "0 whole-inventory messages" and the tool that judges a key still said no table could read
    the capture.)

    A malformed file is an error with its name in it: reading a login with half a table would be worse than not
    reading it. A file that was malformed last time is tried again only when it changes.

    With SHIPPED_ONLY set, places 2 and 3 are not looked at at all. A judge of the tables in this repository must
    not be swayed by a table that happens to lie on the machine: on 2026-12-02 a judge whose account was a
    temporary folder took that folder's PARENT for the reader folder, found an old table a test had left there,
    and read the capture with that instead of the one being judged.
    """
    root = Path(root)
    files = () if SHIPPED_ONLY else table_files(root)
    state = (str(cn_wire.SHIPPED), _stamp(cn_wire.SHIPPED), SHIPPED_ONLY) + tuple((str(f), _stamp(f)) for f in files)
    key = str(files[0].parent) if files else '(shipped only)'
    if key in _loaded and _loaded[key] == state:
        return sorted(cn_wire.SCHEMAS)
    merged = cn_wire.load_schemas(files)
    cn_wire.SCHEMAS.clear()
    cn_wire.SCHEMAS.update(merged)
    _loaded[key] = state
    return sorted(merged)


def sync_tables(root):
    """Download the tables committed to the plugin's repository since this release, for the next game version.

    Same rule as the rules subscription (subscriptions.sync): fetch outside the lock, and an older download must not
    replace a newer one. The download lands in its OWN file; the file the player may have put in the reader folder by
    hand is not touched. What it cannot add is the disc-report command and the discard-mark field of a version that
    shipped without them: those are not in the repository's file until someone worked them out.

    Returns the versions the download holds, or None when nothing was downloaded because the copy on disk is
    already what the repository holds.
    """
    from .subscriptions import fetch
    root = Path(root)
    path = reader_folder(root)/cn_wire.DOWNLOADED
    before = _stamp(path)
    document = fetch(cn_wire.SCHEMA_URL)
    tables = cn_wire._load_schema_file_text(document, cn_wire.DOWNLOADED)
    with exclusive(reader_folder(root)):
        if _stamp(path) != before:
            return None          # another sync wrote it meanwhile
        temporary = path.with_name(path.name + '.part')
        temporary.write_text(document, encoding='utf-8')
        temporary.replace(path)
    return sorted(tables)


def unrecognised(plain):
    """True when a decrypted message is a whole inventory of a game version that has no table yet.

    It is an inventory by shape alone: one top-level field repeated for hundreds of discs, each value a small
    protobuf record. With a table for its version cn_wire.sniff would have named it; so this is what a new game
    version looks like on the day it ships.

    What tells an inventory from every other long message of a login is HOW OFTEN the field repeats: measured on
    the 3.4 logins, 1367 and 1373 times against at most 100 for any other. How many different shapes the records
    have tells nothing: a disc's fields are optional, so its 1367 records came in 5 shapes, and another message's
    62 values came in 7.
    """
    try:
        top = list(cn_wire.fields(plain))
    except (ValueError, IndexError, struct.error):
        return False
    counts = {}
    for number, wire, value in top:
        if wire == 2:
            counts[number] = counts.get(number, 0) + 1
    if not counts:
        return False
    number, count = max(counts.items(), key=lambda item: item[1])
    if count < 200:
        return False
    records = 0
    for n, wire, value in top:
        if n == number and wire == 2:
            try:
                if not value or len(list(cn_wire.fields(value))) < 2:
                    return False
            except (ValueError, IndexError, struct.error):
                return False
            records += 1
    return records == count


def disc_count(plain):
    """How many discs an inventory message holds when no table can read it: how often its most repeated top-level
    field appears. (The message carries a couple of other sub-messages: counting every one gave 1369 for 1367.)"""
    counts = {}
    for number, wire, value in cn_wire.fields(plain):
        if wire == 2:
            counts[number] = counts.get(number, 0) + 1
    return max(counts.values(), default=0) if counts else 0


def keep_sample(root, capture, plain, pad):
    """Leave what is needed to work a new version's table out of this login, on this machine only.

    The capture itself already stays in the account's folder: the decrypted messages carry things of the account
    (a gacha-record link among them), so nothing of them is copied anywhere. What is written here is the way back
    to it: which capture, how many discs, when, and the fact that its key is kept next to the captures.
    """
    _write(root/UNKNOWN, dict(capture=capture.name, discs=disc_count(plain), at=time.time(),
                              key=f'{cn_pad.FOLDER}/session_xorpad_{capture.name}.bin',
                              known_versions=sorted(cn_wire.SCHEMAS),
                              note='游戏更新了，插件还没有这个版本的对照表。这次登录的数据留在本机的抓包目录里，只用于做出新版本的表。'))


def capture_folders(root):
    """The account's capture folders, oldest first by the time in their name."""
    folder = root/'cn-captures'
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if path.is_dir() and path.name.startswith(cn_wire.CAPTURE))


def message_files(capture):
    """A capture's message files in the order the exporter wrote them."""
    return sorted((capture/'extracted').glob('message-*.bin'), key=lambda path: int(path.name.split('_')[0][len('message-')]))


def number_of(path):
    return int(path.name.split('_')[0][len('message-'):])


def key_of(capture):
    """The session key of a capture, the one the exporter names after it: 4096 bytes, or None when it is not there.

    The folder can hold other sessions' keys too: looking for an earlier session to pair with, the exporter
    copies them in. They are named after their own captures, so they are told apart by name.
    """
    pad = capture/'extracted'/'exporter-pads'/f'session_xorpad_{capture.name}.bin'
    try:
        data = pad.read_bytes()
    except OSError:
        return None
    return data if len(data) == cn_wire.PAD_LEN else None


def has_inventory(capture):
    """True when a capture holds the whole-inventory message, key or no key."""
    for path in message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except (cn_wire.NotGameMessage, OSError):
            continue
        if cmd_id == cn_wire.INVENTORY and len(body) >= 8192:
            return True
    return False


def recover_key(exe, capture):
    """The key of a finished login capture whose live run did not save one: the exporter's own offline replay.

    The exporter saves the key after decoding, and on 2026-11-30 one live run stopped before that step. The
    replay reads the capture and adds two files to it (its equip.json and the key); it removes and rewrites
    nothing. It must not run while an exporter is capturing: two captures disturb each other.
    """
    import subprocess
    subprocess.run([str(exe), '--from-capture', str(capture), '--capture-root', str(capture.parent)],
                   input=b'', capture_output=True, timeout=180)
    return key_of(capture)


def finished(capture):
    """True when the exporter is no longer writing into a capture: it left its summary when the capture ended."""
    return (capture/'extracted'/'summary.txt').is_file()


def login_inventory(capture, pad):
    """(the discs of the login, the schema they are written in, the plain text of the inventory message) found
    in a capture, or (None, None, None).

    The whole-inventory message is not looked up by its command id, which every game version changes, but
    recognised by its shape (cn_wire.sniff) among the capture's long messages. So a new version is found as soon
    as its schema exists, whichever command carries the inventory. The plain text is kept to start the next
    login's key recovery from.

    The tables are made current first (load_tables), so that a version whose table was put in the reader folder
    reads from here too, whoever calls: the listener, a judge, a tool.
    """
    load_tables(capture.parent.parent)
    best = None
    for path in message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except (cn_wire.NotGameMessage, OSError):
            continue
        if len(body) < 8192:
            continue
        plain = cn_wire.decrypt(body, pad)
        schema = cn_wire.sniff(plain)
        if schema and (best is None or len(plain) > len(best[1])):
            best = (schema, plain)
    if best is None:
        return None, None, None
    schema, plain = best
    discs = cn_wire.inventory(plain, schema)
    return (discs, schema, plain) if discs else (None, None, None)


def unknown_inventory(capture, pad):
    """The plain text of a whole inventory of a game version that has no table yet, found in a capture under this
    key, or None.

    This is how a new game version shows up: the key is recovered as for any login (that does not depend on the
    version), the inventory is there by its shape, and no table names it. Reading it needs a table that does not
    exist yet (see load_tables).
    """
    load_tables(capture.parent.parent)
    best = None
    for path in message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except (cn_wire.NotGameMessage, OSError):
            continue
        if len(body) < 8192:
            continue
        plain = cn_wire.decrypt(body, pad)
        if cn_wire.sniff(plain):
            return None          # a version the plugin knows: not this case
        if unrecognised(plain) and (best is None or len(plain) > len(best)):
            best = plain
    return best


def to_zood(discs):
    """Decoded discs as the ZOOD file the plugin reads, through the same conversion an export goes through."""
    from .cn_equip import to_zood as from_equip
    record_list = []
    for d in discs:
        record_list.append(dict(
            uid=d['uid'], id=d['template'], suit_id=d['suit'], rarity={'S': 4, 'A': 3, 'B': 2}[d['rarity']],
            slot=d['slot'], level=d['level'], lock=d['locked'], star=d['stars'],
            marked=d['marked'], marked_known=True,      # this inventory read the game's own discard mark
            main_property=dict(key=d['main']['keyId'], base_value=d['main']['base'], count=d['main']['rolls'],
                               total_value=d['main']['base']),
            sub_properties=[dict(key=s['keyId'], base_value=s['base'], count=s['rolls'], total_value=s['base'])
                            for s in d['subs']]))
    return from_equip(dict(equip_list=record_list))


def _write(path, value):
    """Written whole in one step, so a reader never sees half of it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+'.part')
    if isinstance(value, str):
        temporary.write_text(value, encoding='utf-8')
    else:
        save(temporary, value)
    temporary.replace(path)


class LiveInventory:
    """The discs of one login, kept current with the disc reports that follow it. Reads files; writes none.

    The login is one capture folder: the one holding the whole-inventory message. The exporter stops after that
    message and is started again for the next, so everything the game sends afterwards lands in LATER capture
    folders. One key opens them all, the login's: so the login is followed through every capture folder from its
    own onwards.
    """

    def __init__(self):
        self.capture = None        # the login's capture folder
        self.pad = None
        self.schema = None         # the game version the login is written in (cn_wire.SCHEMAS)
        self.discs = {}            # game UID -> decoded disc
        self.read = {}             # capture folder name -> message files of it already decoded
        self.reports = 0           # disc reports applied since the login

    def follow(self, capture, pad, discs, schema=cn_wire.DEFAULT):
        """Take up a login: its capture, its key, its game version and its whole inventory replace any earlier login."""
        self.capture, self.pad, self.schema = capture, pad, schema
        self.discs = {d['uid']: dict(d) for d in discs}
        self.read, self.reports = {}, 0

    def unread(self, root):
        """(capture folder, message file) not yet decoded, in capture order and then in message order."""
        pending = []
        for capture in capture_folders(root):
            if self.capture is None or capture.name < self.capture.name:
                continue
            files = message_files(capture)
            pending += [(capture, path) for path in files[self.read.get(capture.name, 0):]]
        return pending

    def step(self, root):
        """Decode the message files not yet read and apply each disc report. [(capture, number, before, after)]."""
        applied = []
        if self.capture is None:
            return applied
        for capture, path in self.unread(root):
            self.read[capture.name] = self.read.get(capture.name, 0) + 1
            try:
                cmd_id, body = cn_wire.envelope(path.read_bytes())
            except (cn_wire.NotGameMessage, OSError):
                continue
            if not body:
                continue
            for disc in cn_wire.changes(cmd_id, cn_wire.decrypt(body, self.pad), self.schema):
                before = self.discs.get(disc['uid'])
                # The report is the disc's whole record, so it replaces what was known; a disc not seen at login
                # arrived during it.
                self.discs[disc['uid']] = dict(disc)
                self.reports += 1
                applied.append((capture.name, number_of(path), before, dict(disc)))
        return applied


class LoginFinder:
    """Finds the latest login among the capture folders, with its key and its game version.

    A folder is a login when some long message in it, decoded, is a whole inventory (cn_wire.sniff): whichever
    command carries it, whichever game version wrote it. The key is

      1. the exporter's, when it saved one, or one recovered before and kept next to the captures, else
      2. recovered now from the folder's own messages (cn_pad.recover).

    A recovery takes a while, so it is not run over and over: a folder is tried once at a given size, and tried
    again only when more messages have arrived in it (the login was still coming in). It is not tried at all
    while the folder is still growing: recovering needs the whole of the login's traffic.

    A login of a game version that has no table yet is told apart from a login that is not complete: its key is
    recovered and kept (it is a good key, and making the new version's table needs it), its inventory is noted
    in self.unknown, and the folder is not tried again until its table is put in place (load_tables).
    """

    def __init__(self):
        self.seen = {}           # capture folder name -> message files counted at the last look
        self.tried = {}          # capture folder name -> message files counted when a recovery was last run
        self.unknown = {}        # capture folder name -> plain text of an inventory no table can read

    def find(self, capture):
        """(key, schema, discs) of the login a capture folder holds, or None while it holds none."""
        if capture.name in self.unknown:
            # The table may have been put in place since: look again with the key that is already kept.
            if login_inventory(capture, self.unknown[capture.name][0])[0]:
                del self.unknown[capture.name]
            else:
                return None
        pad = key_of(capture)
        if pad:
            discs, schema, _plain = login_inventory(capture, pad)
            if discs:
                return pad, schema, discs
            self._note_unknown(capture, pad)
            return None
        pad = cn_pad.load(capture.parent, capture)
        if pad:
            discs, schema, _plain = login_inventory(capture, pad)
            if discs:
                return pad, schema, discs
            self._note_unknown(capture, pad)
            return None
        # No key on disk. Count the folder: it is left alone while it is still growing, and a recovery is run
        # once per size, so a login still arriving is tried again when more of it has come.
        files = message_files(capture)
        count = len(files)
        last = self.seen.get(capture.name)
        self.seen[capture.name] = count
        if last is None or count != last or count == self.tried.get(capture.name):
            return None
        self.tried[capture.name] = count
        bodies = []
        for path in files:
            try:
                cmd_id, body = cn_wire.envelope(path.read_bytes())
            except (cn_wire.NotGameMessage, OSError):
                continue
            if body:
                bodies.append(body)
        pad, share, _margin = cn_pad.recover(bodies)
        if not pad:
            return None
        discs, schema, _plain = login_inventory(capture, pad)
        if discs:
            cn_pad.save(capture.parent, capture, pad)
            return pad, schema, discs
        self._note_unknown(capture, pad)
        return None

    def _note_unknown(self, capture, pad):
        """A key in hand and no readable inventory: when the inventory is there all the same, it is a game version
        without a table. Keep the key (making the table needs it) and remember the capture."""
        plain = unknown_inventory(capture, pad)
        if plain is None:
            return
        self.unknown[capture.name] = (pad, plain)
        if cn_pad.load(capture.parent, capture) != pad:
            cn_pad.save(capture.parent, capture, pad)


def current(root, exe=None, capturing=lambda: False, finder=None, *, since=None):
    """The latest login to follow: (capture, key), or (None, None) while there is none.

    The newest capture folder first, judged by LoginFinder. When the exporter ran and stopped before saving its
    key, its own offline replay finds it; that replay must not run while an exporter is capturing, so with `exe`
    given it runs only when `capturing()` is False. Without `exe` the plugin's own recovery is all there is.
    """
    finder = finder or LoginFinder()
    from .cn_equip import started_at
    for capture in reversed(capture_folders(root)):
        if since is not None and (started_at(capture) or 0) < since:
            break
        found = finder.find(capture)
        if found:
            return capture, found[0]
        if exe is not None and finished(capture) and not capturing() and has_inventory(capture):
            pad = recover_key(exe, capture)
            if pad:
                return capture, pad
    return None, None


def follow(root, stop, *, on_login=None, on_report=None, on_unknown=None, exe=None, capturing=lambda: False,
           poll=0.5, inventory_file=None, since=None):
    """As long as stop() is False: follow the latest login, apply its disc reports, keep the ZOOD file current.

    Restarts where it left off: a listener started again during a login picks up that login's capture and reads
    on from the first message it has not decoded. A login of a version the exporter does not know has no key of
    its own: the finder recovers one (cn_pad) and keeps it, so a listener started again reads it at once.

    The tables of the game versions are loaded at the start (load_tables): a version whose table was put in the
    shared reader folder is read without the plugin being released again. A login of a version that has no table
    yet is a new game version: the key is recovered and kept, the way back to the capture is written on this
    machine (keep_sample), on_unknown(capture name, discs) is called once, and the listener goes on waiting. When
    the table is put in place the login is read without restarting the listener.

    `exe` and `capturing` let the exporter's own offline replay be used as well for a login it ran on but stopped
    before saving its key (see current).
    """
    root = Path(root)
    versions = load_tables(root)
    # The listener runs on its own (a tool may call follow() without the settings page or a run ever having
    # been there to work out the account folder), and it writes the inventory with the game's own suit keys:
    # so it tells the game's names where the player's files are itself.
    from . import game_data
    game_data.attach(root)
    from .cn_export import EXPORT_NAME
    from .cn_equip import started_at
    output = inventory_file or root/'exports'/EXPORT_NAME
    live = LiveInventory()
    finder = LoginFinder()
    told = set()
    while not stop():
        capture, pad = current(root, exe, capturing, finder, since=since)
        for name, (unknown_pad, plain) in finder.unknown.items():
            if name not in told:
                told.add(name)
                unknown_capture = next((c for c in capture_folders(root) if c.name == name), None)
                if unknown_capture is not None:
                    keep_sample(root, unknown_capture, plain, unknown_pad)
                    if on_unknown:
                        on_unknown(name, disc_count(plain))
        wrote = False
        if capture is not None and capture != live.capture:
            discs, schema, _plain = login_inventory(capture, pad)
            if discs:
                live.follow(capture, pad, discs, schema)
                # A new login is a whole new inventory: the file must say so at once, before any disc report comes.
                inventory = to_zood(live.discs.values())
                if since is not None:
                    inventory['loginInventory'] = dict(account=root.name, started=started_at(capture), login=capture.name)
                    _write(output, inventory)
                    return live
                _write(output, inventory)
                wrote = True
                if on_login:
                    on_login(capture.name, len(live.discs))
        applied = live.step(root)
        if applied:
            with (root/EVENTS).open('a', encoding='utf-8') as out:
                for capture_name, number, before, after in applied:
                    out.write(json.dumps(dict(login=live.capture.name, capture=capture_name, message=number,
                                              before=before, after=after), ensure_ascii=False) + '\n')
            _write(output, to_zood(live.discs.values()))
            if on_report:
                for capture_name, number, before, after in applied:
                    on_report(number, before, after)
        _write(root/STATE, dict(login=live.capture.name if live.capture else None, schema=live.schema, discs=len(live.discs),
                                reports=live.reports, captures={name: read for name, read in live.read.items()},
                                at=time.time()))
        if not stop():
            time.sleep(poll)
    return live
