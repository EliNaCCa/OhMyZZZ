"""Daily OCR additions on top of a verified CN inventory, replayed through daily_read without the game.

The warehouse is a list, newest first, and the front-row reader returns its first places. Covers the first day,
later splicing, physical duplicates, zero-growth anchor proof, same-count and shrink conflicts, refreshed old
receipt anchors, executable local identities/ranks, and the preview-only overlay through service.preview. The
native-dismantle replay checks ordered scope, two-sided rank anchors, durable batch idempotency, later OCR and
preservation of earlier receipts. Needs neither OneDragon nor the game, so it runs in CI.
"""
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import drive_disc_manager.warehouse_sort  # noqa: F401  Needs OneDragon and OpenCV.
except ImportError:
    stub = types.ModuleType('drive_disc_manager.warehouse_sort')
    stub.newest_first = lambda *_: True
    sys.modules['drive_disc_manager.warehouse_sort'] = stub
from drive_disc_manager import daily_stock, disc_order
from drive_disc_manager.cn_export import normalize
from drive_disc_manager.recent_discs import collect_daily_working, collect_dismantle, daily_read
from drive_disc_manager.service import preview
from drive_disc_manager.store import defaults, digest, equipment_keys, fingerprint, inventory as check_inventory, read, save

NAMES = {'MoonlightLullaby': '月光骑士颂', "Phaethon'sMelody": '法厄同之歌'}


def raw(uid, name, slot, main, subs, level=0):
    return dict(id=str(uid), setKey=name, slotKey=slot, rarity='S', level=level, mainStatKey=main,
                substats=[dict(key=k, upgrades=n) for k, n in subs], location='', lock=False, trash=False)


ROWS = [raw(101, 'MoonlightLullaby', '1', 'hp', [('anomProf', 1), ('crit_', 1), ('def', 1)]),
        raw(102, "Phaethon'sMelody", '2', 'atk', [('anomProf', 1), ('atk_', 1), ('crit_', 1)]),
        raw(103, 'MoonlightLullaby', '4', 'crit_', [('atk_', 1), ('def_', 1), ('hp_', 1)]),
        raw(104, "Phaethon'sMelody", '1', 'hp', [('anomProf', 1), ('atk_', 1), ('crit_dmg_', 1)]),
        raw(105, 'MoonlightLullaby', '6', 'def_', [('crit_dmg_', 1), ('def', 1), ('hp_', 1)])]
DROPS = [raw(901, 'MoonlightLullaby', '2', 'atk', [('def', 1), ('def_', 1), ('pen', 1)]),
         raw(902, "Phaethon'sMelody", '6', 'def_', [('anomProf', 1), ('atk_', 1), ('def', 1), ('hp', 1)]),
         raw(903, 'MoonlightLullaby', '3', 'def', [('atk_', 1), ('crit_', 1), ('hp_', 1)])]


def shown_disc(disc):
    shown = {k:disc[k] for k in ('slotKey', 'level', 'rarity', 'mainStatKey', 'substats', 'observedValues')}
    shown.update(setKey=NAMES.get(disc['setKey'], disc['setKey']), markState=disc.get('markState', 'unmarked'),
                 lockState=disc.get('lockState', 'unlocked'), ownerState=disc.get('ownerState', 'bag'),
                 location=disc.get('location', ''))
    if shown['markState'] == 'unknown':
        shown['markState'] = 'unmarked'
    if shown['lockState'] == 'unknown':
        shown['lockState'] = 'unlocked'
    shown['fingerprint'] = fingerprint(shown)
    return shown


def reading(row):
    """What the warehouse shows of one disc: the Chinese suit name, values, lock and mark."""
    disc = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[row]))['discs'][0]
    return shown_disc(disc)


def calibrate(root, rows, login):
    cn = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=rows))
    cn.update(verifiedLogin=dict(account=root.name, login=login, started=1.0), exportFile=str(root/f'{login}.json'),
              exportWrittenNs=len(login), exportStamp=[1, 2, 3, len(login)])
    save(root/'cn-inventory.json', cn)
    order = disc_order.sync(root, cn)
    save(root/disc_order.FILE, dict(order, bound=f'全仓扫描的 {len(rows)} 张都和网络库存对上了'))
    return [reading(r) for r in reversed(rows)]


