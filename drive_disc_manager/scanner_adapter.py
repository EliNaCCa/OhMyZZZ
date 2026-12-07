"""OneDragon's installed warehouse scanner (inventory_scan), through the operations OhMyZZZ uses.

Every reach into the scanner's own objects is here: its registration and settings, its translation file, the
drive-disc grid (card detection, fitting, selection, settling, scrolling), the OCR worker with its screenshot
cache, its warehouse tab navigation and its full scan. Callers keep the application the host returns and pass it,
or the Grid made from it, to these functions. Nothing is imported from one_dragon or inventory_scan when this
module loads, so the plugin's checks run where OneDragon is absent.

open_scanner is the one way to get the scanner: it restores the warehouse screen areas and then hands the
application to scanner_data.prepare, which fits its dictionary and wearer matching to the game data. Every read
of the warehouse through the scanner, its native full scan included, starts from there.
"""
from contextlib import contextmanager, nullcontext
from pathlib import Path

SCANNER_ID = 'inventory_scan'
# inventory_scan 1.4.7 reads its default group even when invoked from another group.
SETTINGS_GROUP = 'one_dragon'


def wiki_path():
    """The scanner's translation file: names of suits, stats and agents."""
    from one_dragon.utils import os_utils
    home = Path(os_utils.get_work_dir())
    current = home/'plugin_data/wiki_data/zzz_translation.json'
    return current if current.is_file() else home/'plugins/inventory_scan/assets/wiki_data/zzz_translation.json'


def scanner_status(ctx, account):
    """Whether the host has the scanner and this account lets it read discs, without opening the scanner."""
    run = ctx.run_context
    if not run.is_app_registered(SCANNER_ID):
        return False, '请在一条龙插件管理中安装并启用「仓库扫描器」'
    settings = run.get_config(SCANNER_ID, account, SETTINGS_GROUP)
    enabled = getattr(settings, 'scan_drive_disk', None)
    if type(enabled) is not bool:
        return False, '未读到本账号的驱动盘扫描设置，请核对仓库扫描器版本'
    if not enabled:
        return False, '请在仓库扫描器设置中开启「驱动盘」'
    return True, '已就绪，可由 OhMyZZZ 调用'


def open_scanner(ctx, account, group=SETTINGS_GROUP):
    """The host's scanner application for this account and group, its screen areas in place and its data prepared."""
    from .scanner_data import prepare
    scanner = ctx.run_context.get_application(SCANNER_ID, account, group)
    ensure_areas(scanner)
    prepare(scanner)
    return scanner


def ensure_areas(scanner):
    """Load the warehouse screen areas again when a host reload dropped them."""
    scanner._ensure_screen_areas()


def scans_discs(scanner):
    """The drive-disc option of the scanner's own settings."""
    return scanner.config.scan_drive_disk


def parser(scanner):
    """The scanner's drive-disc panel parser."""
    return scanner.drive_disk_scanner.parser


def reparse_substats(parser, items, main):
    """The parser's substat lines for OCR items, given the main stat it should have read."""
    return parser._parse_substats(parser._sort_ocr_items(items), main)


def readings(scanner):
    """Discs the OCR worker has parsed in this scanner's current pass."""
    return scanner.ocr_worker.scanned_discs


def agents(scanner):
    """Agents the OCR worker has parsed in this scanner's current pass."""
    return getattr(scanner.ocr_worker, 'scanned_agents', ())


def game_total(scanner):
    """The warehouse count recorded for this pass, None when none was read."""
    return getattr(scanner, '_disc_game_total', None)


def record_total(scanner, count):
    """Record the warehouse count the scanner audits its export against."""
    scanner._disc_game_total = count


def click_tab(operation, template, title, label):
    """Switch warehouse tabs by the scanner's tab template, then check the title (the scanner's navigation)."""
    from inventory_scan.warehouse_nav import click_warehouse_tab
    return click_warehouse_tab(operation, template, title, label=label)


def scroll_min_diff():
    """The smallest mean frame difference the scanner takes for a list that moved."""
    from inventory_scan.drive_disk.drive_disk_scan_const import SCROLL_MOVE_MIN_DIFF
    return SCROLL_MOVE_MIN_DIFF


class Grid:
    """The scanner's drive-disc grid: cards found, fitted, selected and scrolled the way its native scan does."""

    def __init__(self, native):
        self._native = native

    @property
    def rows(self):
        """The fitted page the grid's own clicks and scroll point use."""
        return self._native.grid_rows

    @rows.setter
    def rows(self, rows):
        self._native.grid_rows = rows

    @property
    def page(self):
        """How many pages the native scan has turned."""
        return self._native.scroll_rounds

    def screenshot(self):
        return self._native.screenshot()

    def detect(self, frame):
        """Centres of the cards seen in frame, possibly none."""
        return self._native._detect_points(frame)

    def fit(self, points):
        """The whole page of click points fitted to the detected ones."""
        return self._native._resolve_grid(points)[0]

    def center(self):
        """Where the wheel scrolls the list."""
        return self._native._scroll_list_center()

    def scroll(self, amount, at=None):
        return self._native.ctx.controller.scroll(amount, self.center() if at is None else at)

    def click(self, point):
        return self._native.ctx.controller.click(point)

    def move(self, point):
        return self._native.ctx.controller.mouse_move(point)

    def select(self, point, row, col):
        """Click a card until the detail panel follows; False for an empty slot."""
        return self._native._ensure_selected(point, row, col)

    def park(self):
        """Move the pointer off the cards."""
        self._native._park_mouse()

    def settle(self):
        """The next frame once the detail panel stops moving."""
        return self._native._stable_screenshot()


