"""Daily OCR additions on top of a verified CN inventory, replayed through daily_read without the game.

The warehouse is a list, newest first, and the front-row reader returns its first places. Covers the first day
(old places confirmed against the CN inventory), a later day spliced with discs kept earlier, physical
duplicates, zero growth, a same-count change, a count conflict, a shrink, a changed old disc, new discs that
repeat the old ones, an inventory of fewer than three discs, another account, a new calibration, and the
preview-only overlay through service.preview. Needs neither OneDragon nor the game, so it runs in CI.
"""
import sys
import types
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
from drive_disc_manager import daily_stock
from drive_disc_manager.cn_export import normalize
from drive_disc_manager.recent_discs import daily_read
from drive_disc_manager.service import preview
from drive_disc_manager.store import defaults, digest, fingerprint, inventory as check_inventory, read, save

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


def reading(row):
    """What the warehouse shows of one disc: the Chinese suit name, values, lock and mark."""
    disc = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[row]))['discs'][0]
    shown = {k: disc[k] for k in ('slotKey', 'level', 'rarity', 'mainStatKey', 'substats', 'observedValues')}
    shown.update(setKey=NAMES[row['setKey']], markState='unmarked', lockState='unlocked', ownerState='bag', location='')
    shown['fingerprint'] = fingerprint(shown)
    return shown


def calibrate(root, rows, login):
    cn = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=rows))
    cn.update(verifiedLogin=dict(account=root.name, login=login, started=1.0), exportFile=str(root/f'{login}.json'),
              exportWrittenNs=len(login), exportStamp=[1, 2, 3, len(login)])
    save(root/'cn-inventory.json', cn)
    return [reading(r) for r in reversed(rows)]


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

        def front_row(scanner, total, guard, count, *, previous=None, exact=False):
            assert total == len(shelf)
            calls.append((count, exact, previous is not None))
            return shelf[:count] if exact else shelf[:min(3, total)]

        def day(expected_call):
            calls.clear()
            with (patch('drive_disc_manager.recent_discs.read_front_row', front_row),
                  patch('drive_disc_manager.recent_discs.leave_disc_detail'),
                  patch('drive_disc_manager.recent_discs.describe', return_value=[]),
                  patch('drive_disc_manager.scanner_ocr.adapter.scanner_status', return_value=(True, '')),
                  patch('drive_disc_manager.scanner_data.prepare'),
                  patch('drive_disc_manager.warehouse.enter_warehouse', side_effect=lambda *_: len(shelf))):
                count = daily_read(app, pinned, root/'no-wiki.json')
            assert calls == [expected_call], calls
            recent = read(root/'recent-discs.json')
            assert recent['warehouseCount'] == len(shelf) and len(recent['discs']) == count
            assert (root/'cn-inventory.json').read_bytes() == cn_bytes
            return count, read(root/daily_stock.FILE)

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

        # No growth, then the same count after one drop and one disposal: the latest-disc preview only.
        assert day((3, False, True))[1] == first
        removed = shelf.pop(4)
        shelf.insert(0, reading(DROPS[1]))
        assert day((3, False, True))[1] == first
        shelf.pop(0)
        shelf.insert(4, removed)
        print('PASS zero growth and a same-count change add nothing')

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
        save(root/'config.json', dict(defaults(), inventorySource='cn_export', auto_sync=False, includeOwned=False,
                                      profiles=[], reserve=0, aliases=NAMES))
        report = preview(root, refresh=False, daily=True)
        assert report['dailyOcrCount'] == 3 and report['inventory'] == digest(cn), report.get('dailyOcrCount')
        assert sorted(r['id'] for r in report['discs'] if r.get('dailyOcr')) == ['ocr-new/1', 'ocr-new/2', 'ocr-new/3']
        authoritative = preview(root, refresh=False)
        assert 'dailyOcrCount' not in authoritative and len(authoritative['discs']) == 5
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

        # A shrink keeps the record as it is.
        dropped = shelf.pop(6)
        assert day((3, False, True))[1] == spliced
        shelf.insert(6, dropped)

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


if __name__ == '__main__':
    smoke()
