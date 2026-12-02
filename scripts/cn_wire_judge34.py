"""The real judge for the 3.4 schema: the decoder against REAL captured traffic, not against messages built from
the same table. Three things, each of which a wrong table cannot pass:

  1. sniff: with the recovered pad, the 3.4 login's inventory is recognised as 3.4 and nothing else, and the 3.3
     login's as 3.3; under the wrong schema neither decodes
  2. the same discs, two versions: every disc of yesterday's 3.3 inventory is in today's 3.4 one with the same
     template, lock, level, stars and the same main and sub properties, key, base value and roll count
  3. every 3.4 record obeys the game's rules: a disc template, one main property, stars = level // 3, +15 has
     four sub-stats, a +0 has three or four

Not run by CI: the captures hold an account's traffic and stay on the player's machine.

    python scripts/cn_wire_judge34.py <repo> <3.4 login capture> <3.3 login capture>

The 3.4 pad is the one cn_pad kept for that capture (cn_pad.load). Prints counts and bands only: no key bytes,
no game UID.
"""
import collections
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, cap34, cap33 = (Path(arg) for arg in sys.argv[1:4])
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_live, cn_pad, cn_wire
# Judge the tables of THIS repository: a table lying on the machine (an old download, a test's leftovers)
# must not sway what is read.
cn_live.SHIPPED_ONLY = True

pad33 = cn_live.key_of(cap33)
pad34 = cn_pad.load(cap34.parent, cap34)
assert pad33 and len(pad33) == cn_wire.PAD_LEN and pad34 and len(pad34) == cn_wire.PAD_LEN, 'a key of each login must be on disk'


def candidates(capture, pad):
    """Every long decrypted message of a capture. Which one is the inventory is for sniff to say: the inventory
    is NOT the longest message (in the 3.4 capture a 117 KB message is not it and an 86 KB one is)."""
    for path in cn_live.message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except cn_wire.NotGameMessage:
            continue
        if len(body) >= 8192 and cn_wire.is_message(cn_wire.decrypt(body, pad)):
            yield cmd_id, len(body), cn_wire.decrypt(body, pad)


def section(title):
    print(f'\n{title}')


section('1. sniff: which message is the inventory, and which game version, judged by shape alone')
found = {}
for label, capture, pad in (('3.4', cap34, pad34), ('3.3', cap33, pad33)):
    hits = [(cmd, size, plain, cn_wire.sniff(plain)) for cmd, size, plain in candidates(capture, pad)]
    named = [(cmd, size, name) for cmd, size, plain, name in hits if name]
    print(f'   the {label} login: {len(hits)} long messages that decrypt; recognised as an inventory: '
          f'[{", ".join("0x%04X (%d bytes) as %s" % h for h in named)}]')
    assert len(named) == 1, named
    cmd, size, name = named[0]
    assert name == label, f'the {label} inventory was sniffed as {name}'
    plain = next(p for c, _, p, n in hits if c == cmd and n == label)
    found[label] = (cmd, plain, name)
    right = cn_wire.inventory(plain, label)
    wrong = cn_wire.inventory(plain, '3.3' if label == '3.4' else '3.4')
    print(f'      under its own schema: {len(right)} discs; under the other: {len(wrong)}')
    assert len(right) >= 1000 and not wrong, (label, len(right), len(wrong))
    assert cmd == cn_wire.SCHEMAS[label]['cmd']['inventory'], 'the command id in the schema is not the one captured'
print('   PASS in each capture exactly one message is an inventory; it is recognised for its version and decodes under its own schema only')

section("2. the same discs in two versions: yesterday's 3.3 against today's 3.4")
old = {d['uid']: d for d in cn_wire.inventory(found['3.3'][1], '3.3')}
new = {d['uid']: d for d in cn_wire.inventory(found['3.4'][1], '3.4')}
shared = sorted(old.keys() & new.keys())
print(f'   3.3: {len(old)} discs; 3.4: {len(new)} discs; in both: {len(shared)}; new today: {len(new.keys() - old.keys())}; gone: {len(old.keys() - new.keys())}')
assert len(shared) >= 1000


def shape(d):
    return (d['template'], d['locked'], d['level'], d['stars'],
            (d['main']['keyId'], d['main']['base'], d['main']['rolls']),
            sorted((s['keyId'], s['base'], s['rolls']) for s in d['subs']))


differ = collections.Counter()
for uid in shared:
    a, b = shape(old[uid]), shape(new[uid])
    if a != b:
        for i, what in enumerate(('template', 'lock', 'level', 'stars', 'main property', 'sub properties')):
            differ[what] += a[i] != b[i]
print(f'   of the {len(shared)} shared discs, every property compared: differing by field {dict(differ) or "none"}')
assert not differ, dict(differ)
print('   PASS every property of every shared disc reads the same under the 3.4 schema as under the 3.3 one')

section("3. every 3.4 record obeys the game's rules")
bad = collections.Counter()
levels = collections.Counter()
for d in new.values():
    t = d['template']
    if not (31000 <= t < 35000 and 2 <= t % 100 // 10 <= 4 and 1 <= t % 10 <= 6):
        bad['template'] += 1
    if d['level'] > 0 and d['stars'] != d['level'] // 3:
        bad['stars != level // 3'] += 1
    if d['main'] is None or d['main']['rolls'] != 1:
        bad['main property'] += 1
    n = len(d['subs'])
    if not 3 <= n <= 4:
        bad['number of sub-stats'] += 1
    if d['level'] == 15 and n != 4:
        bad['a +15 without four sub-stats'] += 1
    rolls = sum(s['rolls'] for s in d['subs'])
    if not any(1 <= s['rolls'] <= 6 for s in d['subs']) or rolls > 4 + 5:
        bad['roll counts'] += 1
    keys = [d['main']['keyId']] + [s['keyId'] for s in d['subs']]
    if len(set(keys)) != len(keys) or any(k not in cn_wire.PROPERTIES for k in keys):
        bad['property ids'] += 1
    levels[d['level']] += 1
print(f'   rule violations among {len(new)} records: {dict(bad) or "none"}')
print(f'   by level: {dict(sorted(levels.items()))}')
assert not bad, dict(bad)
print('   PASS no rule is broken by any record')
print('\nPASS judge: the 3.4 schema is right against real traffic')
