"""Turn the exporter's decoded equip.json into this plugin's own inventory.

zzz-drive-exporter v0.2.1 decodes the login response correctly, but its own export is fragile: it gives up
on the whole export as soon as one set is missing from the set table it was built with, and it reports
that only in a console window that closes with it. The disc data does not depend on that table, so the
plugin reads the decoded result itself. Field rules follow the exporter's build_zood; the suit a disc belongs
to is keyed the way the published rules spell it, which is game_data's business (game_data.spellings).
"""
import json
import re
from datetime import datetime

from . import game_data
from .cn_wire import PROPERTIES


EQUIP_NAME = 'equip.json'
CAPTURE_PREFIX = 'zzz-exporter-capture-'
RARITY = {4: 'S', 3: 'A', 2: 'B'}
# The set of a disc whose suit this plugin does not know yet. The scanner uses the same name when it cannot read
# a set, and the planner already sets such discs aside for review.
UNKNOWN_SET = 'Unknown'


def property_key(prop):
    """The plugin's spelling for a numeric game property, retaining one the decoder does not know yet."""
    key = prop['key']
    if type(key) is not int or key <= 0:
        raise KeyError('key')
    return PROPERTIES.get(key, f'prop{key}')


def read_equip(path):
    """The decoded discs of one capture, checked the way the exporter checks its own decode."""
    with open(path, 'rb') as stream:
        data = json.loads(stream.read(64_000_001).decode('utf-8'))
    if (not isinstance(data, dict) or not isinstance(data.get('equip_list'), list) or not data['equip_list']
            or type(data.get('equip_count')) is not int or data['equip_count'] != len(data['equip_list'])):
        raise ValueError('读取器解出的库存不完整')
    return data


def to_zood(data):
    """equip.json in the ZOOD v1 shape. cn_export.normalize then applies the plugin's own checks.

    The game's discard mark is only passed on when the record says it read it (`marked_known`): the exporter
    leaves that field unread and writes a placeholder, which must not pass for "not marked". A record that
    knows the mark is written with markKnown and its trash.

    Every valid numeric suit id is kept as `suitId`, whether the suit is known or not. An unknown suit uses
    UNKNOWN_SET, and an unknown numeric property uses its stable `prop<id>` alias; the planner sets such a disc
    aside for review and leaves it alone. Refusing the whole inventory over one new suit or property would put
    every disc of the account beyond reach.
    """
    discs, seen = [], set()
    suits = game_data.spellings()
    for record in data['equip_list']:
        uid = record.get('uid')
        if type(uid) is not int or not 0 < uid < 2**64 or uid in seen:
            raise ValueError('读取器解出的驱动盘编号无效或重复')
        seen.add(uid)
        # A record that read the game's discard mark says so; the exporter's leaves it unread.
        marked = (dict(markKnown=True, trash=record.get('marked') is True) if record.get('marked_known') is True
                  else dict(trash=False))
        suit_id = record.get('suit_id')
        set_key = suits.get(suit_id, UNKNOWN_SET)
        identity = dict(suitId=str(suit_id)) if type(suit_id) is int and suit_id > 0 else {}
        try:
            discs.append(dict(id=str(uid), setKey=set_key, rarity=RARITY[record['rarity']], slotKey=str(record['slot']),
                              level=record['level'], mainStatKey=property_key(record['main_property']),
                              lock=record.get('lock') is True, location='', **marked, **identity,
                              substats=[dict(key=property_key(sub), upgrades=sub['count'])
                                        for sub in record['sub_properties']]))
        except (KeyError, TypeError) as exc:
            raise ValueError(f'读取器解出的驱动盘 {uid} 缺少属性（{exc}）') from exc
    return dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=discs)


def captures(root):
    """Capture folders under this account, newest first."""
    folder = root/'cn-captures'
    if not folder.is_dir():
        return []
    return sorted((path for path in folder.iterdir() if path.is_dir() and path.name.startswith(CAPTURE_PREFIX)),
                  key=lambda path: path.name, reverse=True)


CAPTURE_NAME = re.compile(r'zzz-exporter-capture-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-(\d{3})')


def started_at(capture):
    """When the exporter started this capture, from the time it puts in the folder name (local clock)."""
    match = CAPTURE_NAME.fullmatch(capture.name)
    if not match:
        return None
    year, month, day, hour, minute, second, millis = map(int, match.groups())
    try:
        return datetime(year, month, day, hour, minute, second, millis*1000).timestamp()
    except ValueError:
        return None


def complete(capture, since):
    """True when the exporter's own summary says this capture, started since `since`, holds the whole response."""
    if (began := started_at(capture)) is None or began < since - 1:
        return False
    try:
        return 'Target complete: true' in (capture/'extracted'/'summary.txt').read_text('ascii')
    except (OSError, UnicodeDecodeError):
        return False


def decode_of(capture):
    """The capture's equip.json when it is a complete decode, else None."""
    equip = capture/'extracted'/'commands'/EQUIP_NAME
    try:
        read_equip(equip)
    except (ValueError, OSError):
        return None
    return equip


def latest(root, since):
    """What this run's newest complete capture offers: ('decoded', equip.json) or ('replay', capture).

    The newest complete capture alone decides, so a capture from an earlier login in the same run is never
    taken for the latest one. None when no capture of this run is complete.
    """
    for capture in captures(root):
        if not complete(capture, since):
            continue
        return ('decoded', equip) if (equip := decode_of(capture)) else ('replay', capture)
    return None


def replay(exe, capture):
    """The exporter's own offline replay: decode a capture that ended before it was decoded."""
    import subprocess
    equip = capture/'extracted'/'commands'/EQUIP_NAME
    # A decode the exporter was still writing when it ended must not pass for what the replay produced.
    equip.unlink(missing_ok=True)
    done = subprocess.run([str(exe), '--from-capture', str(capture), '--capture-root', str(capture.parent)],
                          input=b'', capture_output=True, timeout=180)
    try:
        read_equip(equip)
    except (ValueError, OSError) as exc:
        tail = (done.stderr or done.stdout or b'').decode('utf-8', 'replace').strip()[-300:]
        raise ValueError('读取器没有解出这次登录的库存' + (f' · {tail}' if tail else '')) from exc
    return equip
