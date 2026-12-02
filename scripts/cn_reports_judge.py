"""Judge the disc reports of a game version against what was SEEN ON SCREEN while they were sent.

On 2026-12-02 evening a capture was taken while, one after the other: disc B (place 217) was marked for discard,
unmarked, and upgraded from +0 to +3; disc A (place 94) was marked for discard and dismantled. What the game
showed was written down from frames; here the plugin's own listener reads the capture and what it reports must
match, event by event.

Not run by CI (the capture holds an account's traffic). Prints levels, counts and property values; no game UID.

    python scripts/cn_reports_judge.py <repo> <account folder> <capture name>
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, account, name = (Path(arg) if i < 2 else arg for i, arg in enumerate(sys.argv[1:4]))
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_live, cn_pad, cn_wire
# Judge the tables of THIS repository: a table lying on the machine (an old download, a test's leftovers)
# must not sway what is read.
cn_live.SHIPPED_ONLY = True

capture = account/'cn-captures'/name
pad = cn_live.key_of(capture) or cn_pad.load(capture.parent, capture)
assert pad, 'the key of this capture must be on disk'
files = cn_live.message_files(capture)

# What was seen on screen (frames of 2026-12-02 18:03-18:19), by place in the acquisition-order warehouse.
SEEN = {
    'B': dict(place=217, before=dict(level=0, marked=False, subs=[('anomProf', 9, 1), ('atk', 19, 1), ('hp', 112, 1)], main=('def', 46, 1)),
              events=[('marked', dict(level=0, marked=True)),
                      ('unmarked', dict(level=0, marked=False)),
                      ('upgraded to +3', dict(level=3, marked=False, stars=1, subs=[('anomProf', 9, 1), ('atk', 19, 1), ('hp', 112, 1), ('hp_', 300, 1)]))]),
    'A': dict(place=94, before=dict(level=0, marked=False, subs=[('anomProf', 9, 1), ('def', 15, 1), ('hp', 112, 1)], main=('atk', 79, 1)),
              events=[('marked', dict(level=0, marked=True))]),
}


def section(title):
    print(f'\n{title}')


def shape(d):
    return dict(level=d['level'], stars=d['stars'], marked=d['marked'], locked=d['locked'],
                main=(d['main']['key'], d['main']['base'], d['main']['rolls']),
                subs=sorted((s['key'], s['base'], s['rolls']) for s in d['subs']))


section('1. the login inventory, before anything was touched')
discs, version, _plain = cn_live.login_inventory(capture, pad)
order = sorted(discs, key=lambda d: d['uid'], reverse=True)
print(f'   {len(discs)} discs read as version {version}; the table knows its report command as 0x{cn_wire.SCHEMAS[version]["cmd"]["report"]:04X}, its discard mark as field {cn_wire.SCHEMAS[version]["f"]["marked"]}')
before = {label: order[info['place'] - 1] for label, info in SEEN.items()}
for label, d in before.items():
    got, want = shape(d), SEEN[label]['before']
    same = (got['level'] == want['level'] and not got['marked'] and got['main'] == want['main'] and got['subs'] == sorted(want['subs']))
    print(f'   disc {label} (place {SEEN[label]["place"]}): {"as seen on screen" if same else "DIFFERS: " + str(got) + " against " + str(want)}')
    assert same, label

section('2. the listener follows this capture and applies every disc report')
# a temporary account with copies of the capture's message files, so that nothing is written into the real one
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    for path in files:
        target = root/'cn-captures'/name/'extracted'/path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(path, target)
    cn_pad.save(root/'cn-captures', root/'cn-captures'/name, pad)
    events = []
    began = time.time()
    live = cn_live.follow(root, lambda: time.time() - began > 25 or len(events) >= 4, on_login=lambda n, c: events.append(('login', c)), poll=0.5)
    took = time.time() - began
    print(f'   {took:.0f} s; follows schema {live.schema}; {len(live.discs)} discs after the reports; {live.reports} disc reports applied')
    rows = [json.loads(line) for line in (root/cn_live.EVENTS).read_text('utf-8').splitlines()] if (root/cn_live.EVENTS).is_file() else []
    print(f'   the event log holds {len(rows)} reports')
    assert live.schema == version and live.reports >= 4, (live.schema, live.reports)
    assert not (root/cn_live.UNKNOWN).exists(), 'a version it has a table for was taken for one without'

section('3. each report, against what was on screen when it was sent')
for row in rows:
    before_, after = row['before'], row['after']
    label = next((k for k, d in before.items() if d and d['uid'] == after['uid']), None)
    if label is None:
        print('   a report about a disc that was not one of the two: not expected in this capture')
        continue
    got = shape(after)
    match = next((text for text, want in SEEN[label]['events'] if (got['level'] == want['level'] and got['marked'] == want['marked']
                  and ('subs' not in want or got['subs'] == sorted(want['subs'])) and ('stars' not in want or got['stars'] == want['stars']))), None)
    changed = [k for k in ('level', 'stars', 'marked', 'locked') if before_ and before_[k] != after[k]]
    if before_ and before_['main'] != after['main'] or (before_ and before_['subs'] != after['subs']):
        changed.append('properties')
    print(f'   message {row["message"]:5}  disc {label}  +{after["level"]} marked={after["marked"]}  changed: {", ".join(changed) or "nothing"}'
          f'   -> {"as seen: " + match if match else "NOT ONE OF THE EVENTS SEEN ON SCREEN"}')
    assert match, (label, got)

section('4. what the two discs are now, after everything')
for label, info in SEEN.items():
    d = live.discs.get(before[label]['uid'])
    if label == 'A':
        print(f'   disc A is still in the listener\'s inventory: {d is not None}  (it was dismantled: the dismantle sends no report, the disc is seen gone at the next login)')
    else:
        last = info['events'][-1][1]
        got = shape(d)
        print(f'   disc B: +{got["level"]} marked={got["marked"]} subs {[(k, b) for k, b, _ in got["subs"]]}  '
              f'{"as seen after the upgrade" if got["level"] == 3 and not got["marked"] and ("hp_", 300, 1) in got["subs"] else "DIFFERS"}')
        assert got['level'] == 3 and not got['marked'] and ('hp_', 300, 1) in got['subs']

print('\nPASS judge: the disc reports of this version are read as what the game showed when it sent them')
