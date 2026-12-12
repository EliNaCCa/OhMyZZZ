"""Replay a ranked first pass and an interrupted retry in an isolated account, without game input."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch

host = Path(sys.argv[1])
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(host/'src'), str(host/'plugins')]
from drive_disc_manager import incremental_marks as delta
from drive_disc_manager.cn_export import SOURCE, normalize_disc
from drive_disc_manager.disc_order import FILE as ORDER
from drive_disc_manager.live import Marker
from drive_disc_manager.store import config, digest, fingerprint, read, save
from drive_disc_manager.uid_reposition import UidRepositionFailed


def fixture(root):
    raw_file = root/'fixture.json'
    save(raw_file, {})
    cfg = dict(config(root), applyMarkers=True, autoUpgrade=False, includeOwned=False)
    save(root/'config.json', cfg)
    rules = dict(version='fixture')
    save(root/'rules.json', rules)
    discs, rows = [], []
    for i in range(6):
        uid = str(101+i)
        stats = [('atk_', 1), ('crit_', 1), (('def', 'hp_', 'pen', 'crit_dmg_', 'anomProf', 'def_')[i], 1)]
        if i == 3:
            stats.append(('atk', 5))
        disc = normalize_disc(dict(id=uid, setKey='SoulRock', rarity='S', slotKey='1', mainStatKey='hp',
                                   substats=[dict(key=k, upgrades=n) for k,n in stats], level=15 if i == 3 else 0,
                                   location='', lock=i == 2, trash=i in (0, 1), markKnown=True))
        row = dict(id=uid, exportUid=uid, set=disc['setKey'], slot='1', main='hp', level=disc['level'], fp=fingerprint(disc),
                   observedValues=disc['observedValues'], decision='保留', reasons=['手动保护'], review=[],
                   ambiguous=False, marked=disc['trash'], scannedLock=disc['lockState'], managedSpareLock=False)
        if i == 0:
            row.update(decision='已弃置')
        elif i == 1:
            row.update(decision='待复核', review=['用途尚待复核'], markConflict=True)
        elif i == 3:
            row.update(frozenFifteen=True)
        discs.append(disc)
        rows.append(row)
    inventory = dict(format='ZOD', version=1, dbVersion=2, source=SOURCE, networkPreview=True, characters=[], wengines=[],
                     exportFile=str(raw_file), exportWrittenNs=raw_file.stat().st_mtime_ns, discs=discs)
    save(root/'cn-inventory.json', inventory)
    ranks = {d['id']:len(discs)-i for i,d in enumerate(discs)}
    save(root/ORDER, dict(live={uid:dict(number=rank) for uid,rank in ranks.items()}, source=str(raw_file),
                          stamp=inventory['exportWrittenNs'], bound='都和网络库存对上了'))
    report = dict(discs=rows, issues=[], rules=rules['version'], configuration=digest(cfg), ownedStock=False,
                  inventory=digest(inventory), networkPreview=True)
    app = NS(root=root, account=1, group='one_dragon', ctx=NS(current_instance_idx=1, ocr=None,
             run_context=NS(is_context_running=True), controller=NS(game_win=NS(is_win_active=True))), round_success=str)
    scanner = NS(drive_disk_scanner=NS(parser=None), ctx=app.ctx)
    return app, scanner, inventory, report, (cfg, rules, []), root/'wiki.json', None


with TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    args = fixture(root)
    events, failures, blocks = [], {'105'}, []
    physical = {d['id']:dict(d, ownerState='bag', observedGrade='S', lockState='unlocked') for d in args[2]['discs']}
    @contextmanager
    def reader(scanner, total, guard, names):
        def locate(uid, rank, expected, **kwargs):
            guard()
            events.append(('read', uid))
            if uid in failures:
                raise UidRepositionFailed('选中框复读未通过')
            row = dict(physical[uid], exportUid=uid)
            return row, row
        locate.timing = {}
        yield locate
    def change(marker, mode, detail, state, **kwargs):
        uid = marker.rows[detail[0]]['exportUid']
        events.append((mode, uid))
        physical[uid].update(lock=True, lockState='locked')
    def detail(marker):
        row = next(iter(marker.rows.values()))
        d = physical[row['exportUid']]
        return fingerprint(d), d['lockState'], d['markState'], False
    def saved(path, data):
        save(path, data)
        if path.name.startswith('uid-') and data.get('stage') == 'done':
            events.append(('receipt', data['uid']))
    def start(app, report, exported, *, protected_uids, review_uids):
        blocks.append((set(protected_uids), set(review_uids)))
        return {'token':len(blocks)}
    def finish(app, token, final, *, unfinished_uids, failure=None, **kwargs):
        if failure:
            assert set(unfinished_uids) == failures and [d['id'] for d in final] == ['106']
            raise failure
    with ExitStack() as stack:
        for name, value in [('task_order.marker_conflict', lambda *a:''), ('uid_reposition.uid_reader', reader),
                            ('single_pass.save', saved), ('dismantle.start_single_pass', start),
                            ('dismantle.finalize_single_pass', finish)]:
            stack.enter_context(patch('drive_disc_manager.'+name, value))
        stack.enter_context(patch.object(Marker, 'change', change))
        stack.enter_context(patch.object(Marker, 'detail', detail))
        stack.enter_context(patch('drive_disc_manager.equip_targets.warehouse_observations', side_effect=AssertionError('traversed')))
        try:
            delta.daily(*args)
        except UidRepositionFailed:
            pass
        else:
            raise AssertionError('mismatch did not interrupt the pass')
        assert events == [('read','106'),('lock','106'),('receipt','106'),('read','105')], events
        checkpoint = read(root/delta.FILE)
        directory = root/'mark-actions'/str(checkpoint['startedNs'])
        assert read(directory/'uid-106.json')['disc']['lock']
        assert read(directory/'uid-105.json')['stage'] == 'interrupted'
        assert not delta.already_processed(root, checkpoint, args[2])
        failures.clear()
        args[0].ctx.current_instance_idx = 2
        try:
            delta.daily(*args)
        except ValueError as exc:
            assert '账号' in str(exc)
        else:
            raise AssertionError('account guard allowed a resume')
        args[0].ctx.current_instance_idx = 1
        delta.daily(*args)
        assert events[4:] == [('read','105'),('lock','105'),('receipt','105')], events
        assert blocks == [({'104'}, {'102'})]*2, blocks
        assert delta.already_processed(root, read(root/delta.FILE), args[2])
        save(root/'rules.json', dict(version='different'))
        assert not delta.already_processed(root, read(root/delta.FILE), args[2])
        (root/ORDER).unlink()
        try:
            delta.daily(*args)
        except ValueError as exc:
            assert '顺序号' in str(exc)
        else:
            raise AssertionError('missing rank silently traversed')

with TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    app, scanner, exported, planned, pinned, wiki, field = fixture(root)
    stamp = exported['exportWrittenNs']
    baseline = dict(version=2, account='1', stage='active', revision='old-plan', startedNs=stamp-3_000_000_000,
                    file=str(root/'old.json'), stamp=stamp-3_000_000_000, protected=['104'], review=['102'],
                    lineupAlgorithm='old')
    progress = dict(stage='materials-deferred', startedNs=baseline['startedNs'], pending=0, updatedNs=stamp-2_000_000_000)
    exported.update(verifiedLogin=dict(account='1', login='new', started=(stamp-1_000_000_000)/1e9),
                    discs=[d for d in exported['discs'] if d['id'] != '103'])
    planned.update(inventory=digest(exported), lineupAlgorithm='new',
                   discs=[r for r in planned['discs'] if r['id'] != '103'])
    ranks = {d['id']:len(exported['discs'])-i for i, d in enumerate(exported['discs'])}
    save(root/'cn-inventory.json', exported)
    save(root/ORDER, dict(live={uid:dict(number=rank) for uid,rank in ranks.items()}, source=exported['exportFile'],
                          stamp=stamp, bound='都和网络库存对上了'))
    save(root/delta.FILE, baseline)

    @contextmanager
    def stop_at_new_rank(scanner, total, guard, names):
        assert total == 5
        def locate(uid, rank, disc, **kwargs):
            assert (uid, rank, disc['id']) == ('106', ranks['106'], '106')
            raise UidRepositionFailed('已进入新的获得顺序')
        yield locate

    launch = lambda: delta.daily(app, scanner, exported, planned, pinned, wiki, field)
    save(root/delta.INSPECT_PROGRESS, dict(progress, pending=1))
    try:
        launch()
    except ValueError as exc:
        assert '旧轮仍需核对' in str(exc)
    else:
        raise AssertionError('refreshed login ignored unresolved work')
    assert read(root/delta.FILE) == baseline
    save(root/delta.INSPECT_PROGRESS, progress)
    with patch('drive_disc_manager.uid_reposition.uid_reader', stop_at_new_rank):
        try:
            launch()
        except UidRepositionFailed as exc:
            assert '新的获得顺序' in str(exc)
        else:
            raise AssertionError('refreshed login did not reach the new warehouse ranks')
    resumed = read(root/delta.FILE)
    assert resumed['protected'] == ['104'] and resumed['review'] == ['102']
    assert resumed['startedNs'] > stamp and 'revision' not in resumed
    print('PASS fresh login after manual removal carries protection and review and rejects unresolved operations')

print('PASS ranked normal entry: A read / A lock / durable A receipt / B read; mismatch stops, resume starts at B')
print('PASS frozen +15, held disc, unchanged lock and existing discard stay out of reads and clicks; account and rules guarded')

with TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    args = fixture(root)
    snapshots = args[2]['discs']
    # A legacy released lock is reconciled from the current UID's controls before any other target.
    prior = snapshots[4]
    save(root/'markers.json', {fingerprint(prior):dict(state='released', uid=prior['id'], values=prior['observedValues'])})
    physical = {d['id']:dict(d, ownerState='bag', observedGrade='S', lockState='unlocked') for d in snapshots}
    failures, events = set(), []
    with ExitStack() as stack:
        stack.enter_context(patch('drive_disc_manager.task_order.marker_conflict', return_value=''))
        stack.enter_context(patch('drive_disc_manager.uid_reposition.uid_reader', reader))
        stack.enter_context(patch.object(Marker, 'change', change))
        stack.enter_context(patch.object(Marker, 'detail', detail))
        delta.daily(*args)
    assert events == [('read','105'), ('read','106'), ('lock','106')], events
    assert read(root/'markers.json')[fingerprint(prior)]['state'] == 'manual-unlock'
print('PASS old released UID is reconciled at its own rank and protected from a new click')

with TemporaryDirectory() as tmp:
    from drive_disc_manager.current_actions import CurrentActions
    root = Path(tmp)/'1'
    app, scanner, inventory, report, pinned, wiki, field = fixture(root)
    cfg, rules, warnings = pinned
    cfg.update(autoUpgrade=True, applyMarkers=False)
    save(root/'config.json', cfg)
    report['configuration'] = digest(cfg)
    target = report['discs'][-1]
    target.update(upgrade=dict(target=3), reasons=['试强化'])
    levels = []
    @contextmanager
    def selected(scanner, total, guard, names):
        def locate(uid, rank, expected, **kwargs):
            assert uid == target['id']
            levels.append(expected['level'])
            d = dict(expected, ownerState='bag', observedGrade='S', lockState='unlocked')
            return d, d
        locate.timing = {}
        yield locate
    def interrupted_tier(actions, uid, disc):
        row = actions.rows[uid]
        assert row['level'] == disc['level']
        if disc['level'] == 0:
            upgraded = normalize_disc(dict(disc, level=3, substats=[*disc['substats'], dict(key='atk', upgrades=1)]))
            after = dict(upgraded, exportUid=uid, lockState='unlocked', observedGrade='S', ownerState='bag')
            row.update(level=3, upgrade=None, observedValues=after['observedValues'])
            actions.on_tier(uid, after, row)
            raise ValueError('提交下一档之前停止')
        return disc
    with ExitStack() as stack:
        stack.enter_context(patch('drive_disc_manager.task_order.marker_conflict', return_value=''))
        stack.enter_context(patch('drive_disc_manager.uid_reposition.uid_reader', selected))
        stack.enter_context(patch.object(CurrentActions, 'apply', interrupted_tier))
        args = app, scanner, inventory, report, pinned, wiki, field
        try:
            delta.daily(*args)
        except ValueError as exc:
            assert '提交下一档之前停止' in str(exc), exc
        else:
            raise AssertionError('did not stop between tiers')
        delta.daily(*args)
        assert levels == [0,3], levels
print('PASS upgrade-only run resumes at the verified tier and leaves marker-only targets alone')

with TemporaryDirectory() as tmp:
    from drive_disc_manager.disc_order import trusted_ranks
    from drive_disc_manager.single_pass import _daily_parent, _guard, _open_round, _settle_daily_tokens, run_ranked
    root = Path(tmp)/'1'
    app, scanner, raw, plan, pinned, wiki, _ = fixture(root)
    raw['verifiedLogin'] = dict(account='1', login='fixture')
    save(root/'cn-inventory.json', raw)
    plan['inventory'] = digest(raw)
    ranks = trusted_ranks(root, raw)
    parent, folder, _ = _open_round(root, {}, raw, plan, pinned[1], None)
    rows = {r['id']:r for r in plan['discs']}
    done = dict(raw['discs'][-1], exportUid='106', lockState='locked', lock=True, ownerState='bag')
    save(folder/'uid-106.json', dict(uid='106', rank=ranks['106'], updatedNs=parent['startedNs'], stage='done',
                                   disc=done, row=dict(rows['106'], scannedLock='locked')))
    deferred = dict(uid='105', rank=ranks['105'], updatedNs=parent['startedNs'], stage='deferred')
    save(folder/'uid-105.json', deferred)
    view, _, carry = _daily_parent(root, raw, ranks, parent)
    assert view['discs'][-1]['lockState'] == 'locked' and carry == dict(done=['106'], unfinished=['105'])
    local = 'ocr-fixture-1'
    fresh = dict(raw['discs'][0], id=local, ocrLocal=True, markState='unmarked', trash=False)
    combined = dict(view, discs=[*view['discs'], fresh], ocrBaseInventory=digest(raw))
    shifted = {uid:n+1 for uid,n in ranks.items()} | {local:1}
    before = dict(raw['discs'][4], exportUid='105', ownerState='bag', lockState='unlocked')
    token = dict(status='pending', uid='105', before=before, exportFile=parent['file'], exportWrittenNs=parent['stamp'],
                 target=3, submittedNs=parent['startedNs']+1, label='测试盘')
    save(root/'upgrade-result.json', token)
    seen = []
    @contextmanager
    def shifted_reader(scanner, total, guard, names):
        assert total == len(shifted)
        def locate(uid, n, expected, **kw):
            assert n == shifted[uid] and uid == expected['id']
            seen.append(uid)
            return dict(expected, exportUid=uid, lockState='unlocked', ownerState='bag'), None
        locate.timing = {}
        yield locate
    guard = _guard(app, raw, *pinned[:2], daily=True)
    with patch('drive_disc_manager.uid_reposition.uid_reader', shifted_reader):
        try:
            _settle_daily_tokens(root, scanner, raw, parent, ranks, shifted, view, {}, guard)
        except ValueError as exc:
            assert '定位实物' in str(exc)
        else:
            raise AssertionError('unbound pending spend settled')
        assert not seen and read(root/'upgrade-result.json') == token
        save(folder/'uid-105.json', dict(deferred, disc=before, row=rows['105']))
        assert _settle_daily_tokens(root, scanner, raw, parent, ranks, shifted, view, {}, guard)
        assert seen == ['105'] and read(root/'upgrade-result.json')['status'] == 'unchanged'
    new_rows = [dict(r, scannedLock='locked') if r['id']=='106' else dict(r) for r in plan['discs']]
    new_rows.append(dict(rows['105'], id=local, exportUid=local, localUid=local, ocrLocal=True,
                         fp=fingerprint(fresh), observedValues=fresh['observedValues']))
    new_plan = dict(plan, discs=new_rows, inventory=digest(combined), ocrBaseInventory=digest(raw), ocrLocalCount=1)
    with (patch('drive_disc_manager.uid_reposition.uid_reader', shifted_reader),
          patch('drive_disc_manager.current_actions.CurrentActions.apply', lambda _, uid, disc: disc),
          patch('drive_disc_manager.task_order.marker_conflict', return_value='')):
        run_ranked(app, scanner, raw, new_plan, pinned, wiki, None, parent, shifted, working=combined, carry=carry)
    child = read(root/delta.FILE)
    new_folder = root/'mark-actions'/str(child['startedNs'])
    assert seen == ['105',local,'105'] and child['parentStartedNs'] == parent['startedNs']
    assert read(new_folder/f'uid-{local}.json')['ocrLocal'] and read(new_folder/'uid-105.json')['rank'] == shifted['105']
    assert read(folder/'uid-105.json')['rank'] == ranks['105'] and read(root/'cn-inventory.json') == raw
    save(root/'daily-stock.json', {'changed':True})
    try:
        guard()
    except ValueError as exc:
        assert '变化' in str(exc)
    else:
        raise AssertionError('changed OCR stock did not revoke the guard')
    from drive_disc_manager.cn_export import file_stamp
    weekly_path = root/'new-login.json'
    save(weekly_path, {})
    after = [*raw['discs'], dict(raw['discs'][0], id='107')]
    # Network integers and their OCR float representations describe the same panel.
    readings = after[-1]['observedValues']
    after[-1]['observedValues'] = {field:{stat:float(value) for stat,value in values.items()}
                                   for field,values in readings.items()}
    def next_week(discs):
        return delta.weekly_binding(app, scanner, pinned, wiki, raw, discs, weekly_path, lambda:None, {})
    # A prior native dismantle need not have a matching plug-in receipt. The new login can prove
    # departure of a previously marked local disc, but an unexplained missing potential disc stops.
    missing_uid = 'ocr-fixture-2'
    replayed, prior_ranks, prior_carry = _daily_parent(root, raw, ranks, child)
    missing = dict(raw['discs'][2], id=missing_uid, ocrLocal=True, ownerState='bag',
                   lockState='unlocked', markState='marked', lock=False, trash=True, location='')
    with (patch('drive_disc_manager.single_pass._daily_parent', return_value=(
              dict(replayed, discs=[*replayed['discs'], missing]), dict(prior_ranks, **{missing_uid:8}), prior_carry)),
          patch('drive_disc_manager.recent_discs.read_front_row', return_value=list(reversed(after))[:4])):
        assert next_week(after) == ['107']
        assert read(new_folder/'weekly-binding.json')['departedLocal'] == [missing_uid]
        different_values = dict(missing['observedValues'], main={'hp':9999})
        try:
            next_week([*after, dict(missing, id='108', observedValues=different_values)])
        except ValueError as exc:
            assert '唯一对应' in str(exc)
        else:
            raise AssertionError('a same-shape disc with different values was treated as departed')
        missing.update(markState='unmarked', trash=False)
        try:
            next_week(after)
        except ValueError as exc:
            assert '唯一对应' in str(exc)
        else:
            raise AssertionError('unmarked local gold disc was silently excluded')
    with patch('drive_disc_manager.recent_discs.read_front_row', return_value=list(reversed(after))[:4]):
        try:
            next_week([*after, dict(after[-1], id='108')])
        except ValueError as exc:
            assert '唯一对应' in str(exc)
        else:
            raise AssertionError('ambiguous local ID migrated')
        assert next_week(after) == ['107']
    assert read(new_folder/'weekly-binding.json')['mapping'] == {local:'107'}
    weekly = dict(raw, discs=after, exportFile=str(weekly_path.resolve()), exportStamp=list(file_stamp(weekly_path.stat())),
                  exportWrittenNs=weekly_path.stat().st_mtime_ns, verifiedLogin=dict(account='1',login='new-week'))
    save(root/'cn-inventory.json', weekly)
    # A same-panel twin of a departed disc keeps its twin key, renamed with the real UID.
    save(root/'markers.json', {'mark-key':dict(uid=local, state='manual-keep'), 'twin':dict(uid='18570', state='marked'),
                               'twin@'+local:dict(uid=local, state='marked')})
    def weekly_plan(_, _wiki, *, snapshot, triage_only, working_inventory, fifteen_at_start):
        return dict(plan, inventory=digest(working_inventory), discs=[*plan['discs'], dict(rows['101'], id='107', exportUid='107')])
    with patch('drive_disc_manager.service.preview', weekly_plan):
        assert delta.activate_weekly(root, weekly, pinned, wiki) and not delta.activate_weekly(root, weekly, pinned, wiki)
    assert read(root/'markers.json') == {'mark-key':dict(uid='107', state='manual-keep', ocrOrigin=local),
                                         'twin':dict(uid='18570', state='marked'),
                                         'twin@107':dict(uid='107', state='marked', ocrOrigin=local)}
    assert read(new_folder/f'uid-{local}.json')['uid'] == local and trusted_ranks(root, weekly)['107'] == 1
    print('PASS weekly login binds a local receipt and its marker to a unique real disc and rejects ambiguous twins')
print('PASS shifted daily ranks preserve completed and deferred UID evidence, reconcile old spend before new actions, and keep local receipts distinct')

with TemporaryDirectory() as tmp:
    from drive_disc_manager.single_pass import _open_round
    root = Path(tmp)/'1'
    export = dict(exportFile='week.json', exportWrittenNs=1, ocrBaseInventory='weekly',
                  discs=[dict(id=uid) for uid in ('1', '2', '3', '4', '5', '6')])
    rules = {'version': 'fixture'}
    ranks = {row['id']: i for i, row in enumerate(export['discs'], 1)}
    by_uid = {uid: dict(exportUid=uid, decision='弃置候选', review=[]) for uid in ranks}
    old_note = '四件套收益待核 · 囚徒手记 · 装备者冻结'
    old_rows = {uid: dict(row, decision='待复核', review=[old_note], lineupReviewOnly=[{'suit': '囚徒手记'}])
                for uid, row in by_uid.items()}
    old_rows['3']['review'].append('盘面数值未读清')
    old_rows['5']['ambiguous'] = True
    oldest = dict(version=2, account='1', startedNs=10, stage='active', inventory='oldest',
                  review=['6'], protected=[])
    earlier = dict(oldest, startedNs=20, inventory='earlier', parentStartedNs=10, review=['2', '6'])
    old = dict(earlier, startedNs=30, inventory='old', parentStartedNs=20, review=list(ranks), protected=['4'])
    for checkpoint, parent in ((old, earlier), (earlier, oldest)):
        folder = root/'mark-actions'/str(checkpoint['startedNs'])
        save(folder/'parent-checkpoint.json', parent)
        save(folder/'plan.json', dict(inventory=checkpoint['inventory'], discs=list(old_rows.values())))
    save(root/'mark-actions'/'30'/'uid-6.json', {'stage':'interrupted'})
    save(root/delta.FILE, old)
    plan = dict(inventory=digest(export), configuration='new', lineupAlgorithm='new', discs=list(by_uid.values()))
    record, folder, _ = _open_round(root, old, export, plan, rules, None, daily_ranks=ranks,
                                   carry=dict(done=[], unfinished=['6']))
    assert record['review'] == ['3', '4', '5', '6'] and record['protected'] == ['4']
    assert read(folder/'carry.json') == dict(done=[], unfinished=['6'])
    assert read(folder/'parent-checkpoint.json') == old
    print('PASS a new plan releases set-value-only holds while panel, protected, ambiguous and unresolved holds carry forward')
