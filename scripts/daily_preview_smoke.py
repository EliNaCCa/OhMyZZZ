"""Provisional CN rows rank in previews without acquiring game-action identities."""
import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from drive_disc_manager.optimizer import STATS, exported_s_main
from drive_disc_manager.planner import plan
from drive_disc_manager.store import defaults, digest, fingerprint, read, save


def disc(slot, uid, *, daily=False, variant=False):
    main = ('hp', 'atk', 'def', 'hp_', 'ice_dmg_', 'atk_')[slot-1]
    subs = ('crit_', 'crit_dmg_', 'hp' if variant else 'pen')
    row = dict(id=uid, setKey='SwingJazz', slotKey=str(slot), level=0, rarity='S', mainStatKey=main,
               substats=[dict(key=key, upgrades=1) for key in subs], location='', ownerState='unknown',
               lock=False, lockState='unknown', trash=False, markState='unknown',
               observedValues=dict(main={main:exported_s_main(main, 0)}, subs={key:STATS[key][1] for key in subs}))
    if daily:
        row['dailyOcr'] = True
    return row


def inventory(rows, *, daily=0):
    z = dict(format='ZOD', version=1, dbVersion=2, source='zzz-drive-exporter', networkPreview=True,
             discs=rows, characters=[], wengines=[])
    if daily:
        z['dailyOcrCount'] = daily
    return z


def smoke():
    canonical = inventory([disc(slot, str(slot)) for slot in range(1, 7)])
    temporary = disc(6, 'ocr-new/0', daily=True, variant=True)
    fp = fingerprint(temporary)
    combined = inventory([*canonical['discs'], temporary], daily=1)
    cfg = dict(defaults(), includeOwned=False, reserve=0, protect15=False,
               profiles=[dict(name='冰队', request=dict(characterName='艾莲'))])

    def candidates(_url, _profile, pool, _current):
        assert fp in {row['id'] for row in pool}
        return [dict(ids=[str(slot) for slot in range(1, 6)]+[fp], outputScore=100, critRate=100)]

    report = plan(combined, cfg, {}, {'SwingJazz':'摇摆爵士'}, candidates)
    assert not report['issues']
    assert report['assignments']['冰队']['ids'][-1] == fp
    assert 'ocr-new/0' not in report['assignments']['冰队']['ids']
    row = report['discs'][-1]
    assert row['dailyOcr'] and row['buildId'] == fp and row['pinKeys'][0] == fp
    assert 'exportUid' not in row and not any(key.startswith('cn-uid/') for key in row['pinKeys'])
    assert '配队 · 冰队' in row['reasons'] and '增量 OCR 待网络校准' in row['explanation'][0]

    duplicate = dict(temporary, id='ocr-new/1')
    duplicated = inventory([*combined['discs'], duplicate], daily=2)
    def canonical_only(_url, _profile, pool, _current):
        assert fp not in {row['id'] for row in pool}
        return [dict(ids=[str(slot) for slot in range(1, 7)], outputScore=100, critRate=100)]
    copies = plan(duplicated, cfg, {}, {'SwingJazz':'摇摆爵士'}, canonical_only)
    new_rows = copies['discs'][-2:]
    assert len(new_rows) == 2 and {row['id'] for row in new_rows} == {'ocr-new/0', 'ocr-new/1'}
    assert {row['buildId'] for row in new_rows} == {'ocr-new/0', 'ocr-new/1'}
    assert all('exportUid' not in row for row in new_rows)

    display_only = plan(combined, dict(cfg, profiles=[], autoUpgrade=True), {}, {'SwingJazz':'摇摆爵士'})
    provisional = display_only['discs'][-1]
    assert all(key not in provisional for key in ('checkForDiscard', 'upgrade', 'upgradeFloor', 'spendingFloors', 'outgrown'))
    protected = plan(combined, dict(cfg, profiles=[], pins=[fp]), {}, {'SwingJazz':'摇摆爵士'})['discs'][-1]
    assert '手动保护' in protected['reasons']
    verified_copy = dict(temporary, id='106')
    verified_copy.pop('dailyOcr')
    verified = inventory([*canonical['discs'], verified_copy])
    migrated = plan(verified, dict(cfg, profiles=[], pins=[fp]), {}, {'SwingJazz':'摇摆爵士'})['discs'][-1]
    assert migrated['exportUid'] == '106' and migrated['pinKeys'][0] == 'cn-uid/106'
    assert '手动保护' in migrated['reasons']

    from drive_disc_manager.service import preview
    with TemporaryDirectory() as directory:
        root = Path(directory)
        save(root/'config.json', dict(defaults(), inventorySource='cn_export', auto_sync=False,
                                      includeOwned=False, profiles=[], reserve=0))
        save(root/'cn-inventory.json', canonical)
        before = (root/'cn-inventory.json').read_bytes()
        with patch('drive_disc_manager.service.daily_preview_inventory', return_value=combined):
            displayed = preview(root, refresh=False, daily=True)
        assert displayed['inventory'] == digest(canonical)
        assert displayed['previewInventory'] == digest(combined) and displayed['dailyOcrCount'] == 1
        assert '增量 OCR 待网络校准' in displayed['warnings'][-1]
        assert (root/'cn-inventory.json').read_bytes() == before
        try:
            preview(root, refresh=False, cn_plan=displayed)
        except ValueError as error:
            assert '不能用于游戏操作' in str(error)
        else:
            raise AssertionError('a display-only report authorized game actions')
        with patch('drive_disc_manager.service.daily_preview_inventory', side_effect=AssertionError('authoritative overlay')):
            authoritative = preview(root, refresh=False)
        assert authoritative['inventory'] == digest(canonical) and 'dailyOcrCount' not in authoritative
        assert len(authoritative['discs']) == 6
        with patch('drive_disc_manager.service.daily_preview_inventory', return_value=canonical):
            unchanged = preview(root, refresh=False, daily=True)
        assert 'previewInventory' not in unchanged and 'dailyOcrCount' not in unchanged
        assert not unchanged['warnings'] and len(unchanged['discs']) == 6
    return combined, cfg


