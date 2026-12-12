"""Order numbers for the warehouse: a disc's number is its place, 1 being the newest, by game UID.

The game shows the warehouse in acquisition order, which is game UID order, newest first (seen on a live CN
client, 2026-11-28 and 2026-11-30: a whole-warehouse scan of 1318 discs matched it seat for seat). So the
number is not kept from read to read: every network read numbers the warehouse again, and a number always says
where its disc sits now. A disc's identity is its game UID, which never changes.
"""
from collections import defaultdict
import json

from .store import read, save


FILE = 'cn-disc-order.json'
SCAN = 'acquisition-scan.json'


def sync(root, snapshot):
    """Bring the order file up to date with an inventory: number the warehouse by place, keep those that left.

    Called for every network read, so a disc's number is always where it sits now (see renumber). Skips the
    write when this very inventory was already taken into account.
    """
    path = root/FILE
    state = read(path, {})
    source = snapshot['exportFile']
    items = {d['id'] for d in snapshot['discs']}
    if state.get('source') != source or (state.get('live') and items.isdisjoint(state['live'])):
        # Another export file, or not one disc in common with it: the old numbers are about other discs.
        state = dict(source=source, live={}, removed=[])
    stamp = snapshot.get('exportStamp')
    if state.get('stamp') == snapshot['exportWrittenNs'] and state.get('exportStamp') == stamp and \
            set(state['live']) == items and all('number' in item for item in state['live'].values()):
        return state
    state.pop('bound', None)
    state.pop('order', None)
    renumber(state, snapshot)
    state.update(stamp=snapshot['exportWrittenNs'], exportStamp=stamp)
    save(path, state)
    return state


def align_scan(scanned, discs, names, reverse):
    """Which network disc each scanned row is. Pure: nothing here reads or writes a file.

    The warehouse shows discs newest first, so the r-th scanned row is the disc with the r-th largest game UID
    among those that existed when the scan was made. Discs farmed since the scan sit in front of the old ones
    and carry the largest UIDs, so the scan begins after exactly as many discs as were farmed. Every row is
    then checked against its disc: set, slot, rarity and main stat must be the same, and a disc may have been
    upgraded since (level up, roll counts up, no sub-stat lost). A row that fits nothing means discs left the
    warehouse since the scan, so every later seat has moved, and nothing is bound: a disc's seat is never guessed.

    scanned: rows of the acquisition-order scan, position 1 (the newest) first.
    discs:   the network inventory in any order.
    Returns ({game UID: place}, upgraded count, ''), or ({}, 0, why not) when the scan cannot be bound. The
    place is the disc's seat in the whole inventory, newest first, discs farmed since the scan included.
    """
    from .inventory_comparison import attribute_key
    key = lambda d: attribute_key(d, 1, names, reverse)
    ordered = sorted(discs, key=lambda d: int(d['id']), reverse=True)
    farmed = len(ordered) - len(scanned)
    if farmed < 0:
        return {}, 0, (f'网络库存只有 {len(ordered)} 张，比全仓扫描时的 {len(scanned)} 张还少。'
                       '扫描后拆过盘的话，后面的盘都往前挪了，旧扫描不能再对应，请重新扫描仓库')
    places, changed = {}, 0
    for row_number, (row, disc) in enumerate(zip(scanned, ordered[farmed:]), 1):
        old, new = key(row), key(disc)
        if old == new:
            pass
        elif was_upgraded(old, new):
            changed += 1
        else:
            return {}, 0, (f'全仓扫描的第 {row_number} 张和网络库存对不上（扫描时是 {label(row, names)}，'
                            f'那里现在是 {label(disc, names)}）。扫描后拆过盘的话后面的盘都往前挪了，'
                            '没有接上顺序号，请重新扫描仓库')
        places[disc['id']] = farmed + row_number
    return places, changed, ''