def grid(scanner):
    return Grid(scanner.drive_disk_scanner)


@contextmanager
def parked(grid):
    """Move the grid's corner parking point off a fullscreen desktop's corner."""
    native = grid._native
    ctx = native.ctx

    class Controller:
        def mouse_move(self, point):
            if (point.x, point.y) == (0, 0):
                point = type(point)(40, 182)
            return ctx.controller.mouse_move(point)

        def __getattr__(self, name):
            return getattr(ctx.controller, name)

    class GridContext:
        controller = Controller()

        def __getattr__(self, name):
            return getattr(ctx, name)

    native.ctx = GridContext()
    try:
        yield
    finally:
        native.ctx = ctx


@contextmanager
def guarded(scanner, guard):
    """The scanner's grid, checking the current game session before every grid input."""
    from unittest.mock import patch
    native = scanner.drive_disk_scanner
    ctx = native.ctx

    class GridController:
        def __getattr__(self, key):
            guard()
            return getattr(ctx.controller, key)

    class GridContext:
        controller = GridController()

        def __getattr__(self, key):
            return getattr(ctx, key)

    view = Grid(native)
    with (patch.object(native, 'ctx', GridContext()), parked(view),
          patch.object(native, 'need_check_game_win', False), patch.object(native, 'run_record', None)):
        yield view


@contextmanager
def _quiet_export(scanner):
    """Keep the scanner from opening its export in a browser."""
    from unittest.mock import patch
    with patch.object(scanner, '_open_export', lambda path: None):
        yield


def native_scan(scanner, before_grid=None):
    """Run the scanner's whole native scan.

    before_grid(scanner) runs after the scanner's own navigation, before its first grid click. A ValueError or
    OSError from it ends the scan through the scanner, so the OCR worker shuts down normally, and is raised here.
    """
    from unittest.mock import patch
    failure = None
    hook = nullcontext()
    if before_grid is not None:
        native = scanner.drive_disk_scanner
        scan_grid = native.execute

        def checked_grid():
            nonlocal failure
            try:
                before_grid(scanner)
            except (ValueError, OSError) as exc:
                from one_dragon.base.operation.operation_base import OperationResult
                failure = exc
                return OperationResult(False, str(exc))
            return scan_grid()
        hook = patch.object(native, 'execute', checked_grid)
    with _quiet_export(scanner), hook:
        result = scanner.execute()
    if failure is not None:
        raise failure
    return result


@contextmanager
def ocr_session(scanner):
    """The OCR worker started afresh for one grid pass, stopped and its screenshots dropped afterwards."""
    worker, cache = scanner.ocr_worker, scanner.screenshot_cache
    cache.reset_all()
    worker.reset()
    worker.start()
    try:
        yield
    finally:
        worker.stop()
        cache.reset_all()


def grid_scan(scanner, guard):
    """The scanner's own grid pass over the open drive warehouse, each grid input checked by guard."""
    with guarded(scanner, guard):
        return scanner.drive_disk_scanner.execute()


def wait_readings(scanner):
    """Wait until the OCR worker has parsed every submitted panel."""
    scanner.ocr_worker.wait_complete()


def export(scanner):
    """Write the scanner's export of this pass."""
    with _quiet_export(scanner):
        exported = scanner.export_all_data()
    if not exported.is_success:
        raise ValueError(exported.status or '驱动盘扫描导出失败')


def worker_ocr(scanner):
    """The OCR the worker reads panels with."""
    return scanner.ocr_worker.ctx.ocr


def native_steps(scanner):
    """The native scan's per-cell save(row, col, image), its detail dedupe save_unique(kind, image) and its OCR
    submission submit(kind, image, parser)."""
    return scanner.drive_disk_scanner._save_screenshot, scanner.screenshot_cache.save_unique, scanner.ocr_worker.submit


@contextmanager
def replaced_steps(scanner, save_cell, save_unique, submit, ocr=None):
    """Run the native scan with these three steps (see native_steps) in place of its own, the OCR worker reading
    with ocr when given and the grid parked off the corner; all restored on exit."""
    native, worker, cache = scanner.drive_disk_scanner, scanner.ocr_worker, scanner.screenshot_cache
    originals = native._save_screenshot, cache.save_unique, worker.submit
    worker_ctx = worker.ctx
    if ocr is not None:
        class WorkerContext:
            def __getattr__(self, name):
                return getattr(worker_ctx, name)
        context = WorkerContext()
        context.ocr = ocr
        worker.ctx = context
    native._save_screenshot, cache.save_unique, worker.submit = save_cell, save_unique, submit
    try:
        with parked(Grid(native)):
            yield
    finally:
        native._save_screenshot, cache.save_unique, worker.submit = originals
        worker.ctx = worker_ctx
