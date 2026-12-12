"""Reconcile a native dismantle receipt against the next complete, live scan."""
from collections import Counter, defaultdict
from pathlib import Path
from time import time, time_ns
from uuid import uuid4

from .stat_reading import checked_values
from .store import digest, fingerprint, inventory, read, roll_base, save


GRADE_FILTERS = {'B': {'B'}, 'A及以下': {'A', 'B'}}
GRADE_SOURCES = {'内置低品级范围', '低品级可能入选', '按品级可能入选'}

class ProtectedDismantle(ValueError):
    """The native selector can include an item outside this round's scope."""

    def __init__(self, message, *, receipt=None):
        super().__init__(message)
        self.receipt = receipt


def native_block_reason(receipt):
    risks = receipt.get('protectedDismantleAtRisk', ())
    if not risks:
        return ''
    labels = {'frozenFifteen': '轮初满级盘（+15）', 'review': '待复核盘', 'unfinished': '未完成盘'}
    counts = Counter(row['kind'] for row in risks)
    detail = '、'.join(f'{counts[kind]} 张{labels[kind]}' for kind in labels if counts[kind])
    uids = sorted({row['uid'] for row in risks})
    return (f'原生拆解无法按 UID 排除：{detail}可能被选中（{",".join(uids)}）。'
            '已阻止后续原生拆解；仅可按回执 entries 的 UID 人工逐张选择，不得使用全选已弃置或品级全选')


def _native_scope(receipt, protected_uids, review_uids, unfinished_uids):
    risks = receipt['protectedDismantleAtRisk']
    excluded = set(protected_uids) | set(review_uids) | set(unfinished_uids)
    receipt.update(protectedUids=sorted(protected_uids), reviewUids=sorted(review_uids),
                   unfinishedUids=sorted(unfinished_uids), nativeAllowed=not risks,
                   nativeScopeUids=[entry['uid'] for entry in receipt['entries'] if 'uid' in entry])
    if risks:
        receipt['nativeBlockReason'] = native_block_reason(receipt)
        receipt['manualSelection'] = dict(
            mode='按UID人工逐张选择', uids=receipt['nativeScopeUids'], excludedUids=sorted(excluded),
            instruction='保持原生拆解停止；人工只选 uids 白名单，逐张核对当前位置，不得全选已弃置或按品级全选')



def needs_review(receipt):
    if receipt.get('status') in ('pending', 'native_completed', 'needs_review', 'legacy_unverifiable'):
        return True
    # Older versions closed even ambiguous receipts. Reopen those on upgrade.
    if receipt.get('status') == 'reconciled' and 'resolution' not in receipt:
        states = receipt.get('observations', {})
        return (not states or any(s not in ('已不在库存', '在库且未标弃置') for s in states)
                or any(e.get('beforeMultiplicity') != 1 or
                       (e.get('source'), e.get('after')) == ('内置低品级范围', '在库且未标弃置')
                       for e in receipt.get('entries', []))
                or receipt.get('beforeTotal', 0) - receipt.get('afterTotal', 0) != states.get('已不在库存', 0))
    return False


def latest_batch(account):
    last = read(account/'dismantle-result.json', {})
    if needs_review(last):
        return last
    planned = read(account/'dismantle-preview.json', {})
    if (planned.get('batch') and planned.get('account') == int(account.name)
            and planned['batch'] != last.get('batch') and planned.get('started', 0) > last.get('started', 0)):
        return planned
    return last


def disc_shape(disc):
    # Set names and optional numeric fields can change between scanner dictionaries.
    return digest([str(disc['slotKey']), disc['level'], disc['mainStatKey'], sorted(s['key'] for s in disc['substats'])])


def uid_item(disc):
    return dict(set=disc.get('exportSet', disc['setKey']), slot=str(disc['slotKey']), main=disc['mainStatKey'],
                level=disc['level'], rarity=disc['rarity'], rolls={s['key']:s['upgrades'] for s in disc['substats']})


