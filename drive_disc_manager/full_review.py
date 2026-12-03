"""Save a read-only OCR inventory after a network/warehouse conflict."""
from pathlib import Path
from unittest.mock import patch

from .manual_equip import checked_scan
from .scan_marks import capture_marks
from .store import import_inventory


def scan_conflict(root, scanner, guard):
    from one_dragon.utils import os_utils

    exports = Path(os_utils.get_work_dir())/'.debug/inventory_exports'
    before = {path: path.stat().st_mtime_ns for path in exports.glob('inventory_*.json')}
    with (capture_marks(scanner, root, guard) as cache,
          patch.object(scanner, '_open_export', lambda path: None)):
        result = checked_scan(scanner, guard)
        if not result.success:
            raise ValueError(result.status or '全仓复核中断')
        fresh = [path for path in exports.glob('inventory_*.json') if before.get(path) != path.stat().st_mtime_ns]
        if len(fresh) != 1:
            raise ValueError('无法确认本轮全仓复核导出')
        guard()
        count = import_inventory(root, fresh[0], readings=scanner.ocr_worker.scanned_discs)
        if cache is not None:
            cache.finish()
    return count
