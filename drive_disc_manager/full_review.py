"""Save a read-only OCR inventory after a network/warehouse conflict, every disc at its place in the warehouse.

The installed inventory_scan grid cannot walk this warehouse. Clicking a card in the bottom row scrolls the
game's list on its own by one row, so each of its screens skips a row. Its same-pixels check then counts whole
screens as already seen and stops, and its export merges discs that look alike (seen on a live CN client,
2026-12-03: 7 screens, 115 of 1386 discs). The review reads by place instead (recent_discs.read_front_row): in
acquisition order, newest first, three rows a screen, each screen located by the row it shares with the one
before. Two equal-looking discs stay two places.
"""
from pathlib import Path

from .disc_order import finish_scan
from .recent_discs import read_front_row
from .store import import_inventory, save
from .warehouse import enter_warehouse


def review_export(readings, total):
    """A ZOD export of a whole-warehouse read: id zzz_disc_<place>, 1 being the newest disc."""
    discs = []
    for place, reading in enumerate(readings, 1):
        disc = {key: value for key, value in reading.items() if key != 'fingerprint'}
        disc.update(id=f'zzz_disc_{place}', lock=disc['lockState'] == 'locked', trash=disc['markState'] == 'marked')
        discs.append(disc)
    return dict(format='ZOD', dbVersion=2, version=1, source='Zenless Optimizer', discs=discs, wengines=[],
                characters=[], audit=dict(game_total=total, exported=len(discs), delta=len(discs)-total))


def scan_conflict(root, scanner, guard):
    """Read the whole warehouse by place. Writes inventory.json and the account's acquisition-scan.json, plus
    the export and ordered.json under .debug/full_review/<account>; never the CN inventory. Returns the count."""
    from one_dragon.utils import os_utils

    guard()
    scanner._ensure_screen_areas()
    total = enter_warehouse(scanner, guard)
    readings = read_front_row(scanner, total, guard, total, exact=True, confirm=False) if total else []
    guard()
    if len(readings) != total:
        raise ValueError(f'全仓复核只读到 {len(readings)} / {total} 张')
    run = Path(os_utils.get_work_dir())/'.debug'/'full_review'/root.name
    finish_scan(root, run, total, dict(enumerate(readings, 1)))
    save(run/'inventory.json', review_export(readings, total))
    return import_inventory(root, run/'inventory.json')
