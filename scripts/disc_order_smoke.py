"""Bind a whole-warehouse acquisition-order scan to the CN inventory: newest first, with a time gap.

The game shows the warehouse newest first and the r-th scanned row is the disc with the r-th largest game UID
among those that existed at scan time. Discs farmed since the scan sit in front of them. Every row is checked
against its disc, so a disc dismantled since the scan, which moves every later seat, binds nothing and says so.

The discs are six real ones of a CN account (2026-11-30) by set, slot, level, main stat and sub-stats, among
them two discs with identical stats and three with identical stats: under the old rule, which only bound a disc
whose stats were unique, those could never be bound. Game UIDs are small made-up numbers that keep the real
order. Needs neither OneDragon nor the exporter, so it runs in CI.
"""
import copy
import json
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


def scan_of(rows):
    """The scan record as the warehouse pass writes it: position -> reading, position 1 the newest."""
    readings = {str(place): disc(row) for place, row in enumerate(rows, 1)}
    return dict(account='1', total=len(rows), ordered=len(rows), status='complete', rows=readings)


def inventory(*groups, source='export.json', written=1):
    """A CN inventory snapshot as the plugin stores it. sync() needs where and when it was exported."""
    return dict(discs=[disc(row) for group in groups for row in group], exportFile=source, exportWrittenNs=written)


def numbers(root):
    return {uid: item['number'] for uid, item in read(root/disc_order.FILE)['live'].items() if 'number' in item}


with TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    snapshot = inventory(FARMED, SCANNED)
    save(root/disc_order.SCAN, scan_of(SCANNED))
    disc_order.sync(root, dict(snapshot, exportFile='x', exportWrittenNs=1))
    assert numbers(root) == {}, 'a fresh account must start without numbers'

    # 1. Three discs were farmed after the scan: every scanned disc is bound, the farmed ones wait for a scan.
    #    Numbers count from the oldest, as on the real account: the newest scanned disc has the largest.
    said = disc_order.bind_scan(root, snapshot, NAMES)
    assert said == '已把扫描到的 7 张接上顺序号', said
    bound = numbers(root)
    assert bound == {str(row[0]): len(SCANNED) - place for place, row in enumerate(SCANNED)}, bound
    assert sorted(bound.values()) == list(range(1, 8)), bound
    assert not {'308', '309', '310'} & set(bound), 'a disc farmed after the scan must not get a number from it'
    print('PASS 3 farmed since the scan: all 7 scanned discs bound to 1..7 (newest = 7); the farmed ones stay unnumbered')

    # 2. Discs with identical stats are told apart by their seats, not left out. SCANNED is newest first, so the
    #    r-th row gets 8 - r: the pair (306, 303) gets (6, 3), the triple (305, 302, 301) gets (5, 2, 1).
    assert (bound['306'], bound['303']) == (6, 3) and (bound['305'], bound['302'], bound['301']) == (5, 2, 1), bound
    print('PASS 2 identical discs and 3 identical discs: each bound to its own number (6/3 and 5/2/1)')

    # 3. Same count on both sides (no disc farmed since): bound all the same.
    save(root/disc_order.FILE, {})
    disc_order.sync(root, dict(inventory(SCANNED), exportFile='x', exportWrittenNs=1))
    assert disc_order.bind_scan(root, inventory(SCANNED), NAMES) == '已把扫描到的 7 张接上顺序号'
    assert numbers(root) == bound, 'the numbers must not depend on how many discs were farmed since'
    print('PASS same count on both sides: the same 7 numbers')

    # 4. One disc was upgraded after the scan (+0 then, +15 now: same three sub-stats, more rolls, one more line).
    save(root/disc_order.FILE, {})
    disc_order.sync(root, dict(snapshot, exportFile='x', exportWrittenNs=1))
    upgraded = copy.deepcopy(snapshot)
    for d in upgraded['discs']:
        if d['id'] == '304':
            d['level'] = 15
            d['substats'] = [dict(key='atk_', upgrades=2), dict(key='def_', upgrades=1), dict(key='hp_', upgrades=1),
                             dict(key='pen', upgrades=2)]
    said = disc_order.bind_scan(root, upgraded, NAMES)
    assert said == '已把扫描到的 7 张接上顺序号，其中 1 张在扫描后被强化过', said
    assert numbers(root) == bound
    print('PASS a disc upgraded after the scan: bound, and reported')

    # 5. A disc dismantled after the scan. The count no longer tells how many discs sit in front of the scan, so
    #    the rows are compared against the wrong seats: nothing is bound, and it asks for a new scan.
    save(root/disc_order.FILE, {})
    disc_order.sync(root, dict(snapshot, exportFile='x', exportWrittenNs=1))
    minus = [row for row in SCANNED if row[0] != 305]            # one of the three identical discs
    gone = disc_order.bind_scan(root, inventory(FARMED, minus), NAMES)
    assert gone.startswith('全仓扫描的第') and '和网络库存对不上' in gone and '没有接上顺序号' in gone and '重新扫描仓库' in gone, gone
    assert numbers(root) == {}, gone
    assert read(root/disc_order.FILE)['bound'] == gone
    print(f'PASS a disc dismantled after the scan: nothing bound; says "{gone[:34]}…" and asks for a new scan')

    # 5b. The same, when the disc that left was one of the farmed ones: then the count is right again
    #     and every scanned row still fits its seat, so the scan is bound.
    save(root/disc_order.FILE, {})
    disc_order.sync(root, dict(inventory(FARMED[:2], SCANNED), exportFile='x', exportWrittenNs=1))
    assert disc_order.bind_scan(root, inventory(FARMED[:2], SCANNED), NAMES) == '已把扫描到的 7 张接上顺序号'
    assert numbers(root) == bound
    print('PASS a disc farmed after the scan was dismantled: the scanned rows still fit, all 7 bound')

    # 6. Fewer discs than the scan saw, and no complete scan at all.
    save(root/disc_order.SCAN, dict(scan_of(SCANNED), status='partial'))
    assert disc_order.bind_scan(root, snapshot, NAMES) is None, 'a partial scan is not bound'
    save(root/disc_order.SCAN, dict(scan_of(SCANNED), account='2'))
    assert disc_order.bind_scan(root, snapshot, NAMES) is None, "another account's scan is not bound"
    print('PASS a partial scan and another account\'s scan: nothing bound, nothing said')

    # 7. Numbers are stable: once bound, a disc keeps its number when discs arrive and leave.
    save(root/disc_order.SCAN, scan_of(SCANNED))
    save(root/disc_order.FILE, {})
    disc_order.sync(root, dict(snapshot, exportFile='x', exportWrittenNs=1))
    assert disc_order.bind_scan(root, snapshot, NAMES).startswith('已把扫描到的 7 张')
    first = numbers(root)
    assert first == bound, first
    later = [row for row in FARMED + SCANNED if row[0] != 306] + [(311, 'SoulRock', '1', 0, 'hp', [('atk_', 1)])]
    # The next network read: the same export file, written again.
    disc_order.sync(root, dict(snapshot, discs=inventory(later)['discs'], exportWrittenNs=2))
    second = numbers(root)
    # The six scanned discs still in the warehouse keep the numbers they were given.
    for uid, number in bound.items():
        if uid != '306':
            assert second.get(uid) == number, (uid, number, second.get(uid))
    state = read(root/disc_order.FILE)
    left = [item for item in state['removed'] if item['uid'] == '306']
    assert len(left) == 1 and left[0]['number'] == bound['306'], state['removed']
    print(f'PASS numbers stay put: 6 scanned discs keep theirs after 1 left and 1 arrived; '
          f'the one that left keeps {left[0]["number"]} in the removed list')

    # 8. The inventory offers fewer discs than the scan saw, with nothing farmed since.
    save(root/disc_order.FILE, {})
    disc_order.sync(root, dict(inventory(SCANNED[1:]), exportFile='z', exportWrittenNs=3))
    said = disc_order.bind_scan(root, inventory(SCANNED[1:]), NAMES)
    assert '比全仓扫描时的 7 张还少' in said and numbers(root) == {}, said
    assert read(root/disc_order.FILE)['bound'] == said
    print('PASS fewer discs than the scan saw: nothing bound, and it says so')

print('PASS scan-to-inventory binding: time gap, identical discs, upgrades, dismantles, stability')
