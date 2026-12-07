"""Discs the daily warehouse read proves new since the last verified CN inventory.

The game lists the warehouse newest first, so everything acquired since that inventory sits in front of it. A
day's read is kept only when the warehouse grew by exactly n and the n places in front of the known discs are
followed by the newest known discs, three of them (all, when fewer exist), at their places and nowhere else in
that read. Discs already kept here count as known, so a later day can splice them with the inventory's newest.
Anything else leaves the kept discs as they were. The record belongs to one verified inventory: a new
calibration or another export starts over, and cn-inventory.json itself is never written here. overlay() shows
the kept discs after that inventory's own, for previews only.
"""
from .inventory_comparison import attribute_key
from .store import equipment_key, equipment_keys, inventory as check_inventory, read, save

FILE = 'daily-stock.json'
PREFIX = 'ocr-new/'
ANCHORS = 3
VERSION = 1


def generation(root, cn):
    """The verified CN inventory a daily record builds on, or None when this account has none."""
    login = cn.get('verifiedLogin')
    if (not cn.get('discs') or not cn.get('exportFile')
            or not isinstance(login, dict) or login.get('account') != root.name):
        return None
    return dict(account=root.name, file=cn['exportFile'], writtenNs=cn.get('exportWrittenNs'),
                stamp=cn.get('exportStamp'), login=login)


def current(root, cn):
    """The kept record when it belongs to this verified inventory."""
    base = generation(root, cn)
    saved = read(root/FILE, {}) if base else {}
    if saved.get('version') == VERSION and saved.get('generation') == base:
        return saved
    return None


def overlay(root, z):
    """z itself, or a preview-only copy with the discs kept for exactly this inventory appended oldest first."""
    state = current(root, z)
    if not state or not state['discs']:
        return z
    kept = [dict(disc, dailyOcr=True) for disc in reversed(state['discs'])]
    return dict(z, discs=[*z['discs'], *kept], dailyOcrCount=len(kept))


def plan(root, cfg, total):
    """What today's read has to cover: the warehouse growth and the known places right behind it.

    None when there is no verified inventory, the warehouse did not grow, or an earlier read of this record
    could not be placed."""
    if cfg.get('inventorySource') != 'cn_export':
        return None
    cn = read(root/'cn-inventory.json', {})
    base = generation(root, cn)
    if base is None:
        return None
    state = current(root, cn) or dict(version=VERSION, generation=base, discs=[], next=1)
    if state.get('stalled'):
        return None
    known = len(cn['discs']) + len(state['discs'])
    gain = total - known
    if gain <= 0:
        return None
    anchors = min(ANCHORS, known)
    return dict(state=state, inventory=cn['discs'], total=total, gain=gain, anchors=anchors, count=gain + anchors)


def record(root, plan, observed, names, at):
    """Keep the proven new places of one read, newest first. Returns how many were added."""
    gain, count, state, inventory = plan['gain'], plan['count'], plan['state'], plan['inventory']
    added, m = state['discs'], plan['anchors']
    known = [*added[:m], *inventory[:-m - 1:-1]][:m]
    reverse = equipment_keys(names)

    def key(disc):
        return attribute_key(disc, 1, names, reverse), disc.get('observedValues')

    def same(a, b):
        # A CN export carries values for S discs only; otherwise the stat line decides.
        return a[0] == b[0] and (a[1] is None or b[1] is None or a[1] == b[1])

    def placed(line, offset):
        return all(same(line[offset + k], anchor) for k, anchor in enumerate(anchors))

    reason = None
    if len(observed) != count:
        reason = f'只读到 {len(observed)} 张，应读 {count} 张'
    else:
        line = [key(d) for d in observed]
        anchors = [key(d) for d in known]
        if not placed(line, gain):
            reason = '新增盘后面的旧盘没有对上'
        elif any(placed(line, offset) for offset in range(gain)):
            reason = '新增盘里有与旧盘相同的一段，无法确认新增范围'
        elif any(all(same(anchors[k + shift], anchors[k]) for k in range(len(anchors) - shift))
                 for shift in range(1, len(anchors))):
            reason = '最新的旧盘彼此相同，无法确认新增范围'
    state = dict(state, checked=dict(at=at, warehouseCount=plan['total']))
    if reason:
        state['stalled'] = reason
        save(root/FILE, state)
        return 0
    first = state['next']
    fresh = [stock_disc(disc, f'{PREFIX}{first + gain - 1 - i}', names, reverse) for i, disc in enumerate(observed[:gain])]
    try:
        check_inventory(dict(format='ZOD', version=1, dbVersion=2, networkPreview=True, discs=fresh,
                             characters=[], wengines=[]), preview_only=True)
    except ValueError as exc:
        state['stalled'] = f'新增盘读数不能用于整理：{exc}'
        save(root/FILE, state)
        return 0
    state.update(discs=fresh + added, next=first + gain, warehouseCount=plan['total'])
    save(root/FILE, state)
    return gain


def stock_disc(reading, uid, names, reverse):
    """One OCR reading as a CN-shaped disc under its canonical suit key."""
    disc = dict(id=uid, setKey=equipment_key(reading['setKey'], names, reverse), slotKey=str(reading['slotKey']),
                rarity=reading['rarity'], level=reading['level'], mainStatKey=reading['mainStatKey'],
                substats=[dict(key=s['key'], upgrades=s['upgrades']) for s in reading['substats']],
                location=reading.get('location') or '', ownerState=reading.get('ownerState', 'unknown'),
                lock=reading.get('lockState') == 'locked', lockState=reading.get('lockState', 'unknown'),
                markState=reading.get('markState', 'unknown'), trash=reading.get('markState') == 'marked',
                observedValues=reading['observedValues'])
    if 'mainStatValue' in reading:
        disc['mainStatValue'] = reading['mainStatValue']
    return disc
