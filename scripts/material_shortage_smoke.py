"""A confirmed plating shortage in a ranked CN round: controls continue, tiers wait, refill resumes. No game input."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import time_ns
from types import SimpleNamespace as NS
from unittest.mock import patch

host = Path(sys.argv[1])
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(host/'src'), str(host/'plugins')]
from drive_disc_manager import incremental_marks as delta
from drive_disc_manager.cn_export import SOURCE, normalize_disc
from drive_disc_manager.disc_order import FILE as ORDER
from drive_disc_manager.live import Marker
from drive_disc_manager.owned_stock import STOCK_REVISION
from drive_disc_manager.store import config, digest, fingerprint, read, save
from drive_disc_manager.trial_history import RECEIPT
from drive_disc_manager.upgrade_ui import MaterialShortage

# rank: uid, plan. 201/203/204 wait for a tier; 202/205 are discards; 203 already carries its lock.
PLAN = {'201':('trial', False), '202':('discard', False), '203':('trial', True), '204':('trial', False), '205':('discard', False)}
THIRD = dict(zip(PLAN, ('def', 'hp_', 'pen', 'crit_dmg_', 'anomProf')))


def disc(uid, level, subs, lock, trash=False):
    d = normalize_disc(dict(id=uid, setKey='SoulRock', rarity='S', slotKey='1', mainStatKey='hp', level=level,
                            substats=subs, location='', lock=lock, trash=trash, markKnown=True))
    return dict(d, lockState='locked' if lock else 'unlocked')


class Account:
    def __init__(self, root, review_marked=False):
        self.root = root
        raw = root/'fixture.json'
        save(raw, {})
        self.cfg = dict(config(root), applyMarkers=True, autoUpgrade=True, includeOwned=False)
        save(root/'config.json', self.cfg)
        rules = dict(version='fixture')
        save(root/'rules.json', rules)
        discs, rows = [], []
        for uid, (kind, locked) in PLAN.items():
            d = disc(uid, 0, [dict(key='atk_', upgrades=1), dict(key='crit_', upgrades=1), dict(key=THIRD[uid], upgrades=1)], locked)
            row = dict(id=uid, exportUid=uid, set=d['setKey'], slot='1', main='hp', level=0, fp=fingerprint(d),
                       observedValues=d['observedValues'], rolls={s['key']:s['upgrades'] for s in d['substats']},
                       decision='保留', reasons=['试强化'], review=[], ambiguous=False, marked=False,
                       scannedLock=d['lockState'], managedSpareLock=False, ownerState='unknown', location='',
                       upgrade=dict(target=3))
            if kind == 'discard':
                row.update(decision='弃置候选', reasons=[], upgrade=None)
            if review_marked and uid == '202':
                # An old discard mark awaiting review: the native "select all discarded" would take it.
                d = disc(uid, 0, d['substats'], False, trash=True)
                row.update(decision='待复核', reasons=[], upgrade=None, review=['旧弃置待核'], marked=True, fp=fingerprint(d),
                           observedValues=d['observedValues'])
            discs.append(d)
            rows.append(row)
        self.inventory = dict(format='ZOD', version=1, dbVersion=2, source=SOURCE, networkPreview=True, characters=[],
                              wengines=[], exportFile=str(raw), exportWrittenNs=raw.stat().st_mtime_ns, discs=discs)
        save(root/'cn-inventory.json', self.inventory)
        save(root/ORDER, dict(live={uid:dict(number=i+1) for i, uid in enumerate(PLAN)}, source=str(raw),
                              stamp=self.inventory['exportWrittenNs'], bound='都和网络库存对上了'))
        self.report = dict(discs=rows, issues=[], rules=rules['version'], configuration=digest(self.cfg), ownedStock=True,
                           stockRevision=STOCK_REVISION, inventory=digest(self.inventory), networkPreview=True)
        self.app = NS(root=root, account=1, group='one_dragon', round_success=lambda m:('ok', m), round_fail=lambda m:('fail', m),
                      ctx=NS(current_instance_idx=1, ocr=None, run_context=NS(is_context_running=True),
                             controller=NS(game_win=NS(is_win_active=True))))
        self.physical = {d['id']:dict(d, ownerState='bag', observedGrade='S') for d in discs}
        self.events, self.closes, self.selected = [], [], None
        self.materials, self.ocr, self.legacy, self.next = 0, False, False, {}
        self.interrupt_uid = None

    def run(self, real_handoff=False):
        import copy
        account = self

        @contextmanager
        def reader(scanner, total, guard, names):
            def locate(uid, rank, expected, **kwargs):
                guard()
                account.events.append(('read', uid))
                if uid == account.interrupt_uid:
                    account.interrupt_uid = None
                    raise ValueError('游戏窗口已失去焦点')
                account.selected = uid
                d = dict(account.physical[uid], exportUid=uid)
                return d, d
            locate.after_upgrade = lambda disc, inventory: None
            locate.timing = {}
            yield locate

        class UI:
            chain = True
            def __init__(self, *args, **kwargs):
                pass
            def finish(self):
                d = dict(account.physical[account.selected], readbackSource='warehouse', controlsSource='warehouse')
                for key in ('id', 'exportUid', 'exportSet'):
                    d.pop(key, None)
                return d

        def execute(root, ui, row, before, snapshot, cfg, names, batch=None, **kwargs):
            uid, target = before['exportUid'], row['upgrade']['target']
            account.events.append(('preview', uid))
            message = f"镀剂仅够升到 +{before['level']}，未达到下一档 +{target}，本档未扣料"
            if account.ocr:
                raise ValueError('没读清升级前后的等级')
            if account.materials < 1:
                # The build before this change raised the same text as an ordinary error.
                raise ValueError(message) if account.legacy else MaterialShortage(message)
            receipt = dict(status='pending', uid=uid, before=before, target=target, label=uid, note='', previousMatches=[],
                           managedBefore=row.get('managedSpareLock', False), exportFile=snapshot['exportFile'],
                           exportWrittenNs=snapshot['exportWrittenNs'], submittedNs=time_ns())
            save(root/RECEIPT, receipt)
            account.materials -= 1
            account.events.append(('spend', uid))
            p = account.physical[uid]
            subs = copy.deepcopy(p['substats'])
            if len(subs) == 4:
                subs[0]['upgrades'] += 1
            else:
                subs.append(dict(key='atk', upgrades=1))
            account.physical[uid] = dict(disc(uid, target, subs, p['lock'], p['trash']), ownerState='bag', observedGrade='S')
            save(root/RECEIPT, dict(receipt, status='verified', after=dict(account.physical[uid], exportUid=uid),
                                    nextUpgrade=account.next.pop(uid, None)))

        def change(marker, mode, detail, state, spare=False, **receipt):
            fp = detail[0]
            uid = marker.rows[fp]['exportUid']
            account.events.append((mode, uid))
            d = account.physical[uid]
            if mode in ('lock', 'release'):
                d.update(lock=mode == 'lock', lockState='locked' if mode == 'lock' else 'unlocked')
            else:
                d.update(trash=mode == 'mark', markState='marked' if mode == 'mark' else 'unmarked')
            marker.rows[fp]['marked'] = d['markState'] == 'marked'
            marker.remember(fp, state, spare=spare, action=mode, result=dict(lock=d['lockState'], mark=d['markState']), **receipt)

        def detail(marker):
            d = account.physical[next(iter(marker.rows.values()))['exportUid']]
            return fingerprint(d), d['lockState'], d['markState'], False

        def finish(app, token, final, *, unfinished_uids=(), failure=None, **kwargs):
            account.closes.append((sorted(unfinished_uids), type(failure).__name__ if failure else None))
            if failure is not None:
                raise failure

        patches = [('task_order.marker_conflict', lambda *a:''), ('uid_reposition.uid_reader', reader),
                   ('current_actions.UpgradeUI', UI), ('current_actions.execute', execute)]
        patches += ([('dismantle.native_run', lambda *a:None)] if real_handoff else
                    [('dismantle.start_single_pass', lambda *a, **k:{}), ('dismantle.finalize_single_pass', finish)])
        with ExitStack() as stack:
            for name, value in patches:
                stack.enter_context(patch('drive_disc_manager.'+name, value))
            stack.enter_context(patch.object(Marker, 'change', change))
            stack.enter_context(patch.object(Marker, 'detail', detail))
            start = len(self.events)
            result = delta.daily(self.app, NS(drive_disk_scanner=NS(parser=None), ctx=self.app.ctx), self.inventory,
                                 copy.deepcopy(self.report), (self.cfg, read(self.root/'rules.json'), []), self.root/'wiki.json', None)
            return result, self.events[start:]

    def receipts(self):
        directory = self.root/'mark-actions'/str(read(self.root/delta.FILE)['startedNs'])
        return {p.stem[4:]:read(p) for p in directory.glob('uid-*.json')}

    def spends(self):
        return [uid for event, uid in self.events if event == 'spend']


def expect(text, call):
    try:
        call()
    except ValueError as exc:
        assert text in str(exc) and not isinstance(exc, MaterialShortage), exc
    else:
        raise AssertionError('unexpected success')


with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    (verdict, message), events = account.run()
    assert verdict == 'fail' and '3 张保留当前档位待补料' in message and '已完成 2 张' in message, message
    # The disc that hit the shortage keeps its lock; later discards are still marked; 203 is not read at all.
    assert events == [('read','201'), ('lock','201'), ('preview','201'), ('read','202'), ('mark','202'),
                      ('read','204'), ('lock','204'), ('read','205'), ('mark','205')], events
    stages = {uid:r['stage'] for uid, r in account.receipts().items()}
    assert stages == {'201':'deferred', '202':'done', '203':'deferred', '204':'deferred', '205':'done'}, stages
    progress = read(account.root/delta.INSPECT_PROGRESS)
    assert progress['stage'] == 'materials-deferred' and progress['verified'] == 2 and progress['targets'] == 5
    assert [d['uid'] for d in progress['deferredUids']] == ['201', '203', '204']
    assert read(account.root/delta.FILE)['stage'] == 'active'
    assert account.closes[-1] == (['201', '203', '204'], 'MaterialsDeferred'), 'native dismantle must stay blocked'
    assert not account.spends() and not (account.root/RECEIPT).exists()
    # Materials refilled: the same round resumes at its deferred UIDs only, one spend each.
    account.materials = 10
    (verdict, message), events = account.run()
    assert verdict == 'ok' and account.spends() == ['201', '203', '204'], (verdict, message, events)
    assert [e for e in events if e[0] == 'read'] == [('read','201'), ('read','203'), ('read','204')], events
    assert read(account.root/RECEIPT)['status'] == 'verified' and read(account.root/delta.FILE)['stage'] == 'done'
    assert all(d['level'] == 3 for uid, d in account.physical.items() if PLAN[uid][0] == 'trial')
print('PASS shortage: the shortage disc and later discards get their controls, locked trials are not re-read; refill resumes once each')

with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    account.interrupt_uid = '202'
    expect('游戏窗口已失去焦点', account.run)
    assert account.receipts()['201']['stage'] == 'deferred' and not account.spends()
    account.materials = 3
    (verdict, _), events = account.run()
    assert verdict == 'fail' and ('mark', '202') in events and ('mark', '205') in events, events
    assert not [e for e in events if e[0] in ('preview', 'spend')], events
    assert read(account.root/delta.INSPECT_PROGRESS)['stage'] == 'materials-deferred'
    (verdict, _), events = account.run()
    assert verdict == 'ok' and account.spends() == ['201', '203', '204'], events
print('PASS interrupted controls-only sweep resumes marking without spending; next invocation can consume refilled materials')

with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    account.ocr = True
    expect('没读清', account.run)
    assert account.events == [('read','201'), ('lock','201'), ('preview','201')], account.events
    assert account.receipts()['201']['stage'] == 'interrupted' and 'deferred' not in str(account.receipts())
    assert read(account.root/delta.INSPECT_PROGRESS)['stage'] == 'error' and not account.spends()
    # An OCR interruption is never taken as a shortage: the next run previews 201 again.
    account.ocr = False
    (verdict, _), events = account.run()
    assert verdict == 'fail' and events[:2] == [('read','201'), ('preview','201')], events
print('PASS an unclear preview stops as an ordinary error; only a fresh preview of the same UID opens the controls-only branch')

with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    # The older build: one verified tier 0→3, then the next tier's shortage stopped the whole round.
    account.materials, account.legacy, account.next = 1, True, {'201':dict(target=6)}
    expect('镀剂仅够升到 +3，未达到下一档 +6', account.run)
    assert account.spends() == ['201'] and account.receipts()['201']['stage'] == 'interrupted'
    account.legacy = False
    (verdict, message), events = account.run()
    # Bound to that verified spend, plan and round: no second preview, the rest proceeds controls-only.
    assert verdict == 'fail' and ('preview','201') not in events and ('read','201') not in events, events
    assert events == [('read','202'), ('mark','202'), ('read','204'), ('lock','204'), ('read','205'), ('mark','205')], events
    assert '201(#1 +3→+6)' in message and account.receipts()['201']['disc']['level'] == 3, message
    # The legacy path is used once; another short run previews 201 itself, and nothing else is read again.
    (verdict, _), events = account.run()
    assert verdict == 'fail' and events == [('read','201'), ('preview','201')], events
    account.materials = 10
    (verdict, _), events = account.run()
    assert verdict == 'ok' and account.spends() == ['201', '201', '203', '204'], account.events
    assert account.physical['201']['level'] == 6 and read(account.root/RECEIPT)['status'] == 'verified'
print('PASS an older interrupted shortage bound to its own spend and round continues once, without another preview')

with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    account.run()
    old = read(account.root/delta.FILE)
    directory = account.root/'mark-actions'/str(old['startedNs'])
    base_plan = read(directory/'plan.json')
    base_rows = {row['exportUid']:row for row in base_plan['discs']}
    receipts = account.receipts()
    # One already dismantled UID disappears and a new +15 arrives. Only the three old deferred UIDs resume.
    account.physical.pop('202')
    account.physical['301'] = dict(disc('301', 15, [dict(key='crit_', upgrades=6), dict(key='crit_dmg_', upgrades=1),
                                                      dict(key='def', upgrades=1), dict(key='pen', upgrades=1)], True),
                                   ownerState='bag', observedGrade='S')
    ordered = sorted(account.physical, key=int, reverse=True)
    ranks = {uid:rank for rank, uid in enumerate(ordered, 1)}
    raw = account.root/'after.json'
    save(raw, {})
    after = dict(account.inventory, discs=[account.physical[uid] for uid in ordered], exportFile=str(raw),
                 exportWrittenNs=raw.stat().st_mtime_ns,
                 verifiedLogin=dict(account='1', login='after-salvage', started=raw.stat().st_mtime))
    save(account.root/'cn-inventory.json', after)
    save(account.root/ORDER, dict(live={uid:dict(number=ranks[uid]) for uid in ordered}, source=str(raw),
                                  stamp=after['exportWrittenNs'], bound='都和网络库存对上了'))
    deferred = []
    for uid in sorted(('201', '203', '204'), key=ranks.__getitem__):
        row = receipts[uid].get('row') or base_rows[uid]
        current_disc = account.physical[uid]
        entry = dict(uid=uid, warehouseRank=ranks[uid], level=current_disc['level'], target=row['upgrade']['target'],
                     fingerprint=fingerprint(current_disc), observedValues=current_disc['observedValues'], row=row)
        deferred.append(entry)
    manifest = dict(account='1', startedNs=old['startedNs'], planDigest=digest(base_plan),
                    workingInventory=old['inventory'], protectedUids=[], reviewUids=[])
    from drive_disc_manager.deferred_resume import _build_plan
    planned, _ = _build_plan(base_plan, manifest, dict(batchHistory=[dict(batchId='offline-sample')]),
                             after, ranks, deferred)
    account.inventory, account.report = after, planned
    # Preparation needed no picker scan. The existing selected-UID preview sees no materials and spends nothing.
    (verdict, _), events = account.run()
    assert verdict == 'fail' and not account.spends(), events
    assert read(account.root/delta.INSPECT_PROGRESS)['stage'] == 'materials-deferred'
    account.materials = 10
    (verdict, _), events = account.run()
    expected_order = sorted(('201', '203', '204'), key=ranks.__getitem__)
    assert verdict == 'ok' and account.spends()[-3:] == expected_order, events
    assert not [event for event in events if event[1] in ('205', '301')], events
    checkpoint = read(account.root/delta.FILE)
    assert checkpoint['startedNs'] != old['startedNs']
    assert [item['warehouseRank'] for item in checkpoint['deferredResume']['deferred']] == [ranks[uid] for uid in expected_order]
    assert checkpoint['protected'] == [] and '301' in checkpoint['review'] and '205' in checkpoint['review']
print('PASS post-salvage export uses new ranks and resumes only old deferred UIDs; vanished/new discs are not re-read')


def group_run(account, *, grade='B', native_first=False):
    """Dispatch OhMyZZZ, the native dismantle and a later task through the host's own GroupApplication.run_app."""
    from one_dragon.base.operation.application.application_group_config import ApplicationGroupConfigItem
    from one_dragon.base.operation.application.group_application import GroupApplication
    from drive_disc_manager.drive_disc_manager_const import APP_ID
    from drive_disc_manager.manager_app import ManagerApp
    from drive_disc_manager.task_order import NATIVE_ID

    order = (NATIVE_ID, APP_ID, 'later') if native_first else (APP_ID, NATIVE_ID, 'later')
    saved = NS(group_id='one_dragon', app_list=[ApplicationGroupConfigItem(a, True) for a in order])
    native_record = NS(STATUS_SUCCESS=1, run_status_under_now=0, is_done=False, check_and_update_status=lambda:None,
                       get_current_dt=lambda:'20261211')
    ran, stops, statuses = [], [], []
    app = account.app
    app.run_record = NS(STATUS_WAIT=0, update_status=statuses.append)

    def manager():
        (verdict, message), _ = account.run(real_handoff=True)
        ran.append(APP_ID)
        result = NS(success=verdict == 'ok', status=message)
        ManagerApp._update_record_after_stop(app, result)
        return result

    def application(app_id, instance_idx, group_id):
        if app_id == APP_ID:
            return NS(app_id=app_id, op_name=app_id, execute=manager)
        return NS(app_id=app_id, op_name=app_id, execute=lambda:ran.append(app_id) or NS(success=True))

    run = app.ctx.run_context
    run.__dict__.update(current_application=NS(app_id='one_dragon'), current_app_id=None, current_group_id=None,
                        get_application=application, stop_running=lambda:stops.append(True),
                        get_run_record=lambda app_id, instance_idx:native_record if app_id == NATIVE_ID else None,
                        get_config=lambda *a:NS(dismantle_level=grade, dismantle_abandon=True))
    app.ctx.app_group_manager = NS(get_one_dragon_group_config=lambda account:saved, get_group_list=lambda account:[])
    host = object.__new__(GroupApplication)
    host.__dict__.update(ctx=app.ctx, _group_id='one_dragon', _group_config=saved, _current_app_idx=0, _fail_app_idx_list=[])
    while host.run_app().status != GroupApplication.STATUS_ALL_DONE:
        pass
    assert all(item.enabled for item in saved.app_list), 'the saved group configuration is never changed'
    assert tuple(item.app_id for item in saved.app_list) == order
    return ran, stops, statuses, host._fail_app_idx_list