def ui_smoke(home, combined):
    import os
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path.insert(0, str(home/'src'))
    from PySide6.QtWidgets import QApplication
    from one_dragon.utils import os_utils
    import game_data_fixture
    from drive_disc_manager import daily_stock
    from drive_disc_manager.manager_app import ManagerApp
    from drive_disc_manager.service import preview
    from drive_disc_manager.settings import ManagerInterface

    app = QApplication([])
    with TemporaryDirectory() as directory:
        tmp = Path(directory)
        os_utils.set_work_dir(str(tmp))
        root = tmp/'accounts'/'1'
        game_data_fixture.install(root)
        cfg = dict(defaults(), inventorySource='cn_export', auto_sync=False, includeOwned=False, profiles=[], reserve=0)
        save(root/'config.json', cfg)
        canonical = inventory(combined['discs'][:6])
        canonical.update(verifiedLogin=dict(account='1', login='week', started=1.0),
                         exportFile=str(root/'week.json'), exportWrittenNs=1, exportStamp=[1, 2, 3, 4])
        save(root/'cn-inventory.json', canonical)
        first = dict(combined['discs'][-1])
        first.pop('dailyOcr')
        def write_state(rows):
            save(root/daily_stock.FILE, dict(version=daily_stock.VERSION, generation=daily_stock.generation(root, canonical),
                                            discs=rows, next=len(rows)+1))
        write_state([first])
        preview(root, refresh=False, daily=True)
        ctx = SimpleNamespace(current_instance_idx=1, get_plugin_data_dir=lambda _:root.parent,
                              game_account_config=SimpleNamespace(game_refresh_hour_offset=4),
                              run_context=SimpleNamespace(is_context_stop=True))
        manager = SimpleNamespace(ctx=ctx, root=root, account=1, group='one_dragon',
                                  round_success=lambda message:message, round_fail=lambda message:'FAIL '+message)
        with (patch('drive_disc_manager.reader_region.align_source'),
              patch('drive_disc_manager.cn_reader.current_status', return_value=(None, '等待本周登录库存')),
              patch('drive_disc_manager.recent_discs.daily_read', return_value=3)):
            status = ManagerApp.manage_inventory(manager)
        assert not status.startswith('FAIL'), status
        assert '已读最近 3 张盘 · 增量 OCR 待网络校准 1 张' in status
        # A second day on the same weekly export should count as a successful OCR run even with automation on.
        from drive_disc_manager.incremental_marks import FILE as CHECKPOINT
        save(root/'config.json', dict(cfg, applyMarkers=True, autoUpgrade=True))
        save(root/CHECKPOINT, dict(version=1, account='1', file=canonical['exportFile'], facts={'1': {}}, finished=2))
        with (patch('drive_disc_manager.reader_region.align_source'),
              patch('drive_disc_manager.cn_reader.current_status', return_value=(None, '等待本周登录库存')),
              patch('drive_disc_manager.recent_discs.daily_read', return_value=3) as daily_read,
              patch('drive_disc_manager.cn_export.refresh', side_effect=ValueError('需走库存核对'))):
            assert ManagerApp.manage_inventory(manager) == status
            daily_read.assert_called_once()
            with patch('drive_disc_manager.upgrade.pending_trial', return_value={'uid': '1'}):
                assert ManagerApp.manage_inventory(manager) == 'FAIL 需走库存核对'
            (root/CHECKPOINT).unlink()
            assert ManagerApp.manage_inventory(manager) == 'FAIL 需走库存核对'
        daily_report = read(root/'cn-preview.json')
        assert daily_report['dailyOcrCount'] == 1 and len(daily_report['discs']) == 7
        widget = ManagerInterface(ctx)
        widget.on_interface_shown()
        assert not widget.preview_stale, widget.status.text()
        assert len(widget.rows) == 7 and '增量 OCR 待网络校准 1 张' in widget.warehouse_summary.text()
        item = widget.table.item(6, 0)
        assert item.text().startswith('增量 OCR · ') and 'ocr-new/0' in item.toolTip()
        second = disc(5, 'ocr-new/1', daily=True, variant=True)
        second.pop('dailyOcr')
        write_state([second, first])
        widget.reload()
        assert widget.preview_stale and '库存' in widget.status.text()
        write_state([first])
        widget.reload()
        assert not widget.preview_stale
        widget.table.selectRow(6)
        with patch.object(widget, 'refresh_saved_preview') as refresh:
            widget.pin()
            refresh.assert_called_once()
        assert read(root/'config.json')['pins'] == [fingerprint(combined['discs'][-1])]
        widget.close()
        app.processEvents()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path)
    args = parser.parse_args()
    combined, _ = smoke()
    print('PASS daily OCR ranking, fingerprint protection and authoritative digest separation')
    if args.home:
        ui_smoke(args.home.resolve(), combined)
        print('PASS daily OCR warehouse notice, protection and digest staleness UI')