def uid_control_state(disc):
    return dict(mark=disc.get('markState', 'unknown'), lock=disc.get('lock'), wearer=disc.get('location') or '',
                level=disc['level'], values=disc.get('observedValues'))


def prepare_batch(z, report, observed, grade, *, include_marked=True, before_marking=False, existing_only=False,
                  confirmed_locks=None):
    return _prepare_batch(z, report, observed, grade, include_marked=include_marked, before_marking=before_marking,
                          existing_only=existing_only, confirmed_locks=confirmed_locks)


def prepare_single_pass_batch(z, report, observed, grade, *, protected_uids, review_uids, unfinished_uids=(),
                              include_marked=True, before_marking=False, enforce_native=True):
    return _prepare_batch(z, report, observed, grade, include_marked=include_marked, before_marking=before_marking,
                          protected_uids=protected_uids, review_uids=review_uids, unfinished_uids=unfinished_uids,
                          enforce_native=enforce_native, allow_network_preview=True)


def _prepare_batch(z, report, observed, grade, *, include_marked=True, before_marking=False, existing_only=False,
                   confirmed_locks=None, protected_uids=(), review_uids=(), unfinished_uids=(), enforce_native=True,
                   allow_network_preview=False):
    discs, counts = inventory(z, preview_only=allow_network_preview and z.get('networkPreview') is True)
    protected_uids, review_uids, unfinished_uids = map(set, (protected_uids, review_uids, unfinished_uids))
    by_uid = {disc['id']: disc for disc in discs}
    excluded_uids = protected_uids | review_uids | unfinished_uids
    unknown_uids = excluded_uids - by_uid.keys()
    if unknown_uids:
        raise ValueError('拆解保护集合包含库存外 UID：' + ','.join(sorted(unknown_uids)))
    if any(by_uid[uid]['level'] != 15 for uid in protected_uids):
        raise ValueError('轮初 +15 保护集合包含非满级盘，已停止拆解交接')
    # A read-only preview records even a player's explicit S-grade selection.
    # Marking retains its original narrower selection policy.
    ranks = {'S', 'A', 'B'} if existing_only and grade == 'S及以下' else GRADE_FILTERS.get(grade)
    if report['inventory'] != digest(z) or not ranks:
        raise ValueError('拆解品级或库存已变化，需重新预览')
    entries = []
    unresolved_grades = 0
    unread_marks = 0
    planned = set()
    releasing = set()
    if before_marking:
        releasing = {row['fp'] for row in report.get('discs', [])
                     if row.get('decision') == '弃置候选' and row.get('managedSpareLock')}
    if before_marking and include_marked:
        planned = {row['fp'] for row in report.get('discs', []) if row.get('decision') == '弃置候选'}
    candidates = {}
    cn_source = z.get('source') in ('OhMyZZZ CN', 'zzz-drive-exporter')
    cn = (cn_source and bool(z.get('exportFile')) and
          type(z.get('exportWrittenNs')) is int and 0 < z['exportWrittenNs'] <= time_ns())
    if cn_source and not cn:
        raise ValueError('请先刷新国服导出文件，再核对拆解清单')
    delta = cn and (z.get('audit') or {}).get('incremental') is True
    fresh = set(z['audit'].get('verifiedUids', ())) if delta else set()
    cached_unlocked = []
    # +15 discs from the round's start are read-only. Without plan rows, every +15 disc counts.
    rows = report.get('discs')
    frozen = ({row['fp'] for row in rows if row.get('frozenFifteen')} if rows is not None
              else {fingerprint(d) for d in discs if d['level'] == 15})
    frozen.update(fingerprint(by_uid[uid]) for uid in protected_uids)
    if rows and not (before_marking or existing_only):
        for row in rows:
            if row.get('frozenFifteen') or row.get('exportUid') in excluded_uids:
                continue  # The UID selector check below accounts for marks, grade and unread controls.
            if not (row.get('markConflict') or (row.get('marked') and row['decision'] == '待复核')):
                continue
            fp = row['fp']
            restored = observed.get(fp) == 'unmarked' and (confirmed_locks or {}).get(fp) is True
            if not restored and (include_marked or row.get('rarity') in ranks):
                raise ProtectedDismantle('弃置盘的质量判定与现有标记冲突，尚未核实取消弃置并锁定，已停止拆解交接')
    at_risk = []

    def risk(disc, why, kind='frozenFifteen'):
        at_risk.append(dict(fp=fingerprint(disc), uid=disc['id'], set=disc['setKey'], slot=disc['slotKey'],
                            main=disc['mainStatKey'], level=disc['level'], why=why, kind=kind))
    for disc in discs:
        fp = fingerprint(disc)
        cached = delta and disc['id'] not in fresh
        if cached and disc['lock'] is True:
            continue  # This run's CN export confirms that the native selector cannot take it.
        if cached and include_marked and disc['rarity'] not in ranks:
            # The host selects using its current marks. A later export establishes which UIDs left.
            kind = 'frozenFifteen' if fp in frozen else 'review' if disc['id'] in review_uids else 'unfinished'
            if fp in frozen or disc['id'] in review_uids | unfinished_uids:
                risk(disc, '弃置标记未在本轮核实', kind)
            else:
                cached_unlocked.append(disc['id'])
            continue
        mark = observed.get(fp, disc.get('markState')) if counts[fp]==1 else disc.get('markState')
        if not cached:
            locked = disc.get('lockState') == 'locked' and disc.get('lock') is True
            if counts[fp] == 1 and confirmed_locks is not None and fp in confirmed_locks:
                locked = confirmed_locks[fp]
            worn = disc.get('ownerState') == 'worn' and disc.get('location')
            if worn or (locked and fp not in releasing):
                continue
        if include_marked and mark not in ('marked','unmarked'):
            if not (before_marking or existing_only):
                raise ValueError('存在未读清的弃置标记，已停在可逆标记阶段')
            unread_marks += 1
        rank = disc['rarity'] if delta or z.get('networkPreview') else disc.get('observedGrade')
        if fp in frozen or disc['id'] in excluded_uids:
            kind = 'frozenFifteen' if fp in frozen else 'review' if disc['id'] in review_uids else 'unfinished'
            if include_marked and mark != 'unmarked':
                risk(disc, '已标记弃置' if mark == 'marked' else '弃置标记未读清', kind)
            elif rank in ranks:
                risk(disc, '品级在拆解范围内', kind)
            elif rank not in ('S', 'A', 'B'):
                risk(disc, '品级未读清', kind)
            continue  # Protected, review and unfinished UIDs never enter an executable or manual white list.
        if include_marked and mark == 'marked':
            source = '游戏原有弃置' if disc.get('markState') == 'marked' else '本轮观察到弃置'
        elif rank in ranks:
            # Scanner lock/location fields cannot establish the native selection.
            source = '按品级可能入选' if grade == 'S及以下' else '低品级可能入选'
        else:
            unresolved_grades += int(rank not in ('S','A','B'))
            if fp not in planned or counts[fp] != 1:
                continue
            source = None
        entry = dict(fp=fp, set=disc['setKey'], slot=disc['slotKey'], main=disc['mainStatKey'],
                     level=disc['level'], beforeMultiplicity=counts[fp], shape=disc_shape(disc))
        if cn:
            entry['uid'] = disc['id']
        if source:
            entries.append(dict(entry, source=source))
        else:
            candidates[fp] = entry
    receipt = dict(batch=uuid4().hex, started=time(), inventory=report['inventory'], rules=report.get('rules'),
                configuration=report['configuration'], selector='全选已弃置' if include_marked else '仅按品级', nativeGrade=grade,
                beforeTotal=len(discs), beforeCounts=dict(counts), entries=entries,
                unresolvedGrades=unresolved_grades, status='not_submitted',
                frozenFifteenAtRisk=[row for row in at_risk if row['kind'] == 'frozenFifteen'],
                protectedDismantleAtRisk=at_risk)
    receipt['reviewStateBefore'] = {uid:uid_control_state(by_uid[uid]) for uid in sorted(review_uids)}
    _native_scope(receipt, protected_uids, review_uids, unfinished_uids)
    if at_risk and not existing_only and enforce_native:
        raise ProtectedDismantle(native_block_reason(receipt), receipt=receipt)
    if before_marking:
        receipt.update(markCandidates=candidates, unreadMarks=unread_marks)
    if existing_only:
        receipt.update(existingOnly=True, unreadMarks=unread_marks)
    if cn:
        receipt.update(beforeUids={d['id']:uid_item(d) for d in discs}, exportFile=z['exportFile'], exportWrittenNs=z['exportWrittenNs'])
        if cached_unlocked:
            receipt['uninspectedUids'] = cached_unlocked
    return receipt


