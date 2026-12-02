"""Decode drive discs out of the game's traffic. Pure: works on captured messages, touches nothing.

Every game version renumbers the commands and the fields and changes the XOR constants. So the wire format is
described by a SCHEMA, one per version, and every function takes the schema to read with (3.3 by default, so
older captures still decode). What does not change between versions:

  * a message is an envelope: magic, command id, metadata length, body length, metadata, body, magic
  * the body is XORed with a 4096-byte key that starts again at its first byte for every message
  * inside, every number is the real value XOR a constant
  * the whole inventory is one top-level field per disc; a disc report nests one record deeper
  * a disc is {template, main property, sub properties, game UID, locked, level, stars, discard mark};
    a property is {key, base value, roll count}
  * a field that is absent means its default: a +0 disc has no level, an unlocked disc no lock

The 3.3 schema was read off the exporter's source (core.rs, CNPRODWin3.3.0) and confirmed on a live CN client
on 2026-11-30, where one disc was upgraded from +0 to +1 and then marked for discard. The 3.4 schema was read
off the login of 2026-12-02 with the key recovered by cn_pad: the same 1355 discs in both versions, and every
property of every one of them agrees.

Still unknown for 3.4: the command of a disc report and the field of the discard mark. No disc was marked or
changed during that capture, so neither could be seen.

Other traffic nests a record-shaped field too (a status report every ten minutes, with field numbers in the
thousands), so a disc is recognised by its whole shape, not by one field.
"""
import struct

HEAD, TAIL = b'\x01\x23\x45\x67', b'\x89\xab\xcd\xef'
PAD_LEN = 4096
CAPTURE = 'zzz-exporter-capture-'   # the exporter's capture folders, named zzz-exporter-capture-<time>
# The wire format of one game version. `cmd` are command ids, `f` are field numbers, `x` are XOR constants.
# None where a version has not shown it yet.
SCHEMAS = {
    '3.3': dict(
        name='CNPRODWin3.3.0',
        cmd=dict(inventory=0x06D0, report=0x0203),
        f=dict(list=12, template=1, uid=9, locked=12, level=14, stars=7, marked=5, main=4, subs=8,
               roll=6, base=11, key=15),
        x=dict(uid=1216, stars=7223, level=15335, template=16056, key=11012, base=576, roll=8102)),
    '3.4': dict(
        name='CNPRODWin3.4.0',
        cmd=dict(inventory=0x0538, report=None),
        f=dict(list=8, template=3, uid=9, locked=5, level=4, stars=7, marked=None, main=15, subs=10,
               roll=6, base=15, key=14),
        x=dict(uid=9567, stars=1745, level=12619, template=12444, key=12470, base=3266, roll=14808)),
}
DEFAULT = '3.3'

# The names the plugin first read the wire under. Kept: the listener and the tests use them.
INVENTORY = SCHEMAS[DEFAULT]['cmd']['inventory']   # the whole inventory, server to client, at login
SYNC = SCHEMAS[DEFAULT]['cmd']['report']           # one item's state, client to server
XOR = SCHEMAS[DEFAULT]['x']
# Property ids as the exporter's optimizer_property_key / 1000, spelled the way this plugin spells them
# (cn_export.STAT_KEYS turns the exporter's impact_ and enerRegen_ into these).
PROPERTIES = {11102: 'hp_', 11103: 'hp', 12102: 'atk_', 12103: 'atk', 12202: 'impact', 13102: 'def_', 13103: 'def',
              20103: 'crit_', 21103: 'crit_dmg_', 23103: 'pen_', 23203: 'pen', 30502: 'energyRegen_',
              31203: 'anomProf', 31402: 'anomMas_', 31503: 'physical_dmg_', 31603: 'fire_dmg_', 31703: 'ice_dmg_',
              31803: 'electric_dmg_', 31903: 'ether_dmg_', 32303: 'wind_dmg_'}
RARITY = {4: 'S', 3: 'A', 2: 'B'}


class NotGameMessage(ValueError):
    pass


def varint(data, pos):
    value = shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 70:
            break
    raise ValueError('bad varint')


def fields(data):
    """(field number, wire type, value) in wire order. Bytes values are returned as bytes."""
    pos = 0
    while pos < len(data):
        key, pos = varint(data, pos)
        number, wire = key >> 3, key & 7
        if key == 0 or number == 0:
            raise ValueError('zero key')
        if wire == 0:
            value, pos = varint(data, pos)
        elif wire == 1:
            value, pos = struct.unpack_from('<Q', data, pos)[0], pos + 8
        elif wire == 2:
            length, pos = varint(data, pos)
            value, pos = data[pos:pos + length], pos + length
        elif wire == 5:
            value, pos = struct.unpack_from('<I', data, pos)[0], pos + 4
        else:
            raise ValueError(f'wire type {wire}')
        if pos > len(data):
            raise ValueError('truncated')
        yield number, wire, value


