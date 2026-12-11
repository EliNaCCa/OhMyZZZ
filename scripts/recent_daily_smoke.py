"""Replay saved drops through the daily reader and its embedded result view."""
import argparse
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch


def smoke(home, sample):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src'), str(home/'plugins')]
    from PySide6.QtWidgets import QApplication
    from one_dragon.utils import os_utils
    from drive_disc_manager.manager_app import ManagerApp
    from drive_disc_manager.settings import ManagerInterface
    from drive_disc_manager.store import config, read, save

    qt = QApplication([])
    os_utils.set_work_dir(str(home))
    observed = read(sample)
    discs = observed['discs'][:3]
    assert discs and observed['status'] == 'verified'
    if len(observed['discs']) >= 4:
        replay_recent_window(observed)
    # The fixture scanners carry no parser to prepare.
    with TemporaryDirectory() as directory, patch('drive_disc_manager.scanner_data.prepare'):
        root = Path(directory)/'1'
        cfg = dict(config(root), inventorySource='cn_export', auto_sync=False, applyMarkers=True, includeOwned=False,
                   reserve=0, reserve_rules=[dict(purpose='混合用途', count=1, stats=['anomProf', 'crit_dmg_', 'pen'])])
        save(root/'config.json', cfg)
        src = sample.parent
        for file in ('rules.json', 'owned-agents.json'):
            if (src/file).is_file():
                save(root/file, read(src/file))
        from drive_disc_manager.store import equipment_key, equipment_keys, equipment_names
        from drive_disc_manager.scanner_ocr.adapter import wiki_path
        names = equipment_names(read(wiki_path(), {}))
        rules = read(root/'rules.json', {})
        fields = rules.setdefault('fields', {})
        first = discs[0]
        suit = equipment_key(first['setKey'], names, equipment_keys(names))
        fields[f'matrix/{suit}/{first["slotKey"]}'] = [first['mainStatKey']]
        from drive_disc_manager.roster import agent_id
        cfg['futureAgents'] = [agent_id('Astra Yao')]
        fields['build/Astra Yao/sets4'] = ['MoonlightLullaby']
        fields['build/Astra Yao/slot5'] = ['ATK']
        save(root/'config.json', cfg)
        save(root/'rules.json', rules)
        # Replay one real same-slot peer from the saved scan, not the entire bag.
        past = read(src/'scan-observations.json')
        peer = next(d for d in past['rows'] if d['setKey'] == discs[0]['setKey'] and
                    d['slotKey'] == discs[0]['slotKey'] and d['mainStatKey'] == discs[0]['mainStatKey'] and
                    (d.get('observedValues') or {}).get('subs') == {'crit_dmg_':4.8,'pen':9,'hp_':3})
        save(root/'scan-observations.json', dict(at=past['at'], total=past['total'], rows=[peer]))
        scanner = NS(config=NS(scan_drive_disk=True), _ensure_screen_areas=lambda: None)
        ctx = NS(current_instance_idx=1, get_plugin_data_dir=lambda _: root.parent,
                 controller=NS(game_win=NS(is_win_active=True)),
                 run_context=NS(is_context_running=True, is_context_stop=False,
                                is_app_registered=lambda _:True, get_config=lambda *_:scanner.config,
                                get_application=lambda *_:scanner))
        class Manager:
            manage_inventory = ManagerApp.manage_inventory
            recent_when_waiting = ManagerApp.recent_when_waiting
            round_fail = staticmethod(str)
            round_success = staticmethod(lambda _: (_ for _ in ()).throw(AssertionError('partial recorded as complete')))
        manager = Manager()
        manager.root, manager.account, manager.ctx, manager.group = root, 1, ctx, 'one_dragon'
        with (patch('drive_disc_manager.recent_discs.leave_disc_detail'),
              patch('drive_disc_manager.warehouse.enter_warehouse', return_value=observed['warehouseCount']),
              patch('drive_disc_manager.recent_discs.read_front_row', return_value=discs) as front):
            result = manager.manage_inventory()
            assert f'已记录当前筛选下最近的 {len(discs)} 张盘' in result, result
            assert front.call_count == 1 and front.call_args.args[-1] == 3
            assert front.call_args.kwargs['previous']['warehouseCount'] == past['total']
            original = read(root/'recent-discs.json')
            assert original['discs'] == discs and all(r['suggestion'] for r in original['rows'])
            assert '有效 2 档，这张 1 档' in original['rows'][0]['reference']
            assert all('basis' not in row for row in original['rows'])
            save(root/'config.json', dict(cfg, inventorySource='network'))
            with patch('drive_disc_manager.network_reader.socket.create_connection', side_effect=ConnectionRefusedError()):
                assert '已记录当前筛选下最近的' in manager.manage_inventory()
            saved = read(root/'recent-discs.json')
            assert front.call_args.kwargs['previous'] == original
            assert saved['rows'] == original['rows'] and front.call_count == 2
            with patch('drive_disc_manager.network_reader.capture', side_effect=ValueError('账号不符')):
                assert manager.manage_inventory() == '账号不符' and front.call_count == 2
            assert read(root/'recent-discs.json') == saved
            for f in ('inventory.json', 'cn-inventory.json', 'network-inventory.json', 'markers.json', 'upgrade-result.json'):
                assert not (root/f).exists(), f

            # First CN export, no checkpoint. Replay only the grid entry and the three observed drops.
            from contextlib import nullcontext
            from unittest.mock import Mock
            import numpy as np
            from one_dragon.base.operation.operation_base import OperationResult
            sample_disc = {k:discs[0][k] for k in ('slotKey', 'level', 'rarity', 'setKey', 'mainStatKey', 'substats')}
            sample_disc.update(id='101', location='', lock=False, trash=False)
            # One simulated +15 spare with six proficiency rolls. The recorded +0
            # can reach only five in that use, including all remaining tiers.
            cfg.update(reserve=0, reserve_rules=[dict(purpose='异常精通', count=1, stats=['anomProf'])])
            sample_disc.update(level=15, substats=[dict(key=k, upgrades=v) for k,v in
                               [('anomProf',6), ('def',1), ('hp',1), ('crit_',1)]])
            save(root/'config.json', cfg)
            save(root/'exports/zzz-drives-zood-v1.json', dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[sample_disc]))
            total = observed['warehouseCount']
            ctx.ocr = NS(run_ocr=Mock(return_value={f'驱动仓库 [ {total} / {total + 1} ]':[NS(confidence=.99)]}))
            scanner.ctx = ctx
            grid = NS(execute=Mock(return_value=OperationResult(False, '正常进入逐盘核对')))
            scanner.drive_disk_scanner = grid
            scanner.execute = lambda: grid.execute()
            scanner._open_export = lambda _: None
            scanner.screenshot = lambda: np.zeros((1080,1920,3), dtype=np.uint8)
            with (patch('drive_disc_manager.scan_marks.capture_marks', return_value=nullcontext(None)),
                  patch('drive_disc_manager.scan_observations.save_interrupted_scan')):
                mismatch = manager.manage_inventory()
                assert f'游戏仓库有 {total} 张' in mismatch and '本轮库存有 1 张' in mismatch and front.call_count == 3, mismatch
                assert grid.execute.call_count == 0 and not (root/'inventory.json').exists()
                from datetime import datetime
                cn = read(root/'cn-inventory.json')
                stamp = datetime.fromtimestamp(cn['exportWrittenNs'] / 1e9).strftime('%m-%d %H:%M')
                compared = read(root/'recent-discs.json')['rows']
                assert all(r.get('basis') == '国服导出 ' + stamp and 'reference' not in r for r in compared)
                assert compared[0]['suggestion'] == '跳过试强化' and '最多 5 档' in compared[0]['advice'], compared[0]
                before = (root/'recent-discs.json').read_bytes()
                with patch('drive_disc_manager.upgrade.pending_trial', return_value={'uid':'101'}):
                    assert '已记录' not in manager.manage_inventory()
                assert front.call_count == 3 and (root/'recent-discs.json').read_bytes() == before
                ctx.ocr.run_ocr.return_value = {'驱动仓库 [ 1 / 2000 ]':[NS(confidence=.99)]}
                with (patch('drive_disc_manager.upgrade.pending_trial', return_value={'uid':'101'}),
                      patch('drive_disc_manager.warehouse.enter_warehouse', return_value=1)):
                    matching = manager.manage_inventory()
                assert matching == '正常进入逐盘核对', matching
                assert grid.execute.call_count == 1 and not (root/'inventory.json').exists()
        ctx.run_context.is_context_running = False
        ctx.run_context.is_context_stop = True
        page = ManagerInterface(ctx)
        page.on_interface_shown()
        assert page.recent_result.isEnabled()
        page.recent_result.trigger()
        assert '参考国服导出' in page.probe_note.text()
        table = page.recent_table
        assert table.rowCount() == len(compared) and not table.isHidden()
        assert table.horizontalHeaderItem(1).text() == '读取时的建议'
        assert all(r['name'] in table.item(i, 0).text() and r['suggestion'] == table.item(i, 1).text()
                   for i, r in enumerate(compared))
        page.show_recent(original)
        assert original['rows'][0]['reference'] in table.item(0, 1).toolTip()
        three_rows_height = table.height()
        # Open the real DEF% disc, adjust a personal rule, and return to the same drop.
        from drive_disc_manager.store import known_agents
        save(root/'owned-agents.json', sorted(known_agents(src)))
        save(root/'config.json', cfg)
        save(root/'recent-discs.json', original)
        page.on_interface_shown()
        page.recent_result.trigger()
        table.itemActivated.emit(table.item(2, 0))
        assert page.tabs.currentWidget() is page.detail and '月光骑士颂' in page.detail.title.text()
        assert '不建议试强化' in page.detail.title.text(), page.detail.title.text()
        assert ('build/Astra Yao/slot5', '耀嘉音', '主属性不符') in page.detail.uses, page.detail.uses
        with patch.object(page, 'edit_quota', return_value=None) as edit:
            page.detail.quota.click()
            edit.assert_called_once_with(dict(set='MoonlightLullaby', slot='5', main='def_'), '通用')
        with patch.object(page, 'refresh_saved_preview', side_effect=page.reload):
            page.detail.pin.click()
        assert config(root)['pins'] and '手动保留' in page.detail.title.text()
        page.detail.back.emit()
        assert table.currentRow() == 2 and not table.isHidden() and table.rowCount() == 3
        table.itemActivated.emit(table.item(2, 0))
        save(root/'recent-discs.json', dict(original, discs=discs[:1], rows=original['rows'][:1]))
        page.reload()
        assert page.tabs.currentWidget() is page.navigation.pages['仓库预览'] and table.isHidden()
        print('PASS recent disc opens main-stat sources and spare settings, refreshes after pin, restores selection and handles replaced readings')
        if len(observed['discs']) >= 4:
            from drive_disc_manager.scanner_ocr.adapter import wiki_path
            from drive_disc_manager.recent_discs import describe
            four = dict(observed, discs=observed['discs'][:4])
            real_rows = describe(src, four, read(wiki_path(), {}))
            page.show_recent(dict(four, rows=real_rows))
            assert table.rowCount() == 4 and table.height() == three_rows_height
            last = real_rows[-1]
            assert table.item(3, 0).text() == f"{last['name']} {last['slot']} 号 +{last['level']}"
            assert [table.item(3, c).text() for c in (1, 2, 3)] == [last['suggestion'], last['main'], last['subs']]
        ctx.current_instance_idx = 2
        page.on_interface_shown()
        assert not page.recent_result.isEnabled() and not page.probe_note.text()
        assert table.isHidden() and table.rowCount() == 0
        print('PASS missing/offline reader, stale CN count before grid, pending trial, matching count enters grid, saved rows in UI')
        print([(r['name'],r['slot'],r['suggestion']) for r in saved['rows']])
        manager.round_success = str
        check_weekly(manager, root, cfg, sample_disc)