def record(root, receipt):
    # Keep each intent even if a later login starts a different batch.
    save(root/'dismantle-result.json', receipt)
    save(root/'dismantle-history'/(receipt['batch']+'.json'), receipt)


def native_run(home, account):
    """Read the native task's persisted per-account record, including headless runs."""
    import math
    import yaml
    path = home/'config'/f'{account:02d}'/'app_run_record'/'drive_disc_dismantle.yml'
    try:
        data = yaml.safe_load(path.read_text('utf-8-sig'))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    stamp = data.get('run_time_float')
    state = data.get('run_status')
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp <= 0 or type(state) is not int:
        return None
    return dict(account=account, updated=stamp, status=state, day=str(data.get('dt', '')))


def observe_native(root, account, native, scan_started):
    """Associate a newer run stamp with its batch, even if the host lost the final result."""
    if not native or native['account'] != account or native['status'] not in (0, 1, 2, 3):
        return
    if native['updated'] > scan_started:
        raise ValueError('扫描期间内置拆解记录已变化，请重新扫描后对账')
    before = read(root/'dismantle-preview.json', {})
    last = read(root/'dismantle-result.json', {})
    if (before.get('account') != account or before.get('status') != 'not_submitted'
            or before['batch'] == last.get('batch') or needs_review(last)):
        return
    if before.get('nativeDay') and before['nativeDay'] != native.get('day'):
        return
    baseline = before.get('nativeAtPreview') or {}
    if native['updated'] <= max(before['started'], baseline.get('updated', 0)):
        return
    from .upgrade import pending_trial
    trial = pending_trial(root)
    if trial and trial.get('batch') == before['batch']:
        return  # A confirmed upgrade moves the old fingerprint before this batch is audited.
    candidates = before.pop('markCandidates', {})
    if candidates:
        from .marks import marker_fp
        for key, entry in read(root/'markers.json', {}).items():
            fp = marker_fp(key)
            if fp not in candidates or entry.get('batch') != before['batch'] or entry.get('inventory') != before['inventory']:
                continue
            if entry.get('uid') and entry['uid'] != candidates[fp].get('uid'):
                continue
            if entry.get('state') in ('marked', 'already-discarded'):
                source = '本轮观察到弃置'
            elif entry.get('state') == 'pending' and entry.get('intended') == 'mark':
                source = '弃置标记待核'
            else:
                continue
            before['entries'].append(dict(candidates[fp], source=source))
    if not (before.get('entries') or before.get('unresolvedGrades') or before.get('unreadMarks')
            or before.get('existingOnly') or before.get('marksVerified')):
        return
    record(root, dict(before, status='pending', independentNative=native))


