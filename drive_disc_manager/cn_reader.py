"""Install and run the CN exporter. It only watches login traffic with pktmon.

The exporter is this repository's own verified release when one was installed (cn_reader_release), else the
pinned upstream release below.
"""
import hashlib
import io
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import cn_reader_release
from .maintenance import fetch
from .store import read, save


VERSION = '0.2.1'
URL = 'https://github.com/Treageer/zzz-drive-exporter/releases/download/v{}/zzz-drive-exporter-v{}-windows-x86_64.zip'.format(VERSION, VERSION)
SHA256 = 'c2520492e35ecebfc37ba35358d2b160bfa7af776ca499de5fcb537b5a99d7e8'
FILES = {'zzz-drive-exporter.exe': 'e6e0298877b91839e99884636cafa40a4d76c57666a95f31cad2f3c9a0caa549',
         'LICENSE': '3c714645aa9989b8e620f141fdd99fd265b166312da06c647f89cc41c5d302f5',
         'README.md': 'a377ae7053d560ee99517def3fc98a74f97ef418831509598d79e7faed4fbb59',
         'RELEASE_NOTES.md': 'f128979700521b051fbc08bfeb21561631afab5997cfbaf7a6b0315fa0d7a1a6',
         'THIRD_PARTY_NOTICES.md': 'c73d34e2bba4400250eacebd9535723b9da5ee83cb06f8a75256cbe6fda0a2c3',
         'CHANGELOG.md': '312ae8bca971e8239462f673b2f94cdc284080d0a5087469bca27de02176465e'}
CLIENT_BUILD = 'CNPRODWin3.3.0'
STATE = 'cn-reader-state.json'
# The exporter's own option names, as its --help prints them: hyphenated, not underscored.
CAPTURE_ROOT = '--capture-root'
CALCULATOR_OUTPUT = '--calculator-output'
# One login usually suffices. On a failed single-session recovery the exporter
# asks the player to log in a second time, so allow for that fallback.
WAIT_MINUTES = 20
# The pids of the automatic readers whose login this process is still following.
_followed = set()


def executable(root):
    managed = cn_reader_release.installed(root)
    if managed is not None:
        return managed
    dest = Path(root)/VERSION
    exe = dest/'zzz-drive-exporter.exe'
    if exe.is_file():
        verify(dest)
        return exe
    # The project's own fetch loads a complete root store: OneDragon's embedded Python only sees part of it,
    # and a plain urlopen fails the certificate check against GitHub.
    payload = fetch(URL, 4_000_000)
    if hashlib.sha256(payload).hexdigest() != SHA256:
        raise ValueError('国服读取器下载不完整，请重试')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp, ZipFile(io.BytesIO(payload)) as archive:
        staging = Path(tmp)/VERSION
        staging.mkdir()
        # Only the exact allowlisted release hash reaches extraction.
        for name in FILES:
            (staging/name).write_bytes(archive.read('zzz-drive-exporter-v{}-windows-x86_64/{}'.format(VERSION, name)))
        verify(staging)
        try:
            staging.rename(dest)
        except FileExistsError:
            if not exe.is_file():
                raise
    return exe


def verify(directory):
    for name, checksum in FILES.items():
        path = Path(directory)/name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError('国服读取器文件已变化，请重新安装 · '+name)


def arguments(root, exe):
    """The export lands where this account already reads from; captures stay inside the account."""
    from .cn_export import EXPORT_NAME, source_path
    output = source_path(root, read(root/'cn-inventory.json', {}))
    captures = root/'cn-captures'
    return output, [str(exe), CAPTURE_ROOT, str(captures), '--output', str(output),
                    CALCULATOR_OUTPUT, str(output.with_name('zzz-drives-zzz-calculator-v1.json')), '--force']


def running():
    """Exporter processes now running, as (pid, the account folder it was started for)."""
    import psutil
    found = []
    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        if (proc.info['name'] or '').casefold() != 'zzz-drive-exporter.exe':
            continue
        args = proc.info['cmdline'] or []
        # The account folder is the parent of the value that follows --capture-root on the command line.
        account = next((Path(args[i+1]).parent.name for i, arg in enumerate(args[:-1]) if arg.casefold() == CAPTURE_ROOT), '')
        found.append((proc.pid, account))
    return found


def saved(root):
    return read(root.parent/'_reader'/STATE, {})


def elevated():
    """True when this process already runs with administrator rights. Then a program it starts inherits them,
    and no consent prompt is needed.

    Read from this process's own token, with every argument type declared: with a wrong pointer size the call
    succeeds and hands back a wrong integer.
    """
    import ctypes
    import ctypes.wintypes as wt
    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    advapi32.OpenProcessToken.restype = wt.BOOL
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.GetTokenInformation.restype = wt.BOOL
    advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    token = wt.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise OSError('OpenProcessToken failed: %d' % ctypes.get_last_error())
    try:
        data, size = wt.DWORD(), wt.DWORD()
        if not advapi32.GetTokenInformation(token, 20, ctypes.byref(data), ctypes.sizeof(data), ctypes.byref(size)):
            raise OSError('GetTokenInformation failed: %d' % ctypes.get_last_error())
        return bool(data.value)
    finally:
        kernel32.CloseHandle(token)


