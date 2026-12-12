"""Daily warehouse readings proved against one verified CN inventory.

The game lists discs newest first. A daily read proves the growth from the old and new total, then checks the
three newest already-known discs (all when fewer exist) immediately after the proposed new prefix. Kept local
discs join later reads as known discs. Zero growth is checked too; a shrink, an ambiguous anchor sequence or a
same-count displacement stalls the sidecar instead of silently reusing it.

The CN file is never written here. overlay() retains the original preview-only interface. working_inventory()
instead returns a separately identified execution snapshot and acquisition ranks after the same proof. Its
local IDs belong only to this account and CN generation; persisted ocr-new/N IDs never become game UIDs.
"""
from collections import Counter

from .inventory_comparison import attribute_key
from .store import digest, equipment_key, equipment_keys, inventory as check_inventory, read, save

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
    """The original preview-only overlay, including any dismantles proved against the same CN generation."""
    state = current(root, z)
    if not state:
        return z
    try:
        removed = _removed_ids(state, z)
    except ValueError:
        return z
    kept = [dict(disc, dailyOcr=True) for disc in reversed(state['discs']) if disc['id'] not in removed]
    if not kept and not removed:
        return z
    base = [disc for disc in z['discs'] if disc['id'] not in removed]
    return dict(z, discs=[*base, *kept], dailyOcrCount=len(kept))


def _working_uid(tag, disc):
    uid = disc.get('id')
    if not isinstance(uid, str):
        return None
    if not uid.startswith(PREFIX):
        return uid
    counter = uid[len(PREFIX):]
    if not counter.isascii() or not counter.isdecimal() or int(counter) < 1 or str(int(counter)) != counter:
        return None
    return f'ocr-{tag}-{counter}'


def _removed_ids(state, cn):
    removed = state.get('removed', [])
    known = {d['id'] for d in cn['discs']} | {d['id'] for d in state['discs']}
    if (not isinstance(removed, list) or any(not isinstance(uid, str) for uid in removed)
            or len(set(removed)) != len(removed) or not set(removed) <= known):
        raise ValueError('日常库存的离库记录无效')
    return set(removed)


def _previous_discs(cn, state, previous, tag):
    """Validate receipt-refreshed discs used for anchors; an old round may cover only some local discs."""
    if previous is None:
        return {}
    discs = previous.get('discs') if isinstance(previous, dict) else None
    identity = ('format', 'dbVersion', 'version', 'source', 'exportFile', 'exportWrittenNs', 'exportStamp',
                'verifiedLogin')
    if (not isinstance(discs, list) or previous.get('ocrBaseInventory') != digest(cn)
            or 'dailyOcrCount' in previous or any(previous.get(key) != cn.get(key) for key in identity)
            or any(not isinstance(d, dict) or d.get('dailyOcr') for d in discs)):
        raise ValueError('上一轮工作库存与当前国服基准不符')
    removed = _removed_ids(state, cn)
    base_ids = {d['id'] for d in cn['discs'] if d['id'] not in removed}
    local_ids = {_working_uid(tag, d) for d in state['discs'] if d['id'] not in removed}
    by_id = {d.get('id'):d for d in discs}
    if (None in local_ids or len(by_id) != len(discs)
            or not base_ids <= set(by_id) or set(by_id) - base_ids - local_ids
            or any(by_id[uid].get('ocrLocal') is not True for uid in local_ids & set(by_id))):
        raise ValueError('上一轮工作库存的实物身份不属于当前增量')
    return by_id