def addition_reason(disc, base, duplicate, shapes):
    from .optimizer import STATS
    if duplicate:
        return '同属性盘数量增加'
    if None in shapes:
        return '上批缺少比对信息'
    if disc_shape(disc) in shapes:
        return '与上批候选属性相似'
    if disc['level'] != 0:
        return '本次多出强化盘'
    if (disc.get('observedGrade') != disc['rarity'] or disc['rarity'] not in ('A', 'B', 'S')
            or disc['setKey'].strip() in ('', 'Unknown')):
        return '品级或套装待核'
    subs = disc['substats']
    if any(s['upgrades'] != base for s in subs):
        return '强化档数与零级盘不符'
    if (not subs or (disc['rarity'] == 'S' and len(subs) < 3)
            or any(not STATS.get(s['key'], (None, None))[1] for s in subs) or not checked_values(disc, base)):
        return '词条数值未读全'
    return ''


def stock_changes(root, previous, remaining, counts, by_fp, base):
    """Describe inventory differences without adding any disc to the native batch."""
    missing = remaining - counts
    labels = {}
    if missing:
        preview = read(root/'preview.json', {})
        if preview.get('inventory') == previous['inventory']:
            labels = {e['fp']:e for e in preview.get('discs', []) if e['fp'] in missing}
    candidates = {e['fp']:e for e in previous['entries']}
    changes = []
    for fp, count in missing.items():
        entry = labels.get(fp) or candidates.get(fp, {})
        changes.append(dict(fp=fp, count=count, kind='missing', after='清单内数量减少' if fp in candidates else '清单外少盘',
                            **{k:entry[k] for k in ('set', 'slot', 'main', 'level') if k in entry}))
    shapes = {e.get('shape') for e in previous['entries']}
    if not shapes and not (previous.get('marksVerified') or previous.get('existingOnly')):
        shapes.add(None)  # Older empty receipts don't identify a completed inventory check.
    additions = counts - remaining
    verified = not missing and all(n >= 0 for n in remaining.values())
    for fp, count in additions.items():
        disc = by_fp[fp][0]
        reason = addition_reason(disc, base, count != 1 or fp in previous['beforeCounts'], shapes)
        if reason:
            verified = False
        changes.append(dict(fp=fp, set=disc['setKey'], slot=disc['slotKey'], main=disc['mainStatKey'],
                            level=disc['level'], count=count, kind='extra', after=reason or '本次多出'))
    return changes, additions.total() if verified else None


