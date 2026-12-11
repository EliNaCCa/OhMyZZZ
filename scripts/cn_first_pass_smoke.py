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
