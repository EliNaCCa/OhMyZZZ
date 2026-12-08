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
    from PySide6.QtWidgets import QApplication, QInputDialog
    from qfluentwidgets import PrimaryPushButton
    from one_dragon.utils import os_utils
    from drive_disc_manager.combat_windows import window_requests
    from drive_disc_manager.settings import ManagerInterface
    from drive_disc_manager.store import config, save
    from drive_disc_manager.window_editor import WindowEditor

    app = QApplication([])
    os_utils.set_work_dir(str(temp))
    account = temp/'accounts'/'1'
    actors = [('Lead','配装角色'), ('Support','队友甲'), ('Stun','队友乙'), ('Other','未拥有')]
    save(temp/'plugin_data/wiki_data/zzz_translation.json', dict(character={
        str(i):dict(code=code,EN=code,CHS=name) for i,(code,name) in enumerate(actors)}))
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
    widget.new_team_button.click()
    native = widget.native_team_editor
    assert widget.team_workspace.currentWidget() is widget.team_editor_scroll
    assert widget.team_library.isVisible() and native.isVisible()
    widget.native_team_editor.canceled.emit()
    assert not native.isVisible() and widget.team_library.isVisible()
    assert config(account)['profiles'] == [original_again, other]
    widget.new_team_button.click()
    native.preset.setCurrentIndex(1)
    assert [actor.currentText() for actor in native.actors] == ['配装角色', '队友甲', '队友乙']
    native.group.setText('日常一队')
    native.bangboo.setText('巴特勒')
    native.set_bangboo_candidates(['巴特勒', '艾米莉安'])
    native.findChild(PrimaryPushButton).click()
    created_cfg = config(account)
    imported = created_cfg['profiles'][:2]
    assert imported == [original_again, other]
    created = [p for p in created_cfg['profiles'] if p.get('simultaneous') == '日常一队']
    assert len(created) == 3 and all(p.get('bangboo') == '巴特勒' for p in created)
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
    widget.teams.selectRow(created_cfg['profiles'].index(native_lead))
    widget.edit_team_button.click()
    native.actors[0].setText('队友乙')
    native.actors[1].setText('配装角色')
    native.actors[2].setText('新队友')
    native.bangboo.setText('艾米莉安')
    native.findChild(PrimaryPushButton).click()
    edited_cfg = config(account)
    assert edited_cfg['profiles'][:2] == imported
    edited = [p for p in edited_cfg['profiles'] if p.get('simultaneous') == '日常一队']
    assert len(edited) == 3 and all(p.get('bangboo') == '艾米莉安' for p in edited)
    assert {p['name'] for p in edited} == {lead_name, stun_name, '日常一队 · 新队友'}
    edited_lead = next(p for p in edited if p['name'] == lead_name)
    for field in ('request', 'discSetPlans', 'windows', 'mainWindow'):
        assert edited_lead.get(field) == native_lead.get(field)
    assert edited_lead['squad'] == [dict(agent='队友乙', mindscape=2), dict(agent='新队友', mindscape=4)]
    added = next(p for p in edited if p['name'] == '日常一队 · 新队友')
    assert added['request'] == {'characterName': '新队友'} and added['needsTarget'] and not added['enabled']

    def team_names():
        return [p['name'] for p in config(account)['profiles']]

    def switch(slot, name):
        listed = native.candidates[slot]
        listed.itemDoubleClicked.emit(listed.findItems(name, Qt.MatchFlag.MatchExactly)[0])

    def lead_plans():
        return next(p for p in config(account)['profiles'] if p['name'] == lead_name)['discSetPlans']

    assert all(p['nativeCandidates'] == [['配装角色', '队友乙'], ['队友甲', '配装角色'], ['队友乙', '新队友']] for p in edited)
    lineup_plans = [dict(four='SwingJazz', two='WoodpeckerElectro', reserve=False)]
    widget.teams.selectRow(team_names().index(lead_name))
    widget.team_equipment_button.click()
    assert widget.team_views.currentWidget() is widget.team_set_editor
    with patch.object(widget.team_set_editor, 'values', return_value=dict(discSetPlans=lineup_plans)):
        widget.team_set_editor.saved.emit()
    assert lead_plans() == lineup_plans
    widget.teams.selectRow(team_names().index(lead_name))
    widget.edit_team_button.click()
    assert [actor.currentText() for actor in native.actors] == ['队友乙', '配装角色', '新队友']
    assert '当前阵容' in native.lineup_status.text()
    for slot, name in enumerate(['配装角色', '队友甲', '队友乙']):
        switch(slot, name)
    assert '换回保存过的阵容' in native.lineup_status.text()
    assert native.ranks_edit[2].value() == 2
    native.findChild(PrimaryPushButton).click()
    back = [p for p in config(account)['profiles'] if p.get('simultaneous') == '日常一队']
    assert sorted(p['request']['characterName'] for p in back) == ['配装角色', '队友乙', '队友甲']
    assert lead_plans() == native_lead['discSetPlans']
    returned = next(p for p in back if p['request']['characterName'] == '队友甲')
    assert returned['request'] == {'characterName': '队友甲'} and returned['needsTarget']
    assert all(p['nativeCandidates'] == edited[0]['nativeCandidates'] and len(p['nativeVariants']) == 1 for p in back)
    widget.teams.selectRow(team_names().index(lead_name))
    widget.edit_team_button.click()
    for slot, name in enumerate(['队友乙', '配装角色', '新队友']):
        switch(slot, name)
    native.findChild(PrimaryPushButton).click()
    assert lead_plans() == lineup_plans
    assert next(p for p in config(account)['profiles'] if p['request']['characterName'] == '新队友')['name'] == '日常一队 · 新队友'
    widget.teams.selectRow(team_names().index(lead_name))
    widget.edit_team_button.click()
    native.set_candidates(2, ['新队友'])
    native.findChild(PrimaryPushButton).click()
    pruned = [p for p in config(account)['profiles'] if p.get('simultaneous') == '日常一队']
    assert all(p['nativeCandidates'][2] == ['新队友'] and 'nativeVariants' not in p for p in pruned)
    assert len({p['nativeTeamId'] for p in pruned}) == 1
    assert all(set(p['nativeBangbooCandidates']) == {'巴特勒', '艾米莉安'} for p in pruned)
    assert [len(members) for members in widget.team_members] == [1, 1, 3]
    widget.team_library.setCurrentRow(0)
    assert [i for i in range(widget.teams.rowCount()) if not widget.teams.isRowHidden(i)] == [0]
    widget.team_library.setCurrentRow(2)
    assert [i for i in range(widget.teams.rowCount()) if not widget.teams.isRowHidden(i)] == [2, 3, 4]
    def card():
        return widget.team_library.itemWidget(widget.team_library.item(2))

    before = config(account)
    with patch.object(QInputDialog, 'getItem', return_value=('', False)):
        card().slots[0].click()
    assert config(account) == before
    with patch.object(QInputDialog, 'getItem', return_value=('队友甲', True)):
        card().slots[0].click()
    assert card().slots[0].text() == '队友甲'
    with patch.object(QInputDialog, 'getItem', return_value=('巴特勒', True)):
        card().slots[3].click()
    assert card().slots[3].text() == '巴特勒'
    saved_team = [p for p in config(account)['profiles'] if p.get('nativeTeamId') == pruned[0]['nativeTeamId']]
    assert len(saved_team) == 3 and all(p['bangboo'] == '巴特勒' for p in saved_team)
    assert '队友甲' in saved_team[0]['nativeCandidates'][0]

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
