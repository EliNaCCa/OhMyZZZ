"""Read drive discs out of the game's traffic. Needs neither OneDragon nor the exporter, so it runs in CI.

The bytes are built here to the game's wire format as it was read off real traffic on a live CN client
(2026-11-30) and off the exporter's source (core.rs, schema CNPRODWin3.3.0):

  * a message is an envelope: magic, command id, metadata length, body length (all big endian), metadata,
    body, magic
  * the body is XORed with a 4096-byte key that starts again at its first byte for every message
  * inside, every number is the real value XOR a constant
  * the whole inventory is one top-level field 12 per disc; a disc report is field 3 > field 6 > the disc
  * a disc is {1 template, 4 main property, 8 sub properties, 9 game UID, 12 locked, 14 level, 7 stars, 5 mark}
  * a property is {15 key, 11 base value, 6 roll count}

The discs are six real ones of a CN account by set, slot, level, main stat and sub-stats; the game UIDs, the
key and the numbers around them are made up. A status report that nests a field 9 too is built as well: it is
sent every ten minutes and must not be taken for a disc.

"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import cn_wire

KEY = bytes((i * 7919 + 13) % 256 for i in range(4096))      # any bytes: only the rule matters here


def varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | 0x80 if value else byte)
        if not value:
            return bytes(out)


def field(number, value):
    """One protobuf field on the wire: a varint, or length-delimited bytes."""
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    return varint((number << 3) | 2) + varint(len(value)) + value


def message(cmd_id, body, metadata=b''):
    """A game message as the exporter writes it to a capture folder."""
    head = b'\x01\x23\x45\x67' + (cmd_id).to_bytes(2, 'big') + len(metadata).to_bytes(2, 'big') + len(body).to_bytes(4, 'big')
    return head + metadata + body + b'\x89\xab\xcd\xef'


def x(name, value):
    return value ^ cn_wire.XOR[name]


def wire_property(key, base, rolls):
    return field(15, x('prop_key', key)) + field(11, x('prop_base', base)) + field(6, x('prop_count', rolls))


def wire_disc(template, uid, main, subs, *, level=0, locked=False, marked=False, stars=0):
    """A drive-disc record as the game sends it. Fields at their default are left out, as the game does."""
    body = field(1, x('item_id', template))
    body += field(4, wire_property(*main))
    for sub in subs:
        body += field(8, wire_property(*sub))
    if marked:
        body += field(5, 1)
    if stars:
        body += field(7, x('star', stars))
    body += field(9, x('uid', uid))
    if level:
        body += field(14, x('level', level))
    if locked:
        body += field(12, 1)
    return body


# Six real discs by set, slot, level, main stat and sub-stats (CN account, 2026-11-30); made-up UIDs, and made-up
# base values for the sub-stats. `marked` is what the game shows for the sixth after the experiment of that day.
DISCS = [
    dict(template=31841, uid=501, main=(11103, 2200, 1), subs=[(20103, 24, 1), (13103, 15, 1), (12102, 30, 1)]),
    dict(template=33741, uid=502, main=(11103, 2200, 1), subs=[(23203, 9, 2), (13102, 48, 2), (12103, 19, 2), (11102, 30, 3)]),
    dict(template=33845, uid=503, main=(12102, 750, 1), subs=[(13103, 15, 1), (12103, 38, 2), (21103, 96, 2), (31203, 27, 3)],
         level=15),
    dict(template=31041, uid=504, main=(11103, 2200, 1), subs=[(31203, 18, 2), (20103, 24, 1), (21103, 240, 5), (12102, 30, 1)],
         level=15, locked=True),
    dict(template=33343, uid=505, main=(13103, 440, 1), subs=[(20103, 24, 1), (12103, 19, 1), (23203, 9, 1)]),
    dict(template=33445, uid=506, main=(12102, 750, 1), subs=[(13103, 15, 1), (12103, 19, 1), (23203, 9, 1)], level=1, marked=True),
]


def inventory_message():
    """The whole-inventory message: one field 12 per disc."""
    return message(cn_wire.INVENTORY, encrypted(b''.join(field(12, wire_disc(**d)) for d in DISCS)))


def report_message(**disc):
    """A disc report: the disc's record under field 3 > field 6."""
    return message(cn_wire.SYNC, encrypted(field(3, field(6, wire_disc(**disc)))))


def encrypted(body):
    return bytes(b ^ KEY[i % 4096] for i, b in enumerate(body))