def working_inventory(root, cn, cn_ranks):
    """Return the proven whole working snapshot and 1-based newest-first ranks, or None without full proof.

    cn_ranks binds the untouched CN base. Local discs precede it in acquisition order; proved dismantles are
    filtered before every survivor is renumbered. No field of cn or cn_ranks is mutated.
    """
    state = current(root, cn)
    if not state or state.get('stalled') or not isinstance(cn_ranks, dict) or 'dailyOcrCount' in cn:
        return None
    added = state['discs']
    base = cn['discs']
    ids = {d['id'] for d in base}
    if (len(ids) != len(base) or set(cn_ranks) != ids
            or any(type(rank) is not int for rank in cn_ranks.values())
            or set(cn_ranks.values()) != set(range(1, len(base) + 1))):
        return None
    try:
        removed = _removed_ids(state, cn)
    except ValueError:
        return None
    total = len(base) + len(added) - len(removed)
    checked = state.get('checked', {})
    if (state.get('warehouseCount') != total or checked.get('warehouseCount') != total
            or state.get('next') != len(added) + 1 or (cn.get('audit') or {}).get('partial')):
        return None
    tag = digest(state['generation'])
    local = []
    for saved in added:
        if saved['id'] in removed:
            continue
        uid = _working_uid(tag, saved)
        if (uid is None or saved.get('lockState') not in ('locked', 'unlocked')
                or saved.get('markState') not in ('marked', 'unmarked')
                or saved.get('lock') is not (saved['lockState'] == 'locked')
                or saved.get('trash') is not (saved['markState'] == 'marked')):
            return None
        disc = dict(saved, id=uid, ocrLocal=True)
        disc.pop('dailyOcr', None)
        local.append(disc)
    real = sorted((d for d in base if d['id'] not in removed), key=lambda d:cn_ranks[d['id']])
    ordered = [*local, *real]
    if len({d['id'] for d in ordered}) != total:
        return None
    ranks = {disc['id']:rank for rank, disc in enumerate(ordered, 1)}
    audit = dict(cn.get('audit') or {}, game_total=total, exported=total, delta=0)
    snapshot = dict(cn, discs=[*reversed(real), *reversed(local)], audit=audit, ocrBaseInventory=digest(cn))
    snapshot.pop('dailyOcrCount', None)
    return snapshot, ranks


def plan(root, cfg, total, previous=None):
    """The new prefix and old anchors to read; zero growth is a verification, not an implicit success.

    previous contains the CN discs and any local discs covered by valid old-round receipts. Its refreshed
    attributes are evidence for the anchors only; the returned working inventory remains the raw sidecar.
    """
    if cfg.get('inventorySource') != 'cn_export':
        return None
    cn = read(root/'cn-inventory.json', {})
    base = generation(root, cn)
    if base is None:
        return None
    state = current(root, cn) or dict(version=VERSION, generation=base, discs=[], next=1)
    if state.get('stalled'):
        return None
    result = dict(state=state, inventory=cn['discs'], cn=cn, total=total)
    try:
        removed = _removed_ids(state, cn)
    except ValueError as exc:
        return dict(result, gain=0, error=str(exc), anchors=0, count=0)
    known_count = len(cn['discs']) + len(state['discs']) - len(removed)
    gain = total - known_count
    result['gain'] = gain
    if gain < 0:
        return dict(result, error=f'仓库从已确认的 {known_count} 张变为 {total} 张', anchors=0, count=0)
    anchors = min(ANCHORS, known_count)
    local = [d for d in state['discs'] if d['id'] not in removed]
    real = [d for d in reversed(cn['discs']) if d['id'] not in removed]
    known = [*local[:anchors], *real[:anchors]][:anchors]
    tag = digest(state['generation'])
    try:
        previous_by_id = _previous_discs(cn, state, previous, tag)
        if previous_by_id:
            known = [previous_by_id.get(_working_uid(tag, disc), disc) for disc in known]
    except ValueError as exc:
        return dict(result, error=str(exc), anchors=0, count=0)
    return dict(result, anchors=anchors, count=gain + anchors, anchorDiscs=known)


def alignment_issue(plan, observed, names):
    """Check acquisition-position evidence separately from the quality of the new OCR readings."""
    if plan.get('error'):
        return plan['error']
    if len(observed) != plan['count']:
        return f"只读到 {len(observed)} 张，应读 {plan['count']} 张"
    gain, m = plan['gain'], plan['anchors']
    known = plan.get('anchorDiscs') or [*plan['state']['discs'][:m], *plan['inventory'][:-m - 1:-1]][:m]
    reverse = equipment_keys(names)

    def key(disc):
        return attribute_key(disc, 1, names, reverse), disc.get('observedValues')

    def same(a, b):
        # A CN export carries values for S discs only; otherwise the stat line decides.
        return a[0] == b[0] and (a[1] is None or b[1] is None or a[1] == b[1])

    def placed(line, offset):
        return all(same(line[offset + k], anchor) for k, anchor in enumerate(anchors))

    line = [key(d) for d in observed]
    anchors = [key(d) for d in known]
    if not placed(line, gain):
        return '新增盘后面的旧盘没有对上' if gain else '等量替换或旧盘位置变化，三个锚点没有对上'
    if m and any(placed(line, offset) for offset in range(gain)):
        return '新增盘里有与旧盘相同的一段，无法确认新增范围'
    if any(all(same(anchors[k + shift], anchors[k]) for k in range(m - shift)) for shift in range(1, m)):
        return '最新的旧盘彼此相同，无法确认新增范围'
    return None


