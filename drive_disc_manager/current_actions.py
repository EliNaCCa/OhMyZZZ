"""Execute the network plan at one verified warehouse position, through its last affordable tier."""
from collections import defaultdict
from time import perf_counter, time_ns

from .marks import marker_for, owns_spare
from .owned_stock import STOCK_REVISION, apply_stock
from .planner import hold_fifteen
from .potential import evaluate, group_key
from .reserve_policy import normalized_rule
from .stat_reading import checked_values
from .store import digest, equipment_keys, fingerprint, read, save, saved_keys
from .trial_history import RECEIPT
from .upgrade import (advanced, apply_reading, bag_disc, chained, eligible, execute, finalize, finish_reading,
                      has_lineup_evidence, lineup_context, pending_trial, same_reading)
from .upgrade_ui import MaterialShortage, TrialPaused, UpgradeUI


def _held(row):
    return (row.get('review') or row.get('ambiguous') or row.get('qualityDecision') == '待复核' or
            row['decision'] == '待复核' and not row.get('checkForDiscard'))


def work_needed(row, cfg):
    if row.get('rarity') in ('A', 'B'):
        return False
    if (row.get('frozenFifteen') or row.get('dailyOcr') or _held(row) or
            row.get('manualKeep') or row.get('manualUnlock')):
        return False
    trial = (cfg.get('autoUpgrade') and row.get('upgrade') and row['level'] < 15 and
             row.get('ownerState') != 'worn' and not row.get('location'))
    discard = row.get('checkForDiscard') or row['decision'] == '弃置候选'
    return bool(trial or cfg.get('applyMarkers') and (
        discard and not row.get('marked') or row['decision'] == '保留' and
        (row.get('marked') or row.get('scannedLock') != 'locked')))


def _finished(row):
    return row['level'] == 15 and row.get('singleQuality', row.get('qualityDecision')) == '成品'


def _goal(row):
    # Floor changes alone need no second visit if this disc still has the same terminal action.
    decision = '弃置候选' if row.get('checkForDiscard') else row['decision']
    return decision, bool(row.get('upgrade')), bool(row.get('review'))


