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

The 3.4 report command and the discard mark were measured live the same evening (2026-12-02, 17:56-18:21): with
the exporter capturing, one disc was marked for discard and unmarked (two reports, 59 and 57 bytes), a disc was
upgraded from +0 to +3 (one report, 337 bytes), and another disc was marked and then dismantled. Every report
came on the command 0x0CD3 in the second of the click, with the disc's whole record nested under top-level field
2, inner field 10. The record carried field 12 = 1 when the disc was marked and no field 12 when it was unmarked:
so 12 is the discard mark. The upgrade report read level 3, stars 1, and the fourth sub property it unlocked
(hp_ 300, one roll); the main property's base value did not change (46 before and after: the base is the amount
of ONE roll, the level's bonus is not part of it). The dismantle itself sent no report carrying the disc: that
a disc is gone is seen at the next login, as on 2026-11-30.

Other traffic nests a record-shaped field too (a status report every ten minutes, with field numbers in the
thousands), so a disc is recognised by its whole shape, not by one field.
"""
import json
import struct
from pathlib import Path

HEAD, TAIL = b'\x01\x23\x45\x67', b'\x89\xab\xcd\xef'
PAD_LEN = 4096
CAPTURE = 'zzz-exporter-capture-'   # the exporter's capture folders, named zzz-exporter-capture-<time>
# The tables live in a data file, not here: a new game version is added by dropping a newer copy of that file
# into the shared reader folder, without a new release of the plugin. The copy shipped with the plugin is the
# baseline; a copy in the reader folder adds versions and replaces ones it names. Command ids are written as
# "0x0538" in the file, the way the documents write them.
SCHEMA_FILE = 'wire_schemas.json'
# The copy the plugin downloads from its own repository (cn_live.sync_tables), kept beside the player's own file so
# that the download never overwrites what the player put there by hand.
DOWNLOADED = 'wire_schemas.download.json'
# Where new tables come from: the plugin's own public repository, the file that ships with each release. A table
# committed there is what every player gets.
SCHEMA_URL = 'https://raw.githubusercontent.com/EliNaCCa/OhMyZZZ/drive-disc-manager/drive_disc_manager/assets/wire_schemas.json'
FORMAT = 'ohmyzzz-wire-schemas'
F_KEYS = ('list', 'template', 'uid', 'locked', 'level', 'stars', 'marked', 'main', 'subs', 'roll', 'base', 'key', 'report', 'record')
X_KEYS = ('uid', 'stars', 'level', 'template', 'key', 'base', 'roll')
REQUIRED_F = ('list', 'template', 'uid', 'locked', 'level', 'stars', 'main', 'subs', 'roll', 'base', 'key')
# How a disc report is shaped, for tables written before `report` and `record` were part of it: 3.3 has always
# been read as the record under top-level field 3, inner field 6. For any other version an old table means unknown.
LEGACY_REPORT = {'3.3': dict(report=3, record=6)}


def _load_schema_file(path):
    """{version: table} out of one schema file. A malformed entry names its file and version rather than being skipped."""
    return _load_schema_file_text(Path(path).read_text(encoding='utf-8-sig'), Path(path).name)


def _load_schema_file_text(text, name):
    """{version: table} out of the text of one schema file, checked whole before any of it is used. `name` is what
    an error names: the file's name, or the name of the file a download is going to become."""
    try:
        document = json.loads(text)
    except ValueError as exc:
        # Not JSON at all (an error page in place of the file): say which file, not "Expecting value: line 1".
        raise ValueError(f'{name}: not readable as JSON ({exc})') from exc
    if not isinstance(document, dict) or document.get('format') != FORMAT or not isinstance(document.get('schemas'), dict):
        raise ValueError(f'{name}: not an {FORMAT} file')
    tables = {}
    for version, raw in document['schemas'].items():
        where = f'{name} [{version}]'
        if not isinstance(raw, dict) or not isinstance(raw.get('cmd'), dict) or not isinstance(raw.get('f'), dict) or not isinstance(raw.get('x'), dict):
            raise ValueError(f'{where}: a table needs cmd, f and x')
        command = {}
        for role, value in raw['cmd'].items():
            if value is None:
                command[role] = None
            elif isinstance(value, str) and value.lower().startswith('0x'):
                command[role] = int(value, 16)
            else:
                command[role] = int(value)
        f, x = dict(raw['f']), dict(raw['x'])
        missing = [key for key in REQUIRED_F if f.get(key) is None] + [key for key in X_KEYS if key not in x]
        if missing:
            raise ValueError(f'{where}: missing {", ".join(missing)}')
        for key in ('report', 'record'):
            if key not in f:
                f[key] = LEGACY_REPORT.get(version, {}).get(key)
        if command.get('report') is not None and (f['report'] is None or f['record'] is None):
            # Half a table: a report command with no way to find the disc in the report would read every report as empty.
            raise ValueError(f'{where}: a report command needs the fields the report is shaped by ("report", "record")')
        for key in F_KEYS + X_KEYS:
            if f.get(key) is not None and not isinstance(f.get(key), int):
                raise ValueError(f'{where}: field {key} is not a number')
        tables[version] = dict(name=str(raw.get('name', '')), cmd=command, f={key: f.get(key) for key in F_KEYS}, x={key: x[key] for key in X_KEYS})
    return tables


def load_schemas(extra=None):
    """The tables of every game version this plugin can read.

    The shipped ones first. Then, when `extra` names more schema files or folders holding one (one, or several in
    order): each adds versions and replaces the ones it names, so the LAST one named wins. A folder counts as its
    `wire_schemas.json`. With no `extra` only the shipped tables are read.
    """
    tables = _load_schema_file(SHIPPED)
    for place in (extra,) if isinstance(extra, (str, Path)) else (extra or ()):
        place = Path(place)
        path = place/SCHEMA_FILE if place.is_dir() else place
        if path.is_file():
            tables.update(_load_schema_file(path))
    return tables


# The tables the plugin was released with. A test or a tool points this at another file to stand in for a plugin
# released before some version existed.
SHIPPED = Path(__file__).parent/'assets'/SCHEMA_FILE
SCHEMAS = load_schemas()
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
    """The drive discs a decrypted message reports the state of. [] for any other kind of message.

    The report's shape is the table's: its body is a message under one top-level field (`report`), and the disc's
    record is the field `record` inside that; a report may hold several of them. Measured live on 3.4
    (2026-12-02): a report sent when a disc is marked holds the record and nothing else; one sent when a disc is
    upgraded holds beside the record two short messages of the materials used, and a second top-level field with
    what the upgrade returned. The same command carries the state of other things too (17 messages of it in the
    first second of a login, none with a disc), so the record is still checked by its whole shape, as everywhere.
    """
    s = SCHEMAS[schema] if isinstance(schema, str) else schema
    f = s['f']
    if s['cmd']['report'] is None or f['report'] is None or f['record'] is None or cmd_id != s['cmd']['report'] or not is_message(plain):
        return []
    found = []
    for number, wire, value in fields(plain):
        if number != f['report'] or wire != 2:
            continue
        try:
            for inner_number, inner_wire, inner in fields(value):
                if inner_number == f['record'] and inner_wire == 2:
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