def record(root, plan, observed, names, at):
    """Keep the proven new places of one read, newest first. Returns how many were added."""
    gain, state = plan['gain'], plan['state']
    reason = alignment_issue(plan, observed, names)
    state = dict(state, checked=dict(at=at, warehouseCount=plan['total']))
    if reason:
        state['stalled'] = reason
        save(root/FILE, state)
        return 0
    first = state['next']
    reverse = equipment_keys(names)
    fresh = [stock_disc(disc, f'{PREFIX}{first + gain - 1 - i}', names, reverse) for i, disc in enumerate(observed[:gain])]
    if any(d['lockState'] not in ('locked', 'unlocked') or d['markState'] not in ('marked', 'unmarked')
           for d in fresh):
        state['stalled'] = '新增盘的锁定或弃置状态未读清'
        save(root/FILE, state)
        return 0
    if fresh:
        try:
            check_inventory(dict(format='ZOD', version=1, dbVersion=2, networkPreview=True, discs=fresh,
                                 characters=[], wengines=[]), preview_only=True)
        except ValueError as exc:
            state['stalled'] = f'新增盘读数不能用于整理：{exc}'
            save(root/FILE, state)
            return 0
    state.update(discs=fresh + state['discs'], next=first + gain, warehouseCount=plan['total'])
    state.pop('stalled', None)
    save(root/FILE, state)
    return gain


def plan_dismantle(root, cn, cn_ranks, previous, previous_ranks, selected_uids, total, batch):
    """Build an anchor proof for one successful native-selection batch, without writing its inferred removals.

    The ordered scope comes from the receipt's complete selection. Candidate survivors are every other working
    ID. Their count must equal the live total, and every contiguous deleted block gets surviving physical
    anchors on both sides (the available side at a warehouse edge). A persisted batch replays idempotently.
    """
    state = current(root, cn)
    if state is None or not isinstance(batch, str) or not batch:
        raise ValueError('拆解核实缺少当前增量或有效批号')
    discs = previous.get('discs') if isinstance(previous, dict) else None
    if not isinstance(discs, list) or any(not isinstance(d, dict) for d in discs):
        raise ValueError('拆解前工作库存无效')
    previous_ids = [d.get('id') for d in discs]
    if (len(set(previous_ids)) != len(previous_ids) or set(previous_ranks) != set(previous_ids)
            or any(type(rank) is not int for rank in previous_ranks.values())
            or set(previous_ranks.values()) != set(range(1, len(previous_ids) + 1))):
        raise ValueError('拆解前工作库存或排名不完整')
    selection = tuple(selected_uids)
    scope_set = set(selection)
    if len(scope_set) != len(selection) or not scope_set or not scope_set <= set(previous_ids):
        raise ValueError('原生拆解全选范围不属于拆解前工作库存')
    scope = sorted(scope_set, key=previous_ranks.get)
    batches = state.get('dismantles', [])
    if not isinstance(batches, list):
        raise ValueError('日常库存的拆解回执无效')
    existing = next((item for item in batches if item.get('batch') == batch), None)
    base = dict(state=state, cn=cn, total=total, batch=batch, scope=scope)
    if existing is not None:
        same = (existing.get('previousInventory') == digest(previous)
                and existing.get('previousRanks') == digest(previous_ranks)
                and existing.get('scope') == scope and existing.get('afterTotal') == total
                and state.get('warehouseCount') == total and state.get('checked', {}).get('warehouseCount') == total)
        if not same:
            raise ValueError('同一拆解批号的库存、全选范围或结果数量不一致')
        return dict(base, already=True)
    if state.get('stalled'):
        raise ValueError(state['stalled'])
    tag = digest(state['generation'])
    by_id = _previous_discs(cn, state, previous, tag)
    proven = working_inventory(root, cn, cn_ranks)
    if proven is None or set(by_id) != set(previous_ids) or previous_ranks != proven[1]:
        raise ValueError('拆解前工作库存不是当前已证明的完整库存')
    survivors = [uid for uid in sorted(previous_ids, key=previous_ranks.get) if uid not in scope_set]
    if len(survivors) != total:
        return dict(base, error=f'全选范围外候选存活 {len(survivors)} 张，现场为 {total} 张，不能据此判定离库实物')
    stored = {_working_uid(tag, d):d['id'] for d in state['discs']}
    stored_scope = [stored.get(uid, uid) for uid in scope]
    ordered = sorted(previous_ids, key=previous_ranks.get)
    new_ranks = {uid:rank for rank, uid in enumerate(survivors, 1)}
    blocks = []
    index = 0
    while index < len(ordered):
        if ordered[index] not in scope_set:
            index += 1
            continue
        start = index
        while index + 1 < len(ordered) and ordered[index + 1] in scope_set:
            index += 1
        blocks.append((start, index))
        index += 1
    keys = {uid:attribute_key(by_id[uid], 1, {}, {}) for uid in previous_ids}
    survivor_keys = Counter(keys[uid] for uid in survivors)
    selected_keys = {keys[uid] for uid in scope}
    def unambiguous(uid):
        return survivor_keys[keys[uid]] == 1 and keys[uid] not in selected_keys
    anchors = {}
    sides = []
    for start, end in blocks:
        before_all = [uid for uid in ordered[:start] if uid not in scope_set]
        after_all = [uid for uid in ordered[end + 1:] if uid not in scope_set]
        before = [uid for uid in before_all if unambiguous(uid)][-2 * ANCHORS:]
        after = [uid for uid in after_all if unambiguous(uid)][:2 * ANCHORS]
        if (before_all and not before) or (after_all and not after):
            return dict(base, error='删除位置一侧缺少能与离库盘区分的存活实物锚点')
        sides.extend([side for side in (before, after) if side])
        for uid in [*before, *after]:
            anchors[uid] = dict(uid=uid, rank=new_ranks[uid], previousRank=previous_ranks[uid], disc=by_id[uid])
    if not anchors:
        return dict(base, error='全选后没有可核对的存活实物锚点')
    return dict(base, survivors=survivors, storedScope=stored_scope, beforeTotal=len(ordered),
                previousInventory=digest(previous), previousRanks=digest(previous_ranks), sides=sides,
                anchors=[anchors[uid] for uid in sorted(anchors, key=new_ranks.get)])