def was_upgraded(old, new):
    """The same disc after an upgrade: same set, slot, main stat and rarity; level not lower; no roll lost."""
    if (old[0], old[1], old[2], old[4]) != (new[0], new[1], new[2], new[4]) or old[3] > new[3]:
        return False
    gained = dict(new[5])
    return all(gained.get(stat, 0) >= rolls for stat, rolls in old[5])


def bind_scan(root, snapshot, names):
    """Check the account's whole-warehouse scan against this inventory, then number the warehouse by place.

    The scan is only evidence that the warehouse really is in game UID order; the numbers come from the places.
    A scan that cannot be matched is not a failed inventory refresh: the warehouse is numbered all the same,
    and what happened is kept in the order file for the 驱动盘顺序 window.

    Returns None when the account has no complete scan. Otherwise what happened.
    """
    from .store import equipment_keys
    record = read(root/SCAN, {})
    if record.get('account') != root.name or record.get('status') != 'complete' or not record.get('rows'):
        return None
    rows = record['rows']
    scanned = [rows[rank] for rank in sorted(rows, key=int)]      # JSON keys are strings: keep them as such
    places, count, outcome = align_scan(scanned, snapshot['discs'], names, equipment_keys(names))
    if places:
        outcome = f'全仓扫描的 {len(places)} 张都和网络库存对上了' + (f'，其中 {count} 张在扫描后被强化过' if count else '')
    state = renumber(sync(root, snapshot), snapshot)
    save(root/FILE, dict(state, bound=outcome))
    return outcome


def label(disc, names):
    from .stat_reading import MAIN_STAT_NAMES
    return (f"{names.get(disc['setKey'], disc['setKey'])} {disc['slotKey']} 号位 +{disc['level']} "
            f"{MAIN_STAT_NAMES.get(disc['mainStatKey'], disc['mainStatKey'])}")


def observed_ranks(run, total):
    from .store import fingerprint
    pages = defaultdict(dict)
    with (run/'rows.jsonl').open(encoding='utf-8') as stream:
        for line in stream:
            d = json.loads(line)
            if 'orderedCell' in d:
                page, offset = d['orderedCell']
                pages[page][offset] = d
    rows = {}
    for page,cells in sorted(pages.items()):
        if not rows and page == 0:
            start = 1
        else:
            # Consecutive grid pages overlap. A distinct adjacent pair fixes the new page origin.
            pairs = defaultdict(list)
            for rank in rows:
                if rank+1 in rows:
                    pairs[(fingerprint(rows[rank]),fingerprint(rows[rank+1]))].append(rank)
            offsets = set()
            for off in cells:
                if off+1 in cells:
                    pair = (fingerprint(cells[off]), fingerprint(cells[off+1]))
                    if pair[0] != pair[1] and len(pairs[pair]) == 1:
                        offsets.add(pairs[pair][0] - off)
            if len(offsets) != 1:
                continue
            start = offsets.pop()
        if any(not 1 <= start+off <= total or (start+off in rows and
               fingerprint(rows[start+off]) != fingerprint(d)) for off,d in cells.items()):
            continue
        rows.update({start+off:d for off,d in cells.items()})
    return rows


def finish_scan(root, run, total, rows=None):
    rows = observed_ranks(run, total) if rows is None else rows
    done = set(rows) == set(range(1, total+1))
    metadata = dict(account=root.name, total=total, ordered=len(rows), status='complete' if done else 'partial')
    record = dict(metadata, rows={rank:dict(d, orderNumber=total-rank+1) for rank,d in rows.items()})
    save(run/'ordered.json',record)
    if done:
        save(root/SCAN, record)
        from .cn_export import FILE as CN, same_export
        from .store import config, equipment_names
        from .scanner_ocr.adapter import wiki_path
        from pathlib import Path
        cn = read(root/CN, {})
        if cn and Path(cn['exportFile']).is_file() and same_export(Path(cn['exportFile']), Path(cn['exportFile']).stat(), cn):
            bind_scan(root, cn, equipment_names(read(wiki_path(), {})) | config(root).get('aliases', {}))
    return metadata