def start(root, is_cn, *, output_path=None):
    """Launch the exporter for this account, then the player logs in within WAIT_MINUTES.

    The exporter needs administrator rights to listen to the game's traffic. OneDragon started by a scheduled
    task with highest rights passes them on, so the exporter is simply started and nothing is asked. OneDragon
    started from the desktop does not have them, and only then does the consent prompt appear.
    """
    exe = executable(root.parent/'_reader')
    output, args = arguments(root, exe)
    if output_path is not None:
        args[args.index('--output') + 1] = str(output_path)
        args[args.index(CALCULATOR_OUTPUT) + 1] = str(output_path.with_name('calculator.json'))
        output = output_path
    output.parent.mkdir(parents=True, exist_ok=True)
    (root/'cn-captures').mkdir(parents=True, exist_ok=True)
    for pid, account in running():
        # Two capture programs at once corrupt each other's reassembly.
        whose = '本账号' if account == root.name else '另一个一条龙账号' if account else '手动启动的'
        raise ValueError(f'国服读取器已在运行（{whose}的上一次抓包还没结束）。请等它完成，或在它的窗口按 Ctrl+C 结束')
    if not is_cn():
        raise ValueError('当前游戏目录不是国服客户端。读取器 v{} 只支持 {}'.format(exe.parent.name, CLIENT_BUILD))
    import win32com.shell.shell as shell
    import win32com.shell.shellcon as shellcon
    import win32process
    import pywintypes
    started = time.time()
    inherited = elevated()
    # With no verb the child takes this process's rights, as measured: a child started that way from an elevated
    # OneDragon reports a raised token itself. runas asks Windows for rights instead, which is the UAC prompt, and
    # that call returns only after the player answers it. pywin32 refuses None for the verb: leave it out.
    verb = {} if inherited else dict(lpVerb='runas')
    try:
        info = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpFile=str(exe), lpDirectory=str(exe.parent), nShow=1,
                                    lpParameters=subprocess.list2cmdline(args[1:]), **verb)
    except pywintypes.error as exc:
        # 1223 is the cancelled consent prompt. Report any other failure with Windows' own words.
        detail = '已取消管理员确认。读取器需要管理员权限才能监听登录通信' if exc.winerror == 1223 else '无法启动国服读取器 · ' + str(exc.strerror or exc)
        raise ValueError(detail) from exc
    pid = win32process.GetProcessId(info['hProcess'])
    record = dict(account=root.name, pid=pid, started=started, status='waiting', inherited=inherited)
    if output_path is not None:
        record['currentFile'] = str(output.with_name('inventory.json'))
    save(root.parent/'_reader'/STATE, record)
    return pid


def start_current(root, is_cn, *, automatic=False):
    """Give the managed reader a private output directory for this login.

    `automatic` marks a reader OneDragon armed itself right before its own login, so the run that follows
    knows to wait for this login's inventory instead of asking the player to open the reader.
    """
    from threading import Thread
    from uuid import uuid4

    from .cn_live import follow
    from .maintenance import exclusive

    with exclusive(root.parent/'_maintenance'):
        start(root, is_cn, output_path=(root/'cn-reading'/uuid4().hex/'native.json').resolve())
        record = saved(root)
        if automatic:
            # Saved before the listener takes its copy: it stops as soon as the saved record differs.
            record = dict(record, automatic=True)
            save(root.parent/'_reader'/STATE, record)
    output = Path(record['currentFile'])
    failure = output.with_name('failure.json')
    deadline = time.monotonic() + WAIT_MINUTES * 60

    def listen():
        try:
            follow(root, lambda: time.monotonic() >= deadline or saved(root) != record,
                   inventory_file=output, since=record['started'])
            if not output.is_file() and saved(root) == record:
                reason = outcome(root, record['pid'], output.with_name('native.json'))
                save(failure, {'reason': reason if reason and reason != '已导出库存' else '等待本轮完整登录库存超时'})
        except Exception as exc:
            save(failure, {'reason': str(exc) or type(exc).__name__})
        finally:
            if automatic:
                _followed.discard(record['pid'])
                _stop_automatic_reader(record)

    if automatic:
        _followed.add(record['pid'])
    Thread(target=listen, name='OhMyZZZ current inventory', daemon=True).start()
    return record


def following(root):
    """True while this process follows the automatic reader armed for this account's login and it still waits."""
    record = saved(root)
    return (record.get('pid') in _followed and record.get('account') == root.name
            and waiting(root, record['pid']))


