"""Preview the scope of the account's independently enabled native dismantler."""
from pathlib import Path
from one_dragon.utils import os_utils
from .store import config, digest, read, save
from .salvage_audit import (ProtectedDismantle, native_block_reason, native_run, needs_review,
                            prepare_batch, prepare_single_pass_batch, uid_control_state, uid_item)
from .task_order import following_native, skip_following_native


def handoff(app, report, observed=None, *, batch=None, snapshot=None, confirmed_locks=None):
    upcoming = following_native(app.ctx, app.account, app.group)
    if upcoming is None:
        if batch is not None:
            raise ValueError('标记期间拆解任务有变化，请核对本轮清单')
        return None
    native, day = upcoming
    if app.ctx.current_instance_idx != app.account or not app.ctx.run_context.is_context_running:
        raise ValueError('账号或运行状态变化，请下次从新扫描继续')
    if digest(config(app.root)) != report['configuration']:
        raise ValueError('拆解前配置已变化，需按新配置重新预览')
    previous = read(app.root/'dismantle-result.json', {})
    if needs_review(previous):
        raise ValueError('请先到「库存记录」核对上次的盘')
    if snapshot is None:
        snapshot = read(app.root/'inventory.json')
    receipt = prepare_batch(snapshot, report, observed or {}, native.dismantle_level,
                            include_marked=native.dismantle_abandon, before_marking=observed is None,
                            confirmed_locks=confirmed_locks)
    native_state = native_run(Path(os_utils.get_work_dir()), app.account)
    if batch is not None:
        initial = read(app.root/'dismantle-preview.json')
        if (initial['batch'] != batch or initial['nativeAtPreview'] != native_state or initial.get('nativeDay') != day
                or any(initial[k] != receipt[k] for k in ('inventory', 'configuration', 'selector', 'nativeGrade'))):
            raise ValueError('标记期间拆解任务或筛选条件有变化，请重新扫描')
        receipt.update(batch=batch, started=initial['started'], marksVerified=True)
    receipt.update(account=app.account, nativeAtPreview=native_state, nativeDay=day)
    # Native selection exposes button matches only. Its failure edges can still
    # proceed to confirm. Keep the independent host task out of this invocation.
    save(app.root/'dismantle-preview.json', receipt)
    return receipt['batch']


def note_existing_marks(app, snapshot, scan_started):
    """Record what the next native task can select, even if automatic marking is off."""
    next_task = following_native(app.ctx, app.account, app.group)
    if not next_task or needs_review(read(app.root/'dismantle-result.json', {})):
        return
    native, day = next_task
    state = native_run(Path(os_utils.get_work_dir()), app.account)
    if state and state['updated'] > scan_started:
        return
    if app.ctx.current_instance_idx != app.account or not app.ctx.run_context.is_context_running:
        return
    report = dict(inventory=digest(snapshot), configuration=digest(config(app.root)))
    receipt = prepare_batch(snapshot, report, {}, native.dismantle_level,
                            include_marked=native.dismantle_abandon, existing_only=True)
    receipt.update(account=app.account, nativeDay=day, nativeAtPreview=state)
    save(app.root/'dismantle-preview.json', receipt)


def start_single_pass(app, report, snapshot, *, protected_uids, review_uids):
    try:
        return _start_single_pass(app, report, snapshot, protected_uids=protected_uids, review_uids=review_uids)
    except BaseException:
        # The orchestration starts its per-disc try/failure path after this call returns.
        app.ctx.run_context.stop_running()
        raise