def cn_ranks(root):
    return disc_order.trusted_ranks(root, read(root/'cn-inventory.json'))


def smoke():
    with TemporaryDirectory() as directory:
        root = Path(directory)/'1'
        cfg = dict(inventorySource='cn_export', aliases=NAMES)
        pinned = (cfg, dict(version='rules'))
        app = NS(root=root, account=1, group='one_dragon',
                 ctx=NS(current_instance_idx=1, controller=NS(game_win=NS(is_win_active=True)),
                        run_context=NS(is_context_running=True, get_application=lambda *_: NS(_ensure_screen_areas=lambda: None))))
        shelf = calibrate(root, ROWS, 'week1')
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        calls = []

        def front_row(scanner, total, guard, count, *, previous=None, exact=False, confirm=True, require_controls=None):
            assert confirm is not exact
            assert total == len(shelf)
            if exact:
                assert require_controls is True
            calls.append((count, exact, previous is not None))
            return shelf[:count] if exact else shelf[:min(3, total)]

        def day(expected_call, *, previous=None, formal=False):
            calls.clear()
            working = None
            with (patch('drive_disc_manager.recent_discs.read_front_row', front_row),
                  patch('drive_disc_manager.recent_discs.leave_disc_detail'),
                  patch('drive_disc_manager.recent_discs.describe', return_value=[]),
                  patch('drive_disc_manager.scanner_ocr.adapter.scanner_status', return_value=(True, '')),
                  patch('drive_disc_manager.scanner_data.prepare'),
                  patch('drive_disc_manager.warehouse.enter_warehouse', side_effect=lambda *_: len(shelf))):
                if formal:
                    working = collect_daily_working(app, pinned, root/'no-wiki.json', cn_ranks(root), previous=previous)
                    count = len(read(root/'recent-discs.json')['discs'])
                else:
                    count = daily_read(app, pinned, root/'no-wiki.json')
            assert calls == [expected_call], calls
            recent = read(root/'recent-discs.json')
            assert recent['warehouseCount'] == len(shelf) and len(recent['discs']) == count
            assert (root/'cn-inventory.json').read_bytes() == cn_bytes
            state = read(root/daily_stock.FILE)
            return (count, state, working) if formal else (count, state)

        def kept(state):
            return [(d['id'], fingerprint(d)) for d in state['discs']]

        def as_cn(row):
            return fingerprint(normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[row]))['discs'][0])

        # First day: two drops, one a physical copy of the other. The three newest CN discs confirm the old places.
        shelf[:0] = [reading(DROPS[0]), reading(DROPS[0])]
        count, state = day((5, True, False))
        assert count == 3, count
        assert kept(state) == [('ocr-new/2', as_cn(DROPS[0])), ('ocr-new/1', as_cn(DROPS[0]))], kept(state)
        assert state['discs'][0]['setKey'] == 'MoonlightLullaby' and state['next'] == 3 and state['warehouseCount'] == 7
        assert all(d['observedValues'] for d in state['discs']) and 'stalled' not in state
        first = state
        print('PASS first day keeps two equal drops after three CN places')

        # Zero growth is proved by the same three anchors, and is sufficient for the formal collector.
        count, first, (zero, zero_ranks) = day((3, True, False), formal=True)
        assert count == 3 and [d['id'] for d in first['discs']] == ['ocr-new/2', 'ocr-new/1'] and 'stalled' not in first
        assert len(zero['discs']) == 7 and len(zero_ranks) == 7 and zero['ocrBaseInventory'] == digest(read(root/'cn-inventory.json'))
        removed = shelf.pop(4)
        shelf.insert(0, reading(DROPS[1]))
        count, displaced = day((3, True, False))
        assert count == 3 and displaced['stalled'] and displaced['discs'] == first['discs']
        assert daily_stock.working_inventory(root, read(root/'cn-inventory.json'), cn_ranks(root)) is None
        shelf.pop(0)
        shelf.insert(4, removed)
        save(root/daily_stock.FILE, first)
        print('PASS zero growth proves anchors; equal-count displacement stalls instead of reusing stock')

        # Next day: one drop. The two kept copies and the newest CN disc are the old places.
        shelf.insert(0, reading(DROPS[1]))
        count, state = day((4, True, False))
        assert count == 3 and [d['id'] for d in state['discs']] == ['ocr-new/3', 'ocr-new/2', 'ocr-new/1']
        assert state['discs'][1:] == first['discs'] and state['warehouseCount'] == 8
        spliced = state
        print('PASS later day splices kept drops with the CN inventory, ids stay stable')

        # The preview shows the kept discs after the CN inventory, oldest first, copies as separate discs.
        cn = read(root/'cn-inventory.json')
        shown = daily_stock.overlay(root, cn)
        assert shown['dailyOcrCount'] == 3 and shown['discs'][:5] == cn['discs'] and 'dailyOcrCount' not in cn
        assert [d['id'] for d in shown['discs'][5:]] == ['ocr-new/1', 'ocr-new/2', 'ocr-new/3']
        assert all(d['dailyOcr'] is True for d in shown['discs'][5:]) and not any('dailyOcr' in d for d in cn['discs'])
        assert fingerprint(shown['discs'][5]) == fingerprint(shown['discs'][6]) == as_cn(DROPS[0])
        check_inventory(shown, preview_only=True)
        working, ranked = daily_stock.working_inventory(root, cn, cn_ranks(root))
        tag = digest(spliced['generation'])
        local_ids = [f'ocr-{tag}-{n}' for n in (1, 2, 3)]
        assert [d['id'] for d in working['discs'][5:]] == local_ids
        assert all(d['ocrLocal'] is True and 'dailyOcr' not in d for d in working['discs'][5:])
        assert 'dailyOcrCount' not in working and working['ocrBaseInventory'] == digest(cn)
        assert working['source'] == cn['source'] and working['exportFile'] == cn['exportFile']
        assert working['audit']['game_total'] == working['audit']['exported'] == 8 and working['audit']['delta'] == 0
        assert [ranked[uid] for uid in reversed(local_ids)] == [1, 2, 3]
        assert ranked['105'] == 4 and ranked['101'] == 8 and set(ranked.values()) == set(range(1, 9))
        assert (root/'cn-inventory.json').read_bytes() == cn_bytes
        check_inventory(working, preview_only=True)
        save(root/'config.json', dict(defaults(), inventorySource='cn_export', auto_sync=False, includeOwned=False,
                                      profiles=[], reserve=0, aliases=NAMES))
        report = preview(root, refresh=False, daily=True)
        assert report['dailyOcrCount'] == 3 and report['inventory'] == digest(cn), report.get('dailyOcrCount')
        assert sorted(r['id'] for r in report['discs'] if r.get('dailyOcr')) == ['ocr-new/1', 'ocr-new/2', 'ocr-new/3']
        authoritative = preview(root, refresh=False)
        assert 'dailyOcrCount' not in authoritative and len(authoritative['discs']) == 5
        executable = preview(root, refresh=False, working_inventory=working)
        assert executable['inventory'] == digest(working) and 'dailyOcrCount' not in executable
        local_rows = [r for r in executable['discs'] if r['id'] in local_ids]
        assert {r['exportUid'] for r in local_rows} == set(local_ids)
        assert {r['localUid'] for r in local_rows} == set(local_ids)
        assert all(not any(key.startswith('cn-uid/') for key in r['pinKeys']) for r in local_rows)
        assert (root/'cn-inventory.json').read_bytes() == cn_bytes
        print('PASS overlay appends kept discs to a preview-only copy; the authoritative preview stays CN only')

        # Another account's folder holding the same files, or this record under another account's login: unchanged.
        other = Path(directory)/'2'
        for name in ('cn-inventory.json', daily_stock.FILE):
            save(other/name, read(root/name))
        copied = read(other/'cn-inventory.json')
        assert daily_stock.overlay(other, copied) is copied and daily_stock.plan(other, cfg, 8) is None
        foreign = dict(cn, verifiedLogin=dict(cn['verifiedLogin'], account='2'))
        assert daily_stock.overlay(other, foreign) is foreign and daily_stock.overlay(root, foreign) is foreign
        print('PASS wrong account keeps the CN inventory unchanged')

        # Count conflict: two drops while the oldest CN disc was dismantled. Growth 1 leaves the old places misaligned.
        kept_bytes, kept_shelf = (root/daily_stock.FILE).read_bytes(), list(shelf)
        shelf[:0] = [reading(DROPS[2]), reading(DROPS[1])]
        shelf.pop()
        count, state = day((4, True, False))
        assert state['stalled'] and state['discs'] == spliced['discs'] and state['warehouseCount'] == 8
        assert daily_stock.overlay(root, cn)['dailyOcrCount'] == 3
        (root/daily_stock.FILE).write_bytes(kept_bytes)
        shelf[:] = kept_shelf
        print('PASS count conflict adds nothing and keeps the earlier discs in the preview')

        # A shrink keeps the old discs as evidence but closes execution until a new calibration.
        dropped = shelf.pop(6)
        shrunk = day((3, False, True))[1]
        assert shrunk['stalled'] and shrunk['discs'] == spliced['discs']
        assert daily_stock.working_inventory(root, cn, cn_ranks(root)) is None
        shelf.insert(6, dropped)
        save(root/daily_stock.FILE, spliced)

        # Growth whose old places moved: the newest kept disc was upgraded. Nothing is added, later days stay put.
        upgraded = reading(dict(DROPS[1], level=3, substats=[*DROPS[1]['substats'][:3], dict(key='hp', upgrades=2)]))
        shelf[0] = upgraded
        shelf.insert(0, reading(DROPS[2]))
        count, state = day((4, True, False))
        assert state['discs'] == spliced['discs'] and state['stalled'] and count == 3
        stalled = state
        shelf.insert(0, reading(DROPS[0]))
        assert day((3, False, True))[1] == stalled
        print('PASS shrink and moved old places keep the record, and a stalled record is not read again')

        # A new calibration starts over. Three drops that repeat the three newest CN discs cannot be placed.
        shelf = calibrate(root, ROWS, 'week2')
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        week2 = read(root/'cn-inventory.json')
        assert daily_stock.overlay(root, week2) is week2 and len(read(root/daily_stock.FILE)['discs']) == 3
        shelf[:0] = [reading(r) for r in reversed(ROWS[2:])]
        count, state = day((6, True, False))
        assert state['discs'] == [] and state['stalled'] and state['generation']['login']['login'] == 'week2'
        print('PASS new calibration retires the old record; drops repeating the old places add nothing')

        # Fewer than three CN discs: the one old place, unique within the read. A drop equal to it adds nothing.
        shelf = calibrate(root, ROWS[:1], 'week3')
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        shelf[:0] = [reading(ROWS[0]), reading(DROPS[1])]
        count, state = day((3, True, False))
        assert state['stalled'] and state['discs'] == [] and count == 3
        shelf = calibrate(root, ROWS[:1], 'week3b')
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        shelf[:0] = [reading(DROPS[2]), reading(DROPS[1])]
        count, state = day((3, True, False))
        assert count == 3 and [d['id'] for d in state['discs']] == ['ocr-new/2', 'ocr-new/1']
        assert [d['slotKey'] for d in state['discs']] == ['3', '6'] and 'stalled' not in state
        print('PASS small inventory uses every old place and refuses a drop equal to it')

        # Without a verified login, or with another source, the daily read stays the latest-disc preview.
        shelf = calibrate(root, ROWS, 'week4')
        cn = read(root/'cn-inventory.json')
        del cn['verifiedLogin']
        save(root/'cn-inventory.json', cn)
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        shelf.insert(0, reading(DROPS[0]))
        before = read(root/daily_stock.FILE)
        assert day((3, False, True))[1] == before
        calibrate(root, ROWS, 'week5')
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        cfg['inventorySource'] = 'ocr'
        assert day((3, False, True))[1] == before
        print('PASS unverified inventory and other sources keep the existing preview')


