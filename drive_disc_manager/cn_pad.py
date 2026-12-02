"""Recover a login's XOR key from the capture itself. Nothing here depends on the game version.

The key is 4096 bytes and every message is XORed with it from the message's own first byte. So across many
messages, byte i of each message meets the SAME key byte i, and each key position can be solved on its own: take
the column of message bytes at that position, and pick the key byte under which the column is the most likely
plain text. This is a column-wise likelihood, the method of the exporter's single_pad.rs.

What makes it work on a version nobody has seen yet:

  * all the long messages of the login are STACKED into the columns. One long message gives a column a dozen
    samples; thirty long messages give it hundreds.
  * the profile of plain bytes is not built from a table of field numbers for one version, as the exporter builds
    it, but is INVENTORY_PROFILE below: how often each byte value occurs in the plain text of an inventory. The
    built-in profile alone was enough to recover the true 3.4 key, so a login can be read on a machine that has
    never decoded one.

Where the signal comes from, measured on the 3.4 login (its 34 long messages, in bytes, in arrival order):
86039, 5071, 117504, 20600, ... The key is recovered from the long messages OTHER than the inventory: without the
inventory, 4096 of 4096 bytes right; the inventory and the short messages alone, 0 of 4096. The inventory is of
no use for finding the key and is all there is for PROVING it (below). Made-up traffic is not like real traffic
here: messages whose bytes are drawn from the profile let the key be found from 312 KB, where the real login's
first 12 long messages (470 KB) give 0 of 4096 bytes.

The rounds: the FIRST round works from the built-in profile; each later one re-takes the profile from what decoded.
A later round mends the last few key bytes but can also DRIFT away from the key when the profile it starts from
fits less well. So the best key by messages opened is what is returned, with the margin of that same round, and a
round never lowers the result.

A recovered key is judged, never trusted:

  * what proves it is the INVENTORY: under the true key the whole-inventory message parses disc by disc, all
    1367 of them. Measured on the real 3.4 login: the true key with one byte changed by one, at each of the 4096
    positions in turn: 0 of the 4096 keys still read as an inventory (the message covers every key position many
    times, so one wrong byte breaks it). Other changes than by one were not tried.
  * the share of the login's messages it opens (parse as protobuf end to end) can only REFUSE a key. The 3.3 login
    with its true key: 91%; the two 3.4 logins of 2026-12-02 with their recovered keys: 100% and 99%. How much a
    false key opens differs from login to login: an all-zero key opened about 1% of the first 3.4 login and 19% of
    the second. And a key recovered from the first 21 long messages of the first login opened 88% while 64 of its
    bytes were wrong, one from the first 25 opened 89% with 44 wrong: so a high share alone is no proof, and the
    inventory is what the listener waits for.
  * the weakest column's margin: how much the best key byte beats the second best. It tells how ripe the traffic
    was: 16.0 on the whole login, 1.5 or less on a part of it. A false key has columns with no signal at all.

Measured 2026-12-02 on a CN 3.4.0 login (498 messages, 34 of them long): the true key, byte for byte, in about
15 seconds; the 3.4 schema read off that plain text then agreed with the 3.3 one on every property of all 1355
discs present in both logins.

Recovered from the first K long messages of that login only (K = 4, 6, 8, 10, 12, 15, 18, 21, 25, 30): 602 to
4094 bytes right, not rising steadily with K (K = 12 gave 602, K = 8 gave 2911), and the inventory did not read
under any of them. That is the recovery alone, on a fixed prefix. The listener was checked on one prefix only
(its first 17 long messages, 180 files): nothing was adopted and no key kept there in 9 polls, and the login was
adopted with the true key once the rest had arrived. In those 9 polls the recovery on that prefix may not have
run to its end, so what was shown is that nothing was taken for a login meanwhile, not that the prefix was judged.
"""
import math
from pathlib import Path

from . import cn_wire

PAD_LEN = cn_wire.PAD_LEN
LONG = PAD_LEN + 400          # a message that covers every key position and gives each a few samples
FLOOR = 0.05                  # the share of the profile kept flat, so an unseen byte is never impossible
ROUNDS = 8
FOLDER = 'recovered-pad'      # next to the captures, not inside one: a capture is the exporter's
GOOD = 0.80                   # below this share of the login's messages opened, a key is refused; above it is NOT enough to accept one (see judge)