def retire(root):
    """Stop the reader armed automatically for an earlier login: another account's before a switch, or one an
    earlier OneDragon left running. Nothing reads that login any more, and start() refuses while it runs.
    A reader the player started is left alone."""
    record = saved(root)
    if record.get('automatic'):
        _stop_automatic_reader(record)


def _stop_automatic_reader(record):
    import psutil
    from logging import getLogger

    try:
        proc = psutil.Process(record['pid'])
        if proc.create_time() >= record['started'] and proc.name().casefold() == 'zzz-drive-exporter.exe':
            proc.terminate()
            proc.wait(timeout=5)
    except psutil.NoSuchProcess:
        pass
    except (psutil.AccessDenied, psutil.TimeoutExpired) as exc:
        getLogger(__name__).warning('无法结束本轮国服读取器 · %s', exc)

def current_status(root):
    record = saved(root)
    if record.get('account') != root.name or not record.get('currentFile'):
        return None, ''
    output = Path(record['currentFile'])
    reason = read(output.with_name('failure.json'), {}).get('reason', '')
    if not reason and not output.is_file() and time.time() >= record['started'] + WAIT_MINUTES * 60:
        reason = '等待本轮完整登录库存超时'
    return output, reason


def outcome(root, pid, output):
    """Why the last exporter stopped, in the player's words. '' while it is still working."""
    import psutil
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        proc = None
    record = saved(root)
    if output.is_file() and output.stat().st_size > 0 and output.stat().st_mtime >= record.get('started', 0):
        return '已导出库存'
    if proc is not None and proc.is_running():
        if time.time() - record.get('started', time.time()) < WAIT_MINUTES * 60:
            return ''
        try:
            proc.kill()
        except psutil.AccessDenied:
            # An elevated exporter outlives a non-elevated OneDragon. Say so instead of claiming it stopped.
            return (f'等待登录超过 {WAIT_MINUTES} 分钟。读取器以管理员身份运行，插件无法结束它，'
                    '请在它的窗口按 Ctrl+C')
        return f'等待登录超过 {WAIT_MINUTES} 分钟，已结束读取器。请确认游戏停在登录页后再试'
    return (f'读取器已退出，但没有导出库存。请确认游戏停在登录页、客户端为 {CLIENT_BUILD}，'
            '并查看它窗口里的提示')


# The exporter decoded the discs but could not name one of their sets, or ended before exporting.
# The inventory was then written by the plugin from the exporter's decoded data.
RECOVERED = '读取器自己没有导出库存，已由插件从它解出的数据生成'


def recover(root, since):
    """Write the inventory from what the exporter decoded this run. False when there is nothing to use."""
    import json
    from . import cn_equip
    offer = cn_equip.latest(root, since)
    if offer is None:
        return False
    kind, found = offer
    # The inventory is written with the game's own suit keys; this path may run without the settings page or a
    # run having worked out the account folder, so it tells the game's names where the player's files are itself.
    from . import game_data
    game_data.attach(root)
    # A capture that got the complete response but ended before the exporter decoded it. The exporter's
    # own offline replay needs neither the game nor a second login.
    equip = found if kind == 'decoded' else cn_equip.replay(executable(root.parent/'_reader'), found)
    zood = cn_equip.to_zood(cn_equip.read_equip(equip))
    output, _ = arguments(root, Path())
    # Written whole in one step, so the settings page never loads half of it.
    with TemporaryDirectory(dir=output.parent) as tmp:
        temporary = Path(tmp)/output.name
        temporary.write_text(json.dumps(zood, ensure_ascii=False), encoding='utf-8')
        temporary.replace(output)
    return True


def hint():
    """What the player does after clicking the button."""
    return ('读取器窗口出现「Capture started」后，再登录游戏进入世界。'
            '如果它提示按 Enter，就保持驱动盘不变、完全退出游戏、停在登录页，再回到它的窗口按 Enter 并重新登录')


def waiting(root, pid):
    """True while the exporter is still running inside its time limit."""
    import psutil
    try:
        return (psutil.Process(pid).is_running()
                and time.time() - saved(root).get('started', time.time()) < WAIT_MINUTES * 60)
    except psutil.NoSuchProcess:
        return False


def close(root, pid):
    """Record the final result of this account's exporter. Called once, when it has stopped."""
    output, _ = arguments(root, Path())
    result = outcome(root, pid, output)
    if result != '已导出库存':
        # It has stopped without exporting: write the inventory from what it decoded, if it decoded anything.
        if recover(root, saved(root).get('started', 0)):
            result = RECOVERED
        elif not result:
            return ''  # Still inside its time limit; the page keeps waiting.
    save(root.parent/'_reader'/STATE, dict(saved(root), status='done' if result in ('已导出库存', RECOVERED) else 'failed',
                                          reason=result, finished=time.time()))
    return result
