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
    assert disc_order.trusted_ranks(root, snapshot) == numbers(root)
    assert disc_order.trusted_ranks(root, dict(snapshot, exportWrittenNs=2)) is None
    trusted = read(root/disc_order.FILE)
    save(root/disc_order.FILE, dict(trusted, bound='全仓扫描的第 1 张和网络库存对不上'))
    assert disc_order.trusted_ranks(root, snapshot) is None
    save(root/disc_order.FILE, dict(trusted, order='游戏里的顺序和编号顺序不一致'))
    assert disc_order.trusted_ranks(root, snapshot) is None
    save(root/disc_order.FILE, trusted)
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

with TemporaryDirectory() as tmp:
    from drive_disc_manager.cn_export import FILE as EXPORT, refresh

    root = Path(tmp)/'1'
    source = root/'export.json'
    rows = [dict(disc(row), location='', lock=True, trash=False) for row in FARMED[:2]]
    save(source, dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=rows))
    refresh(root, lambda: None, path=source)
    snapshot = read(root/EXPORT)
    order = disc_order.sync(root, snapshot)
    save(root/disc_order.FILE, dict(order, bound='抽查的盘面都和网络库存对上了'))
    save(root/disc_order.SCAN, scan_of(FARMED))
    assert refresh(root, lambda: None) == '驱动盘没有变化'
    assert disc_order.trusted_ranks(root, snapshot) == {'310': 1, '309': 2}
    save(source, dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=rows[:1]))
    refresh(root, lambda: None)
    updated = read(root/EXPORT)
    assert disc_order.trusted_ranks(root, updated) is None and numbers(root) == {'310': 1}
    print('PASS unchanged export retains verified ranks with an obsolete scan; a different export needs new evidence')

# Direct inspection uses the trusted UID rank even when two discs have identical attributes.
from types import SimpleNamespace
from drive_disc_manager import incremental_marks as delta
from drive_disc_manager.cn_export import InventoryConflict, normalize_disc
raw = dict(id='1001', setKey='MoonlightLullaby', slotKey='1', rarity='S', level=0, mainStatKey='hp',
           substats=[dict(key='crit_', upgrades=1), dict(key='def', upgrades=1), dict(key='hp_', upgrades=1)],
           lock=True, trash=False, location='')
exported_disc = normalize_disc(raw)
reading = dict(exported_disc, ownerState='bag', lockState='locked', markState='unmarked', observedGrade='S')
exported = dict(discs=[exported_disc, dict(exported_disc, id='9999')])
current, positions = [], []
def at_rank(number):
    positions.append(number)
    current[:] = [reading]
    return current[0]
progress = []
found = delta.find_uid_readings(exported, NAMES, {'1001','9999'}, {'1001':2, '9999':1}, at_rank, lambda:current[0],
                                progress=lambda uid, rank, passed:progress.append((uid, rank, passed)))
assert set(found) == {'1001','9999'} and positions == [1,2]
assert progress == [('9999',1,False), ('9999',1,True), ('1001',2,False), ('1001',2,True)]
for bad, expected in ((lambda:dict(current[0], lockState='unlocked', lock=False), '未进行全仓顺扫'),
                      (lambda:dict(current[0], level=1), '属性')):
    positions.clear()
    try:
        delta.find_uid_readings(exported, NAMES, {'9999'}, {'9999':1}, at_rank, bad)
    except ValueError as exc:
        assert expected in str(exc) and '未进行全仓顺扫' in str(exc)
    else:
        raise AssertionError('ranked inspection accepted an inconsistent repeat')
    assert positions == [1]
print('PASS ranked inspection binds identical discs, reads only targets and rejects inconsistent repeats')

row = dict(decision='保留', reasons=[], review=[], level=0, scannedLock='unlocked', markConflict=True)
assert delta.needs_first_read(exported_disc, row, None)
retiring = dict(row, markConflict=False, decision='弃置候选', scannedLock='locked')
assert delta.needs_first_read(exported_disc, retiring, None, True)
assert not delta.needs_first_read(exported_disc, retiring, None, False)
assert delta.intent(row) != delta.intent(dict(row, markConflict=False))
native = SimpleNamespace(dismantle_abandon=True, dismantle_level='A及以下')
frozen = dict(row, frozenFifteen=True, level=15)
unlocked_clear = dict(exported_disc, lock=False, markState='unmarked')
assert delta.needs_first_read(unlocked_clear, frozen, native)
assert not delta.needs_first_read(dict(unlocked_clear, lock=True), frozen, native)
assert not delta.needs_first_read(dict(unlocked_clear, markState='unknown'), frozen, native)
assert not delta.needs_first_read(dict(unlocked_clear, markState='marked', trash=True), frozen, native)
assert not delta.needs_first_read(unlocked_clear, frozen, None)
print('PASS restore, retiring locks and read-only native audit enter inspection; protected +15 stays out of operations')

# A ranked batch enters and rewinds once. Same-screen targets share a viewport; a later screen is one jump,
# and the only cards clicked are the requested positions.
from contextlib import contextmanager
from types import ModuleType
from unittest.mock import patch

class FakePoint:
    def __init__(self, x, y):
        self.x, self.y = x, y

