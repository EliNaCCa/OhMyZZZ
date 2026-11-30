"""The real exporter judges the arguments the plugin builds for it.

An option the exporter does not know makes it exit at once, so this needs no game and captures nothing: with a
good set it passes its argument check and begins waiting for the game, and the smoke stops it there. The earlier
smoke compared the plugin's arguments with the same wrong expectation they were written from, so a hyphen written
as an underscore passed every test until the reader was first run on a live account.
"""
import argparse
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument('--home', required=True, type=Path)
home = ap.parse_args().home
repo = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(repo), str(home/'src'), str(home/'plugins')]
from one_dragon.utils import os_utils
os_utils.set_work_dir(str(home))
from drive_disc_manager import cn_reader

exe = cn_reader.executable(home/'plugin_data'/'drive_disc_manager'/'_reader')
cn_reader.verify(exe.parent)

# The exporter's own --help is the authority on its option names.
help_text = subprocess.run([str(exe), '--help'], capture_output=True, timeout=30).stdout.decode('utf-8', 'replace')
options = {cn_reader.CAPTURE_ROOT, cn_reader.CALCULATOR_OUTPUT, '--output', '--force'}
assert all(option in help_text for option in options), 'an option the plugin passes is not in the exporter --help'
for wrong in ('--capture_root', '--calculator_output'):
    assert wrong not in help_text, 'the exporter now also accepts ' + wrong

with TemporaryDirectory() as tmp:
    output, args = cn_reader.arguments(Path(tmp)/'account'/'1', exe)
    named = [a for a in args[1:] if a.startswith('--')]
    assert set(named) == options, named
    assert args[args.index('--output') + 1] == str(output) and output.name == 'zzz-drives-zood-v1.json'
    assert args[args.index(cn_reader.CAPTURE_ROOT) + 1] == str(Path(tmp)/'account'/'1'/'cn-captures')
    (Path(tmp)/'account'/'1'/'cn-captures').mkdir(parents=True)
    proc = subprocess.Popen(args, cwd=str(exe.parent), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        out, _ = proc.communicate(timeout=8)
        exited = True
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        exited = False
    text = out.decode('utf-8', 'replace')
    assert not exited, 'the exporter rejected the arguments and exited: ' + text.strip()[-400:]
    assert 'unexpected argument' not in text and 'Capture started' in text, text
    assert cn_reader.CLIENT_BUILD in text, 'the exporter is not waiting for the build this plugin supports'
print('PASS  the real exporter accepts the arguments the plugin builds and starts its capture')
print('PASS  every option the plugin passes is one the exporter --help lists')

# running() tells which account a running exporter belongs to, by reading its command line. It is given the
# command lines the plugin itself builds, so that a renamed option cannot slip past it: the settings-page smoke
# replaces this function whole, so before this check it had never been run against a real argument list.
from unittest.mock import patch
import psutil

processes = []
class FakeProcess:
    def __init__(self, pid, name, args):
        self.pid, self.info = pid, dict(name=name, cmdline=args)

def iter_processes(_attrs):
    return list(processes)

def exporter(pid, account_dir):
    return FakeProcess(pid, 'zzz-drive-exporter.exe', cn_reader.arguments(Path(account_dir), exe)[1])

with TemporaryDirectory() as tmp, patch.object(psutil, 'process_iter', iter_processes), patch.object(psutil, 'Error', Exception):
    first, second = Path(tmp)/'驱动盘 账号'/'1', Path(tmp)/'another'/'2'
    for folder in (first, second):
        (folder/'cn-captures').mkdir(parents=True)
    processes[:] = [exporter(11, first), exporter(12, second),
                    FakeProcess(13, 'zzzgui.exe', cn_reader.arguments(first, exe)[1]),      # the overseas reader: not this one
                    FakeProcess(14, 'zzz-drive-exporter.exe', [str(exe), '--from-capture', 'x'])]  # started by hand, offline
    assert cn_reader.running() == [(11, '1'), (12, '2'), (14, '')], cn_reader.running()
    processes[:] = []
    assert cn_reader.running() == []
print('PASS  a running exporter is told apart by account, and one started by hand is recognised as such')
