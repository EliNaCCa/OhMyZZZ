"""Live reversible markers. The inventory scanner's lock/trash/rarity are placeholders.
Read the on-screen lock and trash controls again before handing control to the host.
"""
import time
from collections import Counter
from pathlib import Path

import cv2
from one_dragon.base.geometry.point import Point
from one_dragon.utils import cv2_utils
from .warehouse import enter_warehouse, warehouse_header
from .store import digest, fingerprint, read, save, config, saved_keys
from .marks import mark_action, marker_for, marker_record, owns_spare, refile
from .scan_marks import MarkReader, mark_hint, observed_header, parse_disc_panel, read_controls, reread
from .stat_reading import measure
from .task_order import marker_conflict


def hints(ocr, screen):
    return mark_hint(ocr, screen[995:1065,1550:1920])


class Marker:
    batch = None
    scope = None
    uid_ranks = None
    newly_marked = None
    # Inside settle_selected only: the selected disc's latest verified (fp, lock, mark, worn), read after the
    # last GUI input. Consumed by the next check; every click clears it until its own result is read back.
    _settling = False
    _fresh = None

    def __init__(self, app, scanner, report, *, readings=()):
        if report.get('networkPreview'):
            raise ValueError('请先用游戏画面核对本轮标记清单')
        self.app = app
        self.scanner = scanner
        from .scanner_ocr.adapter import grid, parser
        self.grid = grid(scanner)
        self.parser = parser(scanner)
        self.root = app.root
        self.cfg = config(self.root)
        self.report = report
        self.rows = {row['fp']:row for row in report['discs']}
        self.seen_counts = Counter(row['fp'] for row in report['discs'])
        from .mark_positions import scan_positions
        self.positions = scan_positions(readings, self.rows)
        self.history = read(self.root/'markers.json', {})
        self.observed = {}
        self.released = set()
        self.confirmed_locks = {}
        asset = Path(__file__).parent/'assets'/'lock_open.png'
        import numpy as np
        self.template = cv2.imdecode(np.frombuffer(asset.read_bytes(),np.uint8),cv2.IMREAD_GRAYSCALE)
        if self.template is None:
            raise ValueError('缺少开锁模板')

    def guard(self):
        if getattr(self, 'guard_export', None):
            self.guard_export()
        if not self.app.ctx.run_context.is_context_running or self.app.ctx.current_instance_idx != self.app.account:
            raise ValueError('运行状态或账号已改变')
        if not self.app.ctx.controller.game_win.is_win_active:
            raise ValueError('游戏窗口已失去焦点')

    def frame(self):
        self.guard()
        screen = self.app.screenshot()
        if screen is None or screen.shape[:2]!=(1080,1920):
            raise ValueError('驱动仓库画面尺寸变化')
        _, total = warehouse_header(self.app.ctx.ocr, screen)
        if total != len(self.report['discs']):
            raise ValueError('当前驱动仓库数量与计划不匹配')
        return screen

    def detail(self, screen=None):
        if screen is None:
            screen = self.frame()
        area = self.app.ctx.screen_loader.get_area('仓库-驱动仓库','驱动盘属性')
        part = cv2_utils.crop_image_only(screen, area.rect)
        items = []
        for text,matches in (self.app.ctx.ocr.run_ocr(part) or {}).items():
            for m in matches:
                items.append(dict(text=text,confidence=m.confidence,position=(m.x,m.y,m.x+m.w,m.y+m.h)))
        if not items:
            return None
        texts = ''.join(item['text'] for item in items).replace(' ','')
        slot, level, rank = observed_header(items)
        if slot is None or level is None or rank is None or ('主属性' not in texts and 'MainStat' not in texts):
            return None
        disc = parse_disc_panel(self.parser, items)
        if not disc or str(disc['slotKey']) != slot:
            return None
        disc.update(rarity=rank, level=level)
        fp = fingerprint(disc)
        if fp not in self.rows or self.seen_counts[fp]!=1:
            return None
        if self.scope is not None and self.rows[fp].get('exportUid') not in self.scope:
            return None
        expected = self.rows[fp].get('observedValues')
        values = measure(items, disc, self.parser)
        if values is None or any(item['confidence'] < 0.85 for item in items):
            reader = MarkReader(self.parser, self.app.ctx.ocr, screen[985:1070,1050:1920])
            verified = reread(reader, self.app.ctx.ocr, part, disc)
            if verified is None:
                return None
            values = verified['observedValues']
        if not expected or values != expected:
            return None
        open_icon = cv2.cvtColor(screen[806:854,1508:1552],cv2.COLOR_RGB2GRAY)
        mark, lock = read_controls(self.app.ctx.ocr, screen[985:1070,1050:1920])
        icon_open = float(cv2.matchTemplate(open_icon,self.template,cv2.TM_CCOEFF_NORMED).max())>=0.90
        if (lock == 'unlocked') != icon_open:
            lock = 'unknown'
        from .scanner_ocr.owner import read_owner
        state, owner = read_owner(part, self.parser.icon_matcher)
        planned = self.rows[fp]
        if state == 'unknown' or ('ownerState' in planned and
                (state, owner) != (planned['ownerState'], planned.get('location', ''))):
            return None
        return fp, lock, mark, state == 'worn'

    def remember(self,fp,state,intended=None,spare=False,**receipt):
        entry = dict(state=state,intended=intended,inventory=self.report['inventory'],time=time.time(),**receipt)
        if self.rows[fp].get('exportUid'):
            entry['uid'] = self.rows[fp]['exportUid']
        if self.batch:
            entry['batch'] = self.batch
        if state in ('pending', 'released', 'manual-unlock', 'manual-keep'):
            entry['values'] = self.rows[fp]['observedValues']
        if spare:
            entry['spareLock'] = dict(origin='verified-spare-lock-v1', values=self.rows[fp]['observedValues'])
        held, current = marker_record(self.history, saved_keys(self.rows[fp]), self.rows[fp].get('exportUid'))
        # The disc's record under an older spelling becomes this one; records that disagree stay for review.
        refile(self.history, () if 'conflict' in current else held, fp, entry)
        save(self.root/'markers.json',self.history)
        if spare and state == 'locked':
            # The trial loop uses this same in-memory report after Marker.run returns.
            self.rows[fp].update(managedSpareLock=True, scannedLock='locked')

    def _unchanged(self, detail):
        fresh, self._fresh = self._fresh, None
        return fresh == detail or self.detail() == detail

    def change(self, mode, detail, state, spare=False, **receipt):
        fp, lock, mark, equipped = detail
        if not self._unchanged(detail):
            raise ValueError('点击前实物或状态已变化，请重新扫描')
        if digest(config(self.root)) != self.report['configuration']:
            raise ValueError('配置已变化，需重新预览')
        self.remember(fp, 'pending', mode, before=dict(lock=lock, mark=mark),
                      finalState=state, finalSpare=spare, operation=receipt)
        self.guard()
        self.app.ctx.controller.click(Point(1447,833) if mode in ('mark', 'unmark') else Point(1530,830))
        time.sleep(.55)
        expected_lock = {'lock':'locked', 'release':'unlocked', 'mark':lock, 'unmark':lock}[mode]
        expected_mark = {'mark':'marked', 'unmark':'unmarked'}.get(mode, mark)
        expected = fp, expected_lock, expected_mark, equipped
        for attempt in range(3):
            observed = self.detail()
            if observed == expected:
                break
            if observed is not None and (observed[0] != fp or observed[3] != equipped):
                raise ValueError('点击后选中盘或穿戴者已变化，先对账')
            if attempt < 2:
                time.sleep(.25)
        else:
            raise ValueError('操作结果未能复读，先对账')
        self.observed[fp] = expected_mark
        if self._settling:
            self._fresh = expected
        self.confirmed_locks[fp] = expected_lock == 'locked'
        self.rows[fp]['marked'] = expected_mark == 'marked'
        self.remember(fp, state, spare=spare, action=mode,
                      result=dict(lock=expected_lock, mark=expected_mark), **receipt)
        if mode == 'mark' and self.newly_marked is not None:
            self.newly_marked.append({key:self.rows[fp][key] for key in ('set', 'slot', 'main', 'level')})

    def quality_stock(self):
        return bool(getattr(self, 'report', {}).get('ownedStock'))

    def operation_receipt(self, row):
        receipt = dict(decision=row['decision'], reasons=list(row['reasons']))
        if row.get('_restored'):
            receipt['restoredFrom'] = 'marked'
        return receipt

    def handle_disc(self, mode, detail, row):
        if row.get('rarity') in ('A', 'B') or row.get('frozenFifteen'):
            return False
        fp, lock, mark, equipped = detail
        if lock in ('locked', 'unlocked'):
            self.confirmed_locks[fp] = lock == 'locked'
        entry = marker_for(self.history, saved_keys(row), row.get('exportUid'))
        history = entry.get('state')
        if 'conflict' in entry:
            raise ValueError('这张盘不同读法的标记记录不一致，请先复核')
        if history == 'pending':
            raise ValueError('上次确认附近中断，需要现场对账')
        action = mark_action(mark, history, mode == 'mark')
        if action == 'already-discarded':
            restore = (mode == 'lock' and self.quality_stock() and row.get('markConflict') and
                       row.get('marked') and row['decision'] == '保留' and not row['review'] and not row.get('ambiguous'))
            if restore:
                if row.get('scannedLock') != lock:
                    raise ValueError('扫描后保留盘的锁定状态已变化，请重新计算')
                self.change('unmark', detail, 'restored', restoredFrom='marked', **self.operation_receipt(row))
                return self.handle_disc('lock', (fp, lock, 'unmarked', equipped), dict(row, _restored=True))
            if history not in ('marked','already-discarded'):
                self.remember(fp, 'already-discarded')
            if mode == 'lock':
                raise ValueError('计划保留的盘已被标记弃置，请重新扫描')
            return True
        if mark != 'unmarked' or lock not in ('locked', 'unlocked'):
            return False
        if action == 'manual-keep' and history != 'manual-keep':
            self.remember(fp, 'manual-keep')
        receipt = self.operation_receipt(row)
        if mode == 'lock':
            managed = owns_spare(entry, row['observedValues'], uid=row.get('exportUid'))
            trial = self.quality_stock() and bool(row.get('upgrade'))
            if trial and lock == 'locked' and row.get('scannedLock') != 'locked' and not managed:
                raise ValueError('扫描后试强化盘被锁定，请重新计算')
            if lock == 'locked' or row.get('manualUnlock'):
                if (trial and lock == 'locked' and not managed and not row.get('manualUnlock') and
                        history != 'manual-unlock' and not equipped and action != 'manual-keep'):
                    # An old game lock no longer substitutes for quality. Adopt the verified lock
                    # for this trial so the upgrade flow may later retire it by the same rules.
                    self.remember(fp, 'locked', spare=True, action='verify-lock',
                                  result=dict(lock=lock, mark=mark), **receipt)
                return True
            if row.get('scannedLock') == 'locked':
                self.remember(fp, 'manual-unlock')
                raise ValueError('扫描后发现保留盘被解锁，请重新计算')
            spare = bool(row['reasons']) and all(r.startswith('备用 · ') for r in row['reasons'])
            if row.get('ownedUses') and '试强化' in row['reasons'] and not row.get('baseReasons'):
                spare = True
            if trial:
                spare = True
            if self.cfg.get('autoUpgrade'):
                from .upgrade import eligible
                # A natural four-line double-crit disc can be worth upgrading even when
                # its keep rule exempts it from comparison against the other spares.
                held_at_three = 'upgradeFloor' in row and '+3 胚子留作备用' in row['reasons']
                spare = spare or eligible(row) or held_at_three
            self.change(mode, detail, 'manual-keep' if action == 'manual-keep' else 'locked',
                        spare=spare and not equipped and action != 'manual-keep' and row.get('scannedLock') == 'unlocked',
                        **receipt)
        elif mode == 'release':
            quality_release = (self.quality_stock() and row.get('scannedLock') == 'locked' and
                               row['decision'] == '弃置候选' and not row.get('marked') and
                               not row['review'] and not row['reasons'] and not row.get('manualUnlock') and
                               not row.get('manualKeep') and history != 'manual-unlock' and
                               action != 'manual-keep')
            legacy_release = ((self.cfg.get('rotateSpareLocks') or (self.cfg.get('autoUpgrade') and row.get('outgrown'))) and
                              row.get('managedSpareLock') and row['decision'] == '弃置候选' and
                              not row['review'] and not row['reasons'] and
                              owns_spare(entry, row['observedValues'], uid=row.get('exportUid')) and
                              action != 'manual-keep')
            if not (quality_release or legacy_release):
                raise ValueError('换代条件已变化，请重新扫描')
            if lock != 'locked':
                self.remember(fp, 'manual-unlock')
                raise ValueError('发现旧锁已被手动解除，请重新计算')
            self.change(mode, detail, 'released', **receipt)
            self.released.add(fp)
        elif mode == 'mark' and lock == 'locked':
            raise ValueError('扫描后待弃置盘被锁定，请重新计算')
        elif action != 'manual-keep' and lock == 'unlocked' and history != 'manual-unlock':
            needs_release = row.get('managedSpareLock') or (self.quality_stock() and row.get('scannedLock') == 'locked')
            if needs_release and not (fp in self.released and history == 'released' and
                                      entry.get('inventory') == self.report['inventory']):
                raise ValueError('旧锁缺少本轮解除记录')
            if needs_release:
                receipt['releasedFrom'] = 'locked'
            self.change(mode, detail, 'marked', **receipt)
        return True

    def recover_selected(self, row, disc, entry):
        """Reconcile an interrupted toggle at its verified UID before sending any more input."""
        fp, mode = row['fp'], entry.get('intended')
        prior = entry.get('before')
        lock, mark = disc['lockState'], disc['markState']
        if (not prior or entry.get('uid') != disc['exportUid'] or entry.get('values') != disc['observedValues'] or
                entry.get('inventory') != self.report['inventory'] or mode not in ('lock', 'release', 'mark', 'unmark') or
                self.detail() != (fp, lock, mark, disc['ownerState'] == 'worn')):
            raise ValueError('中断前的标记操作还没有核对到实物')
        intended = dict(lock={'lock': 'locked', 'release': 'unlocked'}.get(mode, prior['lock']),
                        mark={'mark': 'marked', 'unmark': 'unmarked'}.get(mode, prior['mark']))
        actual = dict(lock=lock, mark=mark)
        if actual == intended:
            self.remember(fp, entry['finalState'], spare=entry['finalSpare'], action=mode,
                          result=actual, **entry['operation'])
            if mode == 'release':
                self.released.add(fp)
        elif actual == prior:
            self.remember(fp, 'unchanged', action=mode, result=actual)
        else:
            raise ValueError('中断操作后的锁定与弃置状态待核对')

    def settle_selected(self, row, disc):
        """Settle reversible controls without changing the current warehouse selection."""
        if disc['rarity'] != 'S':
            return disc
        fp = row['fp']
        lock, mark = disc['lockState'], disc['markState']
        worn = disc['ownerState'] == 'worn'
        detail = (fp, lock, mark, worn)
        if self.detail() != detail:
            raise ValueError('当前盘面或控件未与定位时的读数对上，请重新定位这张盘')
        self._settling, self._fresh = True, detail
        try:
            return self._settle(row, disc, fp, lock, mark, worn, detail)
        finally:
            self._settling, self._fresh = False, None

    def _settle(self, row, disc, fp, lock, mark, worn, detail):
        entry = marker_for(self.history, saved_keys(row), row.get('exportUid'))
        if row.get('frozenFifteen') or row['review'] or row['ambiguous']:
            return disc
        if row.get('manualUnlock') or row.get('manualKeep') or entry.get('state') in ('manual-unlock', 'manual-keep'):
            return disc
        if mark == 'unmarked' and entry.get('state') in ('marked', 'already-discarded'):
            self.remember(fp, 'manual-keep')
            row.update(manualKeep=True, decision='保留', upgrade=None)
            return disc
        if row['decision'] == '保留':
            if not self.handle_disc('lock', detail, row):
                raise ValueError('当前盘的锁定或弃置控件未能确认')
            lock, mark = 'locked', 'unmarked'
        elif row['decision'] in ('弃置候选', '已弃置'):
            if mark == 'unmarked' and lock == 'locked':
                if not self.handle_disc('release', detail, row):
                    raise ValueError('当前盘的旧锁未能确认')
                detail = (fp, 'unlocked', mark, worn)
            if not self.handle_disc('mark', detail, row):
                raise ValueError('当前盘的弃置控件未能确认')
            lock, mark = detail[1], 'marked'
        else:
            return disc
        if not self._unchanged((fp, lock, mark, worn)):
            raise ValueError('这张盘的最终锁定或弃置状态待核对')
        self.confirmed_locks[fp] = lock == 'locked'
        self.observed[fp] = mark
        row.update(scannedLock=lock, marked=mark == 'marked')
        if row['marked']:
            row.update(decision='已弃置', managedSpareLock=False, needsUnequip=worn)
        return dict(disc, lockState=lock, lock=lock == 'locked', markState=mark, trash=row['marked'])

    def phase_targets(self, mode):
        todo = {}
        for fp,row in self.rows.items():
            if self.scope is not None and row.get('exportUid') not in self.scope: continue
            if row.get('rarity') in ('A', 'B') or row.get('frozenFifteen'): continue
            if row['review'] or row.get('ambiguous') or self.seen_counts[fp]!=1: continue
            if mode=='lock' and row['decision']=='保留': todo[fp]=row
            if mode=='mark' and row['decision']=='弃置候选': todo[fp]=row
            quality_release = (self.quality_stock() and row.get('scannedLock') == 'locked' and
                               not row.get('marked') and not row.get('manualUnlock') and not row.get('manualKeep') and
                               not row['reasons'])
            legacy_release = (row.get('managedSpareLock') and
                              (self.cfg.get('rotateSpareLocks') or row.get('outgrown')))
            if mode=='release' and row['decision']=='弃置候选' and (quality_release or legacy_release):
                todo[fp]=row
        return todo

    def next_page(self):
        from .scan_copies import scroll_thumb
        from .scanner_ocr.adapter import scroll_min_diff

        def position():
            screen = self.frame()
            thumb = scroll_thumb(screen)
            # Only card pixels count. The footer and right-hand detail panel can animate independently.
            cards = cv2.resize(cv2.cvtColor(screen[240:860,110:1310], cv2.COLOR_RGB2GRAY), (160, 96),
                               interpolation=cv2.INTER_AREA)
            return thumb, cards

        start, before = position()
        self.app.ctx.controller.scroll(3, self.grid.center())
        time.sleep(.6)
        end, after = position()
        return bool(start and end and end[1] > start[1]) or cv2.absdiff(before, after).mean() >= scroll_min_diff()

    def apply(self, mode, todo):
        stop = '达到翻页上限'
        stalled = False
        for _ in range(400):
            points = self.grid.detect(self.frame())
            if not points:
                stop = '仓库网格未识别'
                break
            grid = self.grid.fit(points)
            self.grid.rows = grid
            for r,line in enumerate(grid):
                for c,pt in enumerate(line):
                    self.frame()
                    if not self.grid.select(pt,r,c): continue
                    self.grid.settle()
                    detail = self.detail()
                    if not detail: continue
                    fp,_,mark,_ = detail
                    self.observed[fp] = mark
                    if fp in todo and self.handle_disc(mode, detail, todo[fp]):
                        del todo[fp]
                        if not todo: return
            if not todo: return
            moved = self.next_page()
            if not moved and stalled:
                stop = '仓库列表未移动'
                break
            stalled = not moved
        if todo:
            action = {'lock':'锁定', 'release':'解除旧备用锁', 'mark':'弃置标记'}[mode]
            raise ValueError(f'{stop}，{action}尚有 {len(todo)} 张未核实，保留现场记录')

    def visit_position(self, mode, fp, pos, grid, row):
        from .mark_positions import page_grid_point
        from .scan_cell import selected_card
        from .scan_copies import viewport_stamp
        match = page_grid_point(grid, pos)
        if match is None:
            return False
        screen = self.frame()
        if pos.stamp is not None and viewport_stamp(screen, pos.column) != pos.stamp:
            return False
        r, c, pt = match
        if not self.grid.select(pt, r, c):
            return False
        self.grid.settle()
        screen = self.frame()
        selected = selected_card(screen, pt)
        if not selected or selected[0] != pos.column or abs(selected[1]-pos.center_y) > 4:
            return False
        detail = self.detail(screen)
        if not detail or detail[0] != fp:
            return False
        self.observed[fp] = detail[2]
        return self.handle_disc(mode, detail, row)

    def visit_positions(self, mode, todo):
        """Look up this phase's targets. Leave missed items in todo for normal traversal."""
        from collections import defaultdict
        from .scan_copies import scroll_thumb

        by_thumb, by_page = defaultdict(list), defaultdict(list)
        for fp in todo:
            for pos in self.positions.get(fp, ()):
                if pos.thumb is None:
                    by_page[pos.page].append((fp, pos))
                else:
                    by_thumb[pos.thumb].append((fp, pos))
        last_top = max((thumb[1] for thumb in by_thumb), default=-1)
        last_page = max(by_page, default=-1)
        for page in range(400):
            screen = self.frame()
            thumb = scroll_thumb(screen)
            spots = [*by_thumb.get(thumb, ()), *by_page.get(page, ())]
            if spots:
                points = self.grid.detect(screen)
                if not points:
                    return
                grid = self.grid.fit(points)
                self.grid.rows = grid
                for fp, pos in spots:
                    if fp in todo and self.visit_position(mode, fp, pos, grid, todo[fp]):
                        del todo[fp]
                        if not todo:
                            return
            if page >= last_page and (not by_thumb or (thumb and thumb[1] >= last_top)):
                return
            if not self.next_page():
                return

    def visit_uid_ranks(self, mode, todo):
        """Operate ranked targets directly; never turn a failed jump into a warehouse traversal."""
        from .upgrade import read_at_position
        total = len(self.report['discs'])
        for fp, row in sorted(todo.items(), key=lambda item:self.uid_ranks.get(item[1].get('exportUid'), 0)):
            number = self.uid_ranks.get(row.get('exportUid'))
            if type(number) is not int:
                continue
            if read_at_position(self.scanner, total, self.guard, number) is None:
                continue
            detail = self.detail()
            if not detail or detail[0] != fp:
                continue
            self.observed[fp] = detail[2]
            if self.handle_disc(mode, detail, row):
                del todo[fp]
        if todo:
            action = {'lock':'锁定', 'release':'解除旧备用锁', 'mark':'弃置标记'}[mode]
            raise ValueError(f'按 UID 顺序号定位或复读失败，{action}尚有 {len(todo)} 张未核实，未进行全仓顺扫')

    def rewind(self):
        from .scan_copies import scroll_thumb
        before = scroll_thumb(self.frame())
        for _ in range(32):
            if before and before[1] <= 7:
                return
            self.guard()
            self.app.ctx.controller.scroll(-120, self.grid.center())
            time.sleep(.6)
            after = scroll_thumb(self.frame())
            if after is None or (before and after[1] >= before[1]):
                return
            before = after

    def run(self):
        self.newly_marked = []
        reason = marker_conflict(self.app.ctx,self.app.account,self.app.group)
        if reason: raise ValueError(reason)
        if self.report['issues'] or not self.report['rules']: raise ValueError('配装或规则待复核')
        if any(v.get('state') in ('pending', 'released') for v in self.history.values()):
            raise ValueError('上次确认附近中断，需要现场对账')
        phases = ['lock', 'mark']
        if self.phase_targets('release'):
            if not self.quality_stock() and any(row['review'] and row['reasons'] for row in self.rows.values()):
                raise ValueError('有待复核的保留盘，本轮暂缓备用换代')
            phases.insert(1, 'release')
        for phase in phases:
            todo = self.phase_targets(phase)
            if not todo:
                continue
            from .scanner_ocr.adapter import ensure_areas
            ensure_areas(self.scanner)
            total = len(self.report['discs'])
            navigation = []
            if self.scope is None:
                # A full inventory scan can finish on an agent or W-Engine screen.
                from zzz_od.operation.back_to_normal_world import BackToNormalWorld
                if not BackToNormalWorld(self.app.ctx).execute().success:
                    raise ValueError('无法返回大世界')
            if enter_warehouse(self.app, self.guard, trace=navigation) != total:
                raise ValueError('当前驱动仓库数量与计划不匹配')
            if self.scope is not None:
                # Incremental inspection leaves the warehouse in acquisition order.
                if navigation:
                    from .warehouse_sort import newest_first
                    newest_first(self.scanner, total, self.guard)
                self.rewind()
            from .scanner_ocr.adapter import guarded
            with guarded(self.scanner, self.guard):
                if self.uid_ranks is not None:
                    self.visit_uid_ranks(phase, todo)
                    continue
                if any(self.positions.get(fp) for fp in todo):
                    self.visit_positions(phase, todo)
                    if todo:
                        # Some pages can move after a mark. Restart the normal search
                        # from the top for outstanding discs only.
                        self.rewind()
                if todo:
                    self.apply(phase, todo)
        save(self.root/'last-marking.json', dict(account=self.app.account, finished=time.time(),
                                               batch=self.batch, newlyMarked=self.newly_marked))
        return self.observed