class CurrentActions:
    def __init__(self, app, scanner, report, snapshot, cfg, names, guard, on_tier, *, cache_path=None):
        from .live import Marker
        self.root, self.report, self.snapshot = app.root, report, snapshot
        self.cfg, self.names, self.guard, self.on_tier = cfg, names, guard, on_tier
        self.reverse = equipment_keys(names)
        self.limits = dict(cfg, reserve_rules=[normalized_rule(r, self.reverse) for r in cfg['reserve_rules']])
        self.rows = {r['id']: r for r in report['discs']}
        self.indices = {d['id']: i for i, d in enumerate(snapshot['discs'])}
        if self.rows.keys() != self.indices.keys() or report.get('issues') or not report.get('rules'):
            raise ValueError('国服整理计划与本轮库存或规则不一致')
        if report['inventory'] != snapshot.get('exportInventory') or digest(cfg) != report['configuration']:
            raise ValueError('库存或设置已变化，请重新整理')
        self.stale_stock = report.get('ownedStock') and report.get('stockRevision') != STOCK_REVISION
        if self.stale_stock and not pending_trial(self.root):
            raise ValueError('试强化评分门槛已更新，请先用完整库存重新整理')
        self.groups = defaultdict(list)
        for row in self.rows.values():
            self.groups[group_key(row)].append(row)
        self.finished = {k: sum(map(_finished, rows)) for k, rows in self.groups.items()}
        self.future_groups = [rows for rows in self.groups.values() if any(r.get('embryoScore') and not r.get('ownedUses') for r in rows)]
        self.initial_reviews = {r['id'] for r in self.rows.values() if _held(r)}
        self.changed = set()
        self.steps = 0
        self.started = time_ns()
        self.lineup = (lineup_context(self.root, cfg, names, report['inventory'], cache_path=cache_path)
                       if any(has_lineup_evidence(row) for row in self.rows.values()) else None)
        self.marker = Marker(app, scanner, dict(report, networkPreview=False))
        # Only the UID bound at the current position may be used by the marker.
        self.marker.rows = {}
        self.marker.seen_counts.clear()
        self.marker.guard_export = self.guard
        self.marker.newly_marked = []
        # Wall seconds of this UID's controls, tiers and return to the warehouse, for its round receipt.
        self.timing = {}
        self.stages = {}
        self.ui = UpgradeUI(scanner, self.guard, len(self.indices), names, chain=True,
                            diagnostic_dir=self.root/'live-reads', stages=self.stages)
        self.active_uid = None
        self.active_disc = None
        # A confirmed in-game shortage stops every further spend in this run; reversible controls continue.
        self.shortage = None
        self.deferred = {}

    def _spend(self, key, start):
        self.timing[key] = round(self.timing.get(key, 0) + perf_counter() - start, 3)

    def _store(self, uid, disc):
        if self.rows[uid].get('ocrLocal'):
            disc['ocrLocal'] = True
        self.snapshot['discs'][self.indices[uid]] = disc

    def _rerank(self, row):
        key = group_key(row)
        group = self.groups[key]
        if not self.report.get('ownedStock'):
            old = {peer['id']: _goal(peer) for peer in group}
            evaluate(group, self.limits)
            self.changed.update(peer['id'] for peer in group if peer is not row and old[peer['id']] != _goal(peer))
            return
        # Only finished items set the weighted ladder. Intermediate tiers already compared
        # their actual score and ceiling against the same floors in finalize().
        if row['level'] != 15:
            return
        before = sum(self.finished.values())
        def refresh(rows, elsewhere):
            old = {r['id']: _goal(r) for r in rows}
            apply_stock(rows, self.limits, finished_elsewhere=elsewhere)
            hold_fifteen(rows, stock=True)
            for peer in rows:
                if peer['id'] != row['id'] and old[peer['id']] != _goal(peer):
                    self.changed.add(peer['id'])
        refresh(group, before - self.finished[key])
        self.finished[key] = sum(map(_finished, group))
        after = sum(self.finished.values())
        if before // 3 != after // 3 and self.future_groups:
            future = [r for members in self.future_groups for r in members]
            refresh(future, after - sum(map(_finished, future)))

    def restore(self, uid, disc, row):
        """Replay a durable tier/final reading into this round's working inventory and ladder."""
        current = self.rows[uid]
        self.changed.clear()
        if current.get('frozenFifteen') or uid in self.initial_reviews:
            return
        old_level = current['level']
        current.clear()
        current.update(row)
        self._store(uid, disc)
        if old_level != current['level']:
            self._rerank(current)

    def _record_tier(self, uid, row, receipt, disc):
        apply_reading(row, receipt, self.cfg, self.names)
        self._store(uid, disc)
        self._rerank(row)
        self.on_tier(uid, disc, row)

    def _recover(self, uid, row, disc, expected, receipt):
        status = receipt.get('status')
        if status == 'pending' and receipt.get('uid') != uid:
            raise ValueError('请先定位上次已提交的强化盘核对结果')
        if receipt.get('uid') != uid or status not in ('verified', 'pending'):
            return False
        before = receipt['before']
        if status == 'verified':
            # A crash can separate the verified spend receipt and the working checkpoint.
            if (row['level'] != before['level'] or not self._same(expected, before) or
                    not self._same(disc, receipt['after']) or receipt.get('exportFile') != self.snapshot.get('exportFile') or
                    receipt.get('exportWrittenNs') != self.snapshot.get('exportWrittenNs')):
                return False
        else:
            if not bag_disc(disc) or disc['lockState'] != before['lockState']:
                raise ValueError('上次强化的盘面或控件尚未确认')
            if self._same(before, disc):
                save(self.root/RECEIPT, dict(receipt, status='unchanged', note='按顺序号核实仍为原等级'))
                return False
            if disc['level'] != receipt['target'] or not advanced(before, disc):
                raise ValueError('上次强化结果待核实，请重新定位这张盘')
            self._store(uid, disc)
            finalize(self.root, receipt, disc, copy_verified=True, lineup=self.lineup, lineup_snapshot=self.snapshot)
            receipt = read(self.root/RECEIPT)
            self.marker.history = read(self.root/'markers.json', {})
        self._record_tier(uid, row, receipt, disc)
        return True

    def _finish(self, uid, disc, *, verify=True):
        if self.active_uid != uid:
            return disc
        expected = self.active_disc
        # Clear first: a failed exit must never trigger a second close from the exception path.
        self.active_uid = self.active_disc = None
        if not chained(self.ui):
            return disc
        if not verify:
            self.ui.finish()
            return disc
        return finish_reading(self.ui, expected, self.names, self.reverse)

    def _same(self, a, b):
        return same_reading(a, b, self.names, self.reverse)

    def _controls(self, uid, row, disc):
        lock, mark = disc['lockState'], disc['markState']
        if (lock not in ('locked', 'unlocked') or mark not in ('marked', 'unmarked') or
                disc.get('lock') is not (lock == 'locked') or disc.get('trash') is not (mark == 'marked') or
                (disc['ownerState'], bool(disc.get('location'))) not in (('bag', False), ('worn', True))):
            raise ValueError('这张盘的锁定、弃置或穿戴状态未读清')
        fp = fingerprint(disc)
        if self.marker.history.get(fp, {}).get('uid') not in (None, uid):
            raise ValueError('同盘面标记回执属于另一张实物，已保留旧回执，请复核')
        row.update(fp=fp, exportUid=uid, observedValues=disc['observedValues'], location=disc.get('location', ''),
                   ownerState=disc['ownerState'], marked=mark == 'marked', scannedLock=lock)
        if row.get('checkForDiscard') and not row['review']:
            row.update(decision='弃置候选')
        if mark == 'marked' and row['decision'] == '保留':
            row['markConflict'] = True
        self.marker.rows = {fp: row}
        self.marker.seen_counts[fp] = 1
        self.marker.scope = {uid}
        # finalize moves an owned lock to the new fingerprint as part of the tier commit.
        entry = marker_for(self.marker.history, saved_keys(row), uid)
        if 'conflict' in entry:
            raise ValueError('这张盘不同读法的标记记录不一致，请先复核')
        if entry.get('state') in ('manual-keep', 'manual-unlock'):
            row.update(manualKeep=entry['state'] == 'manual-keep', manualUnlock=entry['state'] == 'manual-unlock',
                       decision='保留', upgrade=None)
        row['managedSpareLock'] = owns_spare(entry, disc['observedValues'], uid=uid)
        if entry.get('state') == 'released' and entry.get('inventory') == self.report['inventory']:
            self.marker.released.add(fp)
        if entry.get('state') == 'pending':
            self.marker.recover_selected(row, disc, entry)
        if entry.get('state') == 'locked' and owns_spare(entry, disc['observedValues'], uid=uid) and lock == 'unlocked':
            self.marker.remember(fp, 'manual-unlock')
            row.update(manualUnlock=True, managedSpareLock=False, decision='保留', upgrade=None)
        if self.cfg['applyMarkers'] and row['decision'] in ('保留', '弃置候选', '已弃置'):
            disc = self.marker.settle_selected(row, disc)
            row.pop('markConflict', None)
            row.pop('checkForDiscard', None)
        self._store(uid, disc)
        return disc

    def apply(self, uid, disc):
        self.guard()
        self.changed.clear()
        self.deferred.pop(uid, None)
        self.timing = {}
        row = self.rows[uid]
        if disc.get('exportUid') != uid or disc.get('id') != uid:
            raise ValueError('当前盘缺少已核对的实物编号')
        expected = self.snapshot['discs'][self.indices[uid]]
        if bool(expected.get('ocrLocal')) != bool(row.get('ocrLocal')):
            raise ValueError('本地增量编号与计划来源不符')
        receipt = read(self.root/RECEIPT, {})
        recovered = self._recover(uid, row, disc, expected, receipt)
        unchanged = receipt.get('status') == 'pending' and read(self.root/RECEIPT).get('status') == 'unchanged'
        if not recovered and not unchanged and not self._same(expected, disc):
            raise ValueError('当前盘面与工作库存不符，请重新定位这张盘')
        if (disc['rarity'] != 'S' or row.get('frozenFifteen') or row.get('dailyOcr') or uid in self.initial_reviews
                or row['review'] or row.get('ambiguous')):
            self._store(uid, disc)
            return disc
        if not checked_values(disc, 1):
            raise ValueError('当前盘的主副词条数值未通过核对')
        start = perf_counter()
        disc = self._controls(uid, row, disc)
        self._spend('controls', start)
        if unchanged:
            # An unchanged post-submit reading authorizes reconciliation, never another click in this call.
            return disc
        if self.stale_stock:
            # A stale plan may reconcile its durable receipt, but never authorizes the next material spend.
            return disc
        if self.shortage and self.cfg['autoUpgrade'] and eligible(row):
            # Its controls are settled at this verified tier; the tier waits for materials.
            self.deferred[uid] = self.shortage
            return disc
        pause = shortage = None
        tiered = False
        try:
            while self.cfg['autoUpgrade'] and eligible(row):
                if self.cfg['upgradeStepLimit'] and self.steps >= self.cfg['upgradeStepLimit']:
                    pause = TrialPaused('已达到本轮强化档数上限，保留当前档位')
                    break
                self.guard()
                peers = [self.snapshot['discs'][self.indices[p['id']]] for p in self.groups[group_key(row)]]
                self.active_uid, self.active_disc = uid, disc
                self.stages.clear()
                start = perf_counter()
                tier = dict(target=row['upgrade']['target'])
                self.timing.setdefault('tiers', []).append(tier)
                try:
                    execute(self.root, self.ui, row, disc, self.snapshot, self.cfg, self.names,
                            run_started_ns=self.started, lineup=self.lineup, family_discs=peers)
                except MaterialShortage as exc:
                    # Raised before the spend receipt: the picker is still open and nothing was bought.
                    shortage = exc
                    tier['shortage'] = True
                    break
                finally:
                    tier.update(stages=dict(self.stages), total=round(perf_counter() - start, 3))
                self.steps += 1
                receipt = read(self.root/RECEIPT)
                disc = self.active_disc = receipt['after']
                self.marker.history = read(self.root/'markers.json', {})
                tiered = True
                start = perf_counter()
                self._record_tier(uid, row, receipt, disc)
                tier['record'] = round(perf_counter() - start, 3)
                if row['review'] or row.get('ambiguous'):
                    break
            if tiered or shortage is not None:
                # The warehouse reading must equal the last verified tier, which proves the shortage spent nothing.
                start = perf_counter()
                disc = self._finish(uid, disc)
                self._spend('finish', start)
                self._store(uid, disc)
            if tiered:
                # Picker/detail controls are inherited. Only this fresh warehouse reading may authorize markers.
                start = perf_counter()
                disc = self._controls(uid, row, disc)
                self._spend('controls', start)
                if row['marked']:
                    save(self.root/RECEIPT, dict(receipt, marked=True,
                                                 note=receipt['note'].replace('建议弃置', '已标记弃置')))
            if shortage is not None:
                self.shortage = str(shortage)
                if eligible(row):
                    self.deferred[uid] = self.shortage
            if pause is not None:
                raise pause
            return disc
        except BaseException:
            self._finish(uid, disc, verify=False)
            raise