class PageRanks:
    """Anchor overlapping warehouse pages to unique discs already seen at a known rank."""
    def __init__(self, total):
        self.total = total
        self.pages = defaultdict(dict)

    def see(self, sample, uid):
        if uid is not None and 'orderedCell' in sample:
            page, offset = sample['orderedCell']
            self.pages[page][offset] = uid

    def ranks(self):
        known = {}
        for page, cells in sorted(self.pages.items()):
            starts = {known[uid] - offset for offset, uid in cells.items() if uid in known}
            if page == 0:
                starts.add(1)
            if len(starts) != 1:
                continue
            start = starts.pop()
            candidates = {uid:start+offset for offset,uid in cells.items()}
            if len(candidates) != len(cells) or any(r < 1 or r > self.total for r in candidates.values()):
                continue
            if len(set((known | candidates).values())) != len(known | candidates):
                continue
            known.update(candidates)
        return known


def complete_ranks(discs, ranks):
    """Every physical UID occurs once and names one distinct integer place in 1..N."""
    return (isinstance(ranks, dict) and len(ranks) == len(discs) and ranks.keys() == {d['id'] for d in discs}
            and all(type(rank) is int for rank in ranks.values())
            and set(ranks.values()) == set(range(1, len(discs) + 1)))


def snapshot_ranks(state, snapshot):
    """UID -> current warehouse place, only for a successful binding of this exact export."""
    live = state.get('live', {})
    bound = state.get('bound', '')
    if (not live or state.get('source') != snapshot.get('exportFile')
            or state.get('stamp') != snapshot.get('exportWrittenNs')
            or ('exportStamp' in snapshot and state.get('exportStamp') != snapshot['exportStamp'])
            or '都和网络库存对上了' not in bound or state.get('order')):
        return None
    ranks = {uid:item.get('number') for uid,item in live.items()}
    return ranks if complete_ranks(snapshot['discs'], ranks) else None


def trusted_ranks(root, snapshot):
    return snapshot_ranks(read(root/FILE, {}), snapshot)


def renumber(state, snapshot):
    """Give every disc in the warehouse its place as its order number: 1 is the newest, by game UID.

    Numbers are for lining the warehouse up, not for keeping: every network read renumbers the whole warehouse,
    so a number is always where the disc sits now. A disc's identity is its game UID, which never changes.
    A disc that left keeps its last number in `removed`, as `lastRank`.
    """
    live = state['live']
    ordered = sorted(snapshot['discs'], key=lambda d: int(d['id']), reverse=True)
    kept = {disc['id'] for disc in ordered}
    removed = [r for r in state.get('removed', []) if r['uid'] not in kept]
    removed += [dict(item, uid=uid, lastRank=item.get('number')) for uid, item in live.items() if uid not in kept]
    for place, disc in enumerate(ordered, 1):
        live.setdefault(disc['id'], {}).update(number=place, set=disc['setKey'], slot=disc['slotKey'],
                                               level=disc['level'])
    for uid in [uid for uid in live if uid not in kept]:
        del live[uid]
    state['removed'] = sorted(removed, key=lambda r: r.get('lastRank') or 0)
    return state


def remember_ranks(root, snapshot, ranks=()):
    """Number the warehouse by place, and check what the game showed against that order.

    `ranks` are places seen in the warehouse (1 = newest) for discs read this round. Everything rests on the
    warehouse being in game UID order, newest first, so what was seen is compared with that. A disc seen where
    the UIDs do not put it means the warehouse is not what the inventory says: it is written to `order` in the
    order file for the window to show, and nothing seen is ever written over the order.
    """
    state = sync(root, snapshot)
    renumber(state, snapshot)
    off = [uid for uid, rank in ranks.items() if uid in state['live'] and state['live'][uid]['number'] != rank]
    state['order'] = '' if not off else (f'游戏里的顺序和编号顺序不一致：{len(off)} 张盘不在网络库存说的位置，'
                                        '请刷新国服库存后重新整理')
    save(root/FILE, state)
    return state
