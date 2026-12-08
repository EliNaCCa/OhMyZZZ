"""Verify a QR session against the official game-record endpoints before saving."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock


class ScanRejected(ValueError):
    """A status message that contains no session data."""


def verify_scan(cookies, destination, finish):
    from one_dragon.mys.mys_client import MysClient
    from one_dragon.mys.mys_device import DeviceIdentity
    from one_dragon.mys.mys_http import RequestsHttpSend
    from one_dragon.mys.mys_session import MysApiError, SessionStore
    from zzz_od.mys.zzz_mys_client import GAME_RECORD_ZZZ_BASE_URL, ZzzMysClient

    allowed = {'account_id', 'account_id_v2', 'account_mid_v2', 'cookie_token', 'cookie_token_v2',
               'ltmid_v2', 'ltoken', 'ltoken_v2', 'ltuid', 'ltuid_v2'}
    jar = {key: value for key, value in cookies.items() if key in allowed and isinstance(value, str) and value}
    if not jar:
        raise ScanRejected('扫码确认后没有收到可用于养成的网页会话。')

    class ProbeStore(SessionStore):
        def load_cookies(self):
            return jar

        def save_cookies(self, cookies):
            jar.update(cookies)

    try:
        with TemporaryDirectory() as tmp:
            store = ProbeStore(Path(tmp), Lock())
            send = RequestsHttpSend()
            client = MysClient(store, DeviceIdentity(store, send), send)
            roster = ZzzMysClient(client, store).get_characters()
            if not roster:
                raise ScanRejected('扫码账号没有可读取的绝区零国服角色。')
            role = store.load_role()
            result = client.request(GAME_RECORD_ZZZ_BASE_URL + 'avatar/info', {
                'role_id': role['role_id'], 'server': role['server'], 'id_list[]': [roster[0].id], 'need_wiki': 'true',
            })
            if not any(isinstance(row, dict) and row.get('properties') for row in result.get('avatar_list', [])):
                raise ScanRejected('扫码会话未能读取角色养成面板。')
    except MysApiError as exc:
        raise ScanRejected(f'米游社养成接口拒绝了扫码会话（{exc.code}）。请使用密码登录。') from None
    return finish(destination, jar, role)
