"""A table of a game version, against real traffic of that version and of the version before it.

Works for any two versions: both are recognised by shape (cn_wire.sniff), nothing is written down here. The table
being judged must be in place (in the repository's wire_schemas.json, or the copy in the reader folder, or
cn_wire.SCHEMAS) before this runs.

Not run by CI: the captures hold an account's traffic and stay on the player's machine.

    python scripts/cn_schema_judge.py <repo> <account folder> <new version's login capture name> <earlier version's login capture name>

Checks, and what each one proves:
  1. each capture holds exactly one whole-inventory message, and its own version's table reads it while the other
     version's table does not (the two tables are not confused with each other)
  2. every record of the new version obeys the game's rules (a +0 disc has 3 or 4 sub properties, a +15 disc has 4,
     stars = level // 3, a property id is one of the 20 known)
  3. the discs the two captures share are the same disc for disc, property for property (the proof the table is
     right: nothing else makes every shared disc agree)

Prints counts only: no key bytes, no game UID.
"""
import collections
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, account, new_name, old_name = (Path(arg) if i < 2 else arg for i, arg in enumerate(sys.argv[1:5]))
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_live, cn_pad, cn_wire

caps = {'new': account/'cn-captures'/new_name, 'old': account/'cn-captures'/old_name}
pads, versions, plains = {}, {}, {}
for which, capture in caps.items():
    pads[which] = cn_live.key_of(capture) or cn_pad.load(capture.parent, capture)
    assert pads[which] and len(pads[which]) == cn_wire.PAD_LEN, f'no key on disk for the {which} capture: recover it first (cn_pad)'
    found = []
    for path in cn_live.message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except cn_wire.NotGameMessage:
            continue
        if len(body) < 8192:
            continue
        plain = cn_wire.decrypt(body, pads[which])
        version = cn_wire.sniff(plain)
        if version:
            found.append((version, plain))
    assert len(found) == 1, f'the {which} capture holds {len(found)} whole-inventory messages, not one'
    versions[which], plains[which] = found[0]
assert versions['new'] != versions['old'], f'both captures are {versions["new"]}: give the earlier version\'s capture'
print(f'the new capture is version {versions["new"]}; the earlier one is {versions["old"]}; tables known to the plugin: {sorted(cn_wire.SCHEMAS)}')


def read(which, version):
    return cn_wire.inventory(plains[which], version)


def shape(d):
    return (d['template'], d['locked'], d['level'], d['stars'], d['main']['keyId'], d['main']['base'], d['main']['rolls'],
            sorted((s['keyId'], s['base'], s['rolls']) for s in d['subs']))


print('\n1. each table reads its own capture and not the other')
new_discs, old_discs = read('new', versions['new']), read('old', versions['old'])
print(f'   {versions["new"]} table: {len(new_discs)} discs from the new capture, {len(read("old", versions["new"]))} from the earlier one')
print(f'   {versions["old"]} table: {len(old_discs)} discs from the earlier capture, {len(read("new", versions["old"]))} from the new one')
assert len(new_discs) >= 200 and len(old_discs) >= 200, 'a table reads too few discs'
assert not read('old', versions['new']) and not read('new', versions['old']), 'one version\'s table reads the other version\'s capture'
s = cn_wire.SCHEMAS[versions['new']]
print('   PASS')

print(f'\n2. every record of {versions["new"]} obeys the game\'s rules')
bad = collections.Counter()
for d in new_discs:
    level, stars, subs = d['level'], d['stars'], len(d['subs'])
    if not 0 <= level <= 15 or stars != level // 3:
        bad['stars are not the third of the level'] += 1
    if (level == 0 and subs not in (3, 4)) or (level == 15 and subs != 4) or (0 < level < 15 and subs not in (3, 4)):
        bad['number of sub properties'] += 1
    for p in [d['main']] + d['subs']:
        if p['keyId'] not in cn_wire.PROPERTIES:
            bad['property id not one of the 20 known'] += 1
        if p['rolls'] is None or p['base'] is None or p['base'] <= 0 or (p is not d['main'] and not 1 <= p['rolls'] <= 6):
            bad['a property with an impossible roll count or base value'] += 1
    if d['main']['rolls'] != 1:
        bad['main property without exactly one roll'] += 1
print(f'   records: {len(new_discs)}; rule violations: {dict(bad) or "none"}')
by_level = collections.Counter(d['level'] for d in new_discs)
print(f'   by level: {dict(sorted(by_level.items()))}')
assert not bad, dict(bad)
print('   PASS')

print(f'\n3. the discs both captures share, disc for disc and property for property')
now, before = ({d['uid']: d for d in new_discs}, {d['uid']: d for d in old_discs})
shared = sorted(now.keys() & before.keys())
differ = [uid for uid in shared if shape(now[uid]) != shape(before[uid])]
print(f'   {versions["old"]}: {len(before)} discs; {versions["new"]}: {len(now)} discs; shared: {len(shared)}')
print(f'   shared discs differing in any property: {len(differ)}; arrived since: {len(now.keys() - before.keys())}; gone since: {len(before.keys() - now.keys())}')
# discs worked on between the two logins differ honestly (an upgrade changes level, stars and properties): they
# are few. Say how many, and what differs, instead of passing or failing on a number written here.
for uid in differ[:5]:
    a, b = before[uid], now[uid]
    print(f'      one that differs: level {a["level"]} -> {b["level"]}, sub properties {len(a["subs"])} -> {len(b["subs"])}, locked {a["locked"]} -> {b["locked"]}')
worked = [uid for uid in differ if before[uid]['level'] != now[uid]['level'] or before[uid]['locked'] != now[uid]['locked']]
unexplained = [uid for uid in differ if uid not in worked]
print(f'   of the differing: {len(worked)} with a changed level or lock (worked on between the logins); {len(unexplained)} with no such change')
assert len(shared) >= 200 and not unexplained, f'{len(unexplained)} shared discs differ without having been worked on'
print('   PASS')

print(f'\nPASS judge: the {versions["new"]} table is right against real traffic')
