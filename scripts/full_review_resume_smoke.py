"""Whole-warehouse review on a scaled warehouse that reaches the real end: 103 discs, so the last screen's bottom row
holds four. Equal-looking discs stay at their own places, the bottom row is clicked only on the last screen, and a
missed click is reselected. A review cut off mid-way, on an account with no earlier OCR inventory, keeps its last
screen in the account folder and publishes nothing; a resume cut off again moves the checkpoint on. Rerunning
OhMyZZZ normally continues it without OCRing the prefix again, even with no conflicting login inventory, after
rereading the warehouse's top row and the saved screen; one dropped wheel step is caught by the scrollbar. A
publication cut off after the whole read is retried. Another account's checkpoint, another warehouse total,
another game process, a changed disc at the top or inside the saved screen, or a later plugin write starts over.
The CN inventory is never touched, and every outcome is checked place by place: no disc missing, none twice.
"""
import argparse
import sys
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

TOTAL = 103


class Warehouse:
    """The game's list as read_front_row sees it: one wheel step moves one row, the list stops at its end."""

    def __init__(self, discs):
        self.discs = discs
        self.position = 0
        self.selected = None
        self.reads = []
        self.missed = []
        self.drop = 0           # wheel steps the game swallows
        self.stop_after = None  # reads before the window loses focus
        self.game = 'game-1'

    @property
    def last_start(self):
        return ((len(self.discs)-1)//9 - 3)*9

    def guard(self):
        if self.stop_after is not None and len(self.reads) >= self.stop_after:
            raise ValueError('游戏窗口已失去焦点')

    def scroll(self, delta, _center):
        if delta == 1 and self.drop:
            self.drop -= 1
            return
        self.position = min(max(self.position + 9*delta, 0), self.last_start)

    def click(self, point):
        row, col = (point.y-275)//174, (point.x-167)//135
        if row == 3 and self.position < self.last_start:
            raise AssertionError('bottom row clicked before the last screen')
        if row == 0 and self.position:
            raise AssertionError('top edge clicked after the first screen')
        if self.position and col == 2 and not self.missed:
            self.missed.append((point.x, point.y, self.selected))
            return True
        self.selected = self.position + row*9 + col
        assert self.selected < len(self.discs)
        return True

    def read(self, _scanner, _total, guard, *, target, confirm, require_controls, frame, header, controls):
        from drive_disc_manager.disc_probe import SelectionUnconfirmed
        from drive_disc_manager.store import fingerprint
        assert not confirm and not require_controls
        assert header(None, frame) == ('驱动仓库', len(self.discs))
        guard()
        if self.missed and self.missed[-1] == (target.x, target.y, self.selected):
            raise SelectionUnconfirmed('selection stayed on the previous card')
        self.reads.append(self.selected)
        disc = self.discs[self.selected]
        return dict(disc, fingerprint=fingerprint(disc))


def make_discs():
    # Neighbouring pairs are identical discs; levels and marks keep the pairs apart.
    return [dict(setKey="Dawn'sBloom", slotKey='4', rarity='S', level=i//2 % 15, mainStatKey='anomProf',
                 substats=[dict(key=k, upgrades=1) for k in ('def_', 'hp_', 'pen')],
                 observedValues=dict(main=dict(anomProf=23), subs={'def_': 4.8, 'hp_': 3, 'pen': 9}),
                 markState='marked' if i//2 % 7 == 0 else 'unknown', lockState='locked' if i == 3 else 'unknown',
                 ownerState='bag', location='')
            for i in range(TOTAL)]


def smoke(home, tmp):
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src'), str(home/'plugins')]
    from one_dragon.base.geometry.point import Point
    from one_dragon.utils import os_utils
    from drive_disc_manager import full_review
    from drive_disc_manager.full_review import CHECKPOINT, pending, scan_conflict
    from drive_disc_manager.manager_app import ManagerApp
    from drive_disc_manager.scanner_ocr.adapter import Grid
    from drive_disc_manager.store import config, digest, fingerprint, read, save

    os_utils.set_work_dir(str(tmp))
    wh = Warehouse(make_discs())
    points = [[Point(167+135*c, 319+174*r) for c in range(9)] for r in range(4)]
    grid = Mock()
    grid._detect_points.side_effect = lambda _: [p for r, row in enumerate(points) for c, p in enumerate(row)
                                                 if wh.position + r*9 + c < len(wh.discs)]
    grid._resolve_grid.return_value = points, ''
    grid.ctx.controller.scroll.side_effect = wh.scroll
    grid.ctx.controller.click.side_effect = wh.click
    import numpy as np
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    grid._stable_screenshot.return_value = frame
    scanner = Obj(ctx=Obj(ocr=None), drive_disk_scanner=grid, _ensure_screen_areas=lambda: None,
                  screenshot=lambda: frame)
    root = tmp/'accounts'/'1'
    cfg = dict(config(root), inventorySource='cn_export', run_scanner=True, autoFullReview=True)
    save(root/'config.json', cfg)
    cn = {'discs': ['previous'], 'exportFile': str(tmp/'gone.json')}
    save(root/'cn-inventory.json', cn)
    checkpoint = root/CHECKPOINT

    def published():
        total = len(wh.discs)
        saved = read(root/'inventory.json')['discs']
        assert [d['id'] for d in saved] == [f'zzz_disc_{p}' for p in range(1, total+1)]
        assert [fingerprint(d) for d in saved] == [fingerprint(d) for d in wh.discs]
        assert [d['observedGrade'] for d in saved] == [d['rarity'] for d in wh.discs]
        assert [(d['lockState'], d['observedValues']) for d in saved] == [(d['lockState'], d['observedValues'])
                                                                          for d in wh.discs]
        order = read(root/'acquisition-scan.json')
        assert (order['status'], order['total'], order['ordered']) == ('complete', total, total)
        assert order['rows']['1']['orderNumber'] == total and order['rows'][str(total)]['orderNumber'] == 1
        assert read(root/'cn-inventory.json') == cn and not checkpoint.exists()

    def fresh():
        """The whole warehouse was read again from its top, every place once."""
        start = wh.reads.index(0, 1) if wh.reads.count(0) > 1 else 0
        assert wh.reads[start:start+27] == list(range(27)) and wh.reads[start:].count(9) == 1
        assert set(range(len(wh.discs))) <= set(wh.reads[start:])

    def stopped(run, after):
        """run() is cut off when the window loses focus after `after` readings; nothing is published."""
        before = read(root/'inventory.json', {})
        wh.reads.clear()
        wh.stop_after = after
        try:
            run()
        except ValueError as exc:
            assert '失去焦点' in str(exc)
        else:
            raise AssertionError('the interruption was not raised')
        wh.stop_after = None
        record = read(checkpoint)
        assert (record['account'], record['game'], record['total']) == ('1', wh.game, len(wh.discs))
        assert record['reason'].startswith('本轮读取') and record['thumb'] == [1, 4+record['start'], 5, 22]
        assert [digest({k: v for k, v in d.items() if k != 'fingerprint'}) for d in record['discs']] == \
               [digest(d) for d in wh.discs[:record['start']+27]]
        assert read(root/'inventory.json', {}) == before and read(root/'cn-inventory.json') == cn
        return record

    def interrupted():
        """A fresh review cut off in its sixth screen: screens 1-5 read 27 + 4 * 9 discs, the last one at 36."""
        reason = f'本轮读取 1385 张，游戏仓库 {len(wh.discs)} 张'
        assert stopped(lambda: scan_conflict(root, scanner, wh.guard, reason=reason), 27 + 4*18 + 5)['start'] == 36

    class Manager:
        manage_inventory = ManagerApp.manage_inventory
        round_fail = staticmethod(str)
        round_success = staticmethod(lambda message: (_ for _ in ()).throw(AssertionError(message)))
    manager = Manager()
    manager.root, manager.account, manager.group = root, 1, 'one_dragon'
    manager.ctx = Obj(current_instance_idx=1, controller=Obj(game_win=Obj(is_win_active=True)),
                      game_account_config=Obj(game_refresh_hour_offset=4),
                      run_context=Obj(is_context_running=True, get_application=lambda *_: scanner))

    with ExitStack() as stack:
        for name, value in [
                ('drive_disc_manager.full_review.enter_warehouse', lambda *_: len(wh.discs)),
                ('drive_disc_manager.full_review.game_identity', lambda _: wh.game),
                ('drive_disc_manager.recent_discs.guarded', lambda *_: nullcontext(Grid(grid))),
                ('drive_disc_manager.recent_discs.newest_first', lambda *_: True),
                ('drive_disc_manager.recent_discs.warehouse_header', lambda *_: ('驱动仓库', len(wh.discs))),
                ('drive_disc_manager.recent_discs.scroll_thumb', lambda _: (1, 4+wh.position, 5, 22)),
                ('drive_disc_manager.recent_discs.viewport_stamp', lambda _, col, thumb=None: (wh.position, col)),
                ('drive_disc_manager.recent_discs.read_selected', wh.read),
                ('drive_disc_manager.recent_discs.sleep', lambda _: None),
                ('drive_disc_manager.reader_region.align_source', lambda *_: None),
                ('drive_disc_manager.manager_app.rule_snapshot', lambda *_, **__: (cfg, {})),
                ('drive_disc_manager.scanner_ocr.adapter.scanner_status', lambda *_: (True, '')),
                ('drive_disc_manager.scanner_data.prepare', lambda _: None)]:
            stack.enter_context(patch(name, value))

        interrupted()
        assert not (root/'inventory.json').exists()
        assert wh.missed and sum((call.args[0].x, call.args[0].y) == wh.missed[0][:2]
                                 for call in grid.ctx.controller.click.call_args_list) >= 2

        # Resumed, then cut off again two screens on: the checkpoint moves to the last screen that matched.
        assert stopped(lambda: scan_conflict(root, scanner, wh.guard), 9 + 18 + 2*18 + 3)['start'] == 54
        assert wh.reads[:27] == [*range(9), *range(45, 63)] and not (root/'inventory.json').exists()

        # Rerun: a dropped wheel step on the way, then the publication is cut off after the whole read.
        wh.reads.clear()
        wh.drop = 1
        with patch.object(full_review, 'import_inventory', side_effect=OSError('磁盘已拔出')):
            try:
                scan_conflict(root, scanner, wh.guard)
            except OSError:
                pass
            else:
                raise AssertionError('publication was not cut off')
        assert wh.drop == 0 and wh.reads[:9] == list(range(9)) and wh.reads[9:27] == list(range(63, 81))
        assert not set(wh.reads) & set(range(9, 63)), 'the saved prefix was read again'
        assert set(range(81, TOTAL)) <= set(wh.reads) and wh.position == wh.last_start
        complete = read(checkpoint)
        assert len(complete['discs']) == TOTAL and complete['start'] == wh.last_start
        assert not (root/'inventory.json').exists() and read(root/'cn-inventory.json') == cn

        # Rerun OhMyZZZ normally with no login inventory at all: the saved whole read is checked and published.
        wh.reads.clear()
        result = manager.manage_inventory()
        assert result == '本轮读取 1385 张，游戏仓库 103 张 · 已完成全仓复核 103 张，保留上次国服库存', result
        assert wh.reads == [*range(9), *range(81, 99)]
        published()

        # A whole read whose checkpoint outlived its publication may publish again; a plugin write ends it.
        save(checkpoint, complete)
        assert pending(root) == complete['reason']
        save(root/'markers.json', {'fp': dict(state='marked')})
        assert pending(root) is None and not checkpoint.exists()

        # A same-count edit inside the saved screen starts over in the same run.
        interrupted()
        wh.discs[50] = dict(wh.discs[50], lockState='locked')
        wh.reads.clear()
        assert scan_conflict(root, scanner, wh.guard) == TOTAL
        assert wh.reads[:16] == [*range(9), *range(45, 51), 50]
        fresh()
        published()

        # So does one at the top of the warehouse, before the list is scrolled at all.
        interrupted()
        wh.discs[2] = dict(wh.discs[2], lockState='locked')
        wh.reads.clear()
        assert scan_conflict(root, scanner, wh.guard) == TOTAL
        assert wh.reads[:4] == [0, 1, 2, 2] and max(wh.reads[:4]) < 9
        fresh()
        published()

        # Another account's checkpoint is dropped before anything is read.
        interrupted()
        save(checkpoint, dict(read(checkpoint), account='2'))
        wh.reads.clear()
        assert scan_conflict(root, scanner, wh.guard) == TOTAL
        assert wh.reads.count(0) == 1
        fresh()
        published()

        # The game restarted: likewise.
        interrupted()
        wh.game = 'game-2'
        wh.reads.clear()
        assert scan_conflict(root, scanner, wh.guard) == TOTAL
        assert wh.reads.count(0) == 1
        fresh()
        published()

        # A new disc arrived: the warehouse total no longer matches, so all 104 are read again.
        interrupted()
        wh.discs.insert(0, dict(wh.discs[28], lockState='locked'))
        wh.reads.clear()
        assert scan_conflict(root, scanner, wh.guard) == TOTAL + 1
        assert wh.reads.count(0) == 1
        fresh()
        published()

        wh.reads.clear()
        def expected(index, reading):
            return reading['fingerprint'] == fingerprint(wh.discs[index])
        assert scan_conflict(root, scanner, wh.guard, reference=expected) == len(wh.discs)
        assert wh.reads == list(range(len(wh.discs)))
        published()

        wh.reads.clear()
        assert scan_conflict(root, scanner, wh.guard,
                             reference=lambda i, reading: i != 40 and expected(i, reading)) == len(wh.discs)
        assert wh.reads[:41] == list(range(41)) and wh.reads[41:68] == [*range(9), *range(18, 36)]
        assert 40 in wh.reads[68:]
        published()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    with TemporaryDirectory() as directory:
        smoke(parser.parse_args().home.resolve(), Path(directory))
    print('PASS whole review to the real end, interruption without earlier OCR, resume without the prefix, '
          'publication retry; account, total, game and changed-disc mismatches start over')
