"""Generated warehouse regressions. Standard library only; never opens an account or the game."""
import sys
from itertools import combinations, permutations, product
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import daily_stock as stock, disc_order, marks, order_positions, warehouse_seats
from drive_disc_manager import cn_export, disc_scoring, reserve_policy, stat_reading, team_sets, upgrade
from drive_disc_manager import incremental_marks, optimizer, owned_stock, telegram_receipt
from drive_disc_manager.store import fingerprint, save


def disc(uid, label):
    return dict(id=str(uid), setKey=label, slotKey='1', rarity='S', level=0, mainStatKey='hp',
                substats=[dict(key=k, upgrades=1) for k in ('crit_', 'atk', 'pen')],
                lockState='unlocked', markState='unmarked')


def positions():
    # Score every possible non-negative start directly, without an inverse index.
    a, b = disc(1, 'A'), disc(2, 'B')
    for layout in product((a, b), repeat=4):
        rows = dict(enumerate(layout, 1))
        for cells in product((None, a, b), repeat=3):
            seen = {i:d for i,d in enumerate(cells) if d}
            scores = [sum(rows.get(start + i + 1) == d for i,d in seen.items()) for start in range(4)]
            best = max(scores)
            expected = scores.index(best) if best and scores.count(best) == 1 else None
            assert order_positions.locate(seen, rows) == expected, (layout, cells, expected)
    for writes in product(product((1, 2, 3), (a, b)), repeat=3):
        rows = {1:a, 2:b}
        index = order_positions.Positions(rows)
        for rank, reading in writes:
            index.put(rank, reading)
            rows[rank] = reading
            for sample in (a, b):
                matches = [i-1 for i,d in rows.items() if d == sample]
                expected = matches[0] if len(matches) == 1 else None
                assert index.locate({0:sample}) == expected, (writes, rank, sample)
    for total in range(1, 120):
        for pos in range(total + 2):
            screens = [s for s in range(warehouse_seats.last_screen(total), -1, -1)
                       if 1 <= pos <= total and 0 <= pos - 1 - 27*s < 36]
            assert warehouse_seats.screens([pos], total) == screens, (pos, total)


def ranks():
    for ids in permutations(('3', '12', '22', '501')):
        discs = [disc(uid, 'A') for uid in ids]
        snapshot = dict(discs=discs, exportFile='export', exportWrittenNs=1, exportStamp=[1])
        state = dict(source='export', stamp=1, exportStamp=[1], live={}, bound='都和网络库存对上了')
        disc_order.renumber(state, snapshot)
        expected = {'501':1, '22':2, '12':3, '3':4}
        assert disc_order.snapshot_ranks(state, snapshot) == expected
        for count in range(1, 5):
            places, changed, reason = disc_order.align_scan(discs[:count], discs, {}, {})
            assert places == {uid:r for uid,r in expected.items() if r > 4-count} and not changed and not reason
        for bad in (True, 1.0, 0, 2, 5, None):
            broken = dict(state, live={**state['live'], '501':dict(number=bad)})
            assert disc_order.snapshot_ranks(broken, snapshot) is None
        assert disc_order.snapshot_ranks(state, dict(snapshot, exportStamp=[2])) is None
        assert disc_order.snapshot_ranks(state, dict(snapshot, discs=discs + discs[:1])) is None
        disc_order.renumber(state, dict(discs=discs[2:]))
        assert {d['uid']:d['lastRank'] for d in state['removed']} == {uid:expected[uid] for uid in ids[:2]}
        assert set(d['number'] for d in state['live'].values()) == {1, 2}


def prepare(root, discs):
    n = len(discs)
    cn = dict(discs=discs[::-1], exportFile='export', verifiedLogin=dict(account=root.name))
    ranks = {d['id']:i for i,d in enumerate(discs, 1)}
    save(root/stock.FILE, dict(version=stock.VERSION, generation=stock.generation(root, cn), discs=[], next=1,
                               warehouseCount=n, checked=dict(warehouseCount=n)))
    previous, proven = stock.working_inventory(root, cn, ranks)
    return root, cn, ranks, previous, proven


