"""Drive the embedded scan button into the real manager with one local fixture disc."""
import argparse
import os
import sys
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as Obj
from unittest.mock import patch


def check_full_review(tmp):
    """A whole-warehouse review keeps equal-looking discs at their own places and never clicks the bottom row
    before the last screen, which in game scrolls the list on its own."""
    from unittest.mock import Mock
    from drive_disc_manager.disc_probe import SelectionUnconfirmed
    from one_dragon.base.geometry.point import Point
    from drive_disc_manager.full_review import scan_conflict
    from drive_disc_manager.store import fingerprint, read, save

    total = 49
    last_start = ((total-1)//9 - 3)*9
    # Neighbouring pairs are identical discs; levels keep the rows apart for the overlap check.
    discs = [dict(setKey="Dawn'sBloom", slotKey='4', rarity='S', level=i//2 % 15, mainStatKey='anomProf',
                  substats=[dict(key=k, upgrades=1) for k in ('def_', 'hp_', 'pen')],
                  observedValues=dict(main=dict(anomProf=23), subs={'def_':4.8, 'hp_':3, 'pen':9}),
                  markState='unknown', lockState='locked' if i == 3 else 'unknown', ownerState='bag', location='')
             for i in range(total)]
    grid = Mock()
    points = [[Point(167+135*c, 319+174*r) for c in range(9)] for r in range(4)]
    grid._detect_points.return_value = [p for row in points for p in row]
    grid._resolve_grid.return_value = points, ''
    scanner = Obj(ctx=Obj(ocr=None), drive_disk_scanner=grid, _ensure_screen_areas=lambda: None,
                  screenshot=lambda: Obj(shape=(1080, 1920, 3)))
    position, selected = 0, None
    missed = []

    def scroll(delta, _center):
        nonlocal position
        position = 0 if delta < 0 else min(position + 9*delta, last_start)

    def click(point):
        nonlocal selected
        row, col = (point.y-275)//174, (point.x-167)//135
        if row == 3 and position < last_start:
            raise AssertionError('bottom row clicked before the last screen')
        if row == 0 and position:
            raise AssertionError('top edge clicked after the first screen')
        if position and col == 2 and not missed:
            missed.append((point.x, point.y, selected))
            return True
        selected = position + row*9 + col
        return True

    def read_card(*_, target, confirm, require_controls):
        assert not confirm and not require_controls
        if missed and missed[-1] == (target.x, target.y, selected):
            raise SelectionUnconfirmed('selection stayed on the previous card')
        return dict(discs[selected], fingerprint=fingerprint(discs[selected]))

    grid.ctx.controller.scroll.side_effect = scroll
    grid.ctx.controller.click.side_effect = click
    root = tmp/'review'/'1'
    cn = {'discs': ['previous'], 'exportFile': str(tmp/'gone.json')}
    save(root/'cn-inventory.json', cn)
    with (patch('drive_disc_manager.full_review.enter_warehouse', return_value=total),
          patch('drive_disc_manager.recent_discs.guarded_grid', return_value=nullcontext(grid)),
          patch('drive_disc_manager.recent_discs.newest_first', return_value=True),
          patch('drive_disc_manager.recent_discs.warehouse_header', return_value=('驱动仓库', total)),
          patch('drive_disc_manager.recent_discs.scroll_thumb', side_effect=lambda _: (1, 4+position, 5, 22)),
          patch('drive_disc_manager.recent_discs.viewport_stamp', side_effect=lambda _, col, thumb=None: (position, col)),
          patch('drive_disc_manager.recent_discs.read_selected', side_effect=read_card),
          patch('drive_disc_manager.recent_discs.sleep')):
        assert scan_conflict(root, scanner, lambda: None) == total
    assert missed
    assert sum((call.args[0].x, call.args[0].y) == missed[0][:2] for call in
               grid.ctx.controller.click.call_args_list) == 4
    saved = read(root/'inventory.json')['discs']
    assert [d['id'] for d in saved] == [f'zzz_disc_{p}' for p in range(1, total+1)]
    assert [d['level'] for d in saved] == [d['level'] for d in discs] and 'fingerprint' not in saved[0]
    assert [d['lock'] for d in saved[:5]] == [False, False, False, True, False]
    order = read(root/'acquisition-scan.json')
    assert (order['status'], order['total'], order['ordered']) == ('complete', total, total)
    assert order['rows']['1']['orderNumber'] == total and order['rows'][str(total)]['level'] == discs[-1]['level']
    assert read(root/'cn-inventory.json') == cn


def smoke(home, tmp):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src'), str(home/'plugins')]
    from PySide6.QtWidgets import QApplication
    from one_dragon.utils import os_utils
    from drive_disc_manager.manager_app import ManagerApp
    from drive_disc_manager.manual_equip import SCAN_GROUP
    from drive_disc_manager.settings import ManagerInterface
    from drive_disc_manager.store import config, read, save

    app = QApplication([])
    os_utils.set_work_dir(str(tmp))
    root = tmp/'accounts'/'1'
    cfg = dict(config(root), run_scanner=True, applyMarkers=True, fieldProfile='日常出场')
    save(root/'config.json', cfg)
    disc = dict(id='1', setKey='SwingJazz', slotKey='4', mainStatKey='def_', rarity='S', level=0,
                substats=[dict(key=s, upgrades=0) for s in ('pen', 'hp', 'atk')],
                lockState='unlocked', markState='unmarked', lock=False, trash=False)
    snapshot = dict(format='ZOD', version=1, dbVersion=2, characters=[], wengines=[], discs=[disc],
                    audit=dict(game_total=1, exported=1, delta=0))
    scanner = Obj(config=Obj(scan_drive_disk=True), ocr_worker=Obj(scanned_discs=[disc]), _open_export=None)
    run = Obj(is_context_stop=True, is_context_running=False, is_app_registered=lambda _:True,
              get_config=lambda *_:scanner.config, get_application=lambda *_:scanner)
    ctx = Obj(current_instance_idx=1, get_plugin_data_dir=lambda _:root.parent, ready_for_application=True,
              run_context=run, controller=Obj(game_win=Obj(active=lambda:None)))
    check_full_review(tmp)
    manager = Obj(group=SCAN_GROUP, ctx=ctx, account=1, root=root, round_success=lambda msg:msg,
                  round_fail=lambda msg:(_ for _ in ()).throw(AssertionError(msg)))
    started, release = Event(), Event()
    def checked(stub, guard):
        assert stub is scanner
        guard()
        started.set()
        assert release.wait(5)
        save(tmp/'.debug/inventory_exports/inventory_demo.json', snapshot)
        return Obj(success=True)
    def launch(app_id, account, group):
        assert group == SCAN_GROUP and account == 1
        run.is_context_stop, run.is_context_running = False, True
        try:
            assert '已扫描 1 张' in ManagerApp.manage_inventory(manager)
        finally:
            run.is_context_stop, run.is_context_running = True, False
        return Obj(app_id=app_id, instance_idx=account, group_id=group, finish_reason=Obj(value='COMPLETED'))
    run.run_application = launch
    widget = ManagerInterface(ctx)
    # A past unresolved batch must still allow the read-only scan required to review it.
    from drive_disc_manager.store import digest
    outstanding = dict(batch='single-fixture', status='needs_review', afterInventory=digest(snapshot),
                       independentNative=dict(account=1, updated=1, status=3))
    save(root/'dismantle-result.json', outstanding)
    widget.on_interface_shown()
    with ExitStack() as stack:
        for name, value in [('drive_disc_manager.disc_probe.interactive_slot', lambda:nullcontext((3, lambda:None))),
                            ('drive_disc_manager.disc_probe.game_guard', lambda *_:(lambda:None, 1)),
                            ('drive_disc_manager.scan_marks.capture_marks', lambda *_:nullcontext()),
                            ('drive_disc_manager.manager_app.checked_scan', checked)]:
            stack.enter_context(patch(name, value))
        forbidden = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            'drive_disc_manager.loadout.apply_loadout', 'drive_disc_manager.dismantle.handoff', 'drive_disc_manager.live.Marker')]
        widget.scan_button.click()
        assert started.wait(3) and not widget.scan_button.isEnabled()
        release.set()
        deadline = monotonic()+5
        while widget.preview_job is not None and monotonic() < deadline:
            app.processEvents()
            sleep(.01)
        assert widget.preview_job is None and widget.scan_button.isEnabled(), widget.preview_note.text()
        assert widget.preview_note.text() == '' and len(widget.rows) == 1
        for action in forbidden:
            action.assert_not_called()
    assert read(root/'inventory.json') == snapshot and config(root) == cfg
    # Reuse the same one-disc warehouse via the daily entry. No new mark can
    # reach the game until the displayed batch has been reviewed.
    manager.group = 'one_dragon'
    manager.round_fail = lambda reason:('failed', reason)
    run.is_context_stop, run.is_context_running = False, True
    scanner.execute = lambda: (save(tmp/'.debug/inventory_exports/inventory_daily.json', snapshot) or Obj(success=True))
    save(root/'config.json', dict(cfg, auto_sync=False, fieldProfile=''))
    with patch('drive_disc_manager.scan_marks.capture_marks', lambda *_:nullcontext()), \
         patch('drive_disc_manager.live.Marker') as marker:
        status, reason = ManagerApp.manage_inventory(manager)
        assert status == 'failed' and '库存记录' in reason
        marker.assert_not_called()
    assert read(root/'dismantle-result.json') == outstanding
    # An interrupted one-disc read supplies observations even without a native export.
    # A stale partial in the shared export directory must never supply this account's rows.
    original = (root/'inventory.json').read_bytes()
    save(tmp/'.debug/inventory_exports/inventory_partial_old.json', dict(snapshot, discs=[dict(disc, level=8)]))
    scanner._disc_game_total = 3
    scanner.ocr_worker.scanned_agents = [{'key':'Soldier11'}]
    def interrupted():
        raise ValueError('人工结束')
    scanner.execute = interrupted
    with patch('drive_disc_manager.scan_marks.capture_marks', lambda *_:nullcontext()):
        assert ManagerApp.manage_inventory(manager) == ('failed', '人工结束')
        record = read(root/'scan-observations.json')
        assert record['total'] == 3 and record['rows'] == [disc]
        assert 'Soldier11' in read(root/'owned-agents.json')
        def switched():
            ctx.current_instance_idx = 2
            return Obj(success=False, status='扫描结束')
        scanner.execute = switched
        assert ManagerApp.manage_inventory(manager) == ('failed','当前账号已改变')
        assert record == read(root/'scan-observations.json') and (root/'inventory.json').read_bytes() == original
    ctx.current_instance_idx = 1
    scanner.execute = lambda: (save(tmp/'.debug/inventory_exports/inventory_daily.json', snapshot) or Obj(success=True))
    from drive_disc_manager.salvage_audit import close_reviewed, needs_review
    close_reviewed(root, outstanding['batch'], outstanding['afterInventory'])
    assert not needs_review(read(root/'dismantle-result.json'))
    # Fresh account, ordinary task-list entry. Use cached sample rules to stay offline.
    from time import time
    fresh = root.parent / '2'
    manager.account = ctx.current_instance_idx = 2
    manager.root = fresh
    save(fresh/'rules.json', dict(updated=time(), fields={}, version='fixture'))
    assert not (fresh/'config.json').exists()
    with patch('drive_disc_manager.scan_marks.capture_marks', lambda *_:nullcontext()), \
         patch('drive_disc_manager.live.Marker') as marker, \
         patch('drive_disc_manager.loadout.apply_loadout') as equip, \
         patch('drive_disc_manager.dismantle.handoff') as dismantle:
        assert '预览' in ManagerApp.manage_inventory(manager)
        assert len(read(fresh/'preview.json')['discs']) == 1
        for action in (marker, equip, dismantle):
            action.assert_not_called()
    # Daily sorting writes the completed marks without applying the saved team.
    from drive_disc_manager.store import fingerprint
    fp = fingerprint(disc)
    save(fresh/'config.json', dict(config(fresh), auto_sync=False, applyMarkers=True, fieldProfile='出场'))
    native = Obj(dismantle_level='A及以下', dismantle_abandon=True)
    group = Obj(app_list=[Obj(app_id='drive_disc_manager', enabled=True), Obj(app_id='drive_disc_dismantle', enabled=True)])
    ctx.app_group_manager = Obj(get_one_dragon_group_config=lambda account:group)
    run.current_application = Obj(app_id='one_dragon')
    run.current_app_id, run.current_group_id = 'drive_disc_manager', 'one_dragon'
    record = Obj(run_status_under_now=0, STATUS_SUCCESS=1, get_current_dt=lambda:'20261126')
    run.get_run_record = lambda **_:record
    run.get_config = lambda app_id,*_:native if app_id == 'drive_disc_dismantle' else scanner.config
    def observed_mark():
        initial = read(fresh/'dismantle-preview.json')
        assert 'markCandidates' in initial and not initial['entries']
        return {fp:'marked'}
    with (patch('drive_disc_manager.scan_marks.capture_marks', lambda *_:nullcontext()),
          patch('drive_disc_manager.live.Marker') as marker, patch('drive_disc_manager.loadout.verify_bindings'),
          patch('drive_disc_manager.equip_ui.EquipUI'), patch('drive_disc_manager.loadout.apply_loadout') as equip):
        marker.return_value.run.side_effect = observed_mark
        marker.return_value.confirmed_locks = {fp:False}
        outcome = ManagerApp.manage_inventory(manager)
        assert '标记完成' in outcome, outcome
        equip.assert_not_called()
        receipt = read(fresh/'dismantle-preview.json')
        assert receipt['account'] == 2 and receipt['batch'] == marker.return_value.batch
        assert receipt['marksVerified'] and 'markCandidates' not in receipt and [e['fp'] for e in receipt['entries']] == [fp]

    # Ordinary daily run with markers off. The host's already marked disc is the only candidate.
    from drive_disc_manager.salvage_audit import observe_native, reconcile
    snapshot['discs'][0].update(markState='marked', trash=True, observedGrade='S', ownerState='bag')
    save(fresh/'config.json', dict(config(fresh), auto_sync=False, applyMarkers=False, fieldProfile=''))
    with (patch('drive_disc_manager.scan_marks.capture_marks', lambda *_:nullcontext()),
          patch('drive_disc_manager.live.Marker') as marker):
        assert '预览' in ManagerApp.manage_inventory(manager)
        marker.assert_not_called()
    receipt = read(fresh/'dismantle-preview.json')
    assert receipt.get('existingOnly') and receipt['nativeDay'] == '20261126'
    assert [(e['fp'], e['source']) for e in receipt['entries']] == [(fp, '游戏原有弃置')]
    assert not receipt.get('markCandidates')
    stamp = receipt['started'] + 1
    native_result = dict(account=2, status=1, updated=stamp, day='20261126')
    observe_native(fresh, 2, dict(native_result, day='20261127'), stamp+1)
    assert not (fresh/'dismantle-result.json').exists()
    observe_native(fresh, 2, native_result, stamp+1)
    reconcile(fresh, dict(snapshot, discs=[], audit=dict(game_total=0, exported=0, delta=0)))
    result = read(fresh/'dismantle-result.json')
    assert result['status'] == 'reconciled' and result['observations'] == {'已不在库存':1}
    from drive_disc_manager.task_order import following_native
    record.run_status_under_now = 1
    assert following_native(ctx, 2, 'one_dragon') is None
    record.run_status_under_now = 0
    group.app_list.reverse()
    assert following_native(ctx, 2, 'one_dragon') is None
    # Read the same disc as a manually locked piece, with the native all-grade filter.
    from drive_disc_manager.salvage_audit import prepare_batch
    scan = dict(snapshot, discs=[dict(disc, lock=True, lockState='locked', markState='unmarked', trash=False)])
    intent = dict(inventory=digest(scan), configuration='fixture')
    empty = prepare_batch(scan, intent, {}, 'S及以下', existing_only=True)
    assert not empty['entries'] and not empty['unreadMarks']
    save(fresh/'dismantle-preview.json', dict(empty, started=stamp+2, account=2, nativeDay='20261126'))
    observe_native(fresh, 2, dict(native_result, updated=stamp+3), stamp+4)
    reconcile(fresh, dict(scan, discs=[], audit=dict(game_total=0, exported=0, delta=0)))
    assert read(fresh/'dismantle-result.json')['stockChanges'][0]['after'] == '清单外少盘'
    assert read(fresh/'dismantle-result.json')['status'] == 'needs_review'
    # Replay two identical pieces from a completed traversal that an earlier
    # counter could not separate. Recalculate from the ordinary warehouse button.
    from drive_disc_manager.store import import_inventory
    recovery = root.parent/'3'
    ctx.current_instance_idx = 3
    first = dict(disc, observedGrade='S', ownerState='bag', markState='unmarked', trash=False,
                 mainStatKey='def_', level=0, scanCell=(0, 2),
                 substats=[dict(key=k, upgrades=1) for k in ('pen','hp','atk')],
                 observedValues=dict(main={'def_':12}, subs={'pen':9,'hp':112,'atk':19}))
    second = dict(first, id='2', scanCell=(1, 7))
    source = tmp/'recount_input.json'
    save(source, dict(snapshot, source='Zenless Optimizer', discs=[first], audit=dict(game_total=2, exported=1, delta=-1)))
    with patch('drive_disc_manager.scan_copies.with_copies', side_effect=lambda z, _:z):
        try:
            import_inventory(recovery, source, readings=[first, second])
        except ValueError as exc:
            assert '游戏内 2，导出 1' in str(exc)
        else:
            raise AssertionError('incomplete warehouse accepted')
    evidence = read(recovery/'scan-observations.json')
    assert len(evidence['recount']['readings']) == 2 and not (recovery/'inventory.json').exists()
    widget.on_interface_shown()
    assert widget.calculate_buttons[0].isEnabled()
    with patch('drive_disc_manager.manual_equip.run_scan_preview', side_effect=AssertionError('unexpected game scan')):
        widget.calculate_buttons[0].click()
        end = monotonic() + 8
        while widget.preview_job is not None and monotonic() < end:
            app.processEvents()
            sleep(.01)
    recovered = read(recovery/'inventory.json')
    assert recovered['observedAt'] == evidence['at'] and recovered['audit']['delta'] == 0
    assert len(widget.rows) == 2 and all(row['ambiguous'] for row in widget.rows)
    widget.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--home', type=Path, required=True)
    with TemporaryDirectory() as tmp:
        smoke(parser.parse_args().home.resolve(), Path(tmp))
    print('PASS one-disc scan, existing mark audit and off-list loss in a temporary account')