def retire_departed_marks(root, receipt, surviving_shapes=()):
    path = root / 'markers.json'
    history = read(path, {})
    from .marks import filed_key
    retired = False
    for disc in receipt['entries']:
        entry = history.get(filed_key(history, disc['fp'], disc.get('uid')), {})
        if disc.get('uid'):
            if entry.get('uid') and entry['uid'] != disc['uid']:
                continue
            if not entry.get('uid') and (disc.get('beforeMultiplicity') != 1 or disc['shape'] in surviving_shapes):
                continue
        if (disc['after'] == '已不在库存' and entry.get('state') in ('marked', 'already-discarded')
                and (entry.get('time', 0) <= receipt['started'] or entry.get('batch') == receipt['batch'])):
            entry.update(previousState=entry['state'], state='absent-after-rescan',
                         observedAt=receipt['observedAt'], batch=receipt['batch'])
            retired = True
    if retired:
        save(path, history)


def reconcile_uids(root, receipt, fresh):
    """Audit a native batch using the next export of the same account's bound file."""
    native = receipt.get('independentNative')
    stamp = fresh.get('exportWrittenNs')
    baseline = receipt.get('exportWrittenNs')
    if (not native or not root.name.isdecimal() or int(root.name) != receipt.get('account')
            or native.get('account') != receipt['account'] or fresh.get('source') not in ('OhMyZZZ CN', 'zzz-drive-exporter')
            or not fresh.get('exportFile') or not receipt.get('exportFile') or Path(fresh['exportFile']) != Path(receipt['exportFile'])
            or type(stamp) is not int or type(baseline) is not int or baseline <= 0
            or stamp <= max(baseline, int(native['updated'] * 1_000_000_000)) or stamp > time_ns()):
        return
    game = fresh['source'] == 'OhMyZZZ CN'
    discs, _ = inventory(fresh, preview_only=not game)
    old = receipt['beforeUids']
    current = {d['id']:d for d in discs}
    if not game and old.keys().isdisjoint(current):
        return
    # A live scan can clarify the first post-run export's marks only while it
    # still describes the very same physical inventory.
    observation = digest({uid:uid_item(disc) for uid, disc in current.items()})
    if receipt.get('firstUidObservation') and (not game or receipt['firstUidObservation'] != observation):
        return
    batch = {entry['uid'] for entry in receipt['entries']}
    protected = set(receipt.get('protectedUids', ())) | set(receipt.get('reviewUids', ())) | set(receipt.get('unfinishedUids', ()))
    gone = old.keys() - current.keys()
    added = current.keys() - old.keys()
    uninspected = set(receipt.get('uninspectedUids', ()))
    issues = bool(gone - batch - uninspected or receipt.get('unreadMarks') or receipt.get('unresolvedGrades'))
    issues |= bool((gone | batch) & protected)
    issues |= len(old) != receipt['beforeTotal'] or not batch <= old.keys() or len(batch) != len(receipt['entries'])
    changes = []
    for uid in sorted(gone - batch):
        cached = uid in uninspected and uid not in protected
        after = '受保护盘离库' if uid in protected else '旧盘已离库' if cached else '清单外少盘'
        changes.append(dict(old[uid], uid=uid, kind='missing', after=after, issue=not cached))
    for uid in sorted(added):
        changes.append(dict(uid_item(current[uid]), uid=uid, kind='extra', after='新入库', issue=False))
    for uid in sorted(old.keys() & current.keys()):
        previous, item = old[uid], uid_item(current[uid])
        if previous == item:
            continue
        grew = (item['level'] > previous['level'] and all(item[k] == previous[k] for k in ('set', 'slot', 'main', 'rarity'))
                and all(item['rolls'].get(k, 0) >= v for k, v in previous['rolls'].items()))
        issues |= not grew
        changes.append(dict(item, uid=uid, kind='changed', issue=not grew,
                            after=f"强化 +{previous['level']} → +{item['level']}" if grew else '同编号属性变化待核'))
    states = Counter()
    for entry in receipt['entries']:
        disc = current.get(entry['uid'])
        if disc is None:
            state = '已不在库存'
        elif not game:
            state = '仍在仓库'
        elif disc.get('markState') == 'unmarked' and entry['source'] not in GRADE_SOURCES:
            state = '在库且未标弃置'
        else:
            state = '仍在仓库'
        entry['after'] = state
        states[state] += 1
        issues |= state == '仍在仓库' or entry['source'] == '弃置标记待核'
    all_gone = bool(batch) and batch <= gone
    checked_run = native['status'] == 1 and (bool(batch) or receipt.get('existingOnly') or receipt.get('marksVerified'))
    resolved = not issues and (checked_run or all_gone)
    if not game and states['仍在仓库']:
        receipt['firstUidObservation'] = observation
    else:
        receipt.pop('firstUidObservation', None)
    receipt.update(status='reconciled' if resolved else 'needs_review', observedAt=time(), afterInventory=digest(fresh),
                   afterTotal=len(current), observations=dict(states), stockChanges=changes, newDiscs=len(added),
                   resolution='已按驱动盘编号核对' if resolved else '请核对这批驱动盘的去向')
    if resolved:
        retire_departed_marks(root, receipt, {disc_shape(disc) for disc in discs})
    record(root, receipt)


