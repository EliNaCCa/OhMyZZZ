"""Decode drive discs out of the game's traffic. Pure: works on captured messages, touches nothing.

Read off the exporter's source (core.rs, schema CNPRODWin3.3.0) and then confirmed against traffic captured on a
live CN client on 2026-11-30, where one disc (game UID 17453) was upgraded from +0 to +1 and marked for discard:

  * every number on the wire is the real value XOR a constant (XOR below)
  * the whole inventory arrives at login in command 0x06D0: one record per disc, each a top-level field 12
  * afterwards the client reports one disc's whole record in command 0x0203 under field 3 -> field 6, at the
    moment the disc is upgraded, marked or unmarked, or merely opened in the warehouse
  * in a record: 1 template id, 4 main property, 8 sub properties (repeated), 9 game UID, 12 locked,
    14 level, 7 upgrade stars; a property is {15 key, 11 base value, 6 roll count}
  * a field that is absent means its default: a +0 disc has no 14, an unlocked disc no 12
  * field 5 = 1 appeared on the disc exactly when it was marked for discard, and in no record of the login
    inventory, where no disc was marked. The exporter leaves this field unread (marked_field: None).

Other traffic nests a field 9 too (a status report every ten minutes, with field numbers in the thousands), so
a disc is recognised by its whole shape, not by one field.
"""
import struct

HEAD, TAIL = b'\x01\x23\x45\x67', b'\x89\xab\xcd\xef'
PAD_LEN = 4096
CAPTURE = 'zzz-exporter-capture-'   # the exporter's capture folders, named zzz-exporter-capture-<time>
INVENTORY = 0x06D0            # the whole inventory, server to client, at login
SYNC = 0x0203                 # one item's state, client to server
XOR = dict(uid=1216, star=7223, level=15335, item_id=16056, prop_key=11012, prop_base=576, prop_count=8102)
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


def _property(record):
    key = base = rolls = None
    for number, wire, value in fields(record):
        if wire == 0 and number == 15:
            key = value ^ XOR['prop_key']
        elif wire == 0 and number == 11:
            base = value ^ XOR['prop_base']
        elif wire == 0 and number == 6:
            rolls = value ^ XOR['prop_count']
    if key is None:
        raise ValueError('property without a key')
    return dict(key=PROPERTIES.get(key, f'prop{key}'), keyId=key, base=base, rolls=rolls)


def disc(record):
    """One drive-disc record, or None when the bytes are not a drive-disc record.

    Returns the game UID, the template id (which fixes set, rarity and slot), level, lock, discard mark and the
    properties with their base values and roll counts: what the game itself keeps, before any naming.
    """
    template = uid = level = stars = None
    locked = False
    marked = None
    main, subs = None, []
    try:
        for number, wire, value in fields(record):
            if wire == 0:
                if number == 1:
                    template = value ^ XOR['item_id']
                elif number == 9:
                    uid = value ^ XOR['uid']
                elif number == 14:
                    level = value ^ XOR['level']
                elif number == 7:
                    stars = value ^ XOR['star']
                elif number == 12:
                    locked = True
                elif number == 5:
                    marked = bool(value)
            elif number == 4:
                main = _property(value)
            elif number == 8:
                subs.append(_property(value))
    except (ValueError, IndexError, struct.error):
        return None
    # A drive-disc template id is 3xxxx: the suit in units of 100, the rarity in the tens, the slot in the units.
    if not (template is not None and uid is not None and main is not None and 31000 <= template < 35000
            and template % 100 // 10 in RARITY and 1 <= template % 10 <= 6 and 0 < uid < 2**32):
        return None
    return dict(uid=uid, template=template, suit=template // 100 * 100, rarity=RARITY[template % 100 // 10],
                slot=template % 10, level=level or 0, stars=stars or 0, locked=locked,
                marked=marked if marked is not None else False, main=main, subs=subs)


def inventory(plain):
    """Every drive disc of a decrypted whole-inventory message."""
    found = []
    for number, wire, value in fields(plain):
        if number == 12 and wire == 2:
            one = disc(value)
            if one:
                found.append(one)
    return found


def changes(cmd_id, plain):
    """The drive discs a decrypted message reports the state of. [] for any other kind of message."""
    if cmd_id != SYNC or not is_message(plain):
        return []
    found = []
    for number, wire, value in fields(plain):
        if wire != 2:
            continue
        try:
            for inner_number, inner_wire, inner in fields(value):
                if inner_wire == 2 and inner_number == 6:
                    one = disc(inner)
                    if one:
                        found.append(one)
        except (ValueError, IndexError, struct.error):
            continue
    return found
