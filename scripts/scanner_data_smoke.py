"""The game's data for the installed scanner (scanner_data wiring game_data into the vendored Scanner OCR component,
scanner_ocr) and the avatars table and portraits game_data keeps for it.

No network and no game. What must hold:

  1. a store with round portraits gives an avatars table; one without (or a file an older release wrote) still
     names everything, avatars() is {} and the next automatic download is due at once
  2. the scanner's suit dictionary: a suit it lacks is added under the key game_data files it under, a suit the
     store names otherwise gets the store's name and keeps its key, the rest is the same object; without game data
     the dictionary is left as installed; the installed dictionary is never written to
  3. portraits: a store portrait is used for an agent the installed set lacks only after the reference copies
     agree with the installed ones; it is never put into the scanner's own matcher; without one (old file, not
     downloaded yet, the store serving other pictures, one too like another agent) that agent stays unknown and
     every installed agent reads as before
  4. downloads: only missing portraits, PNG only, at most PORTRAIT_BATCH per run, in the background, not again
     within RETRY after a failure
  5. with the installed scanner (--home <OneDragon>): its real TranslationService and parser turn the title of a
     suit its dictionary lacks into the key, and its real AgentIconMatcher maps installed portraits as before

    python scripts/scanner_data_smoke.py <repo> [--home <OneDragon install>]
"""
import importlib
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
repo = Path(sys.argv[1])
home = Path(sys.argv[sys.argv.index('--home') + 1]) if '--home' in sys.argv else None
sys.path.insert(0, str(repo))
from drive_disc_manager import game_data, maintenance, scanner_data
from drive_disc_manager.scanner_ocr import data as ocr_data, owner

PASSED = 0


def check(name, condition, detail=''):
    global PASSED
    if not condition:
        raise AssertionError(f'{name} {detail}')
    PASSED += 1
    print(f'PASS {name}')


# ---- the store, in its real shape (measured 2026-12-07): avatars carry CircleIcon "/ui/zzz/IconRoleCircle<n>.png"
SUITS = [(31000, 'Woodpecker Electro', '啄木鸟电音'), (32700, 'Branch & Blade Song', '折枝剑歌'),
         (33700, 'Bunny in Wonderland', '雪兔梦游仙境 '), (34900, 'Brand New Suit', '崭新套装')]
AGENTS = [(1011, 'Anby', '安比', 1), (1041, 'Soldier 11', '「11号」', 5), (1111, 'Anton', '安东', 15),
          (1531, 'Starlight - Billy', '星徽·比利', 62), (1661, 'Robin', '知更鸟', 1661)]


def store(circles=True):
    zh, en = {}, {}
    equipments = {'Suits': {}}
    for sid, english, chinese in SUITS:
        key = f'EquipmentSuit_{sid}_name'
        equipments['Suits'][str(sid)] = {'Name': key}
        zh[key], en[key] = chinese, english
    properties = {'32303': {'Name': 'wind'}}
    zh['wind'], en['wind'] = '风属性伤害加成', 'Wind DMG Bonus'
    avatars = {}
    for aid, english, chinese, circle in AGENTS:
        key = f'Avatar_{aid}'
        avatars[str(aid)] = {'Name': key, **({'CircleIcon': f'/ui/zzz/IconRoleCircle{circle:02d}.png'} if circles else {})}
        zh[key], en[key] = chinese, english
    return equipments, properties, avatars, {'zh-cn': zh, 'en': en}


def portrait(seed):
    """A round portrait of 142 px that no other seed's looks like."""
    blocks = np.random.default_rng(seed).integers(0, 256, (6, 6, 3), dtype=np.uint8)
    return cv2.resize(blocks, (142, 142), interpolation=cv2.INTER_CUBIC)