def check_weekly(manager, root, cfg, disc):
    from datetime import datetime, timezone
    from drive_disc_manager import cn_reader
    from drive_disc_manager.frequency import calibrated_logins, network_week
    from drive_disc_manager.store import save

    ctx = manager.ctx
    ctx.current_instance_idx = 1
    ctx.run_context.is_context_running = True
    ctx.game_account_config = NS(game_refresh_hour_offset=4)
    cfg = dict(cfg, applyMarkers=False, networkWeeklyLimit=1)
    save(root/'config.json', cfg)
    now = datetime(2026, 12, 6, 19, 59, tzinfo=timezone.utc).timestamp()
    week = network_week(now, 4)
    assert week != network_week(now+60, 4)

    def supply(login, started):
        path = (root/login/'inventory.json').resolve()
        save(path, dict(format='ZOOD', version=1, source='zzz-drive-exporter', discs=[disc],
                        loginInventory=dict(account=root.name, login=login, started=started)))
        save(root.parent/'_reader'/cn_reader.STATE, dict(account=root.name, started=started, currentFile=str(path)))

    supply('first', now-1)
    with (patch('time.time', return_value=now),
          patch('drive_disc_manager.warehouse.enter_warehouse', return_value=2) as warehouse,
          patch('drive_disc_manager.recent_discs.daily_read', return_value=3),
          patch('drive_disc_manager.full_review.scan_conflict', return_value=2) as review):
        assert '游戏仓库 2 张' in manager.manage_inventory()
        assert calibrated_logins(root, week) == []
        review.assert_not_called()
        old_inventory = (root/'cn-inventory.json').read_bytes()
        save(root/'config.json', dict(cfg, autoFullReview=True))
        assert '已完成全仓复核 2 张' in manager.manage_inventory()
        review.assert_called_once()
        assert (root/'cn-inventory.json').read_bytes() == old_inventory and calibrated_logins(root, week) == []
        save(root/'config.json', cfg)
        warehouse.return_value = 1
        assert '本轮库存 1 张' in manager.manage_inventory()
        supply('second', now)
        assert '日常增量读取' in manager.manage_inventory()
        save(root/'config.json', dict(cfg, networkWeeklyLimit=2))
        assert '本轮库存 1 张' in manager.manage_inventory()
        assert calibrated_logins(root, week) == ['first', 'second']
    with (patch('time.time', return_value=now+60),
          patch('drive_disc_manager.warehouse.enter_warehouse', return_value=1),
          patch('drive_disc_manager.recent_discs.daily_read', return_value=3)):
        assert '等待本周登录库存' in manager.manage_inventory()
        supply('next-week', now+60)
        save(root/'config.json', dict(cfg, networkWeeklyLimit=0))
        assert '日常增量读取' in manager.manage_inventory()
        save(root/'config.json', cfg)
        assert '本轮库存 1 张' in manager.manage_inventory()
        assert calibrated_logins(root, network_week(now+60, 4)) == ['next-week']
    print('PASS CN weekly quota, failed verification, daily fallback, disabled and rollover')