def alignment_retry_smoke():
    from drive_disc_manager.cn_export import InventoryConflict

    with TemporaryDirectory() as directory:
        root = Path(directory)/'1'
        shelf = calibrate(root, ROWS, 'week1')
        cn = read(root/'cn-inventory.json')
        cfg = dict(inventorySource='cn_export', aliases=NAMES)
        app = NS(root=root, account=1, group='one_dragon',
                 ctx=NS(current_instance_idx=1, controller=NS(game_win=NS(is_win_active=True)),
                        run_context=NS(is_context_running=True)))
        good = [reading(DROPS[0]), *shelf[:3]]
        bad = [good[0], good[3], *good[2:]]
        with (patch('drive_disc_manager.recent_discs.leave_disc_detail'),
              patch('drive_disc_manager.recent_discs.describe', return_value=[]),
              patch('drive_disc_manager.scanner_ocr.adapter.scanner_status', return_value=(True, '')),
              patch('drive_disc_manager.scanner_data.open_scanner', return_value=object()),
              patch('drive_disc_manager.warehouse.enter_warehouse', return_value=6) as enter,
              patch('drive_disc_manager.recent_discs.read_front_row', side_effect=[bad, good]) as scan):
            snapshot, ranks = collect_daily_working(app, (cfg, {}), root/'wiki.json', cn_ranks(root))
            assert enter.call_count == scan.call_count == 2
            assert len(snapshot['discs']) == len(ranks) == 6
            prior = read(root/daily_stock.FILE)
            bad = [good[2], *good[1:3]]
            scan.side_effect = [bad, bad]
            enter.reset_mock()
            scan.reset_mock()
            try:
                collect_daily_working(app, (cfg, {}), root/'wiki.json', cn_ranks(root))
            except InventoryConflict:
                pass
            else:
                raise AssertionError('反复读到位置变化时仍接受了旧库存')
            assert enter.call_count == scan.call_count == 2
            assert read(root/daily_stock.FILE)['discs'] == prior['discs']
            assert read(root/'cn-inventory.json') == cn
    print('PASS a fresh position read recovers a transient anchor miss, while a repeated miss preserves stock')