# How often each byte value occurs in the plain text of a whole-inventory message, in parts per thousand, measured
# on a real login (83,941 bytes, CN 3.3, 2026-12-01; the 3.4 inventory of the next day has much the same profile).
# The common bytes are field tags and the low bytes of the XORed constants; six byte values never occur (0x00 among
# them). This is all the recovery needs to start from. It holds no disc, no game UID and nothing of an account, and
# it is what lets a login be read on a machine that has never decoded one before.
INVENTORY_PROFILE = {
    1:60, 2:8.4, 4:29.5, 5:8.4, 6:10.8, 7:16.5, 8:40.8, 9:28.9, 10:29.7,
    12:0.3, 13:1.5, 14:0.1, 15:0.8, 16:0.1, 17:0.3, 18:0.2, 19:0.2, 20:0.2,
    21:0.1, 22:0.3, 23:0.3, 24:1.1, 25:0.2, 26:0.3, 27:0.2, 28:0.2, 29:0.3,
    30:0.2, 31:0.3, 32:0.1, 33:0.1, 34:16.2, 35:0.1, 36:0.2, 37:0.1, 38:0.2,
    39:0.1, 40:0.2, 41:0.3, 43:0.1, 48:84.3, 49:0.2, 50:0.4, 51:0.7, 52:1.6,
    53:2.3, 54:2.1, 55:1.8, 56:9.1, 57:0.3, 58:0.2, 59:0.1, 60:0.1, 61:0.1,
    62:0.3, 63:71.8, 64:0.8, 65:0.8, 66:55.6, 67:0.4, 68:0.1, 69:0.4, 70:0.8,
    71:1.3, 72:17, 73:0.7, 74:0.1, 76:0.2, 78:0.1, 79:0.1, 80:0.2, 81:0.2,
    82:0.1, 83:0.2, 84:0.1, 85:0.1, 86:0.1, 87:0.1, 88:71.5, 89:0.1, 90:6.1,
    91:7.6, 92:0.1, 93:0.1, 94:0.1, 96:12.7, 98:16.2, 99:0.1, 101:0.1, 102:2.6,
    104:0.1, 105:0.1, 106:0.1, 107:0.2, 108:0.1, 111:0.1, 112:4.1, 115:0.1, 119:4.2,
    120:71.3, 128:1.1, 129:1.2, 130:2.3, 131:9.6, 132:0.9, 133:1.3, 134:0.8, 135:0.5,
    136:1.6, 137:1.1, 138:0.6, 139:0.9, 140:0.2, 141:0.3, 142:2.3, 143:3.6, 144:0.3,
    145:0.5, 146:0.4, 147:0.2, 148:0.2, 149:0.3, 150:0.2, 151:0.1, 152:0.2, 153:0.5,
    154:0.5, 155:0.8, 156:1.1, 157:0.7, 158:1.1, 159:0.5, 160:13.7, 161:0.4, 162:1.5,
    163:0.9, 164:7.2, 165:9.6, 166:0.3, 167:64.8, 168:0.2, 169:0.4, 170:6.2, 171:7.7,
    172:0.3, 173:0.3, 174:5.9, 175:0.5, 176:13.1, 177:0.1, 178:4.1, 179:0.1, 180:0.2,
    181:0.2, 182:0.5, 183:0.1, 184:0.8, 185:0.2, 186:0.4, 187:0.8, 188:0.2, 189:0.2,
    190:0.3, 191:0.4, 192:0.1, 193:0.3, 194:7.4, 195:7, 196:0.2, 197:0.1, 198:0.2,
    199:0.1, 200:0.2, 201:10.4, 202:0.2, 203:8.9, 204:0.2, 205:0.2, 206:0.1, 207:4.5,
    208:0.2, 209:0.2, 210:0.2, 211:4.5, 212:0.1, 213:0.2, 214:0.2, 215:0.6, 216:0.2,
    217:0.2, 218:0.2, 219:0.3, 220:0.1, 221:0.2, 222:0.3, 223:0.2, 224:0.2, 225:0.2,
    226:0.7, 227:5.2, 228:0.3, 229:0.2, 230:0.2, 231:5.9, 232:4.2, 233:0.3, 234:0.4,
    235:9, 236:10.9, 237:0.3, 238:3.3, 239:0.3, 240:1.4, 241:0.3, 242:8.9, 243:0.2,
    244:1.2, 245:0.3, 246:0.3, 247:0.3, 248:2.7, 249:2.4, 250:0.5, 251:0.3, 252:0.7,
    253:1, 254:0.8, 255:1.7,
}