def is_message(data):
    """True when the bytes parse as protobuf end to end (the exporter's scan_protobuf_wire).

    The whole message is walked: a body that starts like protobuf and breaks further on is not protobuf. About a
    tenth of the traffic decrypts to something else, so this is what keeps such bodies out.
    """
    try:
        for _ in fields(data):
            pass
    except (ValueError, IndexError, struct.error):
        return False
    return len(data) > 0


def envelope(data):
    """(command id, encrypted body) of one reassembled message (core.rs parse_game_envelope)."""
    if len(data) < 16 or data[:4] != HEAD or data[-4:] != TAIL:
        raise NotGameMessage('not a game message')
    cmd_id, meta_len, body_len = struct.unpack_from('>HHI', data, 4)
    if len(data) != 16 + meta_len + body_len:
        raise NotGameMessage('envelope length does not add up')
    return cmd_id, data[12 + meta_len:12 + meta_len + body_len]


def decrypt(body, pad):
    """The exporter's rule: body[i] XOR pad[i % 4096], the pad starting at its first byte for every message."""
    return bytes(b ^ pad[i % PAD_LEN] for i, b in enumerate(body))


def _property(record, s):
    key = base = rolls = None
    for number, wire, value in fields(record):
        if wire == 0 and number == s['f']['key']:
            key = value ^ s['x']['key']
        elif wire == 0 and number == s['f']['base']:
            base = value ^ s['x']['base']
        elif wire == 0 and number == s['f']['roll']:
            rolls = value ^ s['x']['roll']
    if key is None:
        raise ValueError('property without a key')
    return dict(key=PROPERTIES.get(key, f'prop{key}'), keyId=key, base=base, rolls=rolls)


def disc(record, schema=DEFAULT):
    """One drive-disc record, or None when the bytes are not a drive-disc record.

    Returns the game UID, the template id (which fixes set, rarity and slot), level, lock, discard mark and the
    properties with their base values and roll counts: what the game itself keeps, before any naming.
    """
    s = SCHEMAS[schema] if isinstance(schema, str) else schema
    f, x = s['f'], s['x']
    template = uid = level = stars = None
    locked = False
    marked = None
    main, subs = None, []
    try:
        for number, wire, value in fields(record):
            if wire == 0:
                if number == f['template']:
                    template = value ^ x['template']
                elif number == f['uid']:
                    uid = value ^ x['uid']
                elif number == f['level']:
                    level = value ^ x['level']
                elif number == f['stars']:
                    stars = value ^ x['stars']
                elif number == f['locked']:
                    locked = True
                elif f['marked'] is not None and number == f['marked']:
                    marked = bool(value)
            elif number == f['main']:
                main = _property(value, s)
            elif number == f['subs']:
                subs.append(_property(value, s))
    except (ValueError, IndexError, struct.error):
        return None
    # A drive-disc template id is 3xxxx: the suit in units of 100, the rarity in the tens, the slot in the units.
    if not (template is not None and uid is not None and main is not None and 31000 <= template < 35000
            and template % 100 // 10 in RARITY and 1 <= template % 10 <= 6 and 0 < uid < 2**32):
        return None
    return dict(uid=uid, template=template, suit=template // 100 * 100, rarity=RARITY[template % 100 // 10],
                slot=template % 10, level=level or 0, stars=stars or 0, locked=locked,
                marked=marked if marked is not None else False, main=main, subs=subs)


def inventory(plain, schema=DEFAULT):
    """Every drive disc of a decrypted whole-inventory message."""
    s = SCHEMAS[schema] if isinstance(schema, str) else schema
    found = []
    for number, wire, value in fields(plain):
        if number == s['f']['list'] and wire == 2:
            one = disc(value, s)
            if one:
                found.append(one)
    return found


def changes(cmd_id, plain, schema=DEFAULT):
    """The drive discs a decrypted message reports the state of. [] for any other kind of message."""
    s = SCHEMAS[schema] if isinstance(schema, str) else schema
    if s['cmd']['report'] is None or cmd_id != s['cmd']['report'] or not is_message(plain):
        return []
    found = []
    for number, wire, value in fields(plain):
        if wire != 2:
            continue
        try:
            for inner_number, inner_wire, inner in fields(value):
                if inner_wire == 2 and inner_number == 6:
                    one = disc(inner, s)
                    if one:
                        found.append(one)
        except (ValueError, IndexError, struct.error):
            continue
    return found


def sniff(plain):
    """Which schema a decrypted whole-inventory message is written in, judged by its shape alone.

    Tries every schema and keeps the one under which the message is a list of drive-disc records: one top-level
    field repeated, and each of its values a disc. A message of another game version, or not an inventory at all,
    gives None. So a new version is recognised as soon as its schema is added, whatever its command id is.
    """
    best = None
    for name, s in SCHEMAS.items():
        try:
            items = list(fields(plain))
            list_field = s['f']['list']
            # A whole inventory is one field repeated many times (the message may carry a few other fields too).
            records = [value for number, wire, value in items if number == list_field and wire == 2]
            if len(records) < 20:
                continue
            discs = [disc(r, s) for r in records]
        except (ValueError, IndexError, struct.error):
            continue
        if all(discs) and (best is None or len(discs) > best[1]):
            best = (name, len(discs))
    return best[0] if best else None