def record_dismantle(root, proof, observed, names, at):
    """Persist removals only after every requested rank and physical anchor matches; replay a saved batch."""
    state = proof.get('state')
    if state is None:
        return False
    if proof.get('already'):
        return not state.get('stalled') and state.get('warehouseCount') == proof['total']
    latest = current(root, proof['cn'])
    if latest != state:
        raise ValueError('拆解锚点读取期间日常库存已变化')
    state = dict(state, checked=dict(at=at, warehouseCount=proof['total']))

    def fail(reason):
        state['stalled'] = reason
        save(root/FILE, state)
        return False

    if proof.get('error'):
        return fail(proof['error'])
    reverse = equipment_keys(names)
    anchors = proof['anchors']
    expected = {anchor['uid'] for anchor in anchors}
    if set(observed) - expected or any(len(set(side) & observed.keys()) < min(ANCHORS, len(side))
                                       for side in proof['sides']):
        return fail('拆解删除位置两侧的实物锚点没有读齐')

    def key(disc):
        return attribute_key(disc, 1, names, reverse), disc.get('observedValues')

    for anchor in anchors:
        if anchor['uid'] not in observed:
            continue
        item = observed[anchor['uid']]
        if not isinstance(item, dict) or item.get('rank') != anchor['rank'] or not isinstance(item.get('disc'), dict):
            return fail(f"存活锚点 {anchor['uid']} 的新排名未核实")
        disc = item['disc']
        if (disc.get('lockState') not in ('locked', 'unlocked')
                or disc.get('markState') not in ('marked', 'unmarked')):
            return fail(f"存活锚点 {anchor['uid']} 的控制状态未读清")
        actual, wanted = key(disc), key(anchor['disc'])
        if actual[0] != wanted[0] or (actual[1] is not None and wanted[1] is not None and actual[1] != wanted[1]):
            return fail(f"存活锚点 {anchor['uid']} 的实物与拆解前位置不符")
    removed = _removed_ids(state, proof['cn']) | set(proof['storedScope'])
    evidence = [dict(uid=a['uid'], rank=a['rank'], previousRank=a['previousRank'],
                     reading=observed[a['uid']]['disc']) for a in anchors if a['uid'] in observed]
    receipt = dict(batch=proof['batch'], previousInventory=proof['previousInventory'],
                   previousRanks=proof['previousRanks'], scope=proof['scope'], storedScope=proof['storedScope'],
                   beforeTotal=proof['beforeTotal'], afterTotal=proof['total'], anchors=evidence, at=at)
    state.update(removed=sorted(removed), warehouseCount=proof['total'],
                 dismantles=[*state.get('dismantles', []), receipt])
    state.pop('stalled', None)
    save(root/FILE, state)
    return True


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