with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    ran, stops, statuses, failed = group_run(account)
    handoff = read(account.root/'dismantle-preview.json')
    assert ran == ['drive_disc_manager', 'drive_disc_dismantle', 'later'] and not stops and not failed, (ran, stops)
    assert handoff['nativeAllowed'] and set(handoff['nativeScopeUids']) == {'202', '205'}, handoff
    assert handoff['deferredUids'] == ['201', '203', '204'] and statuses == [0], statuses
    assert read(account.root/delta.FILE)['stage'] == 'active'
    progress = read(account.root/delta.INSPECT_PROGRESS)
    assert progress['stage'] == 'materials-deferred' and progress['native'] == 'handoff'
    # A preceding task that leaves the same inventory must not change the manager's decisions.
    with TemporaryDirectory() as other:
        first = Account(Path(other)/'1')
        ran, stops, statuses, failed = group_run(first, native_first=True)
        assert ran == ['drive_disc_dismantle', 'drive_disc_manager', 'later'] and not stops and not failed
        assert statuses == [0] and first.events == account.events and first.physical == account.physical
        earlier = read(first.root/delta.INSPECT_PROGRESS)
        assert earlier['native'] == 'absent' and earlier['deferredUids'] == progress['deferredUids']
        assert not (first.root/'dismantle-preview.json').exists()
    print('PASS identical inventory yields the same actions and deferrals in either order, without a retroactive handoff')
    # An earlier verified tier can leave a UID held for review before this invocation.
    root = account.root
    checkpoint = read(root/delta.FILE)
    directory = root/'mark-actions'/str(checkpoint['startedNs'])
    uid = '201'
    current = account.physical[uid]
    subs = [*current['substats'], dict(key='pen', upgrades=1)]
    account.physical[uid] = dict(disc(uid, 3, subs, True), ownerState='bag', observedGrade='S', exportUid=uid)
    receipt = account.receipts()[uid]
    panel = account.physical[uid]
    row = dict(receipt['row'], level=3, fp=fingerprint(panel), observedValues=panel['observedValues'],
               review=['强化后待核'], qualityDecision='待复核', upgrade=None)
    save(directory/f'uid-{uid}.json', dict(receipt, disc=panel, row=row, stage='done'))
    save(root/delta.FILE, dict(checkpoint, review=[uid]))
    ran, stops, statuses, failed = group_run(account)
    handoff = read(root/'dismantle-preview.json')
    assert ran == ['drive_disc_manager', 'drive_disc_dismantle', 'later'] and not stops and not failed
    assert handoff['nativeAllowed'] and uid not in handoff['nativeScopeUids']
    assert handoff['operationInventory'] == checkpoint['inventory']