def dismantles():
    # Oracle: the gaps between consecutive survivors, including the two warehouse boundaries.
    with TemporaryDirectory() as tmp:
        for layout in ('ABCDE', 'ABCBA', 'AAAAB', 'AABBC', 'AAAAA', 'ABCDEFGHIJKLMNOP'):
            discs = [disc(i, label) for i,label in enumerate(layout)]
            args = prepare(Path(tmp), discs)
            for size in range(1, len(layout)+1) if len(layout) < 10 else (1, 2):
                for lost in combinations(range(len(discs)), size):
                    kept = [i for i in range(len(discs)) if i not in lost]
                    unique = [i for i in kept if layout.count(layout[i]) == 1]
                    sides = []
                    for left,right in zip([-1, *kept], [*kept, len(discs)]):
                        if left+1 == right:
                            continue
                        if left >= 0:
                            sides.append([str(i) for i in unique if i <= left][-6:])
                        if right < len(discs):
                            sides.append([str(i) for i in unique if i >= right][:6])
                    proof = stock.plan_dismantle(*args, list(map(str, reversed(lost))), len(kept), 'batch')
                    assert ('error' in proof) == (not sides or [] in sides), (layout, lost)
                    if 'error' in proof:
                        continue
                    assert proof['sides'] == sides and proof['survivors'] == list(map(str, kept))
                    assert proof['scope'] == list(map(str, lost))
                    wanted = {uid for side in sides for uid in side}
                    assert [(a['uid'], a['previousRank'], a['rank']) for a in proof['anchors']] == [
                        (str(i), i+1, r) for r,i in enumerate(kept, 1) if str(i) in wanted]


def twins():
    fp = fingerprint(disc(0, 'A'))
    for order in permutations(('a', 'b', 'c')):
        history = {}
        mapping = {'a':'10', 'b':'20', 'c':'30'}
        for uid in order:
            marks.refile(history, [], fp, dict(uid=uid, state=uid))
        renamed = marks.remap_uids(history, mapping)
        for old,new in mapping.items():
            assert len(history) == len(renamed) == len(order)
            assert marks.marker_for(renamed, [fp], new) == dict(uid=new, state=old, ocrOrigin=old)
            assert not marks.marker_for(renamed, [fp], old)
            assert marks.marker_for(history, [fp], old)['state'] == old


