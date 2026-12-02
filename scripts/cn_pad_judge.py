"""cn_pad.recover on REAL captures, against answers that are known:

  3.3 login   the true key is on disk (the exporter saved it). The recovered key is compared with it byte for byte.
  3.4 login   no exporter ever found a key. The recovered key must open (nearly) every message of the login, and
              the inventory it decodes to must agree disc for disc, property for property, with the 3.3 login.

Nothing to start from: the recovery gets only the login's own messages and its built-in profile.

Not run by CI. Prints counts only: no key bytes, no game UID.

    python scripts/cn_pad_judge.py <repo> <3.3 login capture> <3.4 login capture>
"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo, cap33, cap34 = (Path(arg) for arg in sys.argv[1:4])
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_live, cn_pad, cn_wire
# Judge the tables of THIS repository: a table lying on the machine (an old download, a test's leftovers)
# must not sway what is read.
cn_live.SHIPPED_ONLY = True


def bodies(capture):
    """The bodies of a capture, in the order the exporter wrote the message files."""
    out = []
    for path in cn_live.message_files(capture):
        try:
            cmd_id, body = cn_wire.envelope(path.read_bytes())
        except cn_wire.NotGameMessage:
            continue
        if body:
            out.append(bytes(body))
    return out


def inventory_of(bodies, pad, name):
    """The discs of the whole-inventory message of schema `name` (the listener's rule), by game UID."""
    for body in bodies:
        if len(body) < 8192:
            continue
        plain = cn_wire.decrypt(body, pad)
        if cn_wire.sniff(plain) == name:
            return {d['uid']: d for d in cn_wire.inventory(plain, name)}
    return {}


def shape(d):
    return (d['template'], d['locked'], d['level'], d['stars'],
            (d['main']['keyId'], d['main']['base'], d['main']['rolls']),
            sorted((s['keyId'], s['base'], s['rolls']) for s in d['subs']))


def section(title):
    print(f'\n{title}')


true33 = cn_live.key_of(cap33)
assert true33 and len(true33) == cn_wire.PAD_LEN, 'the 3.3 capture must carry the exporter key'
b33, b34 = bodies(cap33), bodies(cap34)
long33 = [b for b in b33 if len(b) >= cn_pad.LONG]
long34 = [b for b in b34 if len(b) >= cn_pad.LONG]
print(f'3.3 capture: {len(b33)} messages with a body, {len(long33)} long; 3.4 capture: {len(b34)} messages with a body, {len(long34)} long')

section('1. the 3.3 login, whose TRUE key is on disk: the judge must tell it from a false one')
share_true, count_true, total33 = cn_pad.judge(b33, true33)
print(f'   the true key: opens {share_true:.0%} of the messages ({count_true} of {total33}); '
      f'the inventory reads {len(inventory_of(b33, true33, "3.3"))} discs')
assert share_true >= cn_pad.GOOD and len(inventory_of(b33, true33, '3.3')) >= 1000
false = bytes((b + 1) % 256 for b in true33)
share_false = cn_pad.judge(b33, false)[0]
share_off = cn_pad.judge(b33, bytes(cn_wire.PAD_LEN))[0]
print(f'   the true key with every byte off by one: opens {share_false:.0%}, inventory reads {len(inventory_of(b33, false, "3.3"))} discs; '
      f'a key of all zeros: opens {share_off:.0%}')
assert max(share_false, share_off) < cn_pad.GOOD, 'the judge takes a false key for the true one'
print('   PASS the judge accepts the true key and refuses false ones')

section('2. the 3.4 login: no key was ever saved; the recovered one must read its inventory')
pad34, share34, worst34 = cn_pad.recover(b34)
assert pad34, 'the recovery found no key for the 3.4 login'
new = inventory_of(b34, pad34, '3.4')
print(f'   recovered: opens {share34:.0%} of {len(b34)} messages; weakest column margin {worst34:.2f}; the inventory reads {len(new)} discs')
assert share34 >= cn_pad.GOOD and len(new) == 1367, (share34, len(new))

section('3. that inventory against the 3.3 one, disc for disc and property for property')
old = inventory_of(b33, true33, '3.3')
shared = sorted(old.keys() & new.keys())
differ = sum(1 for uid in shared if shape(old[uid]) != shape(new[uid]))
print(f'   3.3: {len(old)} discs; 3.4: {len(new)} discs; shared: {len(shared)}; of those differing in any property: {differ}')
assert len(shared) >= 1000 and differ == 0, (len(shared), differ)

section('4. the same recovery from too little: one long message, or a login only partway in')
few = [max(long34, key=len)] + [b for b in b34[:40] if len(b) < 400]
false, false_share, _worst = cn_pad.recover(few)
read = len(inventory_of(few, false, '3.4')) if false else 0
print(f'   from one long message and the short ones: {"declines" if false is None else "opens %.0f%%" % (100 * false_share)}; inventory reads {read} discs')
assert false is None or false_share < cn_pad.GOOD, 'a key from too little evidence passed as real'
# the first 21 long messages of the login, in arrival order (the inventory is among them)
cut = max(i for i, b in enumerate(b34) if b == long34[20]) + 1
prefix = b34[:cut]
false, false_share, _worst = cn_pad.recover(prefix)
read = len(inventory_of(prefix, false, '3.4')) if false else 0
same = sum(1 for a, b in zip(false or b'', pad34) if a == b)
print(f'   from the first 21 long messages ({len(prefix)} messages): '
      f'{"declines" if false is None else "a key with %d of 4096 bytes like the recovered one, opening %.0f%%" % (same, 100 * false_share)}; '
      f'inventory reads {read} discs')
assert read == 0, 'a key recovered from part of the login reads as its inventory'
print('   PASS the inventory rule does not take a key from too little evidence for a real one')

print('\nPASS judge: the key recovery reads the 3.3 login and the 3.4 login from their own messages')