print('PASS group shortage: marks finish, the native dismantle takes only verified discards, later tasks run, the record stays open')

with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1')
    account.inventory['discs'][4] = purple = dict(account.inventory['discs'][4], rarity='A')
    account.physical['205'] = dict(account.physical['205'], rarity='A', observedGrade='A')
    account.report['discs'][4].update(fp=fingerprint(purple), review=['旧计划：品级待核'])
    account.report['inventory'] = digest(account.inventory)
    save(account.root/'cn-inventory.json', account.inventory)
    ran, stops, statuses, failed = group_run(account, grade='A及以下')
    handoff = read(account.root/'dismantle-preview.json')
    assert ran == ['drive_disc_manager', 'drive_disc_dismantle', 'later'] and not stops and not failed
    assert not any(uid == '205' for _, uid in account.events)
    assert '205' in handoff['nativeScopeUids'] and '205' not in handoff['reviewUids']
print('PASS purple disc never enters control or upgrade queue and is left to native grade selector')

with TemporaryDirectory() as tmp:
    account = Account(Path(tmp)/'1', review_marked=True)
    ran, stops, statuses, failed = group_run(account)
    handoff = read(account.root/'dismantle-preview.json')
    assert ran == ['drive_disc_manager', 'later'] and not stops and not failed, (ran, stops)
    assert handoff['nativeSkipped'] and not handoff['nativeAllowed'] and '202' in handoff['nativeBlockReason'], handoff
    assert statuses == [0] and read(account.root/delta.INSPECT_PROGRESS)['native'] == 'skipped'
    # The next group execution reads the saved configuration again and reaches the guard first.
    ran, stops, statuses, failed = group_run(account)
    assert ran == ['drive_disc_manager', 'later'] and not stops, ran
print('PASS group shortage with a selectable review disc: only this execution skips the native dismantle; later tasks run')