def _start_single_pass(app, report, snapshot, *, protected_uids, review_uids):
    """Open a UID-scoped handoff without delaying this round's reversible per-disc work.

    A blocked token is still returned when the native all-marked selector could take a
    protected disc. finalize_single_pass is the hard boundary before the host advances.
    """
    protected_uids, review_uids = set(protected_uids), set(review_uids)
    upcoming = following_native(app.ctx, app.account, app.group)
    if upcoming is None:
        return dict(batch=None, account=app.account, inventory=report['inventory'],
                    configuration=report['configuration'], protectedUids=sorted(protected_uids),
                    reviewUids=sorted(review_uids), nativePending=False, nativeAllowed=False,
                    _snapshot=snapshot, _report=report)
    if app.ctx.current_instance_idx != app.account or not app.ctx.run_context.is_context_running:
        raise ValueError('账号或运行状态变化，请下次从新扫描继续')
    if digest(config(app.root)) != report['configuration']:
        raise ValueError('拆解前配置已变化，需按新配置重新预览')
    if needs_review(read(app.root/'dismantle-result.json', {})):
        raise ValueError('请先到「库存记录」核对上次的盘')
    native, day = upcoming
    receipt = prepare_single_pass_batch(
        snapshot, dict(report, inventory=digest(snapshot)), {}, native.dismantle_level,
        protected_uids=protected_uids, review_uids=review_uids,
        include_marked=native.dismantle_abandon, before_marking=True, enforce_native=False)
    receipt.update(account=app.account, nativeAtPreview=native_run(Path(os_utils.get_work_dir()), app.account),
                   nativeDay=day, nativePending=True, singlePass=True)
    receipt['operationInventory'] = report['inventory']
    save(app.root/'dismantle-preview.json', receipt)
    # The working CN view is not published as inventory.json. Keep it only in this in-memory token.
    receipt.update(_snapshot=snapshot, _report=report)
    return receipt


def _merged_final_snapshot(handoff, final_discs, unfinished_uids, protected_uids, review_uids):
    snapshot = handoff['_snapshot']
    original = {disc['id']:disc for disc in snapshot['discs']}
    final = {}
    for disc in final_discs:
        uid = disc['id']
        if uid not in original or uid in final:
            raise ValueError('最终盘面包含库存外或重复 UID，已阻止原生拆解')
        final[uid] = disc
    if final.keys() & unfinished_uids:
        raise ValueError('同一 UID 同时声明完成和未完成，已阻止原生拆解')
    for uid in protected_uids | review_uids:
        if uid not in final:
            continue
        before, after = original[uid], final[uid]
        known_mark_changed = before.get('markState') in ('marked', 'unmarked') and after.get('markState') != before['markState']
        if (uid_item(before) != uid_item(after) or before.get('lock') != after.get('lock') or known_mark_changed
                or (before.get('location') or '') != (after.get('location') or '')):
            raise ProtectedDismantle(f'只读或待复核 UID {uid} 的执行前后状态发生变化，已阻止原生拆解')
    merged = dict(snapshot, discs=[final.get(disc['id'], disc) for disc in snapshot['discs']])
    audit = snapshot.get('audit') or {}
    if audit.get('incremental') is True:
        verified = set(audit.get('verifiedUids', ())) | final.keys()
        merged['audit'] = dict(audit, verifiedUids=sorted(verified))
    return merged, original


def _block_host(app, handoff, reason):
    handoff['nativeAllowed'] = False
    handoff['nativeBlockReason'] = reason
    path = app.root/'dismantle-preview.json'
    current = read(path, {})
    if current.get('batch') and current.get('batch') == handoff.get('batch'):
        current.update(nativeAllowed=False, handoffBlocked=True, nativeBlockReason=reason)
        current.setdefault('manualSelection', dict(
            mode='按UID人工逐张选择', uids=current.get('nativeScopeUids', []),
            excludedUids=sorted(set(current.get('protectedUids', ())) | set(current.get('reviewUids', ()))
                                | set(current.get('unfinishedUids', ()))),
            instruction='保持原生拆解停止；人工只选 uids 白名单，逐张核对当前位置，不得全选已弃置或按品级全选'))
        save(path, current)
    if handoff.get('nativePending'):
        # GroupApplication observes this stop before dispatching the following native app.
        app.ctx.run_context.stop_running()