def reconcile(root, fresh):
    previous = read(root/'dismantle-result.json', {})
    if not needs_review(previous):
        return
    if previous.get('independentNative') and previous.get('afterInventory') and not previous.get('firstUidObservation'):
        # Keep the first observation after the independent run. A later manual
        # cleanup cannot prove what the earlier native task selected.
        return
    if 'beforeUids' in previous:
        reconcile_uids(root, previous, fresh)
        return
    discs, counts = inventory(fresh)
    previous.update(observedAt=time(), afterInventory=digest(fresh), afterTotal=len(discs))
    if not previous.get('entries') and not previous.get('independentNative'):
        # v0.1.2 only saved a native result. Its scope cannot be inferred.
        previous.setdefault('batch', uuid4().hex)
        previous.update(status='legacy_unverifiable', resolution='旧版未保存逐盘清单，请人工核对')
        record(root, previous)
        return
    by_fp = defaultdict(list)
    for disc in discs:
        by_fp[fingerprint(disc)].append(disc)
    states = Counter()
    for entry in previous['entries']:
        fp = entry['fp']
        if counts[fp] > 1 or entry['beforeMultiplicity'] != 1:
            state = '重复属性待核'
        elif not counts[fp]:
            state = '已不在库存'
        else:
            mark = by_fp[fp][0].get('markState')
            state = {'marked':'仍标弃置','unmarked':'在库且未标弃置'}.get(mark,'标记待核')
            if state == '在库且未标弃置' and entry['source'] in GRADE_SOURCES:
                state = '仍在低品级范围'
        entry['after'] = state
        states[state] += 1
    previous.setdefault('nativeStatus', previous['status'])
    resolved = (not (set(states) - {'已不在库存', '在库且未标弃置'})
                and previous['beforeTotal'] - len(discs) == states['已不在库存'])
    native = previous.get('independentNative')
    if native:
        expected = previous.get('beforeCounts')
        remaining = Counter(expected or {})
        for entry in previous['entries']:
            if entry['after'] == '已不在库存':
                remaining[entry['fp']] -= 1
        all_gone = bool(previous['entries']) and states['已不在库存'] == len(previous['entries'])
        new_count = None
        if expected is not None and sum(expected.values()) == previous['beforeTotal']:
            previous['stockChanges'], new_count = stock_changes(root, previous, remaining, counts, by_fp, roll_base(fresh))
        # With arrivals, the old batch must be completely absent. For snapshots with
        # no arrivals retain the established success/unchanged-mark reconciliation.
        exact_result = resolved and native['status'] == 1 and new_count == 0
        empty_checked = (not previous['entries'] and native['status'] == 1 and new_count is not None
                         and (previous.get('marksVerified') or previous.get('existingOnly')))
        uncertain_marks = previous.get('unreadMarks') or any(e['source'] == '弃置标记待核' for e in previous['entries'])
        resolved = (not uncertain_marks and previous.get('unresolvedGrades') == 0
                    and (exact_result or empty_checked or (all_gone and new_count is not None)))
        if resolved and new_count:
            previous['newDiscs'] = new_count
    previous.update(status='reconciled' if resolved else 'needs_review', observations=dict(states),
                    resolution='已核对库存差额和现存标记' if resolved else '确认结果待核，本批不会自动重试')
    if native:
        result = {0:'记录已重置，缺少结束结果', 1:'回执成功', 2:'回执失败', 3:'只有开始记录，缺少结束结果'}
        stock = ('本批全部离库，其余盘已对上' if all_gone else '前后库存已对上') if resolved else '库存变化待核'
        if previous.get('newDiscs'):
            stock += f"，另有 {previous['newDiscs']} 张新盘入库"
        previous['resolution'] = '内置任务'+result[native['status']]+' · '+stock
        if resolved:
            retire_departed_marks(root, previous)
    record(root, previous)


def close_reviewed(root, batch, after_inventory):
    from .maintenance import exclusive
    with exclusive(root.parent/'_maintenance'):
        receipt = read(root/'dismantle-result.json', {})
        if (not batch or not after_inventory or not needs_review(receipt) or receipt.get('batch') != batch
                or receipt.get('afterInventory') != after_inventory
                or (not receipt.get('independentNative') and digest(read(root/'inventory.json')) != after_inventory)):
            raise ValueError('请先用本账号的新扫描对账，再核对这批记录')
        record(root, dict(receipt, status='reviewed', reviewedAt=time(), resolution='玩家已核对，按下轮实况重新规划'))
