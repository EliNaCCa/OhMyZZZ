"""The key recovery, on messages made here: no capture, no exporter, so it runs in CI.

What this proves and what it does not: that the RECOVERY still works (a change to cn_pad.py that breaks it turns
this red). It does not prove that it works on a real login, because made-up traffic is easier than real traffic:
on the real 3.4 login the first 12 long messages (470 KB) give 0 of 4096 key bytes and all 33 (726 KB) give all
of them, where 12 messages made as below (312 KB) give all of them. That is what scripts/cn_pad_judge.py proves,
on a real capture, where there is one.

A login's traffic is built to the game's wire format and XORed with a key made up here, and the recovery must find
that key again from the messages alone. What is in it:

  * one whole-inventory message, built to a schema out of made-up discs (as cn_wire_smoke builds them)
  * twenty-four other long messages (twelve when CI runs it), their bytes DRAWN FROM cn_pad.INVENTORY_PROFILE
  * 420 short messages of random bytes

Why the other long messages are drawn from the profile and not built as tidy protobuf: measured on the real 3.4
login, the key is recovered from the 33 long messages other than the inventory (without the inventory: 4096 of
4096 bytes; the inventory and the short messages alone: 0 of 4096). Messages built as neat protobuf records, of
every kind tried (independent records, one repeated record shape, one huge nested field), gave at most 249 bytes.

What must hold:

  1. the true key, byte for byte, from nothing but the messages and the built-in profile
  2. the inventory reads under it: the rule the listener adopts a login by (cn_wire.sniff)
  3. a key one byte wrong does not read the inventory
  4. too little evidence for a key at all (one long message): it declines, or gives a key that does not read the inventory
  5. false keys (all zeros, every byte off by one, random) do not read the inventory
  6. either game version

Not checked here, because made-up traffic cannot show it: that a real key opens most of a login's messages and a
false one does not. The drawn messages are not protobuf, so under the TRUE key only about 2% of this traffic
parses as a message; the share a key opens would refuse any key here, true or false.

    python scripts/cn_pad_smoke.py <repo> [long messages]      (default 24, about what a real login has; CI passes 12)
"""
import argparse
import random
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('repo', type=Path, help='the repository root, to import the plugin from')
parser.add_argument('long_messages', nargs='?', type=int, default=24,
                    help='how many long messages other than the inventory to build (default 24; CI passes 12)')
args = parser.parse_args()
sys.path.insert(0, str(args.repo))
from drive_disc_manager import cn_pad, cn_wire

N, LONG = cn_wire.PAD_LEN, cn_pad.LONG
PROFILE = cn_pad._profile(None)


def varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | 0x80 if value else byte)
        if not value:
            return bytes(out)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    return varint((number << 3) | 2) + varint(len(value)) + value


def property_(s, key, base, rolls):
    x, f = s['x'], s['f']
    return field(f['roll'], rolls ^ x['roll']) + field(f['base'], base ^ x['base']) + field(f['key'], key ^ x['key'])


