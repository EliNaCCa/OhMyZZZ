"""The plugin's interface for a new game version, end to end, on a REAL capture.

The 3.4 capture stands in for a version that has just shipped: the listener is started with only the 3.3 table, as
the plugin would be on the day a version changes. It must recover the key (that does not depend on the version),
see that the inventory belongs to a version it has no table for, keep the key, leave the way back to the capture
on this machine, and say so once. Then the table is put into the shared reader folder: without restarting, the
login is read.

Not run by CI (the capture holds an account's traffic). Prints counts only.

    python scripts/cn_new_version_judge.py <repo> <account folder> <3.4 login capture name>
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, account, name = (Path(arg) if i < 2 else arg for i, arg in enumerate(sys.argv[1:4]))
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_live, cn_pad, cn_wire


def section(title):
    print(f'\n{title}', flush=True)


def plant(root, capture):
    """A temporary account with copies of the capture's message files. The plugin is made to stand for one released
    before the new version existed: its shipped tables are replaced by a copy holding 3.3 only."""
    for path in cn_live.message_files(capture):
        target = root/'cn-captures'/name/'extracted'/path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    released = json.loads(cn_wire.SHIPPED.read_text('utf-8'))
    released['schemas'] = {'3.3': released['schemas']['3.3']}
    (root.parent/'_released').mkdir(parents=True)
    older = root.parent/'_released'/cn_wire.SCHEMA_FILE
    older.write_text(json.dumps(released, ensure_ascii=False, indent=2), encoding='utf-8')
    cn_wire.SHIPPED = older
    (root.parent/'_reader').mkdir(parents=True)


def run(root, polls, callbacks):
    seen = dict(polls=0)
    def stop():
        seen['polls'] += 1
        return seen['polls'] > polls
    began = time.time()
    live = cn_live.follow(root, stop, on_login=callbacks.get('on_login'), on_unknown=callbacks.get('on_unknown'), poll=0.1)
    return live, seen['polls'], time.time() - began


true_key = cn_pad.load(account/'cn-captures', account/'cn-captures'/name)
assert true_key, 'the true key of the capture must be on disk to compare against'
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)/'drive_disc_manager'/'1'
    plant(root, account/'cn-captures'/name)

    section('1. the day a version ships: the plugin has the 3.3 table only')
    logins, unknowns, recoveries = [], [], []
    real_recover = cn_pad.recover
    cn_pad.recover = lambda bodies: (recoveries.append(1), real_recover(bodies))[1]
    events = dict(on_login=lambda n, c: logins.append(c), on_unknown=lambda n, c: unknowns.append(c))
    live, polls, took = run(root, 6, events)
    cn_pad.recover = real_recover
    kept = cn_pad.load(root/'cn-captures', root/'cn-captures'/name)
    sample = json.loads((root/cn_live.UNKNOWN).read_text('utf-8')) if (root/cn_live.UNKNOWN).is_file() else None
    print(f'   {polls} polls, {took:.0f} s, {len(recoveries)} recovery started')
    print(f'   logins adopted: {len(logins)} (must be 0: there is no table for this version)')
    print(f'   said "a version without a table": {len(unknowns)} time(s), {unknowns} discs')
    print(f'   the key it kept {"equals" if kept == true_key else "DIFFERS FROM"} the true one')
    print(f'   left on this machine: {cn_live.UNKNOWN} -> capture …{sample["capture"][-10:] if sample else None}, {sample["discs"] if sample else None} discs; known versions {sample["known_versions"] if sample else None}')
    assert logins == [] and unknowns == [1367], (logins, unknowns)
    assert kept == true_key and sample and sample['capture'] == name and sample['discs'] == 1367
    assert sample['known_versions'] == ['3.3']
    assert len(recoveries) == 1, 'the key was recovered more than once for a version that has no table'
    # nothing of the capture is copied: the sample names the capture, that is all
    text = (root/cn_live.UNKNOWN).read_text('utf-8')
    assert 'authkey' not in text and len(text) < 600
    state = json.loads((root/cn_live.STATE).read_text('utf-8'))
    print(f'   the listener follows: login {state["login"]}, {state["discs"]} discs (nothing, as it should)')
    assert state['login'] is None and state['discs'] == 0

    section('2. more polls in the same run while there is no table: no recovery started again, said once')
    # a second run of the listener says it once more (a listener started again is told again: right, the point is
    # to have the table put in place); within ONE run it is said once and the folder is not recovered from again.
    events = dict(on_login=lambda n, c: logins.append(c), on_unknown=lambda n, c: unknowns.append(c))
    recoveries.clear()
    unknowns.clear()
    cn_pad.recover = lambda bodies: (recoveries.append(1), real_recover(bodies))[1]
    run(root, 40, events)
    cn_pad.recover = real_recover
    print(f'   40 polls in one run: recoveries started {len(recoveries)}; said {len(unknowns)} time(s); logins adopted {logins}')
    assert recoveries == [] and len(unknowns) == 1 and logins == []

    section('3. the table is put in place (the shared reader folder): read without restarting')
    # the file a player would drop there: the current one, which holds the new version
    current = json.loads((repo/'drive_disc_manager'/'assets'/cn_wire.SCHEMA_FILE).read_text('utf-8'))
    (root.parent/'_reader'/cn_wire.SCHEMA_FILE).write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding='utf-8')
    # Before anything is restarted, and without the listener: whoever reads a login sees the table now. (Found the
    # other way by a test of the skill: with the table in place a judge still found "0 whole-inventory messages",
    # because only the listener loaded this folder, at its start.)
    discs, schema, _plain = cn_live.login_inventory(root/'cn-captures'/name, true_key)
    print(f'   read straight away, no listener started: schema {schema}, {len(discs) if discs else 0} discs; '
          f'the plugin now knows {sorted(cn_wire.SCHEMAS)}')
    assert schema == '3.4' and len(discs) == 1367
    assert cn_live.unknown_inventory(root/'cn-captures'/name, true_key) is None, 'still taken for a version without a table'
    logins.clear()
    events = dict(on_login=lambda n, c: logins.append(c), on_unknown=lambda n, c: unknowns.append(c))
    live, polls, took = run(root, 12, events)
    print(f'   {polls} polls, {took:.1f} s; logins adopted: {logins}; schema {live.schema}; {len(live.discs)} discs')
    assert logins == [1367] and live.schema == '3.4' and len(live.discs) == 1367
    state = json.loads((root/cn_live.STATE).read_text('utf-8'))
    print(f'   the listener follows: login …{state["login"][-10:]}, schema {state["schema"]}, {state["discs"]} discs')
    assert state['schema'] == '3.4' and state['discs'] == 1367

    section("4. a table file that is not one: said with the file's name, not read as if it were")
    (root.parent/'_reader'/cn_wire.SCHEMA_FILE).write_text('{"format": "something else"}', encoding='utf-8')
    try:
        cn_live.load_tables(root)
        raised = ''
    except ValueError as exc:
        raised = str(exc)
    print(f'   {raised or "NO ERROR RAISED"}')
    assert 'wire_schemas.json' in raised
    (root.parent/'_reader'/cn_wire.SCHEMA_FILE).write_text('{"format": "ohmyzzz-wire-schemas", "schemas": {"3.5": {"cmd": {"inventory": "0x0001"}, "f": {"list": 8}, "x": {"uid": 1}}}}', encoding='utf-8')
    try:
        cn_live.load_tables(root)
        raised = ''
    except ValueError as exc:
        raised = str(exc)
    print(f'   a table with entries missing: {raised or "NO ERROR RAISED"}')
    assert '3.5' in raised and 'missing' in raised

print('\nPASS judge: a new game version is recognised, its key kept, its capture pointed at, and read once its table is in place')
