"""One rule and one quota edited in a temporary OneDragon account, without a game."""
import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))     # the smokes' shared helpers (this folder)
import game_data_fixture


def smoke(home, tmp):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src'), str(home/'plugins')]
    from PySide6.QtWidgets import QApplication, QInputDialog
    from one_dragon.utils import os_utils
    from drive_disc_manager import subscriptions
    from drive_disc_manager.quota_editor import QuotaEditor
    from drive_disc_manager.settings import ManagerInterface
    from drive_disc_manager.store import config, digest, save

    app = QApplication([])
    os_utils.set_work_dir(str(home))
    account = tmp/'1'
    game_data_fixture.install(account)      # the names the page shows are the game's own data: it has to be there
    key = 'matrix/SwingJazz/5'
    save(account/'rules.json', dict(fields={key:['atk_']}, version='fixture'))
    context = SimpleNamespace(current_instance_idx=1, get_plugin_data_dir=lambda _:tmp)
    widget = ManagerInterface(context)
    widget.on_interface_shown()
    assert widget.auto_sync.isChecked() and '暂无记录' in widget.rule_stamp.text()
    assert widget.cfg['includeOwned'] and not widget.flags['protectNaturalCrit'].isHidden()
    assert widget.flags['protect15'].isHidden()
    started, proceed = Event(), Event()

    def source():
        started.set()
        assert proceed.wait(5)
        return {key:['def_']}, {'Set+Main':'42'}, {key:['Set+Main']}

    def finish():
        proceed.set()
        deadline = monotonic()+5
        while widget.rule_updates and monotonic() < deadline:
            app.processEvents()
            sleep(.005)
        assert not widget.rule_updates

    from drive_disc_manager import cn_live, cn_reader_release, game_data
    widget.cfg['inventorySource'] = 'cn_export'
    with patch.object(subscriptions, 'sources', side_effect=source) as fetch, \
         patch.object(cn_live, 'sync_tables', side_effect=lambda root: ()) as tables, \
         patch.object(game_data, 'sync_later', side_effect=lambda: True) as names, \
         patch.object(cn_reader_release, 'refresh', return_value='国服读取器已更新 · 1.0.0') as reader:
        widget.update_rules()
        assert started.wait(1) and not widget.sync_button.isEnabled()
        widget.update_rules()
        assert fetch.call_count == 1
        widget.rule_search.setText('5号')
        assert widget.visible_keys == [key]
        widget.editor.setPlainText('暂存的配置')
        finish()
        assert widget.rules['fields'][key] == ['def_'] and widget.editor.toPlainText() == '暂存的配置'
        assert widget.rule_stamp.toolTip() == widget.rules['version'] and '暂无记录' not in widget.rule_stamp.text()
        assert tables.call_count == names.call_count == 1
        reader.assert_called_once_with(account.parent/'_reader')

    def switch(*args):
        context.current_instance_idx = 2
        widget.on_interface_shown()
        return '继承上游', True

    with patch.object(QInputDialog, 'getItem', side_effect=switch):
        try:
            widget.edit_rule()
        except ValueError as exc:
            assert '账号已切换' in str(exc)
        else:
            raise AssertionError('rule dialog saved after account switch')
    assert not (account/'config.json').exists() and not (tmp/'2/config.json').exists()
    assert '暂存的配置' != widget.editor.toPlainText()

    context.current_instance_idx = 1
    run = context.run_context = SimpleNamespace(is_app_registered=lambda key: key == 'inventory_scan')
    option = SimpleNamespace(scan_drive_disk=False)
    def scanner_config(key, idx, group_id):
        assert (key,idx,group_id) == ('inventory_scan',1,'one_dragon')
        return option
    run.get_config = scanner_config
    cfg = config(account)
    group = dict(set='SwingJazz', slot='5', main='atk_')
    cfg['aliases'] = {'SwingJazz':'摇摆爵士'}
    broader = dict(set='摇摆爵士', count=3)
    cfg['reserve_rules'] = [broader, dict(set='摇摆爵士', slot=5, main='atk_', count=6)]
    save(account/'config.json', cfg)
    widget.on_interface_shown()
    assert widget.editor.toPlainText() == '暂存的配置'
    with patch.object(subscriptions, 'sources', side_effect=AssertionError('toggling must not fetch')):
        widget.auto_sync.click()
        assert config(account)['auto_sync'] is False and widget.editor.toPlainText() == '暂存的配置'
    widget.reset_text()
    original = json.loads(widget.editor.toPlainText())
    widget.editor.setPlainText(json.dumps(dict(original,reserve=9)))
    widget.auto_sync.click()
    assert config(account)['reserve'] == original['reserve']
    widget.save_text()
    assert config(account)['reserve'] == 9 and config(account)['auto_sync'] is True

    assert '开启「驱动盘」' in widget.scanner_note.text()
    option.scan_drive_disk = True
    widget.on_interface_shown()
    assert widget.scanner_note.isHidden()

    def inherit(dialog):
        assert dialog.custom.isChecked() and dialog.count.value() == 6
        assert '上级规则 3 张' in dialog.inherit.text()
        dialog.inherit.click()
        return True

    with patch.object(QuotaEditor, 'exec', inherit):
        assert widget.set_quota(dict(group, fp='fixture')) == '继承 · 通用'
    assert config(account)['reserve_rules'] == [broader]
    # Create a preset for a non-scanned set, then verify its scope on two different slots.
    page = widget.reserve_presets
    page.suit.setCurrentIndex(page.suit.findData('SwingJazz'))
    assert page.scope() == {'set':'SwingJazz'} and '通用 3 张' in page.current.text()
    page.slot.setCurrentIndex(page.slot.findData('5'))
    assert page.scope() == {'set':'SwingJazz', 'slot':'5'}

    def narrow(dialog):
        dialog.purpose.setCurrentText('偏暴击')
        dialog.custom.click()
        dialog.count.setValue(2)
        dialog.purpose.setCurrentText('偏暴伤')
        dialog.custom.click()
        dialog.count.setValue(4)
        return True

    with patch.object(QuotaEditor, 'exec', narrow):
        page.change.click()
    assert config(account)['reserve_rules'] == [broader, dict(set='SwingJazz', slot='5', purpose='偏暴击', count=2, stats=['crit_']),
                                               dict(set='SwingJazz', slot='5', purpose='偏暴伤', count=4, stats=['crit_dmg_'])]
    assert '偏暴伤 4 张' in page.current.text()
    page.slot.setCurrentIndex(page.slot.findData('4'))
    assert '偏暴伤' not in page.current.text()
    assert page.grid.rowCount() == 3
    from drive_disc_manager.purpose_editor import PurposeEditor
    assert '角色' in page.grid.item(0,4).text() and page.grid.item(2,4).text() == '暴击伤害'
    probe_row = dict(set='SwingJazz',slot='4',main='def_',fp='demo-ap',decision='弃置候选',marked=False,
                     keptBeforeReserves=False,level=0,ambiguous=False,managedSpareLock=False,rolls={'anomProf':1},development={'upgrades':4},review=[],
                     reasons=[],recommendations=[],explanation=[])
    draft = dict(config(account), reserve=0,reserve_rules=[])
    dialog = QuotaEditor(widget,{'set':'SwingJazz'},draft,{},'摇摆爵士',report={'discs':[probe_row]})
    def abnormal(editor):
        editor.name.setText('异常队')
        assert not editor.save_button.isEnabled()
        editor.checks['anomProf'].click()
        assert editor.save_button.isEnabled()
        return True
    with patch.object(PurposeEditor,'exec',abnormal):
        dialog.edit_purpose(new=True)
    dialog.try_button.click()
    assert '保留 0 → 1 张，其中备用 1 张' in dialog.impact.text()
    assert '异常队 1 张' in dialog.impact.text()
    dialog.count.setValue(2)
    assert not dialog.impact.text()
    dialog.purpose.setCurrentText('通用')
    dialog.purpose.setCurrentText('异常队')
    assert dialog.result_rules()[0] == [dict(set='SwingJazz',purpose='异常队',count=2,stats=['anomProf'])]
    assert draft['reserve_rules']==[] and probe_row['decision']=='弃置候选'
    dialog.inherit.click()
    assert dialog.stat_note.text() == '此用途未设名额'
    dialog.custom.click()
    assert dialog.stat_note.text() == '异常精通' and dialog.count.value() == 2
    dialog.purpose.setCurrentText('通用')
    def smart_sort(editor):
        assert editor.by_role.isChecked() and not editor.checks['crit_'].isEnabled()
        editor.by_role.click()
        assert editor.checks['crit_'].isEnabled()
        editor.by_role.click()
        return True
    with patch.object(PurposeEditor,'exec',smart_sort):
        dialog.edit_purpose(new=False)
    dialog.count.setValue(3)
    assert dialog.result_rules()[0][-1] == dict(set='SwingJazz',purpose='通用',count=3)
    cfg = config(account)
    cfg['profiles'] = [dict(name='临时队',request=dict(roleSystem='ATTACK',characterName='艾莲'))]
    save(account/'config.json', cfg)
    widget.on_interface_shown()
    token = widget.edit_token()
    save(account/'config.json', dict(config(account), reserve=8))
    widget.on_interface_shown()
    try:
        widget.edit_profile_fields(token, 0, {'simultaneous':'第一队'})
    except ValueError as exc:
        assert '配置已更新' in str(exc)
    else:
        raise AssertionError('stale team edit replaced a newer configuration')
    assert config(account)['reserve'] == 8 and 'simultaneous' not in config(account)['profiles'][0]
    newer = dict(config(account),reserve=7)
    widget.editor.setPlainText(json.dumps(dict(config(account),reserve=6)))
    save(account/'config.json',newer)
    try:
        widget.save_text()
    except ValueError as exc:
        assert 'reserve' in str(exc)
    else:
        raise AssertionError('concurrent change to the same advanced option was lost')
    assert config(account) == newer
    widget.reset_text()
    team = dict(config(account)['profiles'][0], simultaneous='第一队', tolerancePct=.3, sourceId='test-agent',
                mainWindow='常态', windows=[dict(name='常态',weight=1,buffs=[])])
    save(account/'config.json',dict(config(account), profiles=[team], fieldProfile=team['name'], run_scanner=True))
    widget.reload()
    with patch.object(QInputDialog, 'getText', return_value=('爆发队',True)):
        widget.profile_menu.menu().menuActions()[0].trigger()
    current = config(account)
    original_team, variant = current['profiles']
    assert original_team == team and variant == dict(team, name='爆发队', simultaneous='')
    assert current['fieldProfile'] == original_team['name'] and widget.teams.currentRow() == 1
    widget.teams.selectRow(0)
    with patch.object(QInputDialog, 'getText', return_value=('常态队',True)):
        widget.profile_menu.menu().menuActions()[1].trigger()
    assert config(account)['fieldProfile'] == '常态队' and config(account)['profiles'][1] == variant
    from contextlib import nullcontext
    source = dict(sourceId='ellen', agent='Ellen Joe', requiresClaimMapping=False,
                  request=dict(characterName='艾莲', roleSystem='ATTACK'))
    with patch.object(widget,'optimizer_session',return_value=nullcontext('fixture')), \
         patch('drive_disc_manager.optimizer.saved_targets',return_value=[source]), \
         patch.object(QInputDialog,'getItem',return_value=('1. Ellen Joe',True)), \
         patch.object(QInputDialog,'getText',side_effect=[('冰队', True), ('', True)]):
        widget.import_profile()
    assert config(account)['profiles'][-1]['agentKey'] == 'Ellen'
    with patch.object(widget,'optimizer_session',return_value=nullcontext('fixture')), \
         patch('drive_disc_manager.optimizer.saved_targets',return_value=[dict(source,agent='零号·安比')]), \
         patch.object(QInputDialog,'getItem',return_value=('1. 零号·安比',True)):
        try:
            widget.import_profile()
        except ValueError as exc:
            assert '代理人不一致' in str(exc)
        else:
            raise AssertionError('saved target would map this gear to another agent')
    def disc(key, slot, decision, reasons, marked=False):
        return dict(id=key,fp=key,set='SwingJazz',slot=slot, main='atk_',level=0,decision=decision,
                    marked=marked,reasons=reasons,review=[])
    discs = [disc('chosen','4','保留',['配队 · 常态队']),disc('spare','5','保留',['备用 · 偏暴击']),
             disc('old','5','已弃置',['游戏已标记弃置'],True)]
    save(account/'preview.json',dict(configuration=widget.config_hash,rules='older',counts={},discs=discs,
                                     assignments={'常态队':dict(ids=['demo'])}))
    widget.reload()
    assert '请重新计算' in widget.status.text() and not widget.apply_button.isEnabled()
    old_inventory = dict(format='ZOD', version=1, dbVersion=2, characters=[], wengines=[], discs=[])
    save(account/'inventory.json', old_inventory)
    save(account/'preview.json', dict(widget.report, managerVersion='0.0.0', rules=widget.rules['version'],
                                      inventory=digest(old_inventory)))
    widget.reload()
    assert '插件版本' in widget.status.text() and '请重新计算' in widget.status.text()
    assert not widget.apply_button.isEnabled()
    (account/'inventory.json').unlink()
    browser = widget.inventory_filter
    browser.search.setText('摇摆爵士 5号')
    browser.kind.setCurrentText('额外备用')
    assert browser.total.text() == '1 / 3 张' and browser.selected_identity() == ('spare','spare')
    with patch.object(widget, 'edit_cfg') as change:
        widget.pin()
        change.assert_called_once_with(pins=['spare'])
    browser.kind.setCurrentText('已标记弃置')
    assert browser.selected_identity() == ('old','old') and widget.table.isRowHidden(1) and not widget.pin_button.isEnabled()
    browser.search.setText('无匹配')
    assert widget.table.currentRow() == -1 and browser.total.text() == '0 / 3 张'
    from drive_disc_manager.maintenance import exclusive
    with exclusive(account.parent/'_maintenance'), patch('drive_disc_manager.settings.import_inventory') as importer:
        try:
            widget.calculate(import_path='sample.json')
        except ValueError as exc:
            assert '任务或维护正在运行' in str(exc)
        else:
            raise AssertionError('the game worker did not retain its inventory')
        importer.assert_not_called()
    from PySide6.QtCore import Qt
    from drive_disc_manager.set_rule_editor import SetRuleEditor
    from drive_disc_manager.roster import compile_roster
    role_key = 'build/Ellen/sets2'
    fields = {role_key:['PolarMetal'],key:['atk_']}
    save(account/'rules.json',dict(fields=fields,version='sets-fixture'))
    widget.reload()
    widget.rule_search.setText('Ellen 两件套')
    assert widget.visible_keys == [role_key]
    def choose_set(dialog):
        dialog.search.setText('摇摆爵士')
        shown = [dialog.sets.item(i) for i in range(dialog.sets.count()) if not dialog.sets.item(i).isHidden()]
        assert len(shown)==1 and shown[0].toolTip()=='SwingJazz'
        shown[0].setCheckState(Qt.CheckState.Checked)
        return True
    with patch.object(QInputDialog,'getItem',return_value=('额外接受',True)), patch.object(SetRuleEditor,'exec',choose_set):
        widget.edit_rule()
    assert config(account)['overrides'][role_key] == dict(mode='add',values=['SwingJazz'])
    agent = dict(label='艾莲',selected=True, builds=['Ellen'],guides=[])
    roles, _, _ = compile_roster([agent],fields,{role_key:dict(mode='add',values=['摇摆爵士'])},{'摇摆爵士':'SwingJazz'})
    assert set(roles)=={'swingjazz','polarmetal'}
    from drive_disc_manager.main_rule_editor import MainRuleEditor
    sub_key = 'guide/Ellen Joe/subs'
    fields[sub_key] = ['CR% (until cap) > CD%³ = ATK%']
    save(account/'rules.json', dict(fields=fields, version='role-stats-fixture'))
    widget.reload()
    widget.rule_search.setText('Ellen 副词条')
    assert widget.visible_keys == [sub_key]
    def choose_stats(dialog):
        assert all(dialog.checks[k].isChecked() for k in ('crit_', 'crit_dmg_', 'atk_'))
        assert '暴击伤害' in dialog.checks['crit_dmg_'].text()
        dialog.checks['crit_dmg_'].click()
        return True
    with patch.object(QInputDialog,'getItem',return_value=('只接受',True)), patch.object(MainRuleEditor,'exec',choose_stats):
        widget.edit_rule()
    accepted = config(account)['overrides'][sub_key]
    assert accepted['mode'] == 'only' and set(accepted['values']) == {'crit_', 'atk_'}

    # Hold a one-disc preview open while the settings page receives normal Qt input.
    # A rule edit during the first calculation must be reflected by the last published preview.
    from drive_disc_manager.store import read
    from drive_disc_manager.service import preview as actual_preview, rule_snapshot
    cfg = dict(config(account), profiles=[], fieldProfile='', reserve=0)
    save(account/'config.json', cfg)
    d = dict(id='demo',setKey='SwingJazz',slotKey='5',mainStatKey='atk_',level=0,rarity='S',
             substats=[dict(key=k,upgrades=0) for k in ('crit_','hp','pen')])
    save(account/'inventory.json', dict(old_inventory, discs=[d], audit=dict(game_total=1,exported=1,delta=0)))
    widget.reload()
    started, proceed = Event(), Event()
    def delay_first(root, wiki, **options):
        snap = rule_snapshot(root, refresh=False)
        if not started.is_set():
            started.set()
            assert proceed.wait(5)
        return actual_preview(root, wiki, snapshot=snap, **options)
    def finish_preview():
        proceed.set()
        deadline = monotonic()+5
        while widget.preview_job is not None and monotonic() < deadline:
            app.processEvents()
            sleep(.005)
        assert widget.preview_job is None
        assert widget.calculate_buttons[0].isEnabled() == (widget.root/'inventory.json').is_file()
        assert not widget.calculate_buttons[1].isEnabled()  # no saved team in this fixture
    with patch('drive_disc_manager.settings.preview', side_effect=delay_first) as worker:
        widget.calculate_buttons[0].click()
        assert started.wait(1) and not widget.import_button.isEnabled()
        widget.calculate_buttons[1].click()
        widget.rule_search.setText('Ellen 副词条')
        widget.edit_cfg(reserve=1)
        finish_preview()
        assert worker.call_count == 2 and not widget.preview_stale
        assert read(account/'preview.json')['configuration'] == digest(config(account))
    started.clear(); proceed.clear()
    with patch('drive_disc_manager.settings.preview', side_effect=delay_first) as worker:
        widget.calculate_buttons[0].click()
        assert started.wait(1)
        context.current_instance_idx = 2
        widget.on_interface_shown()
        finish_preview()
        assert worker.call_count == 1 and widget.report == {} and not (tmp/'2/preview.json').exists()

    from drive_disc_manager import cn_export, game_data
    account = tmp/'2'
    context.run_context = SimpleNamespace(is_context_stop=True)
    save(account/'config.json', dict(config(account), inventorySource='cn_export', auto_sync=False))
    file = account/'exports'/cn_export.EXPORT_NAME
    save(file, dict(format='ZOOD', version=1, source=cn_export.SOURCE, discs=[
        dict(id='501', setKey='Unknown', suitId='39900', slotKey='1', rarity='S', level=0, mainStatKey='hp',
             lock=False, trash=False, substats=[dict(key=k, upgrades=1) for k in ('atk', 'def', 'crit_')])]))
    cn_export.refresh(account, lambda: None)
    before = read(account/cn_export.FILE)
    assert before['discs'][0]['setKey'] == 'Unknown'
    widget.reload()
    data_file = tmp/'_reader'/game_data.FILE
    data = read(data_file)
    data['suits_en']['39900'] = 'NewSuit'
    data['suits']['39900'] = '新套装'
    data['updated'] += 1
    save(data_file, data)
    widget.refresh_new_export()
    deadline = monotonic()+5
    while widget.preview_job is not None and monotonic() < deadline:
        app.processEvents()
        sleep(.005)
    after = read(account/cn_export.FILE)
    assert (widget.rows[0]['id'], widget.rows[0]['set']) == ('501', 'NewSuit'), widget.preview_note.text()
    assert after['exportStamp'] == before['exportStamp']

    from time import time
    from drive_disc_manager import cn_reader
    pending = (account/'cn-reading'/'round'/'inventory.json').resolve()
    state = account.parent/'_reader'/cn_reader.STATE
    started_at = time() - 10
    record = dict(account=account.name, currentFile=str(pending), started=started_at)
    save(state, dict(record, started=started_at-cn_reader.WAIT_MINUTES*60))
    widget.refresh_cn_reader()
    assert '上次库存' in widget.cn_inventory_status.text() and '超时' in widget.cn_inventory_status.text()
    save(state, record)
    raw = read(file)
    raw['discs'].append(dict(raw['discs'][0], id='502'))
    raw['loginInventory'] = dict(account='2', login='current', started=started_at + 1)
    save(pending, raw)
    widget.refresh_cn_reader()
    assert '请点「读取仓库」' in widget.cn_inventory_status.text()

    from drive_disc_manager.recent_discs import verify_new_discs
    observed = []

    def read_new(_scanner, total, _guard, count, *, exact):
        assert (total, count, exact) == (2, 1, True)
        return observed

    def check_live(ctx, instance, *, current_inventory):
        assert current_inventory and instance == 2 and ctx is context
        with patch('drive_disc_manager.recent_discs.read_front_row', side_effect=read_new):
            cn_export.refresh(account, lambda: None, path=pending, game_count=warehouse_total,
                              verify_new=lambda old, new: verify_new_discs(None, lambda: None, old, new, {}))
        from drive_disc_manager.service import preview
        preview(account, refresh=False, triage_only=True)

    def verify():
        widget.scan_button.click()
        deadline = monotonic()+5
        while widget.preview_job is not None and monotonic() < deadline:
            app.processEvents()
            sleep(.005)
        assert widget.preview_job is None

    with patch('drive_disc_manager.manual_equip.run_scan_preview', side_effect=check_live):
        warehouse_total = 3
        verify()
        assert '游戏仓库 3 张' in widget.preview_note.text() and '上次库存' in widget.cn_inventory_status.text()
        assert read(account/cn_export.FILE) == after
        warehouse_total = 2
        for stale in (dict(raw['loginInventory'], account='1'), dict(raw['loginInventory'], started=started_at-1)):
            save(pending, dict(raw, loginInventory=stale))
            verify()
            assert read(account/cn_export.FILE) == after and '上次库存' in widget.cn_inventory_status.text()
        save(pending, raw)
        verify()
        assert '只读清 0 张' in widget.preview_note.text() and read(account/cn_export.FILE) == after
        expected = cn_export.normalize(raw)['discs'][-1]
        observed[:] = [dict(expected, level=1)]
        verify()
        assert '第 1 张盘与国服库存不符' in widget.preview_note.text() and read(account/cn_export.FILE) == after
        observed[:] = [expected]
        verify()
    assert '本轮库存 · 2 张' in widget.cn_inventory_status.text(), widget.preview_note.text()
    assert {row['id'] for row in widget.rows} == {'501', '502'}
    assert '增量 OCR 核对 1 张' in widget.cn_inventory_status.text()
    assert read(account/cn_export.FILE)['ocrNewUids'] == ['502']
    cn_export.refresh(account, lambda: None, path=pending, game_count=2,
                      verify_new=lambda *_: (_ for _ in ()).throw(AssertionError('same export reread')))
    assert verify_new_discs(None, None, [], [expected], {}) is None
    assert verify_new_discs(None, None, [expected], [expected], {}) == []
    check_cross_screen(expected)
    widget.close()


