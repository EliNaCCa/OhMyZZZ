"""Compare two offline warehouse operations to the pinned Git baseline, including index construction."""
import subprocess
import sys
from io import BytesIO
from itertools import combinations, product
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

from warehouse_properties import cn_export, disc, order_positions, prepare, stock
from drive_disc_manager.store import fingerprint, read

BASE = '7b91429fc1cbc85934c8c2bc4473ebda153c3a22'
REPO = Path(__file__).resolve().parents[1]


def compare(label, old, new):
    times = {old:[], new:[]}
    expected = old()
    assert expected == new(), label
    for i in range(5):
        for run in ((old, new) if i % 2 == 0 else (new, old)):
            start = perf_counter()
            result = run()
            times[run].append(1000 * (perf_counter() - start))
            assert result == expected, label
    a, b = median(times[old]), median(times[new])
    print(f'{label}: {a:.3f} -> {b:.3f} ms ({a/b:.2f}x), equal outputs')


def sample(n):
    suits = read(REPO/'drive_disc_manager/assets/suit_keys.json')['keys'].values()
    stats = ('atk_', 'crit_', 'pen', 'crit_dmg_', 'hp_', 'anomProf', 'def_')
    choices = product(combinations(stats, 3), ('1', '2', '3'), suits)
    raw = [dict(disc(uid, suit), slotKey=slot, mainStatKey={'1':'hp', '2':'atk', '3':'def'}[slot],
                substats=[dict(key=k, upgrades=1) for k in lines], lock=False, trash=False)
           for uid, (lines, slot, suit) in zip(range(n, 0, -1), choices)]
    export = cn_export.normalize(dict(format='ZOOD', version=1, source=cn_export.SOURCE, discs=raw))
    assert len(set(map(fingerprint, export['discs']))) == n
    return dict(enumerate(reversed(export['discs']), 1))


def bench(root):
    data = subprocess.check_output(['git', 'archive', '--format=zip', BASE, 'drive_disc_manager'], cwd=REPO)
    with ZipFile(BytesIO(data)) as archive:
        archive.extractall(root)
    (root/'drive_disc_manager').rename(root/'baseline')
    sys.path.insert(0, str(root))
    from baseline import daily_stock as old_stock, order_positions as old_positions

    for n, removed in ((888, 49), (3000, 300)):
        rows = sample(n)
        args = prepare(root/'sample', list(rows.values()))
        scope = [rows[1 + i*n//removed]['id'] for i in range(removed)]
        plan = (*args, scope, n-removed, 'test')
        assert 'error' not in stock.plan_dismantle(*plan)
        compare(f'plan_dismantle {n}/{removed}', lambda:old_stock.plan_dismantle(*plan),
                lambda:stock.plan_dismantle(*plan))

        # One hole near the end. Each viewport stops at its first decisive reading, just like capture().
        last = max(0, (n+8)//9 - 4) * 9
        starts = [*range(0, last, 27), last]
        seed = dict(rows)
        del seed[n]
        for twins in (False, True):
            if twins:
                for start in starts:
                    seed[start+1] = dict(seed[start+3], id=seed[start+1]['id'])
            probes = [{0:seed[s+1], **({1:seed[s+2]} if twins else {})} for s in starts]

            def replay(locate):
                results = []
                for cells in probes:
                    seen = {}
                    for offset, reading in cells.items():
                        seen[offset] = reading
                        results.append(locate(seen))
                        if results[-1] is not None:
                            break
                return results

            def indexed():
                return replay(order_positions.Positions(seed).locate)

            assert [s for s in indexed() if s is not None] == starts
            compare(f'locate {n}, {len(starts)} screens, twins={twins}',
                    lambda:replay(lambda seen:old_positions.locate(seen, seed)), indexed)


if __name__ == '__main__':
    with TemporaryDirectory() as directory:
        bench(Path(directory))
