"""Judge the wire decoder and the live listener against the exporter and against real captured traffic.

Not run by CI: it needs captures, which hold an account's traffic and stay on the player's machine. Run it after
any change to cn_wire or cn_live:

    python scripts/cn_wire_judge.py <repo> <login capture> <later capture> [<exporter's equip.json>]

  login capture   a capture folder that holds a whole-inventory message and the exporter's session key
                  (exporter-pads/session_xorpad_*.bin). If the live run did not save the key, replay the
                  capture first: zzz-drive-exporter.exe --from-capture <folder> --capture-root <its parent>
  later capture   a capture folder recorded after that login, in the same game session
  equip.json      optional: the exporter's own decoding of the login inventory (extracted/commands/equip.json)

It reads the captures and nothing else; everything it writes goes to a temporary folder.
"""
import collections
import json
import shutil
import struct
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, login, later = (Path(arg) for arg in sys.argv[1:4])
equip_json = Path(sys.argv[4]) if len(sys.argv) > 4 else login/'extracted'/'commands'/'equip.json'
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_export, cn_live, cn_wire
# Judge the tables of THIS repository: a table lying on the machine (an old download, a test's leftovers)
# must not sway what is read.
cn_live.SHIPPED_ONLY = True

pad = cn_live.key_of(login)
assert pad and len(pad) == 4096, 'the login capture must carry exactly one session key'


def messages(capture):
    for path in cn_live.message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except cn_wire.NotGameMessage:
            continue
        yield cn_live.number_of(path), path.name.split('_')[1], cmd_id, body


def section(title):
    print(f'\n{title}')


# 1. The decoder against the exporter on the login inventory.
section('1. the login inventory: decoder against the exporter')
decoded = cn_wire.inventory(next(cn_wire.decrypt(body, pad) for _, _, cmd, body in messages(login)
                                 if cmd == cn_wire.INVENTORY and len(body) >= 8192))
mine = {d['uid']: d for d in decoded}
print(f'   the decoder reads {len(decoded)} discs from the whole-inventory message')
assert decoded, 'no whole-inventory message in the login capture'
if equip_json.is_file():
    theirs = {d['uid']: d for d in json.loads(equip_json.read_text('utf-8'))['equip_list']}
    mismatch = collections.Counter()
    for uid, d in theirs.items():
        m = mine.get(uid)
        if not m:
            mismatch['missing'] += 1
            continue
        for field, bad in (('template', m['template'] != d['id']), ('level', m['level'] != d['level']),
                           ('lock', m['locked'] != d['lock']), ('stars', m['stars'] != d['star']),
                           ('main', (m['main']['keyId'], m['main']['base'], m['main']['rolls'])
                            != (d['main_property']['key'], d['main_property']['base_value'], d['main_property']['count'])),
                           ('subs', collections.Counter((s['keyId'], s['base'], s['rolls']) for s in m['subs'])
                            != collections.Counter((s['key'], s['base_value'], s['count']) for s in d['sub_properties']))):
            mismatch[field] += int(bad)
    print(f'   the exporter reads {len(theirs)}; same game UIDs: {mine.keys() == theirs.keys()}; '
          f'discs differing by field: {dict(mismatch) or "none"}')
    # Every field is listed even at zero, so the test is on the count, not on the dict being empty.
    assert mine.keys() == theirs.keys() and not any(mismatch.values()), 'the decoder disagrees with the exporter'
print(f'   locked: {sum(d["locked"] for d in decoded)}; marked: {sum(d["marked"] for d in decoded)}')

# 2. The disc reports of the later recording.
section('2. the disc reports recorded after that login')
reports = [(n, d) for n, _, cmd, body in messages(later) if body
           for d in cn_wire.changes(cmd, cn_wire.decrypt(body, pad))]
for n, d in reports:
    print(f'   #{n}: UID {d["uid"]} +{d["level"]} main {d["main"]["key"]} {d["main"]["base"]} '
          f'subs {[(s["key"], s["rolls"], s["base"]) for s in d["subs"]]} locked={d["locked"]} marked={d["marked"]}')
by_uid = collections.Counter(d['uid'] for _, d in reports)
print(f'   {len(reports)} disc reports; by game UID: {dict(by_uid)}')
lookalikes = set()
def nests_field_9(data, depth=0):
    if depth > 4:
        return False
    try:
        for number, wire, value in cn_wire.fields(data):
            if wire == 0 and number == 9:
                return True
            if wire == 2 and nests_field_9(value, depth + 1):
                return True
    except (ValueError, IndexError, struct.error):
        pass
    return False
for n, _, cmd, body in messages(later):
    if cmd == cn_wire.SYNC and body and nests_field_9(cn_wire.decrypt(body, pad)):
        lookalikes.add(n)
rejected = sorted(lookalikes - {n for n, _ in reports})
print(f'   messages that nest a field 9 but are not a disc report: {len(rejected)} {rejected[:8]}')

# 3. The listener on the same recording: login, then the reports, then the file the plugin reads.
section('3. the listener: the login in one capture, the reports in the next')
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    captures = root/'cn-captures'
    # The listener reads message files only, so only those are copied: the recordings are large.
    for source in (login, later):
        (captures/source.name/'extracted').mkdir(parents=True)
        for path in cn_live.message_files(source):
            shutil.copy2(path, captures/source.name/'extracted'/path.name)
    pads = captures/login.name/'extracted'/'exporter-pads'
    pads.mkdir()
    (pads/f'session_xorpad_{login.name}.bin').write_bytes(pad)
    # The exporter copies earlier sessions' keys into a folder while looking for one to pair with.
    (pads/f'session_xorpad_{cn_wire.CAPTURE}19700101-000000-000.bin').write_bytes(bytes(cn_wire.PAD_LEN))
    adopted, adopted_pad = cn_live.current(root)
    assert adopted is not None and adopted.name == login.name and adopted_pad == pad, adopted
    live = cn_live.LiveInventory()
    discs, schema, _plain = cn_live.login_inventory(adopted, adopted_pad)
    assert schema == '3.3', f'the login was recognised as schema {schema}, not 3.3'
    live.follow(adopted, adopted_pad, discs, schema)
    applied = live.step(root)
    assert not live.step(root) and live.reports == len(reports), 'a second step must read nothing new'
    print(f'   adopts the login {adopted.name[-10:]} (schema {schema}, {len(live.discs)} discs) among {len(cn_live.capture_folders(root))} captures; '
          f'applies {len(applied)} disc reports from the later capture')
    assert [(n, a['uid']) for _, n, _, a in applied] == [(n, d['uid']) for n, d in reports]
    zood = cn_live.to_zood(live.discs.values())
    snapshot = cn_export.normalize(zood)
    states = collections.Counter(d['markState'] for d in snapshot['discs'])
    print(f'   the plugin normalises {len(snapshot["discs"])} discs; discard states: {dict(states)}')
    assert len(snapshot['discs']) == len(decoded)
    # What the plugin reads of each reported disc is its last report, as the latest news of that disc.
    latest = {after['uid']: after for *_, after in applied}
    for uid, after in latest.items():
        disc = next(d for d in snapshot['discs'] if d['id'] == str(uid))
        assert disc['level'] == after['level'] and disc['trash'] is after['marked'], (uid, disc, after)
    print(f'   of the {len(latest)} reported discs, each is read by the plugin as its latest report: level and mark agree')
print('\nPASS judge: decoder equals the exporter; every disc report of the recording is applied and reaches the plugin')
