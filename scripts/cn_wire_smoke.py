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


def x(s, name, value):
    return value ^ s['x'][name]


def wire_property(s, key, base, rolls):
    f = s['f']
    return field(f['key'], x(s, 'key', key)) + field(f['base'], x(s, 'base', base)) + field(f['roll'], x(s, 'roll', rolls))


def wire_disc(s, template, uid, main, subs, *, level=0, locked=False, marked=False, stars=0):
    """A drive-disc record as the game sends it for this schema. Fields at their default are left out, as the game does."""
    f = s['f']
    body = field(f['template'], x(s, 'template', template))
    body += field(f['main'], wire_property(s, *main))
    for sub in subs:
        body += field(f['subs'], wire_property(s, *sub))
    if marked and f['marked'] is not None:
        body += field(f['marked'], 1)
    if stars:
        body += field(f['stars'], x(s, 'stars', stars))
    body += field(f['uid'], x(s, 'uid', uid))
    if level:
        body += field(f['level'], x(s, 'level', level))
    if locked:
        body += field(f['locked'], 1)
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


def report_message(s, **disc):
    """A disc report: the disc's record nested where this version's table says it is."""
    return message(s['cmd']['report'], encrypted(nested_report(s, wire_disc(s, **disc))))


def nested_report(s, record):
    """The body of a disc report around one record, as this version writes it: under the top-level field `report`,
    in the field `record` (3.3: 3 > 6; 3.4: 2 > 10)."""
    return field(s['f']['report'], field(s['f']['record'], record))


def encrypted(body):
    return bytes(b ^ KEY[i % 4096] for i, b in enumerate(body))


def status_report(s):
    """The ten-minute status report: field numbers in the thousands, strings, something record-shaped deep inside.

    Only its shape is real (field numbers and nesting, as seen on a live client); every value here is made up.
    """
    inner = (field(1, 1900000000) + field(3, 1899000000) + field(6, 12000) + field(9, 31000)
             + field(10, 1234) + field(13, 5678))
    nested = field(1, 7) + field(2, field(6, 24000) + field(13, 5000) + field(7, b'zenkov:000:00'))
    body = field(1459, field(1, inner + field(1175, nested))) + field(1378, 9000)
    return message(0x0203, encrypted(body))


def open_message(raw, s):
    cmd_id, body = cn_wire.envelope(raw)
    return cn_wire.decrypt(body, KEY)


