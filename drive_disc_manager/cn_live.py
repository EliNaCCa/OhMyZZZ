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
import time
from pathlib import Path

from . import cn_pad, cn_wire
from .store import read, save


STATE = 'cn-live-state.json'       # which login the listener follows and how far it has read
EVENTS = 'cn-live-events.jsonl'    # one line per disc report, oldest first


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
    """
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
    """

    def __init__(self):
        self.seen = {}           # capture folder name -> message files counted at the last look
        self.tried = {}          # capture folder name -> message files counted when a recovery was last run

    def find(self, capture):
        """(key, schema, discs) of the login a capture folder holds, or None while it holds none."""
        pad = key_of(capture)
        if pad:
            discs, schema, _plain = login_inventory(capture, pad)
            return (pad, schema, discs) if discs else None
        pad = cn_pad.load(capture.parent, capture)
        if pad:
            discs, schema, _plain = login_inventory(capture, pad)
            if discs:
                return pad, schema, discs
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
        return None


def current(root, exe=None, capturing=lambda: False, finder=None):
    """The latest login to follow: (capture, key), or (None, None) while there is none.

    The newest capture folder first, judged by LoginFinder. When the exporter ran and stopped before saving its
    key, its own offline replay finds it; that replay must not run while an exporter is capturing, so with `exe`
    given it runs only when `capturing()` is False. Without `exe` the plugin's own recovery is all there is.
    """
    finder = finder or LoginFinder()
    for capture in reversed(capture_folders(root)):
        found = finder.find(capture)
        if found:
            return capture, found[0]
        if exe is not None and finished(capture) and not capturing() and has_inventory(capture):
            pad = recover_key(exe, capture)
            if pad:
                return capture, pad
    return None, None


def follow(root, stop, *, on_login=None, on_report=None, exe=None, capturing=lambda: False, poll=0.5):
    """As long as stop() is False: follow the latest login, apply its disc reports, keep the ZOOD file current.

    Restarts where it left off: a listener started again during a login picks up that login's capture and reads
    on from the first message it has not decoded. A login of a version the exporter does not know has no key of
    its own: the finder recovers one (cn_pad) and keeps it, so a listener started again reads it at once.
    `exe` and `capturing` let the exporter's own offline replay be used as well for a login it ran on but stopped
    before saving its key (see current).
    """
    root = Path(root)
    live = LiveInventory()
    finder = LoginFinder()
    while not stop():
        capture, pad = current(root, exe, capturing, finder)
        wrote = False
        if capture is not None and capture != live.capture:
            discs, schema, _plain = login_inventory(capture, pad)
            if discs:
                live.follow(capture, pad, discs, schema)
                # A new login is a whole new inventory: the file must say so at once, before any disc report comes.
                _write(root/'exports'/'zzz-drives-zood-v1.json', to_zood(live.discs.values()))
                wrote = True
                if on_login:
                    on_login(capture.name, len(live.discs))
        applied = live.step(root)
        if applied:
            with (root/EVENTS).open('a', encoding='utf-8') as out:
                for capture_name, number, before, after in applied:
                    out.write(json.dumps(dict(login=live.capture.name, capture=capture_name, message=number,
                                              before=before, after=after), ensure_ascii=False) + '\n')
            _write(root/'exports'/'zzz-drives-zood-v1.json', to_zood(live.discs.values()))
            if on_report:
                for capture_name, number, before, after in applied:
                    on_report(number, before, after)
        _write(root/STATE, dict(login=live.capture.name if live.capture else None, schema=live.schema, discs=len(live.discs),
                                reports=live.reports, captures={name: read for name, read in live.read.items()},
                                at=time.time()))
        if not stop():
            time.sleep(poll)
    return live