state = dict(top=0, thumb=0, selected=None, moving=False)
clicks, scrolls, enters, sorts, reads = [], [], [], [], []
points = [FakePoint(167+135*col, 300+174*row) for row in range(4) for col in range(9)]
class FakeGrid:
    def center(self):
        return FakePoint(900, 500)
    def scroll(self, delta, center):
        scrolls.append(delta)
        if delta < 0:
            state.update(top=0, thumb=0, moving=False)
        else:
            state.update(top=min(state['top']+delta, 8), thumb=state['thumb']+delta, moving=True)
    def detect(self, shot):
        if state['moving']:
            return [FakePoint(point.x, point.y-174) for point in points]
        return points
    def fit(self, detected):
        return [detected[row*9:(row+1)*9] for row in range(4)]
    def click(self, target):
        assert (target.y - 256) % 174 == 0
        row = (target.y - 256)//174
        col = round((target.x-167)/135)
        state['selected'] = (state['top']+row)*9+col+1
        clicks.append(state['selected'])
        return True
    def park(self):
        pass
    def settle(self):
        pass

grid = FakeGrid()
scanner = SimpleNamespace(screenshot=lambda:dict(thumb=(0, state['thumb'], 1, 100)))
def module(name, **values):
    result = ModuleType(name)
    vars(result).update(values)
    return result
@contextmanager
def fake_guarded(scanner, guard):
    yield grid
def fake_read(scanner, total, guard, **kwargs):
    reads.append(state['selected'])
    return dict(position=state['selected'])
def fake_settle_scroll(view, guard):
    guard()
    state['moving'] = False
    shot = scanner.screenshot()
    return shot, shot['thumb'], view.detect(shot)
modules = {
    'one_dragon.base.geometry.point':module('one_dragon.base.geometry.point', Point=FakePoint),
    'drive_disc_manager.disc_probe':module('drive_disc_manager.disc_probe', read_selected=fake_read),
    'drive_disc_manager.scan_copies':module('drive_disc_manager.scan_copies', scroll_thumb=lambda shot:shot['thumb'],
                                            settle_scroll=fake_settle_scroll),
    'drive_disc_manager.scanner_ocr.adapter':module('drive_disc_manager.scanner_ocr.adapter', ensure_areas=lambda scanner:None,
                                                     guarded=fake_guarded),
    'drive_disc_manager.warehouse':module('drive_disc_manager.warehouse',
                                           enter_warehouse=lambda scanner, guard:enters.append(1) or 100),
    'drive_disc_manager.warehouse_sort':module('drive_disc_manager.warehouse_sort',
                                                newest_first=lambda scanner, total, guard:sorts.append(1) or True),
}
with patch.dict(sys.modules, modules):
    with delta.ranked_readings(scanner, 100, lambda:None) as at_rank:
        targets = [2, 10, 29, 30, 83]
        assert [at_rank(position)['position'] for position in targets] == targets
assert enters == [1] and sorts == [1] and clicks == targets and reads == targets
assert scrolls == [-120, 2, 6], scrolls
print('PASS ranked batch: one warehouse visit, grouped same-screen reads, direct later screen, targets only')

# The visible anchor belongs to this one selected seat. A scrolled, reordered, or closed warehouse cannot
# confirm the return. Crossing the viewport is left to a freshly sorted visit, without clicking another card.
class Frame(dict):
    shape = (1080, 1920, 3)

page = dict(seat=(1, 270), neighbors='page A', count=100)
def shot():
    return Frame(thumb=(0, state['thumb'], 1, 100), **page)
def read_return(scanner, total, guard, *, target, frame=None, **kwargs):
    if frame is not None and frame['count'] != total:
        raise ValueError('仓库数量变动')
    return {'position': state['selected']}
modules['drive_disc_manager.scan_copies'].selected_position = lambda frame, point: frame['seat']
modules['drive_disc_manager.scan_copies'].viewport_stamp = lambda frame, col, thumb: frame['neighbors']
with (patch.dict(sys.modules, modules), patch.object(scanner, 'screenshot', shot),
      patch.object(grid, 'settle', shot), patch.object(modules['drive_disc_manager.disc_probe'], 'read_selected', read_return)):
    with delta.ranked_readings(scanner, 100, lambda: None) as at_rank:
        assert at_rank(2) == {'position': 2}
        count_clicks = len(clicks)
        assert at_rank.returned_panel(3) == {'position': 2}
        for change in (dict(seat=None), dict(seat=(1, 430)), dict(neighbors='page B')):
            with patch.dict(page, change):
                assert at_rank.returned_panel(3) is None
        with patch.dict(state, thumb=state['thumb'] + 1):
            assert at_rank.returned_panel(3) is None
        with patch.dict(page, count=99):
            try:
                at_rank.returned_panel(3)
            except ValueError as exc:
                assert '数量' in str(exc)
            else:
                raise AssertionError('changed warehouse count accepted')
        assert at_rank.returned_panel(28) is None
        assert len(clicks) == count_clicks
print('PASS same-frame post-upgrade seat check rejects scrollbar drift, reordered neighbors, lost selection and changed count')

# Only two identical wrong counts are an inventory conflict. A transient OCR/navigation miss retries successfully;
# two different wrong counts stay an ordinary read failure and must not trigger the manager's whole-review path.
def counted_session(counts):
    attempts = iter(counts)
    modules['drive_disc_manager.warehouse'].enter_warehouse = lambda scanner, guard:next(attempts)
    return patch.dict(sys.modules, modules)
with counted_session([99, 100]):
    with delta.ranked_readings(scanner, 100, lambda:None):
        pass
for counts, exception in (([99, 99], InventoryConflict), ([99, 98], ValueError)):
    with counted_session(counts):
        try:
            with delta.ranked_readings(scanner, 100, lambda:None):
                pass
        except exception as exc:
            if counts == [99, 98]:
                assert not isinstance(exc, InventoryConflict)
        else:
            raise AssertionError(f'warehouse counts {counts} accepted without the required result')
print('PASS ranked count mismatch: retry, stable conflict classification and unstable-count rejection')

print('PASS order numbers = places by game UID: scan with a time gap, identical discs, upgrade, dismantle, stability')