def tiers():
    def reading(level, initial):
        lines = [dict(key=k, upgrades=1) for k in ('crit_', 'atk', 'pen', 'def')]
        lines[0]['upgrades'] += max(0, level//3 - (4-initial))
        return cn_export.normalize_disc(dict(disc(1, 'SoulRock'), level=level, lock=False, trash=False,
                                             substats=lines[:min(4, initial+level//3)]))

    for initial in (3, 4):
        discs = [reading(level, initial) for level in range(16)]
        for before in discs:
            level = before['level']
            remaining = [t for t in (3, 6, 9, 12, 15) if t > level]
            growth = reserve_policy.development(level, upgrade.rolls(before))
            assert growth['initial'] == initial and growth['remaining'] == len(remaining)
            for after in discs:
                crossed = sum(t <= after['level'] for t in remaining)
                assert upgrade.advanced(before, after) == (crossed == 1), (initial, level, after)
                assert not upgrade.advanced(before, dict(after, observedValues=None))
                assert not upgrade.advanced(before, dict(after, setKey='Other'))


def ceilings():
    # Enumerate actual paths: a three-line opening must reveal a new stat first.
    pool = ('atk', 'crit_', 'pen', 'def', 'atk_')
    for visible in (3, 4):
        for lines in combinations(pool, visible):
            for weights in ({}, {'hp':99, 'atk':10}, dict(zip(pool, (2, 7, 4, 10, 0)))):
                def best(rolls, remaining):
                    if not remaining:
                        return sum(weights.get(k, 0)*v for k,v in rolls.items())
                    options = rolls if len(rolls) == 4 else set(pool) - rolls.keys()
                    return max(best({**rolls, k:rolls.get(k, 0)+1}, remaining-1) for k in options)
                rolls = dict.fromkeys(lines, 1)
                assert disc_scoring.ceiling(0, rolls, 'hp', weights) == best(rolls, 5), (rolls, weights)
                useful = {k for k in pool if weights.get(k)}
                assert reserve_policy.max_useful_rolls(0, rolls, useful) == disc_scoring.ceiling(
                    0, rolls, 'hp', dict.fromkeys(useful, 1))


def set_pairs():
    choices = [p for n in (1, 2, 3) for p in permutations('ABC', n)]
    for fours, twos in product(choices, repeat=2):
        plan = team_sets._plan(fours, twos)
        expected = [(a,b) for a,b in product(fours, twos) if a != b]
        assert list(team_sets.plan_pairs(plan)) == expected
        try:
            team_sets.validate_set_plans(dict(discSetPlans=[plan]))
        except ValueError:
            assert not expected, plan
        else:
            assert expected, plan


def ocr_labels():
    parser = SimpleNamespace(MAIN_STAT_MAP={}, SUB_STAT_MAP={})
    for name,key in (('风','wind'), ('火','fire'), ('冰','ice'), ('电','electric'), ('以太','ether'), ('物理','physical')):
        for suffix in ('伤害加成', '属性伤害加成'):
            items = [dict(text=t, confidence=1, position=(0, y*20, 10, y*20+10))
                     for y,t in enumerate(('主属性', name+suffix, '副属性'))]
            for order in permutations(items):
                assert stat_reading.main_stat_label(order, parser) == key+'_dmg_'
    for badge in range(1, 6):
        cells = [(0, 0, 10, 'atk', 1), (0, 15, 25, f'+{badge}', 1), (0, 30, 40, '19', 1)]
        for order in permutations(cells):
            assert stat_reading.read_row(list(order), {'atk':'atk'}) == ('atk', 19, badge)


def departures():
    markers = [{}, dict(conflict=['locked', 'marked']),
               *(dict(state=s) for s in ('pending', 'released', 'manual-keep', 'manual-unlock'))]
    for grade, mark, lock, owner, location, protected, marker in product(
            'SAB', ('marked', 'unmarked', 'unknown'), ('locked', 'unlocked', 'unknown'),
            ('bag', 'worn', 'unknown'), ('', 'actor'), (set(), {'local'}), markers):
        row = dict(id='local', rarity=grade, markState=mark, lockState=lock, ownerState=owner, location=location)
        veto = (grade == 'S' and mark != 'marked') or lock != 'unlocked' or owner != 'bag' or location
        assert incremental_marks._may_have_departed(row, protected, marker) == (not (veto or protected or marker)), (
            row, protected, marker)


def crit():
    for level, enabled, used, count in product(range(16), (False, True), (False, True), (3, 4)):
        for lines in combinations(('crit_', 'crit_dmg_', 'pen', 'def', 'atk'), count):
            row = dict(level=level, ownedUses=used, development=dict(initial=count), rolls=dict.fromkeys(lines, 1))
            keep = enabled and not used and not level and count == 4 and 'crit_' in lines and 'crit_dmg_' in lines
            assert owned_stock.future_crit_protected(row, dict(protectNaturalCrit=enabled)) == keep, row
    for raw, output in product(('99.9999', '100', '100.0001'), (1, 99.9999, 101)):
        a = dict(critRate=100, rawCritRate=raw, ids=['a'], outputScore=output)
        b = dict(critRate=100, rawCritRate='99.9998', ids=['b'], outputScore=100)
        for choices in ((a, b), (b, a)):
            winner = a if float(raw) >= 100 or output > 100 else b
            assert optimizer.prefer(choices, ())['ids'] == winner['ids']


def chunks():
    for size in range(6):
        for chars in product('a盘\n\U00020000', repeat=size):
            text = ''.join(chars)
            for limit in range(1, 7):
                try:
                    parts = telegram_receipt._chunks(text, limit)
                except ValueError:
                    assert limit == 1 and '\U00020000' in text
                    continue
                assert ''.join(parts) == text and (all(parts) if text else parts == [''])
                assert all(telegram_receipt._units(part) <= limit for part in parts)
                for left, right in zip(parts, parts[1:]):
                    assert telegram_receipt._units(left + right[0]) > limit


if __name__ == '__main__':
    for test in (positions, ranks, dismantles, twins, tiers, ceilings, set_pairs, ocr_labels, departures, crit, chunks):
        test()
        print('PASS', test.__name__)
