"""Cache the OneDragon account's official character training for team setup."""
from .store import read, save


FILE = 'mys-roster.json'


def mindscape(row):
    """The account's mindscape rank; OneDragon's `potentials` is the six-mindscape unlock list."""
    value = row.get('rank')
    if type(value) is not int or not 0 <= value <= 6:
        raise ValueError(f'{row.get("name", "代理人")} 的米游社影画等级无效')
    entries = row.get('potentials')
    name = row.get('name', '代理人')
    if not isinstance(entries, list) or len(entries) != 6:
        raise ValueError(f'{name} 的米游社影画条目缺失或不是 6 项')
    if any(not isinstance(entry, dict) for entry in entries):
        raise ValueError(f'{name} 的米游社影画条目格式未知')
    if [entry.get('pos') for entry in entries] != [1, 2, 3, 4, 5, 6]:
        raise ValueError(f'{name} 的米游社影画条目的 pos 必须按 1–6 连续排列且不得重复')
    if any(type(entry.get('is_unlocked')) is not bool for entry in entries):
        raise ValueError(f'{name} 的米游社影画解锁状态缺失或不是布尔值')
    unlocked = sum(entry['is_unlocked'] for entry in entries)
    if unlocked != value:
        raise ValueError(f'{row.get("name", "代理人")} 的米游社影画数据不一致：rank={value}，已解锁={unlocked}')
    return value


def potential(row):
    """The account's potential level, stored by OneDragon in the misleadingly named mindscape_level field."""
    value = row.get('mindscape_level')
    if type(value) is not int or not 0 <= value <= 6:
        raise ValueError(f'{row.get("name", "代理人")} 的米游社潜能等级无效')
    return value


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
