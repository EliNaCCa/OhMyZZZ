"""Keep a live inventory of the drive discs from the game's traffic. Nothing here plays the game.

The exporter (zzz-drive-exporter) captures and reassembles the game's messages and writes each one into its
capture folder the moment it is complete. It stops after the first complete inventory, and it only reads that one
message. This module builds on what it writes:

  * at login the server sends the whole inventory (command 0x06D0). One capture folder is one login: the exporter
    stops as soon as it has that message. It recovers the session key from it and leaves the key in the folder.
  * the key changes with every login, but opens every message of that login (seen: 91% of 4765 messages).
  * afterwards, each time a disc is upgraded, marked or merely opened, the client reports that disc's whole
    record (command 0x0203), and cn_wire reads it.

So the live inventory is the login inventory with every later disc report applied on top. It is written as the
ZOOD file the plugin already reads (cn_equip.to_zood), so nothing downstream changes.

What it does not know: who wears a disc. These messages carry no wearer; that stays with the showcase and the
warehouse reading.
"""
import json
import time
from pathlib import Path

from . import cn_wire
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
    """The discs of the complete inventory message of a capture, or None while the capture holds none."""
    for path in message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except (cn_wire.NotGameMessage, OSError):
            continue
        if cmd_id == cn_wire.INVENTORY and len(body) >= 8192:
            discs = cn_wire.inventory(cn_wire.decrypt(body, pad))
            if discs:
                return discs
    return None


def to_zood(discs):
    """Decoded discs as the ZOOD file the plugin reads, through the same conversion an export goes through."""
    from .cn_equip import SETS, to_zood as from_equip
    record_list = []
    for d in discs:
        if d['suit'] not in SETS:
            raise ValueError(f"游戏里有本插件还不认识的驱动盘套装（编号 {d['suit']}），请更新插件后再读取")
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
        self.discs = {}            # game UID -> decoded disc
        self.read = {}             # capture folder name -> message files of it already decoded
        self.reports = 0           # disc reports applied since the login

    def follow(self, capture, pad, discs):
        """Take up a login: its capture, its key and its whole inventory replace any earlier login."""
        self.capture, self.pad, self.discs = capture, pad, {d['uid']: dict(d) for d in discs}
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
            for disc in cn_wire.changes(cmd_id, cn_wire.decrypt(body, self.pad)):
                before = self.discs.get(disc['uid'])
                # The report is the disc's whole record, so it replaces what was known; a disc not seen at login
                # arrived during it.
                self.discs[disc['uid']] = dict(disc)
                self.reports += 1
                applied.append((capture.name, number_of(path), before, dict(disc)))
        return applied


def current(root, exe=None, capturing=lambda: False):
    """The latest login to follow, with its key: (capture, pad), or (None, None) while there is none.

    A login is the newest capture folder that holds the whole-inventory message. Its key comes from the
    exporter, which saves it after decoding. A live run can stop before that step (seen on 2026-11-30), and
    then the key is recovered by the exporter's own offline replay, which must not run while an exporter is
    capturing: with `exe` given, a login without a key is recovered only when `capturing()` is False.
    """
    for capture in reversed(capture_folders(root)):
        if not has_inventory(capture):
            continue
        pad = key_of(capture)
        if not pad and exe is not None and finished(capture) and not capturing():
            pad = recover_key(exe, capture)
        if pad:
            return capture, pad
    return None, None


def follow(root, stop, *, on_login=None, on_report=None, exe=None, capturing=lambda: False, poll=0.5):
    """As long as stop() is False: follow the latest login, apply its disc reports, keep the ZOOD file current.

    Restarts where it left off: a listener started again during a login picks up that login's capture and reads
    on from the first message it has not decoded. `exe` and `capturing` let a login whose key the exporter did
    not save be recovered (see current).
    """
    root = Path(root)
    live = LiveInventory()
    while not stop():
        capture, pad = current(root, exe, capturing)
        wrote = False
        if capture is not None and capture != live.capture:
            live.follow(capture, pad, login_inventory(capture, pad))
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
        _write(root/STATE, dict(login=live.capture.name if live.capture else None, discs=len(live.discs),
                                reports=live.reports, captures={name: read for name, read in live.read.items()},
                                at=time.time()))
        if not stop():
            time.sleep(poll)
    return live