def status_report():
    """The ten-minute status report: field numbers in the thousands, a field 9 deep inside, strings.

    Only its shape is real (field numbers and nesting, as seen on a live client); every value here is made up.
    """
    inner = (field(1, 1900000000) + field(3, 1899000000) + field(6, 12000) + field(9, 31000)
             + field(10, 1234) + field(13, 5678))
    nested = field(1, 7) + field(2, field(6, 24000) + field(13, 5000) + field(7, b'zenkov:000:00'))
    body = field(1459, field(1, inner + field(1175, nested))) + field(1378, 9000)
    return message(cn_wire.SYNC, encrypted(body))


parser = argparse.ArgumentParser()
parser.add_argument('repo', type=Path, help='the repository root, to import the plugin from')
args = parser.parse_args()
if args.repo is None:
    print(__doc__)
    raise SystemExit(2)

# 1. The whole inventory at login.
discs = cn_wire.inventory(cn_wire.decrypt(cn_wire.envelope(inventory_message())[1], KEY))
assert [d['uid'] for d in discs] == [d['uid'] for d in DISCS], discs
assert [(d['template'], d['suit'], d['rarity'], d['slot']) for d in discs[:3]] == [
    (31841, 31800, 'S', 1), (33741, 33700, 'S', 1), (33845, 33800, 'S', 5)], discs[:3]
assert [(d['level'], d['locked'], d['marked'], d['stars']) for d in discs] == [
    (0, False, False, 0), (0, False, False, 0), (15, False, False, 0), (15, True, False, 0), (0, False, False, 0), (1, False, True, 0)]
assert discs[3]['main'] == dict(key='hp', keyId=11103, base=2200, rolls=1)
assert [(s['key'], s['base'], s['rolls']) for s in discs[3]['subs']] == [
    ('anomProf', 18, 2), ('crit_', 24, 1), ('crit_dmg_', 240, 5), ('atk_', 30, 1)]
print(f'PASS the whole inventory: {len(discs)} discs, each with template, set, rarity, slot, level, lock, mark and properties')

# 2. A disc report: the same kind of record, one disc, under field 3 > field 6.
sixth = DISCS[5]
def read(raw):
    cmd_id, body = cn_wire.envelope(raw)
    return cn_wire.changes(cmd_id, cn_wire.decrypt(body, KEY))
found = read(report_message(template=sixth['template'], uid=sixth['uid'], main=sixth['main'], subs=sixth['subs'], level=1))
assert len(found) == 1 and found[0]['uid'] == 506 and found[0]['level'] == 1 and not found[0]['marked'], found
found = read(report_message(template=sixth['template'], uid=sixth['uid'], main=sixth['main'], subs=sixth['subs'], level=1, marked=True))
assert len(found) == 1 and found[0]['marked'] and found[0]['level'] == 1, found
print('PASS a disc report: the upgrade reads +1 and unmarked; the discard mark reads marked at the same level')

# 3. What must not be taken for a disc.
one = dict(template=sixth['template'], uid=sixth['uid'], main=sixth['main'], subs=sixth['subs'])
refused = {
    'the ten-minute status report': status_report(),
    'an empty report': message(cn_wire.SYNC, b''),
    'a disc record under another command': message(cn_wire.INVENTORY, encrypted(field(3, field(6, wire_disc(**one))))),
    'a report whose body is not protobuf': message(cn_wire.SYNC, encrypted(b'\xff\xff\xff\x07')),
}
for name, raw in refused.items():
    assert read(raw) == [], name
assert not cn_wire.inventory(cn_wire.decrypt(cn_wire.envelope(report_message(**one))[1], KEY)), 'a report is not an inventory'
assert not cn_wire.disc(field(9, x('uid', 506))), 'a game UID alone is not a disc'
assert not cn_wire.disc(field(1, x('item_id', 12103)) + field(9, x('uid', 506))), 'not a drive-disc template'
for name, raw in (('an envelope whose lengths do not add up', message(cn_wire.SYNC, b'\x00' * 8)[:-1] + b'\x00'),
                  ('a message without the tail magic', message(cn_wire.SYNC, b'\x00' * 8)[:-1]),
                  ('a truncated message', message(cn_wire.SYNC, b'\x00' * 8)[:20])):
    try:
        cn_wire.envelope(raw)
    except cn_wire.NotGameMessage:
        continue
    raise AssertionError(f'{name} was accepted')
# An empty message is a well-formed envelope: the game sends them (the client's own upgrade notice is one).
assert cn_wire.envelope(message(cn_wire.SYNC, b'')) == (cn_wire.SYNC, b'')
print(f'PASS refused: {len(refused)} kinds of message, a UID alone, a non-disc template; malformed envelopes refused')

print('PASS wire decoder')
