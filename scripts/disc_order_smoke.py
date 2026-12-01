"""Order numbers for the warehouse: a disc's number is its place, 1 the newest, by game UID. Checked against a
whole-warehouse scan with a time gap, and against places seen in the game.

The game shows the warehouse newest first and the r-th scanned row is the disc with the r-th largest game UID
among those that existed at scan time. Discs farmed since the scan sit in front of them. Every row is checked
against its disc, so a disc dismantled since the scan, which moves every later seat, is seen and said.

The discs are six real ones of a CN account (2026-11-30) by set, slot, level, main stat and sub-stats, among
them two discs with identical stats and three with identical stats: under an earlier rule, which only bound a
disc whose stats were unique, those could never be told apart. Game UIDs are small made-up numbers that keep the
real order. Needs neither OneDragon nor the exporter, so it runs in CI.
"""
import copy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import disc_order
from drive_disc_manager.store import read, save


# uid, set, slot, level, main, [(sub-stat, rolls)]. Newest scanned disc first, as the warehouse showed them.
SCANNED = [(307, 'MoonlightLullaby', '6', 0, 'def_', [('crit_dmg_', 1), ('def', 1), ('hp_', 1)]),
           (306, 'MoonlightLullaby', '1', 0, 'hp', [('anomProf', 1), ('crit_', 1), ('def', 1)]),   # same stats as 303
           (305, "Phaethon'sMelody", '1', 0, 'hp', [('anomProf', 1), ('atk_', 1), ('crit_', 1)]),   # same as 302 and 301
           (304, 'MoonlightLullaby', '4', 0, 'crit_', [('atk_', 1), ('def_', 1), ('hp_', 1)]),       # upgraded after the scan
           (303, 'MoonlightLullaby', '1', 0, 'hp', [('anomProf', 1), ('crit_', 1), ('def', 1)]),
           (302, "Phaethon'sMelody", '1', 0, 'hp', [('anomProf', 1), ('atk_', 1), ('crit_', 1)]),
           (301, "Phaethon'sMelody", '1', 0, 'hp', [('anomProf', 1), ('atk_', 1), ('crit_', 1)])]
FARMED = [(310, 'MoonlightLullaby', '2', 0, 'atk', [('def', 1), ('def_', 1), ('pen', 1)]),
          (309, "Dawn'sBloom", '6', 0, 'def_', [('anomProf', 1), ('atk_', 1), ('def', 1), ('hp', 1)]),
          (308, 'MoonlightLullaby', '2', 0, 'atk', [('anomProf', 1), ('atk_', 1), ('hp_', 1)])]
NAMES = {'MoonlightLullaby': '月光骑士颂', "Phaethon'sMelody": '法厄同之歌', "Dawn'sBloom": '拂晓生花'}


def disc(row):
    uid, name, slot, level, main, subs = row
    return dict(id=str(uid), setKey=name, slotKey=slot, rarity='S', level=level, mainStatKey=main,
                substats=[dict(key=k, upgrades=n) for k, n in subs], location='', ownerState='unknown',
                markState='unknown', lock=False, lockState='unknown')


def inventory(*groups, source='export.json', written=1):
    """A CN inventory snapshot as the plugin stores it: discs, and where and when it was exported."""
    return dict(discs=[disc(row) for group in groups for row in group], exportFile=source, exportWrittenNs=written)


def scan_of(rows):
    """The scan record as the warehouse pass writes it: position -> reading, position 1 the newest."""
    return dict(account='1', total=len(rows), ordered=len(rows), status='complete',
                rows={str(place): disc(row) for place, row in enumerate(rows, 1)})


def numbers(root):
    return {uid: item['number'] for uid, item in read(root/disc_order.FILE)['live'].items()}


def by_place(groups):
    """What the numbers must equal: each disc's place, newest first by UID, over the groups in the warehouse."""
    return {str(row[0]): place for place, row in enumerate(sorted((r for g in groups for r in g), reverse=True), 1)}


with TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    snapshot = inventory(FARMED, SCANNED)
    save(root/disc_order.SCAN, scan_of(SCANNED))

    # 1. A network read numbers the whole warehouse by place, scan or no scan: 1 is the newest disc.
    disc_order.sync(root, snapshot)
    assert numbers(root) == by_place([FARMED, SCANNED]) == {str(u): p for p, u in enumerate([310, 309, 308, 307, 306, 305, 304, 303, 302, 301], 1)}, numbers(root)
    print('PASS a network read numbers all 10 discs by place, newest = 1; no scan needed')

    # 2. The whole-warehouse scan is checked against the inventory, discs farmed since the scan included.
    save(root/disc_order.SCAN, scan_of(SCANNED))
    said = disc_order.bind_scan(root, snapshot, NAMES)
    assert said == '全仓扫描的 7 张都和网络库存对上了', said
    assert read(root/disc_order.FILE)['bound'] == said
    assert numbers(root) == by_place([FARMED, SCANNED])
    print('PASS the scan matches the inventory, 3 discs farmed since it: said so, numbers unchanged')

    # 3. Discs with identical stats are two different places, so two different numbers.
    bound = numbers(root)
    assert (bound['306'], bound['303']) == (5, 8) and (bound['305'], bound['302'], bound['301']) == (6, 9, 10), bound
    print('PASS 2 identical discs and 3 identical discs: 5/8 and 6/9/10, each its own number')

    # 4. A disc upgraded after the scan is still the same disc, and it is said.
    upgraded = copy.deepcopy(snapshot)
    for d in upgraded['discs']:
        if d['id'] == '304':
            d['level'] = 15
            d['substats'] = [dict(key='atk_', upgrades=2), dict(key='def_', upgrades=1), dict(key='hp_', upgrades=1),
                             dict(key='pen', upgrades=2)]
    said = disc_order.bind_scan(root, upgraded, NAMES)
    assert said == '全仓扫描的 7 张都和网络库存对上了，其中 1 张在扫描后被强化过', said
    assert numbers(root) == bound
    print('PASS a disc upgraded after the scan: matched, and reported')

    # 5. A disc dismantled after the scan moved every later seat: the scan no longer matches, which is said,
    #    and the warehouse is still numbered by place (the scan is evidence, not the source of numbers).
    minus = [row for row in SCANNED if row[0] != 305]
    later = inventory(FARMED, minus, written=2)
    said = disc_order.bind_scan(root, later, NAMES)
    assert said.startswith('全仓扫描的第') and '和网络库存对不上' in said and '重新扫描仓库' in said, said
    assert numbers(root) == by_place([FARMED, minus]), numbers(root)
    assert read(root/disc_order.FILE)['bound'] == said
    print('PASS a disc dismantled after the scan: the mismatch is said; numbers follow the new places')

    # 6. A partial scan, or another account's scan, is no evidence: nothing is said.
    save(root/disc_order.SCAN, dict(scan_of(SCANNED), status='partial'))
    assert disc_order.bind_scan(root, later, NAMES) is None
    save(root/disc_order.SCAN, dict(scan_of(SCANNED), account='2'))
    assert disc_order.bind_scan(root, later, NAMES) is None
    print('PASS a partial scan and another account\'s scan: not used, nothing said')

    # 7. Numbers follow the warehouse: when a disc leaves, those behind it move up one.
    save(root/disc_order.SCAN, scan_of(SCANNED))
    gone = [row for row in FARMED + SCANNED if row[0] != 309]
    disc_order.sync(root, dict(snapshot, discs=[disc(r) for r in gone], exportWrittenNs=3))
    now = numbers(root)
    assert now == by_place([gone]) and len(now) == 9, now
    left = [r for r in read(root/disc_order.FILE)['removed'] if r['uid'] == '309']
    assert len(left) == 1 and left[0]['lastRank'] == 2, read(root/disc_order.FILE)['removed']
    assert '309' not in now
    print('PASS 309 left: the 8 discs behind it moved up one number each; 309 is listed with its last place 2')

    # 8. The same inventory read again changes nothing.
    before = read(root/disc_order.FILE)
    disc_order.sync(root, dict(snapshot, discs=[disc(r) for r in gone], exportWrittenNs=3))
    assert read(root/disc_order.FILE) == before
    print('PASS reading the same inventory again leaves the order file as it was')

    # 9. What the game showed is checked against the numbers. Places that agree are silent; one that does not is said.
    disc_order.remember_ranks(root, dict(snapshot, discs=[disc(r) for r in gone], exportWrittenNs=4),
                              {uid: n for uid, n in now.items() if uid in {'307', '306'}})
    assert read(root/disc_order.FILE)['order'] == ''
    disc_order.remember_ranks(root, dict(snapshot, discs=[disc(r) for r in gone], exportWrittenNs=4),
                              {'307': now['307'] + 1, '306': now['306']})
    order = read(root/disc_order.FILE)['order']
    assert '不一致' in order and '1 张' in order, order
    assert numbers(root) == now, 'a place seen in the game must never be written over the numbers'
    print('PASS places seen in the game: agreeing ones silent; a disc one seat off is named in count, numbers untouched')

    # 10. Another export file, with not one disc in common: the old numbers are about other discs.
    other = [(501, 'SoulRock', '1', 0, 'hp', [('atk_', 1)]), (502, 'SoulRock', '2', 0, 'atk', [('def', 1)])]
    disc_order.sync(root, inventory(other, source='elsewhere.json', written=5))
    state = read(root/disc_order.FILE)
    assert numbers(root) == {'502': 1, '501': 2} and state['removed'] == [], (numbers(root), state['removed'])
    print('PASS an export file with other discs: numbered afresh, no leftovers from the previous one')

print('PASS order numbers = places by game UID: scan with a time gap, identical discs, upgrade, dismantle, stability')