def detail_with(face):
    """A 501×430 warehouse detail with a slot badge and `face` (RGB, any size) as the wearer badge."""
    detail = np.full((501, 430, 3), 30, np.uint8)
    detail[54:85, 8:40] = np.where((np.indices((31, 32)).sum(axis=0) // 4 % 2)[:, :, None], 220, 20)
    detail[54:85, 54:85] = cv2.resize(face, (31, 31), interpolation=cv2.INTER_AREA)
    return detail


class Matcher:
    """The installed AgentIconMatcher's two members the readers use: icon_cache and its icon -> agent table."""
    def __init__(self, icons):
        self.icon_cache = {f'IconRoleCircle{n:02d}.webp': portrait(n) for n in icons}
        self.translation_dict = {'character': {str(aid): {'code': code, 'icon': f'IconRole{n:02d}'}
                                               for aid, code, _, n in AGENTS if n in icons}}

    def _find_agent_key_by_icon(self, icon):
        return next((c['code'] for c in self.translation_dict['character'].values() if c['icon'] == icon), None)


INSTALLED = {'equipment': {'31000': {'EN': {'name': 'Woodpecker Electro'}, 'CHS': {'name': '啄木鸟电音', 'desc2': '暴击率+8%'}},
                           '32700': {'EN': {'name': 'Branch & Blade Song'}, 'CHS': {'name': '折枝剑歌'}},
                           '33700': {'EN': {'name': 'Bunny in Wonderland'}, 'CHS': {'name': '雪兔梦游'}}},
             'character': {}, 'weapon': {}}


class Service:
    """The installed TranslationService's one member the parser translates with."""
    def __init__(self, table):
        self.translation_dict = table


def scanner(matcher, table):
    service = Service(table)
    return SimpleNamespace(drive_disk_scanner=SimpleNamespace(parser=SimpleNamespace(translation_service=service, icon_matcher=matcher)))


def write_portrait(reader, n, image):
    folder = reader/game_data.PORTRAITS
    folder.mkdir(exist_ok=True)
    cv2.imencode('.png', cv2.cvtColor(image, cv2.COLOR_RGB2BGR))[1].tofile(str(folder/f'IconRoleCircle{n:02d}.png'))


asked = []
game_data.fetch_portraits_later = lambda circles: asked.append(list(circles)) or True

with tempfile.TemporaryDirectory() as tmp:
    account = Path(tmp)/'plugin_data'/'drive_disc_manager'/'1'
    account.mkdir(parents=True)
    reader = account.parent/'_reader'
    reader.mkdir()
    game_data.attach(account)
    old_matcher = Matcher([1, 5, 15])

    # 1. the avatars table, and a file an older release wrote
    data = game_data.build(*store())
    check('1 the avatars table holds each agent\'s English name, Chinese name and round portrait',
          data['avatars']['1661'] == dict(en='Robin', name='知更鸟', circle='IconRoleCircle1661')
          and data['avatars']['1011']['circle'] == 'IconRoleCircle01', data['avatars'])
    check('1 a store without round portraits still builds, with no avatars', game_data.build(*store(circles=False))['avatars'] == {})
    old = {key: value for key, value in data.items() if key != 'avatars'}
    (reader/game_data.FILE).write_text(json.dumps(dict(old, updated=time.time()), ensure_ascii=False), encoding='utf-8')
    check('1 an older file still names suits and agents', game_data.set_name(34900) == '崭新套装' and game_data.agent_name('Robin') == '知更鸟')
    check('1 ...has no avatars', game_data.avatars() == {})
    started = []
    game_data.sync = lambda: started.append(1)
    check('1 ...and the automatic download is due at once for it', game_data.sync_later(if_stale=True) is True)
    for _ in range(50):
        if game_data._refreshing.acquire(blocking=False):
            game_data._refreshing.release()
            break
        time.sleep(.02)
    check('1 ...and ran', started == [1])

    # with an older file: the dictionary gets the store's suits, the portraits stay the installed ones
    installed_json = json.dumps(INSTALLED, ensure_ascii=False, sort_keys=True)
    old_scanner = scanner(old_matcher, INSTALLED)
    scanner_data.prepare(old_scanner)
    check('3 an older file: no portrait is asked for and only the installed ones are used',
          not asked and [k for k, _ in ocr_data.owner_templates(old_matcher).items] == ['Anby', 'Soldier 11', 'Anton'])
    check('3 an older file: an installed agent reads as before',
          owner.read_owner(detail_with(portrait(15)), old_matcher) == ('worn', 'Anton'))

    (reader/game_data.FILE).write_text(json.dumps(dict(data, updated=time.time()), ensure_ascii=False), encoding='utf-8')
    check('1 a new file has the avatars, and makes the next automatic call wait a day',
          len(game_data.avatars()) == 5 and game_data.sync_later(if_stale=True) is False)

    # 2. the scanner's suit dictionary
    table = ocr_data.translations(INSTALLED, game_data)
    check('2 a suit the dictionary lacks is added under its key',
          table['equipment']['34900'] == {'EN': {'name': game_data.suit_spelling(34900)}, 'CHS': {'name': '崭新套装'}}
          and ' ' not in game_data.suit_spelling(34900))
    check('2 a suit the store names otherwise gets the store\'s name and keeps its English name',
          table['equipment']['33700'] == {'EN': {'name': 'Bunny in Wonderland'}, 'CHS': {'name': '雪兔梦游仙境'}})
    check('2 the rest is the very same entry', table['equipment']['31000'] is INSTALLED['equipment']['31000']
          and table['character'] is INSTALLED['character'])
    check('2 the installed dictionary is not written to', json.dumps(INSTALLED, ensure_ascii=False, sort_keys=True) == installed_json)
    check('2 a dictionary that already has every suit is returned as it is', ocr_data.translations(table, game_data) is table)
    service = old_scanner.drive_disk_scanner.parser.translation_service
    scanner_data.prepare(old_scanner)
    extended = service.translation_dict
    scanner_data.prepare(old_scanner)
    check('2 prepare extends once and keeps it', extended is service.translation_dict and '34900' in extended['equipment'])
    service.translation_dict = INSTALLED                      # the scanner reloaded its dictionary
    scanner_data.prepare(old_scanner)
    check('2 a dictionary the scanner reloaded is extended again', service.translation_dict is not INSTALLED
          and service.translation_dict['equipment']['34900']['CHS']['name'] == '崭新套装')
    game_data.attach(Path(tmp)/'elsewhere'/'1')
    check('2 without game data the dictionary is left as installed', ocr_data.translations(INSTALLED, game_data) is INSTALLED)
    game_data.attach(account)

    # 3. portraits. Installed: Anby, Soldier 11, Anton. The store adds Starlight Billy (62) and Robin (1661).
    matcher = Matcher([1, 5, 15])
    cache_before = dict(matcher.icon_cache)
    asked.clear()
    scanner_data.prepare(scanner(matcher, INSTALLED))
    check('3 the references and the missing agents are asked for, nothing else',
          asked == [['IconRoleCircle01', 'IconRoleCircle05', 'IconRoleCircle62', 'IconRoleCircle1661']], asked)
    check('3 not downloaded yet: a new agent stays unknown', owner.read_owner(detail_with(portrait(1661)), matcher)[0] == 'unknown')
    write_portrait(reader, 62, portrait(62))
    write_portrait(reader, 1661, portrait(1661))
    scanner_data.prepare(scanner(matcher, INSTALLED))
    check('3 no reference downloaded: the store\'s portraits are not used', len(ocr_data.owner_templates(matcher).items) == 3
          and owner.read_owner(detail_with(portrait(1661)), matcher)[0] == 'unknown')
    write_portrait(reader, 1, portrait(101))                 # the store serves other pictures than the scanner ships
    write_portrait(reader, 5, portrait(5))
    scanner_data.prepare(scanner(matcher, INSTALLED))
    check('3 a reference that disagrees: the store\'s portraits are not used',
          owner.read_owner(detail_with(portrait(1661)), matcher)[0] == 'unknown')
    write_portrait(reader, 1, portrait(1))
    asked.clear()
    scanner_data.prepare(scanner(matcher, INSTALLED))
    check('3 everything downloaded: nothing more is asked for', asked == [], asked)
    check('3 verified: a new agent is read by its store name', owner.read_owner(detail_with(portrait(1661)), matcher) == ('worn', 'Robin')
          and owner.read_owner(detail_with(portrait(62)), matcher) == ('worn', 'Starlight - Billy'))
    check('3 verified: an installed agent reads as before', owner.read_owner(detail_with(portrait(15)), matcher) == ('worn', 'Anton')
          and owner.read_owner(detail_with(portrait(1)), matcher) == ('worn', 'Anby'))
    check('3 a badge like no portrait stays unknown', owner.read_owner(detail_with(portrait(999)), matcher)[0] == 'unknown')
    check('3 an empty badge is still the bag', owner.read_owner(detail_with(np.full((31, 31, 3), 30, np.uint8)), matcher) == ('bag', ''))
    check('3 the scanner\'s own matcher is untouched', matcher.icon_cache == cache_before
          and all(matcher.icon_cache[k] is v for k, v in cache_before.items()))
    write_portrait(reader, 62, portrait(15))                 # the store's picture for a new agent looks like Anton
    scanner_data.prepare(scanner(matcher, INSTALLED))
    keys = [k for k, _ in ocr_data.owner_templates(matcher).items]
    check('3 a store portrait too like another agent\'s is not used, and that agent still reads as before',
          'Starlight - Billy' not in keys and 'Robin' in keys
          and owner.read_owner(detail_with(portrait(15)), matcher) == ('worn', 'Anton'), keys)
    write_portrait(reader, 62, portrait(62))
    twin = Matcher([1, 5, 15])
    twin.translation_dict['character']['1661'] = {'code': 'Robin', 'icon': 'IconRole70'}
    twin.icon_cache['IconRoleCircle70.webp'] = portrait(70)   # the scanner has Robin under another picture
    scanner_data.prepare(scanner(twin, INSTALLED))
    check('3 an agent the scanner already has a portrait of gets no second one',
          [k for k, _ in ocr_data.owner_templates(twin).items].count('Robin') == 1)

    # 4. downloads
    importlib.reload(game_data)
    game_data.attach(account)
    (reader/game_data.FILE).write_text(json.dumps(dict(data, updated=time.time()), ensure_ascii=False), encoding='utf-8')
    png = cv2.imencode('.png', portrait(7))[1].tobytes()
    urls, limits = [], set()

    def fetch(url, maximum):
        urls.append(url)
        limits.add(maximum)
        return b'<html>' if 'IconRoleCircle66' in url else png
    maintenance.fetch = fetch
    check('4 only missing portraits are fetched', game_data.fetch_portraits(['IconRoleCircle01', 'IconRoleCircle07', '../x', 'IconRoleCircle07']) == 1
          and urls == [game_data.PORTRAIT_STORE + 'IconRoleCircle07.png'], urls)
    check('4 ...into the reader folder, with the portrait size limit', game_data.portrait('IconRoleCircle07').read_bytes() == png
          and limits == {game_data.PORTRAIT_LIMIT})
    try:
        game_data.fetch_portraits(['IconRoleCircle66'])
    except ValueError:
        check('4 something that is not a PNG is refused and not written', game_data.portrait('IconRoleCircle66') is None)
    else:
        raise AssertionError('not a PNG was written')
    urls.clear()
    check('4 at most PORTRAIT_BATCH per run', game_data.fetch_portraits([f'IconRoleCircle{n}' for n in range(200, 260)]) == game_data.PORTRAIT_BATCH
          and len(urls) == game_data.PORTRAIT_BATCH)
    maintenance.fetch = lambda url, maximum: (_ for _ in ()).throw(ValueError('offline'))   # noqa: E731
    began = time.monotonic()
    check('4 in the background, returning at once', game_data.fetch_portraits_later(['IconRoleCircle300']) is True and time.monotonic() - began < 1)
    for _ in range(50):
        if game_data._portraits_failed_at is not None:
            break
        time.sleep(.02)
    check('4 a failure is kept quiet and not retried within RETRY', game_data._portraits_failed_at is not None
          and game_data.fetch_portraits_later(['IconRoleCircle300']) is False)
    check('4 nothing is started when every portrait is here', game_data.fetch_portraits_later(['IconRoleCircle07']) is False)
    game_data.attach(Path(tmp)/'elsewhere'/'1')


# 5. with the installed scanner
if home is None:
    print('SKIP 5 no --home: the installed scanner is not checked')
else:
    sys.path[:0] = [str(home/'src'), str(home/'plugins')]
    from inventory_scan.parser.drive_disk_parser import DriveDiskParser
    from inventory_scan.translation.translation_service import TranslationService
    from inventory_scan.utils.agent_icon_matcher import AgentIconMatcher
    with tempfile.TemporaryDirectory() as tmp:
        account = Path(tmp)/'1'
        account.mkdir()
        (Path(tmp)/'_reader').mkdir()
        game_data.attach(account)
        (Path(tmp)/'_reader'/game_data.FILE).write_text(json.dumps(dict(data, updated=time.time()), ensure_ascii=False), encoding='utf-8')
        service = TranslationService.__new__(TranslationService)
        service.__dict__.update(name_to_code_override={}, special_name_mapping={},
                                translation_dict=json.loads((home/'plugins/inventory_scan/assets/wiki_data/zzz_translation.json').read_text('utf-8')))
        parser = DriveDiskParser.__new__(DriveDiskParser)
        parser.translation_service = service
        matcher = AgentIconMatcher.__new__(AgentIconMatcher)
        matcher.icon_dir = str(home/'plugins/inventory_scan/assets/wiki_data/icons')
        matcher.icon_cache, matcher.translation_dict = {}, service.translation_dict
        matcher._load_icons()
        parser.icon_matcher = matcher
        before = parser._parse_set_name(['崭新套装 [2]'])
        scanner_data.prepare(SimpleNamespace(drive_disk_scanner=SimpleNamespace(parser=parser)))
        check('5 the installed parser turns a suit its dictionary lacks into the key',
              before == '崭新套装' and parser._parse_set_name(['崭新套装 [2]']) == game_data.suit_spelling(34900))
        check('5 ...and a suit it has as before', parser._parse_set_name(['啄木鸟电音 [1]']) == 'WoodpeckerElectro')
        keys = [k for k, _ in ocr_data.owner_templates(matcher).items]
        check('5 the installed matcher\'s portraits keep their agents', len(keys) == len(matcher.icon_cache) and 'Anton' in keys, keys)

print(f'PASS scanner data ({PASSED} checks)')
