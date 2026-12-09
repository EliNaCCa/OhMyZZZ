"""Save a party and copy it to a second profile in an offscreen OneDragon window."""
import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


def smoke(host, temp):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(host/'src')]
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QAbstractButton, QApplication, QInputDialog, QMessageBox
    from qfluentwidgets import PrimaryPushButton
    from one_dragon.utils import os_utils
    from drive_disc_manager.native_team import move_candidates

    slots = [['妮可'], ['安比', '照'], ['照', '妮可', '丽娜'], []]
    assert move_candidates(slots, 1, 1, 1, 0) == [['妮可'], ['照', '安比'], ['丽娜', '妮可', '照'], []]
    assert slots[2][0] == '照'
    from drive_disc_manager.combat_windows import window_requests
    from drive_disc_manager.settings import ManagerInterface
    def unexpected_warning(_parent, title, text):
        raise AssertionError(f'{title} · {text}')

    QMessageBox.warning = unexpected_warning
    from drive_disc_manager.store import config, save
    from drive_disc_manager.window_editor import WindowEditor

    app = QApplication([])
    os_utils.set_work_dir(str(temp))
    account = temp/'accounts'/'1'
    actors = [('Lead','配装角色'), ('Support','队友甲'), ('Stun','队友乙'), ('Other','未拥有')]
    save(temp/'plugin_data/wiki_data/zzz_translation.json', dict(character={
        str(i):dict(code=code,EN=code,CHS=name) for i,(code,name) in enumerate(actors)}))
    wiki_file = temp/'plugin_data/wiki_data/zzz_translation.json'
    from drive_disc_manager.store import read
    save(wiki_file, dict(read(wiki_file, {}), weapon={'1': dict(code='TestEngine', CHS='测试音擎')}))
    team = dict(name='常态队', agentKey='Lead', request=dict(characterName='配装角色', roleSystem='ATTACK'),
                discSetPlans=[dict(four='SwingJazz', two='', reserve=True)])
    save(account/'config.json', dict(config(account), profiles=[team]))
    save(account/'owned-agents.json', ['Lead', 'Support', 'Stun'])
    save(account/'challenge-preferences.json', {
        'agents': {'配装角色': {'mindscape': 6}, '新队友': {'mindscape': 4}, '队友甲': {'mindscape': 3}},
        'parties': [['配装角色', '队友甲', '队友乙']],
    })
    save(account/'network-inventory.json', dict(networkPreview=True, characters=[dict(key='Support', mindscape=0), dict(key='Stun', mindscape=2)]))
    widget = ManagerInterface(SimpleNamespace(current_instance_idx=1,get_plugin_data_dir=lambda _:account.parent))
    widget.on_interface_shown()
    widget.navigation.open('我的配队')
    widget.show()
    app.processEvents()
    actions = {a.text():a for a in widget.profile_menu.menu().menuActions()}
    actions['队伍成员'].trigger()
    editor = widget.squad_editor
    assert widget.team_views.currentWidget() is editor and editor.actors[1].findText('配装角色') == -1
    assert editor.actors[1].findText('未拥有') == -1
    assert editor.ranks[0].value() == 6
    editor.actors[1].setCurrentText('新队友')
    assert editor.ranks[1].value() == 4
    editor.actors[1].setCurrentText('队友甲')
    assert editor.ranks[1].value() == 0
    editor.ranks[1].setValue(6)
    editor.findChild(PrimaryPushButton).click()
    assert config(account)['profiles'][0]['squad'] == [dict(agent='队友甲', mindscape=6)]
    assert '队友甲 6影' in widget.team_score.text()

    def choose_buff(dialog):
        dialog.enabled.setChecked(True)
        dialog.add_buff({})
        row = dialog.buffs
        row.cellWidget(0,0).setCurrentText('队友甲')
        row.cellWidget(0,1).setValue(6)
        row.cellWidget(0,2).setText('爆发加成')
        row.cellWidget(0,4).setValue(15)
        dialog.commit()
        return dialog.result()

    with patch.object(WindowEditor, 'exec', choose_buff):
        actions['输出窗口'].trigger()
    original, = config(account)['profiles']
    assert original['windows'][0]['buffs'][0]['member'] == '队友甲'
    assert window_requests(original)[0][2]['combatExtraStats'] == {'CRIT_RATE':15}
    with patch.object(QInputDialog,'getText',return_value=('换人队',True)):
        actions['复制为另一配队'].trigger()
    actions['队伍成员'].trigger()
    assert editor.ranks[1].value() == 6
    editor.actors[1].setCurrentText('队友乙')
    assert editor.ranks[1].value() == 2
    editor.findChild(PrimaryPushButton).click()
    original_again, other = config(account)['profiles']
    assert original == original_again and other['squad'] == [dict(agent='队友乙', mindscape=2)]
    assert window_requests(other)[0][2]['combatExtraStats'] == {}
    assert '队友乙 2影' in widget.team_score.text()

    assert '关卡分队' not in widget.navigation.pages
    widget.resize(1140, 786)
    app.processEvents()
    widget.team_library.new_card.slots[1].click()
    assert widget.team_library.editing == (len(widget.team_members), 1)
    assert widget.team_library.new_card is None
    picker = widget.team_library.picker
    picker.tiles['未拥有'].portrait.click()
    assert widget.team_library.cards[-1].slots[1].text() == '未拥有' and picker.isVisible()
    picker.owned_only.setChecked(True)
    assert picker.tiles['队友甲'].isVisible() and not picker.tiles['未拥有'].isVisible()
    assert '未拥有' in picker.result()[1]
    picker.search.setText('未拥有')
    assert picker.empty.isVisible()
    picker.owned_only.setChecked(False)
    assert picker.tiles['未拥有'].isVisible() and not picker.empty.isVisible()
    picker.search.clear()
    picker.profession_buttons['击破'].click()
    assert picker.tiles['安比'].isVisible() and not picker.tiles['妮可'].isVisible(), (
        picker.profession, picker.professions.get('安比'), picker.professions.get('妮可'))
    picker.search.setText('妮可')
    assert picker.empty.isVisible()
    picker.profession_buttons[''].click()
    assert picker.tiles['妮可'].isVisible()
    picker.search.clear()
    for width in (1140, 820, 1140):
        widget.resize(width, 786)
        app.processEvents()
        app.processEvents()
        viewport = picker.scroll.viewport()
        visible = [tile for tile in picker.tiles.values() if tile.isVisible()]
        assert visible and all(tile.geometry().right() < viewport.width() for tile in visible)
        assert picker.scroll.horizontalScrollBar().maximum() == 0
        assert picker.flow.horizontalSpacing() <= 8
    assert widget.team_draft_bar.isVisible() and widget.team_library.isVisible()
    widget.team_draft_cancel.click()
    assert not widget.team_draft_bar.isVisible() and widget.team_library.isVisible()
    assert config(account)['profiles'] == [original_again, other]
    board = widget.team_library
    board.cards[1].slots[0].click()
    assert board.picker_column() == 0 and board.cards[1].editing == 0
    widget.team_draft_cancel.click()
    widget.team_library.new_card.slots[0].click()
    row = len(widget.team_members)
    widget.team_draft_preset.setCurrentIndex(1)
    widget.team_draft_name.setText('日常一队')
    widget.team_draft_group.setText('日常一队')
    widget.team_library.cards[row].slots[0].click()
    picker.fielded_only.setChecked(True)
    picker.owned_only.setChecked(True)
    assert {name for name, tile in picker.tiles.items() if tile.isVisible()} == {'配装角色', '队友甲', '队友乙'}
    picker.fielded_only.setChecked(False)
    picker.owned_only.setChecked(False)
    board.close_picker()

    def pick(row, slot, active, candidates, *, confirms=False):
        board = widget.team_library
        board.cards[row].slots[slot].click()
        assert board.editing == (row, slot)
        assert board.picker_column() == 1 - row % 2
        picker = board.picker
        for name in picker.result()[1]:
            picker.tiles[name].portrait.click()
        for name in dict.fromkeys([active, *candidates]):
            picker.tiles[name].portrait.click()
        assert set(picker.result()[1]) == set(candidates)
        assert picker.isVisible()
        if confirms:
            old_card = board.cards[0]
            picker.done_button.click()
            if row < len(board.cards) and len(board.cards) == len(widget.team_members) and old_card is not None:
                assert board.cards[0].title.text() == old_card.title.text()
        else:
            board.close_picker()
        assert board.editing is None and not picker.isVisible()
        if confirms:
            assert widget.team_draft is None

    pick(row, 1, '队友甲', ['队友甲', '队友乙', '未拥有', '新队友'])
    assert len(widget.team_draft['values']['candidates'][1]) == 4
    pick(row, 1, '队友甲', ['队友甲'], confirms=True)
    created_cfg = config(account)
    imported = created_cfg['profiles'][:2]
    assert imported == [original_again, other]
    created = [p for p in created_cfg['profiles'] if p.get('simultaneous') == '日常一队']
    assert len(created) == 3
    native_lead = next(p for p in created if p['request']['characterName'] == '配装角色')
    assert native_lead['request'] == original_again['request']
    assert native_lead['discSetPlans'] == original_again['discSetPlans']
    assert not native_lead.get('needsTarget')
    for profile in created:
        if profile is not native_lead:
            assert profile['request'] == {'characterName': profile['request']['characterName']}
            assert profile['needsTarget'] and not profile['enabled']
    lead_name = native_lead['name']
    stun_name = next(p['name'] for p in created if p['request']['characterName'] == '队友乙')
    widget.select_library_team(row)
    widget.edit_card_team(row)
    pick(row, 0, '队友乙', ['配装角色', '队友乙'])
    pick(row, 1, '配装角色', ['队友甲', '配装角色'])
    pick(row, 2, '新队友', ['队友乙', '新队友'])
    widget.team_draft_save.click()
    edited_cfg = config(account)
    assert edited_cfg['profiles'][:2] == imported
    edited = [p for p in edited_cfg['profiles'] if p.get('simultaneous') == '日常一队']
    assert len(edited) == 3
    assert {p['name'] for p in edited} == {lead_name, stun_name, '日常一队 · 新队友'}
    edited_lead = next(p for p in edited if p['name'] == lead_name)
    for field in ('request', 'discSetPlans', 'windows', 'mainWindow'):
        assert edited_lead.get(field) == native_lead.get(field)
    assert edited_lead['squad'] == [dict(agent='队友乙', mindscape=2), dict(agent='新队友', mindscape=4)]
    added = next(p for p in edited if p['name'] == '日常一队 · 新队友')
    assert added['request'] == {'characterName': '新队友'} and added['needsTarget'] and not added['enabled']

    def team_names():
        return [p['name'] for p in config(account)['profiles']]

    def lead_plans():
        return next(p for p in config(account)['profiles'] if p['name'] == lead_name)['discSetPlans']

    expected_candidates = [{'配装角色', '队友乙'}, {'队友甲', '配装角色'}, {'队友乙', '新队友'}]
    assert all([set(slot) for slot in p['nativeCandidates']] == expected_candidates for p in edited)
    lineup_plans = [dict(four='SwingJazz', two='WoodpeckerElectro', reserve=True),
                    dict(four='SwingJazz', two='PufferElectro', reserve=False),
                    dict(four='SwingJazz', twos=['PolarMetal', 'FreedomBlues'], reserve=True)]
    buttons = board.cards[row].findChildren(QAbstractButton)
    summary = next(button for button in buttons if button.accessibleName().startswith('配装角色的主选套装'))
    summary.click()
    assert widget.team_set_edit[0][2]['profiles'][widget.team_set_edit[1]]['name'] == lead_name
    assert widget.team_library.equipment_panel is widget.team_set_panel
    assert board.box.indexOf(board.scroll) < board.box.indexOf(widget.team_set_panel)
    from drive_disc_manager.team_set_editor import WEngineChoiceEditor

    def select_test_engine(dialog):
        item = next(dialog.engines.item(i) for i in range(dialog.engines.count())
                    if dialog.engines.item(i).data(Qt.ItemDataRole.UserRole) == 'TestEngine')
        item.setCheckState(Qt.CheckState.Checked)
        return 1

    with patch.object(WEngineChoiceEditor, 'exec', select_test_engine):
        widget.team_set_editor.engine_button.click()
    setup = widget.team_set_editor
    setup.load_plan_rows(lineup_plans)
    main_choice = setup.slot_mains['5']
    main_choice.setCurrentIndex(1)
    preferred_main = main_choice.currentData()
    setup.saved.emit()
    assert lead_plans() == lineup_plans
    widget.open_team_sets(team_names().index(lead_name))
    assert setup.values()['discSetPlans'] == lineup_plans
    from drive_disc_manager.team_set_editor import SuitPlanChoiceEditor
    from drive_disc_manager.team_set_editor import SuitChoiceEditor

    def check_set(picker, name):
        picker.search.setText(name)
        visible = [picker.sets.item(i) for i in range(picker.sets.count())
                   if not picker.sets.item(i).isHidden()]
        assert len(visible) == 1 and visible[0].text().startswith(name)
        visible[0].setCheckState(Qt.CheckState.Checked)
        return 1

    starting_plan = dict(four='SwingJazz', twos=['MoonlightLullaby', 'PufferElectro'], reserve=True)
    setup.load_plan_rows([starting_plan])
    with patch.object(SuitChoiceEditor, 'exec', lambda picker: check_set(picker, '月光骑士颂')):
        setup.primary.four_button.click()
    with patch.object(SuitChoiceEditor, 'exec', lambda picker: check_set(picker, '摇摆爵士')):
        setup.primary.two_button.click()
    from drive_disc_manager.team_sets import plan_pairs
    grouped = setup.values()['discSetPlans'][0]
    assert set(plan_pairs(grouped)) == {
        ('SwingJazz', 'MoonlightLullaby'), ('SwingJazz', 'PufferElectro'),
        ('MoonlightLullaby', 'SwingJazz'), ('MoonlightLullaby', 'PufferElectro'),
    }
    with patch.object(SuitPlanChoiceEditor, 'exec', return_value=1):
        setup.choose_plans()
    assert setup.values()['discSetPlans'] == [grouped]
    setup.saved.emit()
    widget.open_team_sets(team_names().index(lead_name))
    assert setup.values()['discSetPlans'] == [grouped]
    setup.load_plan_rows(lineup_plans)
    setup.saved.emit()
    widget.open_team_sets(team_names().index(lead_name))
    bulk = SuitPlanChoiceEditor(setup, '完整 4+2', setup.names, (), lineup_plans)
    bulk.four_filter.setCurrentIndex(bulk.four_filter.findData('MoonlightLullaby'))
    pair = ('MoonlightLullaby', 'PufferElectro')
    option = next(bulk.plans.item(i) for i in range(bulk.plans.count())
                  if bulk.pairs[bulk.plans.item(i).data(Qt.ItemDataRole.UserRole)] == pair)
    option.setCheckState(Qt.CheckState.Checked)
    bulk.four_filter.setCurrentIndex(bulk.four_filter.findData('SwingJazz'))
    assert pair in bulk.values() and ('SwingJazz', 'WoodpeckerElectro') in bulk.values()
    pairs = [('SwingJazz', two) for two in ('WoodpeckerElectro', 'PufferElectro', 'PolarMetal', 'FreedomBlues', 'ChaosJazz')]
    with patch.object(SuitPlanChoiceEditor, 'exec', return_value=1), patch.object(SuitPlanChoiceEditor, 'values', return_value=pairs):
        setup.choose_plans()
    assert setup.values()['discSetPlans'] == [*lineup_plans, dict(four='SwingJazz', two='ChaosJazz', reserve=False)]
    setup.canceled.emit()
    widget.open_team_sets(0)
    assert board.box.indexOf(board.scroll) < board.box.indexOf(widget.team_set_panel)
    source_index = setup.copy_plan.findText(lead_name)
    assert source_index > 0
    setup.copy_plan.activated.emit(source_index)
    assert setup.values()['discSetPlans'] == lineup_plans
    assert setup.values()['teamSlotMains'] == {'5': preferred_main}
    assert config(account)['profiles'][0]['discSetPlans'] == imported[0]['discSetPlans']
    setup.canceled.emit()
    summaries = [button for button in board.cards[row].findChildren(QAbstractButton)
                 if button.accessibleName().startswith('配装角色的主选套装')]
    from drive_disc_manager.suit_effects import suit_icon
    assert [button.count for button in summaries] == [4, 2]
    assert all(button.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextUnderIcon for button in summaries)
    assert all(not button.icon().pixmap(17, 17).isNull() for button in summaries)
    assert all(suit_icon(key) for key in ('SwingJazz', 'WoodpeckerElectro'))
    summary = summaries[0]
    assert '四件套' in summary.toolTip() and '能量自动回复' in summary.toolTip()
    assert '暴击率' in summary.toolTip()
    widget.teams.selectRow(team_names().index(lead_name))
    widget.edit_card_team(row)
    for slot, name in enumerate(['配装角色', '队友甲', '队友乙']):
        pick(row, slot, name, edited[0]['nativeCandidates'][slot])
    widget.team_draft_save.click()
    back = [p for p in config(account)['profiles'] if p.get('simultaneous') == '日常一队']
    assert sorted(p['request']['characterName'] for p in back) == ['配装角色', '队友乙', '队友甲']
    assert lead_plans() == native_lead['discSetPlans']
    returned = next(p for p in back if p['request']['characterName'] == '队友甲')
    assert returned['request'] == {'characterName': '队友甲'} and returned['needsTarget']
    assert all([set(slot) for slot in p['nativeCandidates']] == expected_candidates and len(p['nativeVariants']) == 1 for p in back)
    widget.teams.selectRow(team_names().index(lead_name))
    widget.edit_card_team(row)
    for slot, name in enumerate(['队友乙', '配装角色', '新队友']):
        pick(row, slot, name, edited[0]['nativeCandidates'][slot])
    widget.team_draft_save.click()
    assert lead_plans() == lineup_plans
    from drive_disc_manager.wengines import agent_engine_preferences
    current = config(account)
    assert agent_engine_preferences(current, current['profiles'][0]) == ['TestEngine']
    assert next(p for p in config(account)['profiles'] if p['request']['characterName'] == '新队友')['name'] == '日常一队 · 新队友'
    widget.teams.selectRow(team_names().index(lead_name))
    widget.edit_card_team(row)
    pick(row, 2, '新队友', ['新队友'])
    widget.team_draft_save.click()
    pruned = [p for p in config(account)['profiles'] if p.get('simultaneous') == '日常一队']
    assert all(p['nativeCandidates'][2] == ['新队友'] for p in pruned)
    widget.edit_card_team(row)
    for slot, name in enumerate(['配装角色', '队友甲', '队友乙']):
        pick(row, slot, name, edited[0]['nativeCandidates'][slot])
    widget.team_draft_save.click()
    assert lead_plans() == native_lead['discSetPlans']
    widget.edit_card_team(row)
    for slot, name in enumerate(['队友乙', '配装角色', '新队友']):
        pick(row, slot, name, pruned[0]['nativeCandidates'][slot])
    widget.team_draft_save.click()
    assert lead_plans() == lineup_plans
    assert len({p['nativeTeamId'] for p in pruned}) == 1
    assert [len(members) for members in widget.team_members] == [1, 1, 3]
    widget.select_library_team(0)
    assert [i for i in range(widget.teams.rowCount()) if not widget.teams.isRowHidden(i)] == [0]
    widget.select_library_team(2)
    assert [i for i in range(widget.teams.rowCount()) if not widget.teams.isRowHidden(i)] == [2, 3, 4]
    before = config(account)
    widget.team_library.cards[2].slots[0].click()
    board.close_picker()
    widget.team_draft_cancel.click()
    assert config(account) == before
    widget.edit_card_team(row)
    pick(2, 0, '队友甲', ['队友甲', '配装角色', '队友乙'])
    widget.team_draft_save.click()
    saved_team = [p for p in config(account)['profiles'] if p.get('nativeTeamId') == pruned[0]['nativeTeamId']]
    assert len(saved_team) == 3
    assert '队友甲' in saved_team[0]['nativeCandidates'][0]
    pick(2, 2, '新队友', ['新队友', '未拥有'], confirms=True)
    assert any('未拥有' in p['nativeCandidates'][2] for p in config(account)['profiles'] if p.get('nativeTeamId'))
    pick(2, 1, '配装角色', ['配装角色', '队友乙'], confirms=True)
    board.cards[2].link_button.click()
    assert board.cards[2].drop(1, 1, 1, 0)
    assert [slot.text() for slot in board.cards[2].slots[:3]] == ['队友甲', '队友乙', '未拥有']
    assert '3 生效' in board.cards[2].badge.toolTip()
    assert board.cards[2].drop(0, 0, 2, 0)
    assert board.cards[2].link_button.isChecked()
    assert [slot.text() for slot in board.cards[2].slots[:3]] == ['未拥有', '队友乙', '队友甲']
    assert all(p['nativeLinkedSlots'] for p in config(account)['profiles'] if p.get('nativeTeamId') == pruned[0]['nativeTeamId'])
    board.cards[2].rename_button.click()
    assert widget.team_draft_name.selectedText() == board.cards[2].title.text()
    widget.team_draft_name.setText('新队名')
    widget.team_draft_save.click()
    assert board.cards[2].title.text() == '新队名'
    assert all(p['simultaneous'] == '日常一队' for p in config(account)['profiles']
               if p.get('nativeTeamId') == pruned[0]['nativeTeamId'])
    with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
        board.cards[2].delete_button.click()
    assert board.cards[2].title.text() == '新队名'
    with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
        board.cards[2].delete_button.click()
    assert config(account)['profiles'] == imported
    board.new_card.slots[0].click()
    board.close_picker()
    for slot, name in enumerate(['配装角色', '队友乙', '新队友']):
        pick(row, slot, name, [name])
    widget.team_draft_save.click()
    rebuilt = next(p for p in config(account)['profiles'][2:] if p['request']['characterName'] == '配装角色')
    assert rebuilt['discSetPlans'] == lineup_plans

    second_account = account.parent/'2'
    save(second_account/'config.json', dict(config(second_account), profiles=[team]))
    save(second_account/'challenge-preferences.json', {'agents': {'配装角色': {'mindscape': 1}, '另一位队友': {}}})
    widget.ctx.current_instance_idx = 2
    widget.on_interface_shown()
    widget.navigation.open('我的配队')
    actions['队伍成员'].trigger()
    assert editor.ranks[0].value() == 1 and editor.actors[1].findText('新队友') == -1
    assert editor.actors[1].findText('另一位队友') > 0
    widget.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--home', type=Path, required=True)
    with TemporaryDirectory() as temp:
        smoke(parser.parse_args().home.resolve(), Path(temp))
    print('PASS native three-agent team, slot candidates with per-lineup presets, retained preferences, embedded party editor, window buff and account isolation')
