"""Cache the OneDragon account's official character training for team setup."""
from .store import read, save


FILE = 'mys-roster.json'


def cached_roster(root):
    return read(root / FILE, [])


def refresh_roster(root, check_account):
    from one_dragon.mys.mys_session import SESSION_FILE_NAME
    from one_dragon.mys.mys_http import RequestsHttpSend
    from zzz_od.backend.mcp.mys_tools import MysAccessController, resolve_instance_mys_dir

    def no_login():
        raise RuntimeError('请在一条龙完成米游社登录')

    check_account()
    session_dir = resolve_instance_mys_dir(int(root.name))
    if not (session_dir / SESSION_FILE_NAME).is_file():
        raise ValueError('当前一条龙账号尚未登录米游社')
    controller = MysAccessController(session_dir=session_dir,
                                     http_send=RequestsHttpSend(), verifier_factory=no_login)
    result = controller.get_roster_detail()
    if result['status'] != 'success':
        raise ValueError(result['message'] or '暂时读不到米游社角色养成')
    rows = result['data']
    if not rows:
        raise ValueError('米游社未返回角色养成')
    check_account()
    save(root / FILE, rows)
    return len(rows)