def replay_recent_window(record):
    from contextlib import nullcontext
    from unittest.mock import Mock
    import numpy as np
    from one_dragon.base.geometry.point import Point
    from drive_disc_manager.recent_discs import read_front_row
    from drive_disc_manager.scanner_ocr.adapter import Grid

    four = record['discs'][:4]
    # Across a row break, include a repeated drop and a pair resembling the
    # old leading pair earlier than the known net increase.
    drops = [*four, *four, four[2], four[2]]
    cards = [*drops, *four[:2]]
    total = record['warehouseCount']
    previous = dict(warehouseCount=total-len(drops), discs=four[:2])
    rows = [[Point(167+c*135,319+r*174) for c in range(9)] for r in range(2)]
    points = [p for line in rows for p in line][:len(cards)]
    grid = Mock()
    grid._detect_points.return_value = points
    grid._resolve_grid.return_value = rows, ''
    scanner = NS(ctx=NS(ocr=None), screenshot=lambda:np.zeros((1080,1920,3), dtype=np.uint8), drive_disk_scanner=grid)
    checked = []
    def read_card(scanner, total, guard, *, target, confirm, require_controls):
        assert confirm and require_controls
        idx = len(checked)
        assert (target.x,target.y) == (points[idx].x, points[idx].y-44)
        checked.append(cards[idx])
        return cards[idx]
    with (patch('drive_disc_manager.recent_discs.guarded', return_value=nullcontext(Grid(grid))),
          patch('drive_disc_manager.recent_discs.newest_first', return_value=True),
          patch('drive_disc_manager.recent_discs.warehouse_header', return_value=('驱动仓库',total)),
          patch('drive_disc_manager.recent_discs.scroll_thumb', return_value=(1,4,5,22)),
          patch('drive_disc_manager.recent_discs.read_selected', read_card),
          patch('drive_disc_manager.recent_discs.sleep')):
        assert read_front_row(scanner,total,lambda:None,3,previous=previous) == drops
        assert checked == cards
        # Same net total after a disposal. Four new positions precede the old pair.
        previous['warehouseCount'] = total
        previous['discs'] = [four[1], four[0]]
        cards = [*four, *previous['discs']]
        checked.clear()
        assert read_front_row(scanner,total,lambda:None,3,previous=previous) == four
        assert checked == cards
    print('PASS ten new positions across two rows, duplicate rolls, four drops with unchanged warehouse count')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('home', type=Path)
    parser.add_argument('sample', type=Path)
    args = parser.parse_args()
    smoke(args.home.resolve(), args.sample.resolve())
