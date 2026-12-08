"""Read a small showcase fixture from the normal embedded team page, without a disc export."""
import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch


def smoke(host, temp):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(host/'src')]
    from PySide6.QtWidgets import QApplication, QInputDialog
    from one_dragon.utils import os_utils
    from drive_disc_manager.settings import ManagerInterface
    from drive_disc_manager.store import config, known_agents, read, save

    app = QApplication([])
    os_utils.set_work_dir(str(temp))
    root = temp/'accounts/1'
    uid = '123456789'
    wiki = dict(character={'1141': dict(CHS='莱卡恩', EN='Lycaon', code='Lycaon'),
                           '1281': dict(CHS='朱鸢', EN='Zhu Yuan', code='ZhuYuan')})
    save(temp/'plugin_data/wiki_data/zzz_translation.json', wiki)
    save(root/'challenge-preferences.json', dict(agents={'莱卡恩': dict(mindscape=2)}))
    avatar = dict(Id=1141, Level=60, TalentLevel=6, Weapon=dict(Id=14114, BreakLevel=4, UpgradeLevel=5))
    hidden = dict(Id=1281, IsHidden=True, Level=60, TalentLevel=6)
    payload = dict(uid=uid, PlayerInfo=dict(ShowcaseDetail=dict(AvatarList=[avatar, hidden, {'Id':1401}])) )
    widget = ManagerInterface(SimpleNamespace(current_instance_idx=1, get_plugin_data_dir=lambda _:root.parent))
    widget.on_interface_shown()
    from drive_disc_manager.challenge import account_pool
    widget.navigation.open('我的配队')
    with patch.object(QInputDialog, 'getText', return_value=(uid, True)), patch('drive_disc_manager.showcase.fetch', return_value=payload) as fetch:
        for _ in range(2):
            widget.read_agents_button.click()
            end = monotonic() + 8
            while root in widget.showcase_jobs and monotonic() < end:
                app.processEvents()
                sleep(.01)
            assert widget.read_agents_button.isEnabled() and '2 位' in widget.showcase_status.text(), widget.showcase_status.text()
        fetch.assert_called_once_with(uid)
    pool = account_pool(root, {}, wiki)
    assert pool['莱卡恩']['level'] == 60 and pool['莱卡恩']['engineRank'] == 5 and '朱鸢' not in pool
    assert known_agents(root) >= {'1141', '1401'}
    assert read(root/'showcase-agents.json')['training']['1401'] == {}
    save(root/'config.json', dict(config(root), showcaseUid='987654321'))
    pool = account_pool(root, {}, wiki)
    assert pool['莱卡恩']['mindscape'] == 2 and 'engineRank' not in pool['莱卡恩']
    from zzz_od.backend.mcp import mys_tools
    from drive_disc_manager.mys_roster import cached_roster

    def read_mys_from_page():
        widget.read_mys_button.click()
        end = monotonic() + 8
        while root in widget.mys_roster_jobs and monotonic() < end:
            app.processEvents()
            sleep(.01)
        assert widget.read_mys_button.isEnabled()
        return widget.showcase_status.text()

    session = temp / 'mys-fixture'
    with patch.object(mys_tools, 'resolve_instance_mys_dir', return_value=session), \
            patch.object(mys_tools, 'MysAccessController') as controller:
        assert '尚未登录' in read_mys_from_page()
        controller.assert_not_called()
        session.mkdir()
        (session / 'session.json').touch()
        roster = [dict(name='朱鸢', level=50, mindscape_level=4, weapon={'star': 3})]
        request = controller.return_value.get_roster_detail
        request.return_value = dict(status='success', data=roster)
        assert '已读取 1 位' in read_mys_from_page()
        assert account_pool(root, {}, wiki)['朱鸢']['engineRank'] == 3
        assert not cached_roster(root.parent / '2')
        request.return_value = dict(status='verification_required', message='需要人工验证')
        assert read_mys_from_page() == '需要人工验证'
        assert cached_roster(root) == roster
    widget.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--home', required=True, type=Path)
    with TemporaryDirectory() as folder:
        smoke(parser.parse_args().home.resolve(), Path(folder))
    print('PASS: embedded roster read, UID-scoped cache, zero disc exports, two visible agents')