def _closing_receipt(app, handoff, final_discs, unfinished_uids, protected_uids, review_uids, deferred_uids=frozenset()):
    """Check the run still owns the handoff and build the UID-scoped native receipt over the final discs."""
    if protected_uids != set(handoff['protectedUids']) or not set(handoff['reviewUids']) <= review_uids:
        raise ValueError('执行期间保护或待复核集合被缩减，已阻止原生拆解')
    if app.ctx.current_instance_idx != app.account:
        raise ValueError('账号已切换，已阻止原生拆解')
    if digest(config(app.root)) != handoff['configuration']:
        raise ValueError('拆解前配置已变化，已阻止原生拆解')
    if needs_review(read(app.root/'dismantle-result.json', {})):
        raise ValueError('上次拆解记录尚未核对，已阻止原生拆解')
    upcoming = following_native(app.ctx, app.account, app.group)
    if upcoming is None:
        raise ValueError('执行期间原生拆解任务或运行状态变化，已阻止原生拆解')
    native, day = upcoming
    native_state = native_run(Path(os_utils.get_work_dir()), app.account)
    initial = read(app.root/'dismantle-preview.json', {})
    if (initial.get('batch') != handoff.get('batch') or initial.get('inventory') != handoff.get('inventory')
            or initial.get('nativeAtPreview') != native_state or initial.get('nativeDay') != day
            or native_state != handoff.get('nativeAtPreview') or day != handoff.get('nativeDay')):
        raise ValueError('执行期间拆解任务、库存或原生记录变化，已阻止原生拆解')
    snapshot, original = _merged_final_snapshot(handoff, final_discs, unfinished_uids,
                                                protected_uids, set(handoff['reviewUids']))
    report = dict(handoff['_report'], inventory=digest(snapshot))
    # A deferred UID keeps its verified controls but still waits for a tier: it is never in the native scope.
    receipt = prepare_single_pass_batch(
        snapshot, report, {}, native.dismantle_level, protected_uids=protected_uids, review_uids=review_uids,
        unfinished_uids=unfinished_uids | deferred_uids, include_marked=native.dismantle_abandon, enforce_native=False)
    after_review = receipt.pop('reviewStateBefore')
    receipt.update(batch=handoff['batch'], started=handoff['started'], account=app.account,
                   nativeAtPreview=handoff['nativeAtPreview'], nativeDay=day, nativePending=True, singlePass=True,
                   operationInventory=handoff['operationInventory'], executionInventory=receipt['inventory'],
                   reviewStateBefore={uid:handoff.get('reviewStateBefore', {}).get(uid) or uid_control_state(original[uid])
                                      for uid in sorted(review_uids)}, reviewStateAfter=after_review)
    if deferred_uids:
        receipt['deferredUids'] = sorted(deferred_uids)
    if snapshot.get('ocrBaseInventory'):
        receipt['ocrBaseInventory'] = snapshot['ocrBaseInventory']
    return receipt


def _manual_selection(receipt, excluded):
    receipt['manualSelection'] = dict(
        mode='按UID人工逐张选择', uids=receipt['nativeScopeUids'], excludedUids=sorted(excluded),
        instruction='保持原生拆解停止；人工只选 uids 白名单，逐张核对当前位置，不得全选已弃置或按品级全选')


def _skip_empty(app, receipt):
    """Skip this group execution's native task when its quick selection can take nothing.

    The native app then has nothing to confirm and can end as a failed task. An unread cached
    mark could still be selected, so only a fully resolved empty scope counts.
    """
    if receipt['entries'] or receipt.get('uninspectedUids') or not skip_following_native(app.group):
        return False
    receipt.update(nativeAllowed=False, handoffBlocked=False, marksVerified=True, nativeSkipped=True,
                   nativeBlockReason='本轮没有可交给内置拆解的盘')
    save(app.root/'dismantle-preview.json', receipt)
    return True


def _daily_scope_reason(receipt):
    if not receipt.get('ocrBaseInventory'):
        return ''
    if (receipt.get('uninspectedUids') or receipt.get('unreadMarks') or receipt.get('unresolvedGrades')
            or len(receipt['nativeScopeUids']) > 300):
        return '日常增量库存的拆解范围未逐张核实或超过单批上限'
    return ''