def record(s, rng):
    """A disc record of the given schema with plausible, varied values: the shape real traffic has."""
    x, f = s['x'], s['f']
    level = rng.choice([0] * 6 + [15] * 3 + [1, 3, 4, 6, 9, 12])
    template = rng.randrange(310, 341) * 100 + rng.choice([2, 3, 4]) * 10 + rng.randrange(1, 7)
    body = b''
    if level:
        body += field(f['level'], level ^ x['level'])
    body += field(f['template'], template ^ x['template'])
    if rng.random() < 0.4:
        body += field(f['locked'], 1)
    for i in rng.sample(range(10), rng.choice([3, 3, 3, 4])):
        body += field(f['subs'], property_(s, 11100 + i * 1000 + 3, rng.choice([9, 15, 19, 24, 27, 30, 38, 48, 96, 240]), rng.randrange(1, 7)))
    body += field(f['uid'], rng.randrange(1, 30000) ^ x['uid'])
    body += field(f['main'], property_(s, rng.choice([11103, 12102, 13103, 20103, 21103]), rng.choice([750, 2200, 600, 1200]), 1))
    if level >= 3:
        body += field(f['stars'], (level // 3) ^ x['stars'])
    return body


def envelope(cmd_id, body):
    return b'\x01\x23\x45\x67' + cmd_id.to_bytes(2, 'big') + (0).to_bytes(2, 'big') + len(body).to_bytes(4, 'big') + body + b'\x89\xab\xcd\xef'


def encrypt(body, key):
    return bytes(b ^ key[i % N] for i, b in enumerate(body))


def login(s, key, seed, *, discs=1300, long_messages=24, short=420):
    """A login's traffic as the wire carries it: envelopes in the clear, only the bodies XORed with the key.

    Returns (bodies, plain text of the inventory).
    """
    rng = random.Random(seed)
    inventory = b''.join(field(s['f']['list'], record(s, rng)) for _ in range(discs))
    bodies = [inventory]
    bodies += [bytes(rng.choices(range(256), weights=PROFILE, k=rng.randrange(LONG, 60000))) for _ in range(long_messages)]
    bodies += [bytes(rng.randrange(256) for _ in range(rng.choice([0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377]))) for _ in range(short)]
    cipher = [envelope(s['cmd']['inventory'] if i == 0 else rng.randrange(1, 10000), encrypt(body, key)) for i, body in enumerate(bodies)]
    out = []
    for raw in cipher:
        try:
            cmd_id, body = cn_wire.envelope(raw)
        except cn_wire.NotGameMessage:
            continue
        if body:
            out.append(bytes(body))
    return out, inventory


# Twelve drawn long messages already give the whole key (the other 12 of a login made as above: 4096 of 4096
# bytes). The CI job has three minutes for all its steps, so CI passes 12; the default is what a real login has.


def a_key(seed):
    return bytes(random.Random(seed).randrange(256) for _ in range(N))


def discs_read(bodies, pad):
    """The listener's rule for taking a key for real (cn_live.login_inventory): how many discs the inventory
    reads as under this key; 0 when no long message is a whole inventory."""
    best = 0
    for body in bodies:
        if len(body) < 8192:
            continue
        plain = cn_wire.decrypt(body, pad)
        schema = cn_wire.sniff(plain)
        if schema:
            best = max(best, len(cn_wire.inventory(plain, schema)))
    return best


def right(pad, key):
    return sum(1 for a, b in zip(pad, key) if a == b) if pad else -1


LONG_MESSAGES = args.long_messages
print(f'a login made here: 1 inventory, {LONG_MESSAGES} other long messages drawn from the built-in profile, 420 short ones; per game version')

for version, s in cn_wire.SCHEMAS.items():
    key, seed = a_key(len(version)), sum(map(ord, version))
    bodies, inventory = login(s, key, seed, long_messages=LONG_MESSAGES)
    assert cn_wire.sniff(inventory) == version and len(cn_wire.inventory(inventory, version)) == 1300, 'the made-up inventory is not an inventory'

    # 1. The true key, byte for byte.
    pad, share, worst = cn_pad.recover(bodies)
    print(f'   {version}: recovered {right(pad, key)} of {N} key bytes right (weakest column margin {worst:.0f})')
    assert pad and right(pad, key) == N, (version, right(pad, key))
    # 2. The inventory reads under it.
    read = discs_read(bodies, pad)
    print(f'   {version}: the inventory reads {read} discs under the recovered key')
    assert read == 1300, (version, read)
    # 3. A key one byte wrong does not.
    wrong = 0
    for position in (0, 1, N - 1, N // 2, 1000, 3131):
        changed = bytearray(key)
        changed[position] ^= 1
        wrong += discs_read(bodies, bytes(changed))
    assert wrong == 0, f'{version}: a key wrong in one byte still reads as an inventory ({wrong} discs)'
    # 4. Too little evidence for a key at all: one long message and some short ones. (How much of a REAL login must
    #    have arrived before its key can be found is a property of real traffic, which is harder than this made-up
    #    one: six drawn messages already give the whole key here, where the first 12 long messages of the real login
    #    give 0 of 4096 bytes. That cut-off is judged on a real capture by scripts/cn_pad_judge.py.)
    few = [b for b in bodies if len(b) >= LONG][:1] + [b for b in bodies if len(b) < 400][:60]
    pad, share, _worst = cn_pad.recover(few)
    read = discs_read(bodies, pad) if pad else 0
    assert pad is None or read == 0, f'{version}: a key from one long message reads the inventory'
    print(f'   {version}: one long message and 60 short ones: {"declines" if pad is None else "a key that does not read the inventory"}')
    # 5. False keys do not read the inventory. (Their share of messages opened is printed, not asserted: see the
    #    module docstring.)
    print(f'   {version}: false keys read {", ".join(str(discs_read(bodies, false)) for false in (bytes(N), bytes((b + 1) % 256 for b in key), a_key(99)))} discs '
          f'(they open {", ".join(f"{cn_pad.judge(bodies, false)[0]:.0%}" for false in (bytes(N), bytes((b + 1) % 256 for b in key), a_key(99)))} of the messages)')
    assert not any(discs_read(bodies, false) for false in (bytes(N), bytes((b + 1) % 256 for b in key), a_key(99)))

print('PASS key recovery')