alignment_retry_smoke()


def working_smoke():
    """Receipt-refreshed anchors and native dismantles, replayed without a scanner or game."""
    with TemporaryDirectory() as directory:
        root = Path(directory)/'9'
        cfg = dict(inventorySource='cn_export', aliases=NAMES)
        shelf = calibrate(root, ROWS, 'native-base')
        cn = read(root/'cn-inventory.json')
        cn_bytes = (root/'cn-inventory.json').read_bytes()
        shelf[:0] = [reading(DROPS[2]), reading(DROPS[1]), reading(DROPS[0])]
        stock = daily_stock.plan(root, cfg, len(shelf))
        assert daily_stock.record(root, stock, shelf[:stock['count']], NAMES, 1.0) == 3
        stock = daily_stock.plan(root, cfg, len(shelf))
        assert stock['gain'] == 0 and stock['count'] == 3
        assert daily_stock.record(root, stock, shelf[:3], NAMES, 2.0) == 0
        previous, previous_ranks = daily_stock.working_inventory(root, cn, cn_ranks(root))
        assert previous and len(previous_ranks) == 8

        # A partial old round may refresh the newest local anchor; absent locals use their saved OCR reading.
        upgraded = reading(dict(DROPS[2], level=3,
                                substats=[*DROPS[2]['substats'], dict(key='def_', upgrades=1)]))
        newest = min((d for d in previous['discs'] if d.get('ocrLocal')), key=lambda d:previous_ranks[d['id']])
        refreshed = daily_stock.stock_disc(upgraded, newest['id'], NAMES, equipment_keys(NAMES))
        refreshed['ocrLocal'] = True
        omitted = next(d['id'] for d in previous['discs'] if d.get('ocrLocal') and d['id'] != newest['id'])
        partial = dict(previous, discs=[dict(d) for d in previous['discs'] if d['id'] != omitted])
        partial['discs'] = [refreshed if d['id'] == newest['id'] else d for d in partial['discs']]
        shelf[0] = upgraded
        shelf.insert(0, reading(DROPS[0]))
        stock = daily_stock.plan(root, cfg, len(shelf), previous=partial)
        assert daily_stock.record(root, stock, shelf[:stock['count']], NAMES, 3.0) == 1
        previous, previous_ranks = daily_stock.working_inventory(root, cn, cn_ranks(root))
        stored = read(root/daily_stock.FILE)
        assert next(d for d in stored['discs'] if d['id'] == 'ocr-new/3')['level'] == 0
        assert daily_stock.working_inventory(root, cn, {}) is None
        print('PASS receipt-refreshed partial anchors prove the next drop without rewriting the raw local reading')

        # Unknown controls cannot become executable local stock.
        before = read(root/daily_stock.FILE)
        bad = dict(reading(DROPS[1]), lockState='unknown')
        stock = daily_stock.plan(root, cfg, len(shelf) + 1, previous=partial)
        observed = [bad, *[shown_disc(d) for d in stock['anchorDiscs']]]
        assert daily_stock.record(root, stock, observed, NAMES, 4.0) == 0
        assert read(root/daily_stock.FILE)['stalled'] == '新增盘的锁定或弃置状态未读清'
        save(root/daily_stock.FILE, before)

        # Delete two equal-looking local discs and one real UID in separate blocks. Count alone is not enough.
        local_one = next(d['id'] for d in previous['discs'] if d['id'].endswith('-1'))
        local_four = next(d['id'] for d in previous['discs'] if d['id'].endswith('-4'))
        selected = [local_one, local_four, '104']
        count_only = daily_stock.plan_dismantle(root, cn, cn_ranks(root), previous, previous_ranks,
                                                [local_one], 6, 'native-count-only')
        assert '候选存活' in count_only['error'] and 'removed' not in read(root/daily_stock.FILE)
        proof = daily_stock.plan_dismantle(root, cn, cn_ranks(root), previous, previous_ranks,
                                           selected, 6, 'native-1')
        assert proof['scope'] == sorted(selected, key=previous_ranks.get)
        assert proof['storedScope'] == ['ocr-new/4', 'ocr-new/1', '104']
        expected_order = [uid for uid in sorted(previous_ranks, key=previous_ranks.get) if uid not in selected]
        assert proof['survivors'] == expected_order
        assert {a['uid']:a['rank'] for a in proof['anchors']} == {uid:i for i, uid in enumerate(expected_order, 1)}

        app = NS(root=root, account=9, group='one_dragon',
                 ctx=NS(current_instance_idx=9, controller=NS(game_win=NS(is_win_active=True)),
                        run_context=NS(is_context_running=True, get_application=lambda *_: NS(_ensure_screen_areas=lambda: None))))
        calls = []
        fail_at = proof['anchors'][1]['uid']
        from drive_disc_manager.uid_reposition import UidRepositionFailed
        before_audit = (root/daily_stock.FILE).read_bytes()
        @contextmanager
        def fake_reader(*args):
            def locate(uid, rank, expected):
                if uid == fail_at:
                    raise UidRepositionFailed('选中框未读清')
                calls.append((uid, rank))
                return None, shown_disc(expected)
            yield locate
        with (patch('drive_disc_manager.recent_discs.leave_disc_detail'),
              patch('drive_disc_manager.scanner_ocr.adapter.scanner_status', return_value=(True, '')),
              patch('drive_disc_manager.scanner_data.prepare'),
              patch('drive_disc_manager.warehouse.enter_warehouse', side_effect=lambda *_: 6),
              patch('drive_disc_manager.uid_reposition.uid_reader', fake_reader)):
            try:
                collect_dismantle(app, (cfg, {}), root/'no-wiki.json', cn, cn_ranks(root),
                                  previous, previous_ranks, selected, 'native-1')
            except ValueError as exc:
                assert str(exc) == '选中框未读清'
            else:
                raise AssertionError('部分锚点读数通过了拆解核对')
            assert (root/daily_stock.FILE).read_bytes() == before_audit
            fail_at = None
            calls.clear()
            after, after_ranks = collect_dismantle(app, (cfg, {}), root/'no-wiki.json', cn, cn_ranks(root),
                                                   previous, previous_ranks, selected, 'native-1')
        assert set(after_ranks) == set(expected_order) and len(after['discs']) == 6
        assert [after_ranks[uid] for uid in expected_order] == list(range(1, 7))
        assert len(calls) == len({uid for uid, _ in calls}) and dict(calls).items() <= after_ranks.items()
        dismantled = read(root/daily_stock.FILE)
        assert dismantled['removed'] == ['104', 'ocr-new/1', 'ocr-new/4'] and len(dismantled['discs']) == 4
        assert len(dismantled['dismantles']) == 1 and dismantled['dismantles'][0]['batch'] == 'native-1'
        assert dismantled['dismantles'][0]['anchors'] and 'stalled' not in dismantled
        assert (root/'cn-inventory.json').read_bytes() == cn_bytes

        # A crash after the durable proof replays the batch without another positioned read.
        receipt_bytes = (root/daily_stock.FILE).read_bytes()
        with (patch('drive_disc_manager.recent_discs.leave_disc_detail'),
              patch('drive_disc_manager.scanner_ocr.adapter.scanner_status', return_value=(True, '')),
              patch('drive_disc_manager.scanner_data.prepare'),
              patch('drive_disc_manager.warehouse.enter_warehouse', side_effect=lambda *_: 6),
              patch('drive_disc_manager.uid_reposition.uid_reader',
                    side_effect=AssertionError('a proven batch was read twice'))):
            replay = collect_dismantle(app, (cfg, {}), root/'no-wiki.json', cn, cn_ranks(root),
                                       previous, previous_ranks, selected, 'native-1')
        assert replay == (after, after_ranks) and (root/daily_stock.FILE).read_bytes() == receipt_bytes
        print('PASS native scope + two-sided rank anchors rebase real/local IDs and replay by batch idempotently')

        # The same CN generation continues with zero-growth verification and another daily drop.
        stock = daily_stock.plan(root, cfg, 6, previous=after)
        assert stock['gain'] == 0
        assert daily_stock.record(root, stock, [shown_disc(d) for d in stock['anchorDiscs']], NAMES, 5.0) == 0
        stock = daily_stock.plan(root, cfg, 7, previous=after)
        observed = [reading(DROPS[1]), *[shown_disc(d) for d in stock['anchorDiscs']]]
        assert daily_stock.record(root, stock, observed, NAMES, 6.0) == 1
        continued, continued_ranks = daily_stock.working_inventory(root, cn, cn_ranks(root))
        assert len(continued['discs']) == 7 and min(continued_ranks, key=continued_ranks.get).endswith('-5')
        assert local_one not in continued_ranks and local_four not in continued_ranks and '104' not in continued_ranks

        # A later bad anchor cannot erase the first batch or silently add another departure.
        second = daily_stock.plan_dismantle(root, cn, cn_ranks(root), continued, continued_ranks,
                                            ['103'], 6, 'native-2')
        observed = {a['uid']:dict(rank=a['rank'], disc=shown_disc(a['disc'])) for a in second['anchors']}
        wrong = second['anchors'][0]['uid']
        observed[wrong]['rank'] += 1
        assert daily_stock.record_dismantle(root, second, observed, NAMES, 7.0) is False
        failed = read(root/daily_stock.FILE)
        assert failed['stalled'] and failed['removed'] == ['104', 'ocr-new/1', 'ocr-new/4']
        assert [r['batch'] for r in failed['dismantles']] == ['native-1']
        assert daily_stock.working_inventory(root, cn, cn_ranks(root)) is None
        assert (root/'cn-inventory.json').read_bytes() == cn_bytes
        print('PASS failed later anchors preserve every old receipt and close execution; CN bytes never change')


if __name__ == '__main__':
    smoke()
    working_smoke()