def _skip_blocked(app, receipt, reason, excluded):
    receipt.update(nativeAllowed=False, handoffBlocked=True, marksVerified=True, nativeSkipped=True,
                   nativeBlockReason=reason)
    _manual_selection(receipt, excluded)
    save(app.root/'dismantle-preview.json', receipt)
    if not skip_following_native(app.group):
        raise ProtectedDismantle('无法只跳过本次内置拆解：' + reason, receipt=receipt)


def finalize_single_pass(app, handoff, final_discs, *, unfinished_uids=(), protected_uids=(), review_uids=(),
                         failure=None):
    """Close the per-disc round, always stopping the host before an unsafe native run.

    If failure is supplied, the same exception object is re-raised after the host stop.
    """
    if not handoff.get('nativePending'):
        if failure is not None:
            raise failure
        if unfinished_uids:
            raise ValueError('仍有未完成 UID：' + ','.join(sorted(unfinished_uids)))
        return None
    try:
        protected_uids, review_uids, unfinished_uids = set(protected_uids), set(review_uids), set(unfinished_uids)
        receipt = _closing_receipt(app, handoff, final_discs, unfinished_uids, protected_uids, review_uids)
        block_reason = native_block_reason(receipt)
        if unfinished_uids:
            block_reason = '有未完成 UID（' + ','.join(sorted(unfinished_uids)) + '），已阻止后续原生拆解' + (
                '；' + block_reason if block_reason else '')
        if failure is not None:
            block_reason = '逐盘处理失败：' + str(failure) + ('；' + block_reason if block_reason else '')
        if receipt.get('ocrBaseInventory') and not failure and not unfinished_uids:
            reason = block_reason or _daily_scope_reason(receipt)
            if reason:
                _skip_blocked(app, receipt, reason, protected_uids | review_uids)
                return None
        if block_reason:
            receipt.update(nativeAllowed=False, handoffBlocked=True, marksVerified=False, nativeBlockReason=block_reason)
            _manual_selection(receipt, protected_uids | review_uids | unfinished_uids)
            save(app.root/'dismantle-preview.json', receipt)
            if failure is not None:
                raise failure
            raise ProtectedDismantle(block_reason, receipt=receipt)
        if _skip_empty(app, receipt):
            return None
        receipt.update(nativeAllowed=True, handoffBlocked=False, marksVerified=True)
        save(app.root/'dismantle-preview.json', receipt)
        return receipt['batch']
    except BaseException as exc:
        _block_host(app, handoff, str(exc))
        if failure is not None and exc is not failure:
            raise failure
        raise


def finish_deferred(app, handoff, final_discs, *, deferred_uids, protected_uids, review_uids):
    """Close a round whose only remaining work is tiers the held materials cannot buy.

    final_discs holds every completed UID plus the verified current state of each deferred UID.
    Returns ('handoff', '') when the native selection provably excludes every deferred, protected
    and review UID; ('empty', '') or ('skipped', reason) when only this group execution's native
    task was skipped because it could take nothing or could take a disc outside the scope;
    ('absent', '') when no native task follows in this group run. Any check that cannot be completed
    stops the host before the native task, exactly as finalize_single_pass does.
    """
    if not handoff.get('nativePending'):
        return 'absent', ''
    try:
        protected_uids, review_uids, deferred_uids = set(protected_uids), set(review_uids), set(deferred_uids)
        receipt = _closing_receipt(app, handoff, final_discs, set(), protected_uids, review_uids, deferred_uids)
        reason = native_block_reason(receipt) or _daily_scope_reason(receipt)
        if not reason:
            if _skip_empty(app, receipt):
                return 'empty', ''
            receipt.update(nativeAllowed=True, handoffBlocked=False, marksVerified=True)
            save(app.root/'dismantle-preview.json', receipt)
            return 'handoff', ''
        reason = '缺料延后时' + reason
        _skip_blocked(app, receipt, reason, protected_uids | review_uids | deferred_uids)
        return 'skipped', reason
    except BaseException as exc:
        _block_host(app, handoff, str(exc))
        raise