def check_cross_screen(example):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from one_dragon.base.geometry.point import Point
    from drive_disc_manager.recent_discs import read_front_row, verify_new_discs
    from drive_disc_manager.scanner_ocr.adapter import Grid

    total = 85
    discs = [dict(example, id=str(i+1), fingerprint=str(i//2)) for i in range(total)]
    grid = Mock()
    offsets = [[Point(167+135*c, 319+174*r) for c in range(9)] for r in range(4)]
    grid._detect_points.return_value = [point for row in offsets for point in row]
    grid._resolve_grid.return_value = offsets, ''
    scanner = SimpleNamespace(ctx=SimpleNamespace(ocr=None), drive_disk_scanner=grid,
                              screenshot=lambda: SimpleNamespace(shape=(1080, 1920, 3)))
    position, selected, reads, advance = 0, 0, [], 18
    recenter, failures = False, 0
    def scroll(delta, _center):
        nonlocal position
        position = 0 if delta < 0 else position + advance
    def click(point):
        nonlocal selected
        selected = position + (point.y-275)//174*9 + (point.x-167)//135
        return True
    def read_card(*_, **_options):
        nonlocal position, failures
        from drive_disc_manager.disc_probe import SelectionUnconfirmed
        if recenter and ((selected == 45 and position == 36 and failures == 0) or failures == 1):
            failures += 1
            if failures == 1:
                position = 27
            raise SelectionUnconfirmed('synthetic edge-card recenter')
        reads.append(selected)
        return discs[selected]
    grid.ctx.controller.scroll.side_effect = scroll
    grid.ctx.controller.click.side_effect = click
    with (patch('drive_disc_manager.recent_discs.guarded', return_value=nullcontext(Grid(grid))),
          patch('drive_disc_manager.recent_discs.newest_first', return_value=True),
          patch('drive_disc_manager.recent_discs.warehouse_header', return_value=('驱动仓库', total)),
          patch('drive_disc_manager.recent_discs.scroll_thumb', side_effect=lambda _: (1, 4+position, 5, 22)),
          patch('drive_disc_manager.recent_discs.viewport_stamp', side_effect=lambda *_, **__: position),
          patch('drive_disc_manager.recent_discs.read_selected', side_effect=read_card),
          patch('drive_disc_manager.recent_discs.sleep')):
        for count, turns in ((27, 0), (36, 1), (37, 1), (65, 3)):
            reads.clear()
            ordered = list(reversed(discs))
            assert verify_new_discs(scanner, lambda: None, ordered[:-count], ordered, {}) == [d['id'] for d in discs[:count]]
            assert reads[-1] == count-1 and set(reads) == set(range(count)) and position == turns*18
        # At 45 -> 46 the native edge selection recenters one row. Re-anchor the fresh viewport and keep
        # the 45 already proved cards; two failed selections on that fresh viewport would stop instead.
        position, recenter, failures = 0, True, 0
        reads.clear()
        assert read_front_row(scanner, total, lambda:None, 54, exact=True) == discs[:54]
        assert failures == 2 and position == 27 and reads[-1] == 53
        recenter = False
        # A daily pass reads through the known old prefix, even when it begins on page two.
        old = dict(warehouseCount=total-38, discs=[dict(discs[38], fingerprint='old-a'),
                                                  dict(discs[39], fingerprint='old-b'), discs[40]])
        discs[38:40] = old['discs'][:2]
        assert read_front_row(scanner, total, lambda: None, 3, previous=old) == discs[:38]
        advance = 36
        try:
            read_front_row(scanner, total, lambda: None, 37, exact=True)
        except ValueError as exc:
            assert '重叠盘位' in str(exc)
        else:
            raise AssertionError('a skipped row was accepted')


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--home', type=Path, required=True)
    with TemporaryDirectory() as tmp:
        smoke(args.parse_args().home.resolve(), Path(tmp))
    print('PASS embedded settings, same-file metadata refresh, current inventory verification and previous inventory fallback')