def check(name):
    """Read the six discs back under one schema, from messages built with that same schema."""
    s = cn_wire.SCHEMAS[name]
    f = s['f']
    other = cn_wire.SCHEMAS['3.4' if name == '3.3' else '3.3']
    one = dict(template=31841, uid=501, main=(11103, 2200, 1), subs=[(20103, 24, 1)])

    # 1. The whole inventory: one top-level field per disc.
    raw = message(s['cmd']['inventory'], encrypted(b''.join(field(f['list'], wire_disc(s, **d)) for d in DISCS)))
    discs = cn_wire.inventory(open_message(raw, s), s)
    assert [d['uid'] for d in discs] == [d['uid'] for d in DISCS], discs
    assert [(d['template'], d['suit'], d['rarity'], d['slot']) for d in discs[:3]] == [
        (31841, 31800, 'S', 1), (33741, 33700, 'S', 1), (33845, 33800, 'S', 5)], discs[:3]
    # what the six discs must read back as: their own level and lock, the mark only where the schema has its field
    wanted = [(d.get('level', 0), d.get('locked', False), f['marked'] is not None and d.get('marked', False), 0) for d in DISCS]
    assert [(d['level'], d['locked'], d['marked'], d['stars']) for d in discs] == wanted, discs
    assert discs[3]['main'] == dict(key='hp', keyId=11103, base=2200, rolls=1)
    assert [(p['key'], p['base'], p['rolls']) for p in discs[3]['subs']] == [
        ('anomProf', 18, 2), ('crit_', 24, 1), ('crit_dmg_', 240, 5), ('atk_', 30, 1)]
    # The same bytes under the OTHER schema do not decode: the two schemas are really different.
    assert not cn_wire.inventory(open_message(raw, s), other), 'a %s inventory decoded as %s' % (name, other['name'])
    assert cn_wire.disc(wire_disc(s, **one), s)['uid'] == 501
    assert cn_wire.disc(wire_disc(s, **one), other) is None, 'a %s record passed as a %s record' % (name, other['name'])
    # What is not a disc.
    assert not cn_wire.disc(field(f['uid'], x(s, 'uid', 506))), 'a game UID alone is not a disc'
    assert not cn_wire.disc(field(f['template'], x(s, 'template', 12103)) + field(f['uid'], x(s, 'uid', 506))), 'not a drive-disc template'
    print(f'PASS {name}: the whole inventory, {len(discs)} discs; the other schema does not decode it; shape refusals')

    # 2. The discard mark: read where the schema knows its field, not guessed where it does not.
    marked_disc = wire_disc(s, 31841, 501, (11103, 2200, 1), [], marked=True)
    plain_disc = wire_disc(s, 31841, 501, (11103, 2200, 1), [])
    if f['marked'] is None:
        assert cn_wire.disc(marked_disc, s)['marked'] is False, 'a schema with no mark field must not claim to read one'
        assert cn_wire.disc(marked_disc, s)['uid'] == 501, 'the disc itself is still read'
        print(f'PASS {name}: the field of the discard mark is not known yet; the disc is read, the mark is not guessed')
    else:
        assert cn_wire.disc(marked_disc, s)['marked'] is True and cn_wire.disc(plain_disc, s)['marked'] is False

    # 3. A disc report: only where the schema knows the command.
    record = encrypted(nested_report(s, wire_disc(s, **one)))
    if s['cmd']['report'] is None:
        for cmd in (cn_wire.SCHEMAS['3.3']['cmd']['report'], s['cmd']['inventory'], 0x0204):
            assert cn_wire.changes(cmd, open_message(message(cmd, record), s), s) == [], cmd
        print(f'PASS {name}: the command of a disc report is not known yet; nothing is taken for one')
    else:
        def read(raw):
            cmd_id, body = cn_wire.envelope(raw)
            return cn_wire.changes(cmd_id, cn_wire.decrypt(body, KEY), s)
        sixth = DISCS[5]
        found = read(report_message(s, template=sixth['template'], uid=sixth['uid'], main=sixth['main'], subs=sixth['subs'], level=1))
        assert len(found) == 1 and found[0]['uid'] == 506 and found[0]['level'] == 1 and not found[0]['marked'], found
        found = read(report_message(s, template=sixth['template'], uid=sixth['uid'], main=sixth['main'], subs=sixth['subs'], level=1, marked=True))
        assert len(found) == 1 and found[0]['marked'] and found[0]['level'] == 1, found
        refused = {
            'the ten-minute status report': status_report(s),
            'an empty report': message(s['cmd']['report'], b''),
            'a disc record under another command': message(s['cmd']['inventory'], record),
            'a report whose body is not protobuf': message(s['cmd']['report'], encrypted(b'\xff\xff\xff\x07')),
        }
        for label, raw in refused.items():
            assert read(raw) == [], label
        assert not cn_wire.inventory(open_message(report_message(s, **one), s), s), 'a report is not an inventory'
        print(f'PASS {name}: a disc report reads the disc; {len(refused)} kinds of message are not taken for one')


for name in sys.argv[2:] or cn_wire.SCHEMAS:
    check(name)

# The envelope, which is the same in every version.
for name, raw in (('an envelope whose lengths do not add up', message(0x0203, b'\x00' * 8)[:-1] + b'\x00'),
                  ('a message without the tail magic', message(0x0203, b'\x00' * 8)[:-1]),
                  ('a truncated message', message(0x0203, b'\x00' * 8)[:20])):
    try:
        cn_wire.envelope(raw)
    except cn_wire.NotGameMessage:
        continue
    raise AssertionError(f'{name} was accepted')
# An empty message is a well-formed envelope: the game sends them (the client's own upgrade notice is one).
assert cn_wire.envelope(message(0x0203, b'')) == (0x0203, b'')
print('PASS the envelope: malformed ones refused')
print('PASS wire decoder')
