"""Save a read-only OCR inventory after a network/warehouse conflict, every disc at its place in the warehouse.

The installed inventory_scan grid cannot walk this warehouse. Clicking a card in the bottom row scrolls the
game's list on its own by one row, so each of its screens skips a row. Its same-pixels check then counts whole
screens as already seen and stops, and its export merges discs that look alike (seen on a live CN client,
2026-12-03: 7 screens, 115 of 1386 discs). The review reads by place instead (recent_discs.read_front_row): in
acquisition order, newest first, three rows a screen, each screen located by the row it shares with the one
before. Two equal-looking discs stay two places.

A long review can be cut off (a remote desktop check failed after 1314 of 1386 discs, 2026-12-07). What it has
read is kept in the account folder (CHECKPOINT) every few screens and when it stops. A later run continues only
in the same game process, with the same warehouse count, while the account's inventories and the plugin's own
game-changing records are as they were, and after the warehouse's top row and the saved screen read exactly as
saved. Otherwise it reads the whole warehouse again. Only a whole read becomes the OCR inventory.
"""
import hashlib
import logging
from pathlib import Path
from time import time

from .disc_order import finish_scan
from .recent_discs import ReferenceMismatch, ResumeMismatch, read_front_row
from .stat_reading import checked_values
from .store import digest, import_inventory, read, save
from .warehouse import enter_warehouse
from .warehouse_seats import COLUMNS, SCREEN

CHECKPOINT = 'full-review-checkpoint.json'
SAVE_EVERY = 4 * COLUMNS    # discs: a whole review keeps nine new discs a screen


def review_export(readings, total):
    """A ZOD export of a whole-warehouse read: id zzz_disc_<place>, 1 being the newest disc."""
    discs = []
    for place, reading in enumerate(readings, 1):
        disc = {key: value for key, value in reading.items() if key != 'fingerprint'}
        disc.update(id=f'zzz_disc_{place}', lock=disc['lockState'] == 'locked', trash=disc['markState'] == 'marked')
        # read_selected only supplies measured values after observing the level cap and grade.
        if checked_values(reading, 1):
            disc['observedGrade'] = reading['rarity']
        discs.append(disc)
    return dict(format='ZOD', dbVersion=2, version=1, source='Zenless Optimizer', discs=discs, wengines=[],
                characters=[], audit=dict(game_total=total, exported=len(discs), delta=len(discs)-total))


def basis(root):
    """What a saved review depends on: the published inventories and the plugin's records of game changes."""
    from .cn_export import FILE as CN
    from .incremental_marks import FILE as MARKS
    from .trial_history import RECEIPT
    found = {}
    for name in (CN, 'inventory.json', 'markers.json', 'last-marking.json', 'dismantle-result.json', RECEIPT,
                 'equip-result.json', MARKS):
        try:
            found[name] = hashlib.sha256((root/name).read_bytes()).hexdigest()
        except FileNotFoundError:
            found[name] = None
    return found


def unchanged(root, record):
    """Whether the account still holds what the saved review was read against. A whole read whose publication
    was cut off may already have written its own inventory.json."""
    current = basis(root)
    changed = {name for name in current.keys() | record['basis'].keys() if current.get(name) != record['basis'].get(name)}
    return not changed or (changed == {'inventory.json'} and current['inventory.json'] and len(record['discs']) == record['total']
                           and digest(read(root/'inventory.json')) == digest(review_export(record['discs'], record['total'])))


def pending(root):
    """The reason of this account's unfinished whole-warehouse review, or None. A review the account has since
    moved past (another inventory published, discs marked, dismantled, upgraded or equipped) is dropped."""
    path = root/CHECKPOINT
    record = read(path, {})
    if not record:
        return None
    if record.get('account') != root.name or not unchanged(root, record):
        path.unlink(missing_ok=True)
        return None
    return record['reason'] or '上次全仓复核未完成'


def game_identity(ctx):
    """The running game process, as pid/creation time, or None when no game window is found."""
    import psutil
    import win32process
    hwnd = ctx.controller.game_win.get_hwnd()
    if not hwnd:
        return None
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    try:
        return f'{pid}/{psutil.Process(pid).create_time()}'
    except psutil.NoSuchProcess:
        return None


def scan_conflict(root, scanner, guard, *, reason='', reference=None):
    """Read the whole warehouse by place, continuing this game's saved review when it still matches. Writes
    inventory.json and the account's acquisition-scan.json, plus the export and ordered.json under
    .debug/full_review/<account>; never the CN inventory. Returns the count."""
    from one_dragon.utils import os_utils
    from .scanner_ocr.adapter import ensure_areas

    guard()
    ensure_areas(scanner)
    total = enter_warehouse(scanner, guard)
    path = root/CHECKPOINT
    game = game_identity(scanner.ctx) if total > SCREEN else None
    record = read(path, {})
    resume = None
    if (game and record.get('account') == root.name and record.get('game') == game
            and record.get('total') == total and unchanged(root, record)):
        resume = record
        reason = reason or record['reason']
    else:
        path.unlink(missing_ok=True)
    head = dict(account=root.name, game=game, total=total, reason=reason,
                basis=resume['basis'] if resume else basis(root))
    kept = saved = None

    def persist():
        nonlocal saved
        discs, count, start, thumb = kept
        save(path, dict(head, start=start, thumb=list(thumb), discs=discs[:count], savedAt=time()))
        saved = count

    def progress(discs, start, thumb):
        nonlocal kept
        kept = discs, len(discs), start, thumb
        if len(discs) == total or len(discs) - (saved or 0) >= SAVE_EVERY:
            if game_identity(scanner.ctx) != game:
                raise ValueError('游戏进程已变化，全仓复核需要重新扫描')
            persist()

    def read_all(resume):
        def run(resume, expected):
            return read_front_row(scanner, total, guard, total, exact=True, confirm=False, resume=resume,
                                  progress=progress if game else None, reference=expected)
        try:
            try:
                return run(resume, reference)
            except ReferenceMismatch as exc:
                logging.getLogger(__name__).info('改用逐屏核对 · %s', exc)
                if kept and kept[1] != saved:
                    persist()
                return run(read(path, {}) or None, None)
        except Exception:
            # Keep the last screen that matched, unless the game it was read in is gone.
            if kept and kept[1] != saved and game_identity(scanner.ctx) == game:
                persist()
            raise

    if not total:
        readings = []
    elif resume:
        saved = len(resume['discs'])
        try:
            readings = read_all(resume)
        except ResumeMismatch as exc:
            logging.getLogger(__name__).info('全仓复核从头扫描 · %s', exc)
            path.unlink(missing_ok=True)
            head['basis'], saved, kept = basis(root), None, None
            readings = read_all(None)
    else:
        readings = read_all(None)
    guard()
    if len(readings) != total:
        raise ValueError(f'全仓复核只读到 {len(readings)} / {total} 张')
    run = Path(os_utils.get_work_dir())/'.debug'/'full_review'/root.name
    finish_scan(root, run, total, dict(enumerate(readings, 1)))
    save(run/'inventory.json', review_export(readings, total))
    count = import_inventory(root, run/'inventory.json')
    path.unlink(missing_ok=True)
    return count
