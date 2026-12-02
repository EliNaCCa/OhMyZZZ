"""The listener, end to end, on the REAL 3.4 capture, given nothing at all.

A temporary account folder gets copies of the 3.4 capture's message files. There is no key anywhere for it (the
exporter never found one) and no earlier login: only what the plugin carries in its code. The listener must, by
itself, recover the key, recognise the game version as 3.4, follow the login and write the inventory file.

Then twice more: with the key now kept on disk (the same login at once, nothing recovered anew), and while the
login is still coming in (the first 17 long messages are not taken for a whole login; once the rest has arrived
it is).

Not run by CI. Prints counts only.

    python scripts/cn_live_judge34.py <repo> <3.4 login capture>
"""
import collections
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, cap34 = (Path(arg) for arg in sys.argv[1:3])
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_export, cn_live, cn_pad, cn_wire
# Judge the tables of THIS repository: a table lying on the machine (an old download, a test's leftovers)
# must not sway what is read.
cn_live.SHIPPED_ONLY = True


def section(title):
    print(f'\n{title}', flush=True)


def plant(root, capture, limit=None):
    """Copy a capture's message files (the first `limit` of them) into the temporary account."""
    (root/'cn-captures'/capture.name/'extracted').mkdir(parents=True)
    for path in cn_live.message_files(capture)[:limit]:
        shutil.copy2(path, root/'cn-captures'/capture.name/'extracted'/path.name)


def run(root, want, limit=400):
    """Follow until `want` logins are adopted or `limit` polls have passed. (the listener, the logins seen, polls, seconds).

    A recovery that ends in nothing takes up to about 45 seconds (measured), spent inside one poll, so the limit
    counts polls and not time.
    """
    seen, polls = [], []
    began = time.time()
    live = cn_live.follow(root, lambda: polls.append(1) or len(seen) >= want or len(polls) > limit,
                         on_login=lambda name, count: seen.append((name, count)), poll=0.1)
    return live, seen, len(polls), time.time() - began


true34 = cn_pad.load(cap34.parent, cap34)
assert true34, 'the true key of the 3.4 capture must be on disk to compare against'
files = cn_live.message_files(cap34)
print(f'the 3.4 capture: {len(files)} message files')
# What the capture holds, measured here rather than written down: the login's inventory is not the whole of what the
# server sends for a login (on the morning capture six discs arrived as reports in the second after the inventory),
# and the number changes from capture to capture. Nothing below is a number typed in.
_login, _, _ = cn_live.login_inventory(cap34, true34)
AT_LOGIN = len(_login)
_report_cmd = cn_wire.SCHEMAS['3.4']['cmd']['report']
_reported = []
for _path in files:
    try:
        _cmd, _body = cn_wire.envelope(_path.read_bytes())
    except cn_wire.NotGameMessage:
        continue
    if _body and _cmd == _report_cmd:
        _reported += cn_wire.changes(_cmd, cn_wire.decrypt(_body, true34), '3.4')
AFTER = AT_LOGIN + len({d['uid'] for d in _reported} - {d['uid'] for d in _login})
print(f'   measured on it: {AT_LOGIN} discs at login; {len(_reported)} disc reports in it, {AFTER - AT_LOGIN} of them discs the inventory did not hold; so {AFTER} discs once the reports are applied')
assert AT_LOGIN >= 1000, AT_LOGIN

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    plant(root, cap34)
    assert not cn_pad.load(root/'cn-captures', cap34)

    section('1. the listener on its own: no key, no earlier login')
    live, seen, polls, took = run(root, 1)
    for name, count in seen:
        print(f'   login adopted: {name[-10:]} with {count} discs')
    kept = cn_pad.load(root/'cn-captures', cap34)
    print(f'   {polls} polls, {took:.0f} s; follows schema {live.schema} with {len(live.discs)} discs; '
          f'the key it kept {"equals" if kept == true34 else "DIFFERS FROM"} the true one')
    assert len(seen) == 1 and seen[0][0] == cap34.name, seen
    assert live.schema == '3.4' and len(live.discs) == AFTER, (live.schema, len(live.discs), AFTER)
    assert live.reports == len(_reported), ('reports applied', live.reports, 'reports in the capture', len(_reported))
    assert kept == true34, 'the key the listener recovered is not the true one'

    section('2. what it wrote')
    state = json.loads((root/cn_live.STATE).read_text('utf-8'))
    print(f'   state file: login {state["login"][-10:]}, schema {state.get("schema")}, discs {state["discs"]}')
    assert state['login'] == cap34.name and state.get('schema') == '3.4' and state['discs'] == AFTER
    snapshot = cn_export.normalize(cn_live.to_zood(live.discs.values()))
    levels = collections.Counter(d['level'] for d in snapshot['discs'])
    print(f'   the inventory file under the plugin\'s own rules: {len(snapshot["discs"])} discs; by level {dict(sorted(levels.items()))}')
    assert len(snapshot['discs']) == AFTER

    section('3. again, the key now on disk: the same login at once, nothing recovered anew')
    live2, seen2, polls2, took2 = run(root, 1)
    same = {k: (v['template'], v['level']) for k, v in live2.discs.items()} == {k: (v['template'], v['level']) for k, v in live.discs.items()}
    print(f'   {polls2} polls, {took2:.1f} s; follows schema {live2.schema} with {len(live2.discs)} discs; the same discs: {same}')
    assert seen2 == seen and same and took2 < took / 4, (polls2, took2, took)

    section('4. the login still coming in: followed only once its traffic is enough')
    # The files of this capture arrived in bursts over five minutes. Taken in order, the first 17 long messages are
    # not enough to read the inventory from (measured: the key is 3000 to 3900 bytes right at most).
    root2 = Path(tmp)/'2'
    long_seen, cut = 0, None
    for path in files:
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except cn_wire.NotGameMessage:
            continue
        if body and len(body) >= cn_pad.LONG:
            long_seen += 1
            if long_seen == 17:
                cut = files.index(path) + 1
    assert cut, 'the capture has fewer than 17 long messages'
    plant(root2, cap34, limit=cut)
    # Polls while the folder does not grow: the finder tries the folder once at this size, and then leaves it alone.
    live3, seen3, polls3, took3 = run(root2, 1, limit=8)
    half = len(seen3), len(cn_pad.load(root2/'cn-captures', cap34) or b'')
    print(f'   the first {cut} of {len(files)} files ({took3:.0f} s, {polls3} polls): logins adopted {half[0]}, key kept {half[1]} bytes')
    assert half == (0, 0), 'a login that is still coming in was taken for a whole one'
    # the rest of the capture arrives; now it is recovered and followed
    for path in files[cut:]:
        shutil.copy2(path, root2/'cn-captures'/cap34.name/'extracted'/path.name)
    live4, seen4, polls4, took4 = run(root2, 1)
    kept4 = cn_pad.load(root2/'cn-captures', cap34)
    print(f'   the rest arrived ({took4:.0f} s): login adopted {len(seen4)} time(s); schema {live4.schema}, {len(live4.discs)} discs; '
          f'the key kept {"equals" if kept4 == true34 else "DIFFERS FROM"} the true one')
    assert len(seen4) == 1 and live4.schema == '3.4' and len(live4.discs) == AFTER and kept4 == true34

print('\nPASS judge: the listener finds the 3.4 login by itself, recovers its key and follows it')