def _profile(data):
    """The likelihood of each plain byte value. Counted from `data` when it is given; otherwise INVENTORY_PROFILE."""
    if data:
        counts = [1] * 256
        for byte in data:
            counts[byte] += 1
    else:
        counts = [0] * 256
        for byte, parts in INVENTORY_PROFILE.items():
            counts[byte] = parts
    total = sum(counts)
    return [(1 - FLOOR) * (count / total) + FLOOR / 256 for count in counts]


def _columns(bodies):
    columns = [{} for _ in range(PAD_LEN)]
    for body in bodies:
        for i, byte in enumerate(body):
            column = columns[i % PAD_LEN]
            column[byte] = column.get(byte, 0) + 1
    return columns


def _recover(columns, profile):
    logs = [math.log(p) for p in profile]
    pad, margins = bytearray(PAD_LEN), [math.nan] * PAD_LEN
    for position, hist in enumerate(columns):
        if not hist:
            continue
        best, second, best_key = -math.inf, -math.inf, 0
        for key in range(256):
            score = sum(n * logs[c ^ key] for c, n in hist.items())
            if score > best:
                best, second, best_key = score, best, key
            elif score > second:
                second = score
        pad[position], margins[position] = best_key, best - second
    known = [margin for margin in margins if not math.isnan(margin)]
    return bytes(pad), min(known) if known else 0.0


def _opened(bodies, pad):
    """How many of the messages the key opens, and their plain text."""
    plain = [cn_wire.decrypt(body, pad) for body in bodies]
    good = [p for p in plain if cn_wire.is_message(p)]
    return len(good), good


def recover(bodies):
    """The key of a login from its messages' bodies (encrypted).

    (key, share of the messages it opens, weakest column margin of that key), or (None, 0, 0) when no key is found
    or there is too little to go on. The key is NOT proof of itself: see the module docstring for how it is judged.
    """
    bodies = [bytes(body) for body in bodies if body]
    long_bodies = [body for body in bodies if len(body) >= LONG]
    if len(bodies) < 50 or len(long_bodies) < 3:
        return None, 0, 0
    columns = _columns(long_bodies)
    best, best_share, best_worst = None, 0.0, 0.0
    pad, worst = _recover(columns, _profile(None))
    for _ in range(ROUNDS):
        count, good = _opened(bodies, pad)
        share = count / len(bodies)
        if share > best_share:
            best, best_share, best_worst = bytes(pad), share, worst
        if share >= 0.99 or len(good) < 5:
            break
        # The next round re-takes the profile from what decoded. It can drift (see the module docstring), so the
        # best key so far is what is returned, never the last one: with its own margin, not the last round's.
        pad, worst = _recover(columns, _profile(b''.join(good)))
    return best, best_share, best_worst


def judge(bodies, pad):
    """(share of the messages the key opens, how many that is, how many messages).

    A share below GOOD refuses the key. A high one does not accept it: a key from a login only half in opened 89%
    with 44 wrong bytes. What accepts a key is the inventory reading under it (cn_live.login_inventory).
    """
    bodies = [bytes(body) for body in bodies if body]
    count, _ = _opened(bodies, pad)
    return count / len(bodies) if bodies else 0.0, count, len(bodies)


def save(captures, capture, pad):
    """Keep a recovered key next to the captures, named after its capture as the exporter names its own."""
    folder = Path(captures)/FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    path = folder/f'session_xorpad_{Path(capture).name}.bin'
    temporary = path.with_name(path.name + '.part')
    temporary.write_bytes(pad)
    temporary.replace(path)
    return path


def load(captures, capture):
    """A key recovered for this capture and kept before, or None."""
    path = Path(captures)/FOLDER/f'session_xorpad_{Path(capture).name}.bin'
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data if len(data) == PAD_LEN else None
