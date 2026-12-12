from pathlib import Path
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils import os_utils
from zzz_od.application.zzz_application import ZApplication
from .drive_disc_manager_const import APP_ID, APP_NAME
from .scanner_ocr.adapter import wiki_path
from .service import lineup_report_current, preview, rule_snapshot
from .store import InventoryUnavailable, account_folder, import_inventory, read
from .manual_equip import MANUAL_GROUP, SCAN_GROUP, SelectionChanged, checked_scan, manual_request, verify_selection


def daily_read_preview(app, pinned):
    from .recent_discs import daily_read
    wiki = wiki_path()
    count = daily_read(app, pinned, wiki)
    report = None
    if pinned[0].get('inventorySource') == 'cn_export' and (app.root/'cn-inventory.json').is_file():
        report = preview(app.root, wiki, snapshot=pinned, triage_only=True, daily=True)
    return count, report


class ManagerApp(ZApplication):
    def __init__(self,ctx,instance_idx,group_id):
        self.account = instance_idx
        self.group = group_id
        self.root = account_folder(ctx, instance_idx)
        super().__init__(ctx,APP_ID,op_name=APP_NAME,need_check_game_win=False)
        if group_id in (MANUAL_GROUP, SCAN_GROUP):
            self.run_record = None
        # Set when a confirmed material shortage ended a group run with only upgrades left.
        self.materials_pending = False

    def _update_record_after_stop(self, result):
        if result.success and self.materials_pending and self.run_record is not None:
            # Neither done nor failed: a same-day rerun of the group runs this guard again before
            # the native task, and nothing reads the shortage as a failure that reruns the group.
            self.run_record.update_status(self.run_record.STATUS_WAIT)
            return
        super()._update_record_after_stop(result)

    @operation_node(name='驱动盘管理', is_start_node=True, screenshot_before_round=False)
    def manage(self):
        from .maintenance import Deferred, exclusive
        try:
            with exclusive(self.root.parent/'_maintenance'):
                run = self.ctx.run_context
                if (self.group != 'one_dragon' or run.current_app_id != APP_ID
                        or getattr(run.current_application, 'app_id', None) != 'one_dragon'):
                    return self.manage_inventory()
                from time import time_ns
                from .telegram_receipt import send_production_receipt

                invoked_ns = time_ns()
                try:
                    return self.manage_inventory()
                finally:
                    try:
                        send_production_receipt(self, invoked_ns)
                    except Exception as exc:
                        from one_dragon.utils.log_utils import log
                        log.warning(f'Telegram 整理回执生成失败（{type(exc).__name__}）')
        except Deferred as exc:
            return self.round_fail(str(exc))
        except Exception as exc:
            if self.group in (MANUAL_GROUP, SCAN_GROUP):
                return self.round_fail(str(exc))
            raise

    def manage_inventory(self):
        from .salvage_audit import ProtectedDismantle

        try:
            if self.ctx.current_instance_idx != self.account:
                return self.round_fail('当前账号已改变')
            request = None
            scan_only = self.group == SCAN_GROUP
            interactive = self.group in (MANUAL_GROUP, SCAN_GROUP)
            if interactive:
                request, guard = manual_request(self.account, self.group)
                interruption = None
                def check_session():
                    nonlocal interruption
                    if interruption:
                        raise ValueError(interruption)
                    try:
                        if self.ctx.current_instance_idx != self.account or not self.ctx.run_context.is_context_running:
                            raise ValueError('操作已停止或当前账号已变化')
                        guard()
                    except Exception as exc:
                        interruption = str(exc) or '游戏状态已变化'
                        raise
                self.guard_game = check_session
                self.guard_game()
            from .reader_region import align_source
            align_source(self.ctx, self.root)
            pinned = rule_snapshot(self.root, refresh=not interactive)
            cfg = pinned[0]
            current_requested = scan_only and request.get('currentInventory')
            def guard_window():
                if (self.ctx.current_instance_idx != self.account or not self.ctx.run_context.is_context_running
                        or not self.ctx.controller.game_win.is_win_active):
                    raise ValueError('任务已停止、账号或游戏窗口已变化')
            if not interactive and cfg['inventorySource'] == 'cn_export' and cfg['run_scanner'] and cfg['autoFullReview']:
                # An interrupted whole-warehouse review continues first, whether or not its conflict still shows.
                from .full_review import pending
                unfinished = pending(self.root)
                if unfinished:
                    from .full_review import scan_conflict
                    from .scanner_data import open_scanner
                    from .scanner_ocr.adapter import scanner_status
                    ready, reason = scanner_status(self.ctx, self.account)
                    if not ready:
                        return self.round_fail(reason)
                    scanner = open_scanner(self.ctx, self.account)
                    total = scan_conflict(self.root, scanner, guard_window, reason=unfinished)
                    return self.round_fail(f'{unfinished} · 已完成全仓复核 {total} 张，保留上次国服库存')
            weekly = False
            if not interactive and cfg['inventorySource'] == 'cn_export' and cfg['run_scanner']:
                from .cn_reader import current_status, saved
                candidate, reason = current_status(self.root)
                inventory = read(self.root/'cn-inventory.json', {})
                if inventory:
                    from .incremental_marks import activate_weekly
                    activate_weekly(self.root, inventory, pinned, wiki_path())
                saved_login = inventory.get('verifiedLogin')
                if candidate is not None or saved_login:
                    from time import time
                    from .frequency import calibrated_logins, calibration_request, network_week

                    offset = self.ctx.game_account_config.game_refresh_hour_offset
                    week = network_week(time(), offset)
                    logins = calibrated_logins(self.root, week)
                    requested = calibration_request(self.root)
                    periodic = len(logins) < cfg['networkWeeklyLimit']
                    due = periodic or bool(cfg['networkWeeklyLimit'] and requested)
                    already_counted = (saved_login and str(candidate) == inventory.get('exportFile')
                                       and saved_login['login'] in logins)
                    run = saved(self.root) if due and candidate is not None else {}
                    this_week = run and network_week(run['started'], offset) == week
                    due_for_run = this_week and (periodic or run['started'] >= requested)
                    if due_for_run and run.get('automatic') and not already_counted and not reason:
                        from time import monotonic, sleep

                        deadline = monotonic() + 60
                        while not candidate.is_file() and monotonic() < deadline:
                            if self.ctx.current_instance_idx != self.account or not self.ctx.run_context.is_context_running:
                                raise ValueError('任务已停止或账号已切换')
                            sleep(.5)
                            path, reason = current_status(self.root)
                            if path != candidate or reason:
                                break
                        if not reason and not candidate.is_file():
                            reason = '等待本轮登录库存超时'
                    weekly = bool(due and candidate and not reason and candidate.is_file()
                                  and due_for_run and not already_counted)
                    ocr_only = not (cfg['applyMarkers'] or cfg['autoUpgrade'])
                    if not weekly and not ocr_only and saved_login:
                        from .incremental_marks import daily_ranked
                        from .task_order import following_native, skip_following_native
                        try:
                            return daily_ranked(self, inventory, pinned, wiki_path())
                        except Exception as exc:
                            if following_native(self.ctx, self.account, self.group) and not skip_following_native(self.group):
                                self.ctx.run_context.stop_running()
                            from .cn_export import InventoryConflict
                            if isinstance(exc, InventoryConflict) and cfg['networkWeeklyLimit']:
                                from .frequency import request_calibration
                                request_calibration(self.root)
                                raise ValueError(f'{exc} · 已安排下次登录校准国服库存') from exc
                            raise
                    if not weekly and ocr_only:
                        count, report = daily_read_preview(self, pinned)
                        status = (reason or '等待本周登录库存，请先打开读取器再登录') if due else '日常增量读取'
                        pending = f" · 增量 OCR 待网络校准 {report['dailyOcrCount']} 张" if report and report.get('dailyOcrCount') else ''
                        return self.round_success(f'{status} · 已读最近 {count} 张盘{pending}')
            if current_requested or weekly:
                if cfg['inventorySource'] != 'cn_export':
                    return self.round_fail('读取方式已切换，请重新读取')
                from .cn_export import InventoryConflict, refresh
                from .cn_reader import current_status
                from .scanner_data import open_scanner
                from .scanner_ocr.adapter import scanner_status
                from .warehouse import enter_warehouse

                path, reason = current_status(self.root)
                if reason or path is None or not path.is_file():
                    return self.round_fail(reason or '尚未收到本轮完整登录库存')
                ready, reason = scanner_status(self.ctx, self.account)
                if not ready:
                    return self.round_fail(reason)
                scanner = open_scanner(self.ctx, self.account)
                def guard_current():
                    if interactive:
                        self.guard_game()
                    else:
                        guard_window()

                count = enter_warehouse(scanner, guard_current)
                from .recent_discs import verify_new_discs
                from .store import equipment_names
                wiki = wiki_path()
                dictionary = read(wiki, {})
                names = equipment_names(dictionary) | cfg.get('aliases', {})
                previous_cn = read(self.root/'cn-inventory.json', {})
                def verify_increment(before, after):
                    from .incremental_marks import weekly_binding
                    bound = weekly_binding(self, scanner, pinned, wiki, previous_cn, after, path, guard_current, names)
                    if bound is not None:
                        return bound
                    try:
                        return verify_new_discs(scanner, guard_current, before, after, names)
                    except ValueError as exc:
                        guard_current()
                        raise InventoryConflict(str(exc)) from exc

                try:
                    refresh(self.root, guard_current, path=path, game_count=count,
                            showcase_uid=cfg.get('showcaseUid', ''), wiki=dictionary, verify_new=verify_increment)
                except InventoryConflict as exc:
                    if not cfg['autoFullReview']:
                        raise
                    from .full_review import scan_conflict
                    total = scan_conflict(self.root, scanner, guard_current, reason=str(exc))
                    return self.round_fail(f'{exc} · 已完成全仓复核 {total} 张，保留上次国服库存')
                from .incremental_marks import activate_weekly
                rebound = activate_weekly(self.root, read(self.root/'cn-inventory.json'), pinned, wiki)
                if interactive or not (cfg['applyMarkers'] or cfg['autoUpgrade']):
                    preview(self.root, wiki, snapshot=pinned, triage_only=True, daily=True)
                from .frequency import record_calibration
                record_calibration(self.root, read(self.root/'cn-inventory.json')['verifiedLogin'],
                                   self.ctx.game_account_config.game_refresh_hour_offset)
                if interactive or not (cfg['applyMarkers'] or cfg['autoUpgrade']):
                    return self.round_success(f'本轮库存 {count} 张 · 预览已保存')
                if rebound:
                    from .incremental_marks import daily_ranked
                    return daily_ranked(self, read(self.root/'cn-inventory.json'), pinned, wiki)
            if self.group == MANUAL_GROUP:
                from .store import digest
                if digest(cfg) != request['configuration'] or request['rules'] != pinned[1].get('version'):
                    return self.round_fail('配队配置或规则已更新，请重新计算')
            manual_build = self.group == MANUAL_GROUP
            field = request['name'] if manual_build else None
            if field:
                from .loadout import verify_bindings
                verify_bindings(cfg, field, read(wiki_path(), {}))
            mark = not interactive and cfg.get('applyMarkers')
            upgrade = not interactive and cfg.get('autoUpgrade')
            if (mark or upgrade) and not cfg['run_scanner']:
                return self.round_fail('请开启「整理前刷新驱动仓库」再执行标记或试强化')
            source = cfg['inventorySource']
            from .upgrade import pending_trial, recover
            pending = pending_trial(self.root)
            network = source in ('cn_export', 'network')
            cn_inventory = cn_plan = network_plan = None
            guard_export = None
            recovered = None
            manual_cn = self.group == MANUAL_GROUP and source == 'cn_export'
            if manual_cn or (network and cfg['run_scanner'] and not interactive):
                def same_account():
                    if self.ctx.current_instance_idx != self.account or not self.ctx.run_context.is_context_running:
                        raise ValueError('账号已切换或任务已停止')
                try:
                    if source == 'cn_export':
                        if not weekly:
                            from .cn_export import refresh
                            refresh(self.root, same_account, showcase_uid=cfg.get('showcaseUid', ''), wiki=read(wiki_path(), {}))
                    else:
                        from .network_reader import capture
                        capture(self.root, same_account)
                except InventoryUnavailable as exc:
                    if interactive or pending:
                        raise
                    return self.recent_when_waiting(pinned, exc)
                if mark or field or upgrade:
                    if source == 'network':
                        from .network_reader import inventory_guard
                        guard_export = inventory_guard(self.root)
                    if manual_cn:
                        from .owned_stock import STOCK_REVISION
                        from .store import preview_path
                        cn_inventory = read(self.root/'cn-inventory.json')
                        saved = read(preview_path(self.root, cfg), {})
                        if (not saved.get('triageOnly') and not saved.get('dailyOcrCount') and not saved.get('mysPanelProfiles')
                                and saved.get('stockRevision') == STOCK_REVISION and saved.get('fullCritPriority') and saved.get('networkPreview') and saved.get('inventory') == digest(cn_inventory)
                                and saved.get('configuration') == request['configuration'] and saved.get('rules') == request['rules']
                                and lineup_report_current(saved, cfg)):
                            cn_plan = saved
                    network_plan = cn_plan or preview(self.root, wiki_path(), snapshot=pinned, reuse_allocations=manual_cn,
                                                      triage_only=not manual_build)
                    if network_plan['issues']:
                        return self.round_fail('配装待复核 · '+' / '.join(network_plan['issues']))
                    if source == 'cn_export':
                        if cn_inventory is None:
                            cn_inventory = read(self.root/'cn-inventory.json')
                        cn_plan = network_plan
                        from .incremental_marks import check_file
                        guard_export = lambda: check_file(cn_inventory)
            scanner = None
            if interactive or (cfg['run_scanner'] and (not network or mark or field or upgrade)):
                from time import time
                from .scanner_data import open_scanner
                from .scanner_ocr.adapter import scanner_status, scans_discs
                ready, reason = scanner_status(self.ctx, self.account)
                if not ready:
                    return self.round_fail(reason)
                scanner = open_scanner(self.ctx, self.account, 'one_dragon' if interactive else self.group)
                if not scans_discs(scanner):
                    return self.round_fail('请在仓库扫描器中启用驱动盘')
                if field and cn_plan is not None and not mark and not pending:
                    from .equip_targets import equip_cn_targets
                    from .store import equipment_names
                    wiki = wiki_path()
                    names = equipment_names(read(wiki, {})) | cfg.get('aliases', {})
                    return equip_cn_targets(self, scanner, cfg, cn_plan, cn_inventory, field, names, wiki, request)
                if (mark or upgrade) and cn_plan is not None:
                    from .incremental_marks import daily
                    from .cn_export import InventoryConflict
                    from .task_order import following_native
                    native_next = following_native(self.ctx, self.account, self.group)
                    def stop_before_dismantle():
                        if native_next and self.ctx.run_context.is_context_running:
                            self.ctx.run_context.stop_running()
                    try:
                        delta = daily(self, scanner, cn_inventory, cn_plan, pinned, wiki_path(), field)
                    except InventoryConflict as exc:
                        try:
                            if not cfg['autoFullReview']:
                                raise
                            from .full_review import scan_conflict
                            def guard_conflict():
                                guard_window()
                                if guard_export:
                                    guard_export()
                            total = scan_conflict(self.root, scanner, guard_conflict, reason=str(exc))
                            return self.round_fail(f'{exc} · 已完成全仓复核 {total} 张，保留上次国服库存')
                        finally:
                            stop_before_dismantle()
                    except InventoryUnavailable as exc:
                        stop_before_dismantle()
                        if native_next or pending:
                            raise
                        return self.recent_when_waiting(pinned, exc)
                    except Exception:
                        stop_before_dismantle()
                        raise
                    if delta is not None:
                        if not delta.is_success:
                            stop_before_dismantle()
                        return delta
                    stop_before_dismantle()
                    return self.round_fail('国服库存的逐盘整理需先核对上次操作回执')
                scan_started = time()
                exports = Path(os_utils.get_work_dir())/'.debug/inventory_exports'
                before = {p:p.stat().st_mtime_ns for p in exports.glob('inventory_*.json')}
                needs_uid = (pending and pending.get('uid')) or ((mark or field or upgrade) and
                            any(str(key).startswith('cn-uid/') for key in cfg['pins']))
                if cn_inventory is None and needs_uid:
                    from .cn_export import FILE, refresh
                    def current_account():
                        if self.ctx.current_instance_idx != self.account or not self.ctx.run_context.is_context_running:
                            raise ValueError('账号已切换或任务已停止')
                    refresh(self.root, current_account, showcase_uid=cfg.get('showcaseUid', ''), wiki=read(wiki_path(), {}))
                    cn_inventory = read(self.root/FILE)
                    from .incremental_marks import check_file
                    prior_guard = guard_export
                    def guard_export():
                        if prior_guard:
                            prior_guard()
                        check_file(cn_inventory)
                from .scan_marks import capture_marks
                from .scanner_ocr.adapter import native_scan, readings
                def guard_scan_cell():
                    if interactive:
                        self.guard_game()
                    if (self.ctx.current_instance_idx != self.account or not self.ctx.run_context.is_context_running or
                            not self.ctx.controller.game_win.is_win_active):
                        raise ValueError('补读盘位时账号或游戏窗口已变化')
                try:
                    with capture_marks(scanner, self.root, guard_scan_cell) as text_cache:
                        if interactive:
                            result = checked_scan(scanner, self.guard_game)
                        elif source == 'cn_export' and cn_inventory is not None:
                            from .warehouse import scan_with_export_count
                            def guard_cn_scan():
                                guard_scan_cell()
                                guard_export()
                            result = scan_with_export_count(scanner, len(cn_inventory['discs']), guard_cn_scan)
                        else:
                            result = native_scan(scanner)
                    if self.ctx.current_instance_idx != self.account:
                        return self.round_fail('当前账号已改变')
                    if not result.success:
                        raise ValueError(getattr(result, 'status', None) or '扫描中断')
                    if interactive:
                        self.guard_game()
                except InventoryUnavailable as exc:
                    if pending or interactive:
                        raise
                    return self.recent_when_waiting(pinned, exc)
                except Exception:
                    if self.ctx.current_instance_idx == self.account:
                        from .scan_observations import save_interrupted_scan
                        save_interrupted_scan(self.root, scanner, scan_started)
                    raise
                fresh = [p for p in exports.glob('inventory_*.json') if before.get(p)!=p.stat().st_mtime_ns]
                if len(fresh)!=1:
                    return self.round_fail('本轮扫描文件无法唯一识别')
                from .marks import reconcile_scan
                from .salvage_audit import native_run, observe_native, reconcile
                native = native_run(Path(os_utils.get_work_dir()), self.account)
                observe_native(self.root, self.account, native, scan_started)
                from .store import equipment_names
                names = equipment_names(read(wiki_path(), {}))
                names.update(cfg.get('aliases', {}))
                import_inventory(self.root, fresh[0], readings=readings(scanner), cn_export=cn_inventory, names=names)
                if text_cache is not None:
                    text_cache.finish()
                snapshot = read(self.root/'inventory.json')
                if pending:
                    if guard_export:
                        guard_export()
                    recovered = recover(self.root, pending, snapshot)
                    observe_native(self.root, self.account, native, scan_started)
                reconcile(self.root,snapshot)
                reconcile_scan(self.root, snapshot, names)
                if recovered and network_plan is not None:
                    from .service import round_fifteen
                    network_plan = preview(self.root, wiki_path(), snapshot=pinned,
                                           expected_inventory=network_plan['inventory'], triage_only=not manual_build,
                                           fifteen_at_start=round_fifteen(cn_plan) if cn_plan is not None else None)
                    if cn_plan is not None:
                        cn_plan = network_plan
                # The host advances to the next task even if planning or marking fails.
                if not interactive:
                    from .dismantle import note_existing_marks
                    note_existing_marks(self, snapshot, scan_started)
            if (mark or upgrade) and cn_plan is not None:
                from .service import reassign_discards
                cn_plan = reassign_discards(self.root, wiki_path(), pinned, cn_plan, snapshot)
            from .store import snapshot_path
            if scanner is None and not snapshot_path(self.root, cfg).is_file():
                return self.round_fail('请先在仓库页读取库存')
            report = preview(self.root,wiki_path(),snapshot=pinned, verified_game=scanner is not None, cn_plan=cn_plan,
                             field=field, triage_only=not manual_build,
                             network_plan=network_plan if source == 'network' else None)
            if scan_only:
                resumed = f' · 复用 {text_cache.reused} 次词条识别' if text_cache and text_cache.reused else ''
                return self.round_success(f"已扫描 {len(snapshot['discs'])} 张驱动盘{resumed} · 预览已保存")
            if mark:
                from .salvage_audit import needs_review
                if needs_review(read(self.root/'dismantle-result.json', {})):
                    return self.round_fail('请先到「设置 → 库存记录」核对上次的盘')
            if self.group == MANUAL_GROUP:
                self.guard_game()
                try:
                    verify_selection(request, cfg, report, snapshot, names=names)
                except SelectionChanged as change:
                    return self.round_fail(str(change), data=dict(confirmed=request, revised=change.current, targets=change.targets))
            elif report['issues']:
                return self.round_fail('配装待复核 · '+' / '.join(report['issues']))
            if field and scanner is None:
                return self.round_fail('应用出场方案需要本轮重新扫描')
            messages = [recovered] if recovered else []
            if mark:
                from .live import Marker
                from .dismantle import handoff
                marker = Marker(self, scanner, report, readings=readings(scanner))
                if guard_export:
                    marker.guard_export = guard_export
                    guard_export()
                marker.batch = handoff(self, report)
                observed = marker.run()
                if marker.batch:
                    if guard_export:
                        guard_export()
                    handoff(self, report, observed, batch=marker.batch, confirmed_locks=marker.confirmed_locks)
                messages.append('标记完成')
            if field:
                from .loadout import apply_loadout
                from .equip_ui import EquipUI
                receipt = apply_loadout(self.root,cfg,report,snapshot,EquipUI(self,scanner,wiki_path()),name=field,names=names)
                messages.append(f"{receipt['profile']} · 已复读 {len(receipt['verified'])} 个号位")
            if mark and cn_plan is not None:
                from .incremental_marks import checkpoint
                checkpoint(self.root, cn_inventory, cn_plan, snapshot, report, marker)
            if upgrade and not recovered:
                from .upgrade import run_trials
                messages.append(run_trials(self, scanner, report, snapshot, cfg, names,
                                           network_plan=cn_plan or network_plan, guard_export=guard_export))
            if weekly:
                messages.insert(0, f'本周国服校准 · 库存 {count} 张')
            return self.round_success(' / '.join(messages) if messages else '预览 · '+str(report['counts']))
        except ProtectedDismantle as exc:
            self.ctx.run_context.stop_running()
            return self.round_fail(str(exc))
        except (KeyError,ValueError,OSError,TypeError) as exc:
            return self.round_fail(str(exc))

    def recent_when_waiting(self, pinned, reason):
        try:
            count, report = daily_read_preview(self, pinned)
        except (ValueError, OSError) as read_error:
            return self.round_fail(f'{reason} · {read_error}')
        pending = f" · 增量 OCR 待网络校准 {report['dailyOcrCount']} 张" if report and report.get('dailyOcrCount') else ''
        return self.round_fail(f'{reason} · 已记录当前筛选下最近的 {count} 张盘，库存更新后继续整理{pending}')
