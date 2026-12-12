"""Offline replay at one selected card, including the two sides of a durable spend receipt."""
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(sys.argv[1])/'src')]
import game_data_fixture
from drive_disc_manager.cn_export import normalize_disc
from drive_disc_manager.current_actions import CurrentActions, MaterialShortage, TrialPaused, work_needed
from drive_disc_manager.live import Marker
from drive_disc_manager.marks import filed_key, owns_spare
from drive_disc_manager.owned_stock import STOCK_REVISION
from drive_disc_manager.store import config, digest, fingerprint, read, save
from drive_disc_manager.trial_history import RECEIPT, latest_trials
from drive_disc_manager.upgrade_ui import UpgradeUI


def piece(level, rolls):
    d = normalize_disc(dict(id='1', setKey='TestSet', slotKey='4', mainStatKey='atk_', rarity='S',
                       level=level, substats=[dict(key=k, upgrades=v) for k, v in rolls.items()],
                       lock=False, trash=False, location=''))
    return dict(d, exportUid='1', exportSet='TestSet', ownerState='bag', observedGrade='S',
                lockState='unlocked', markState='unmarked')


class Warehouse:
    def __init__(self, root, levels, *, interrupt=None, minimum=5, chain=False, apply_markers=True, review_at=None,
                 revision=STOCK_REVISION):
        self.root, self.levels, self.interrupt = root, levels, interrupt
        self.screen = dict(levels[0]); self.base = dict(self.screen)
        self.spends, self.tiers, self.clicks = [], [], []
        self.minimum, self.chain, self.review_at, self.revision = minimum, chain, review_at, revision
        self.active = False
        self.shortage_at = self.ocr_at = None
        self.finishes = self.warehouse_entries = 0
        self.prepare_sources = []
        self.cfg = dict(config(root), applyMarkers=apply_markers, autoUpgrade=True, rotateSpareLocks=True, reserve=1)
        save(root/'config.json', self.cfg)
        self.app = NS(root=root, account=1, group='test', ctx=NS(current_instance_idx=1,
                      run_context=NS(is_context_running=True), controller=NS(click=self.toggle, game_win=NS(is_win_active=True))))

    def action(self):
        d = self.base
        row = dict(id='1', exportUid='1', fp=fingerprint(d), set=d['setKey'], slot='4', main='atk_', level=d['level'],
                   reasons=['试强化'], review=[], decision='保留', baseReasons=[], marked=False, ambiguous=False,
                   scannedLock='unlocked', ownedUses={'a':dict(label='A', stats=['crit_'], weights={'crit_':10})},
                   upgradeFloor=[dict(label='A', stats=['crit_'], weights={'crit_':10}, minimum=self.minimum*8,
                                      perfect=60, full=True, weightSource='角色')],
                   upgrade=dict(target=3*(d['level']//3+1)), observedValues=d['observedValues'],
                   rolls={s['key']:s['upgrades'] for s in d['substats']}, explanation=[], baseExplanation=[])
        report = dict(ownedStock=True, stockRevision=self.revision, networkPreview=True, rules='rules', configuration=digest(self.cfg),
                      issues=[], inventory='generation', discs=[row])
        snap = dict(source='OhMyZZZ CN', exportInventory='generation', exportFile='test', exportWrittenNs=1, discs=[dict(d)])
        def marker(*args):
            obj = Marker.__new__(Marker)
            obj.app, obj.root, obj.cfg, obj.report = self.app, self.root, self.cfg, args[2]
            obj.history, obj.confirmed_locks, obj.observed, obj.released = read(self.root/'markers.json', {}), {}, {}, set()
            obj.seen_counts = Counter()
            obj.detail = lambda: (fingerprint(self.screen), self.screen['lockState'], self.screen['markState'], False)
            return obj
        with patch('drive_disc_manager.live.Marker', marker), patch('drive_disc_manager.current_actions.UpgradeUI', return_value=self):
            return CurrentActions(self.app, None, report, snap, self.cfg, {}, self.guard, self.tier)

    def guard(self):
        if not self.app.ctx.controller.game_win.is_win_active:
            raise ValueError('窗口失焦')

    def toggle(self, point):
        history = read(self.root/'markers.json')
        mode = history[filed_key(history, fingerprint(self.screen), '1')]['intended']
        self.clicks.append(mode)
        if mode in ('lock', 'release'):
            self.screen.update(lock=mode == 'lock', lockState='locked' if mode == 'lock' else 'unlocked')
        else:
            self.screen.update(trash=mode == 'mark', markState='marked' if mode == 'mark' else 'unmarked')
        if self.interrupt == mode:
            self.interrupt = None
            raise ValueError('toggle interrupted')
        return True

    def tier(self, uid, disc, row):
        assert read(self.root/RECEIPT)['after']['level'] == disc['level']
        self.tiers.append(disc['level'])
        if self.review_at == disc['level']:
            row['review'].append('实测后待复核')
        if self.interrupt == 'checkpoint':
            self.interrupt = None
            raise ValueError('checkpoint interrupted')

    def prepare(self, before, target):
        assert before['observedValues'] == self.screen['observedValues']
        assert before['level'] == self.screen['level']
        source = 'material-picker' if self.chain and self.active else 'warehouse'
        self.warehouse_entries += source == 'warehouse'
        self.prepare_sources.append(source)
        self.active = self.chain

    def preview(self):
        if self.shortage_at == len(self.spends):
            raise MaterialShortage(f"镀剂仅够升到 +{self.screen['level']}，未达到下一档 +{self.levels[len(self.spends)+1]['level']}，本档未扣料")
        if self.ocr_at == len(self.spends):
            raise ValueError('没读清升级前后的等级')
        return self.screen['level'], self.levels[len(self.spends)+1]['level']

    def confirm(self, current, goal, before_click):
        self.guard()
        before_click()
        assert read(self.root/RECEIPT)['status'] == 'pending'
        self.spends.append((current, goal))
        controls = {k:self.screen.get(k) for k in ('lock', 'lockState', 'trash', 'markState', 'ownerState', 'location')}
        self.screen = dict(self.levels[len(self.spends)], **controls)

    def read_after(self):
        if self.interrupt == 'after':
            self.interrupt = None
            raise ValueError('interrupted after click')
        result = dict(self.screen, slotKey='3') if self.interrupt == 'other' else dict(self.screen)
        if self.chain:
            result.update(readbackSource='material-picker', controlsSource='inherited',
                          prepareSource=self.prepare_sources[-1])
            for key in ('id', 'exportUid', 'exportSet'):
                result.pop(key, None)
        return result

    def finish(self):
        self.finishes += 1
        self.active = False
        result = dict(self.screen, readbackSource='warehouse', controlsSource='warehouse')
        for key in ('id', 'exportUid', 'exportSet'):
            result.pop(key, None)
        return result


def expect(exc_type, text, call):
    try:
        call()
    except exc_type as exc:
        assert text in str(exc), exc
    else:
        raise AssertionError('unexpected success')


base = dict(crit_=1, hp=1, def_=1)
levels = [piece(0, base), piece(4, dict(base, pen=1)), piece(6, dict(base, pen=2))]
with TemporaryDirectory() as tmp, patch('drive_disc_manager.live.time.sleep'):
    root = Path(tmp)
    game_data_fixture.install(root)
    stale = Warehouse(root/'stale', levels, revision=STOCK_REVISION-1)
    expect(ValueError, '重新整理', stale.action)
    assert not stale.spends and not stale.clicks
    stale_pending = Warehouse(root/'stale-pending', levels, interrupt='after')
    expect(ValueError, 'interrupted', lambda:stale_pending.action().apply('1', dict(stale_pending.screen)))
    assert stale_pending.spends == [(0,4)]
    stale_pending.revision = STOCK_REVISION-1
    recovered = stale_pending.action().apply('1', dict(stale_pending.screen))
    assert recovered['level'] == 4 and stale_pending.spends == [(0,4)], 'stale receipt recovery must not buy another tier'
    for mode in (None, 'after', 'checkpoint'):
        w = Warehouse(root/str(mode), levels, interrupt=mode, chain=mode is None)
        actions = w.action()
        if mode:
            expect(ValueError, 'interrupted', lambda: actions.apply('1', dict(w.screen)))
            assert w.spends == [(0,4)]
            assert read(w.root/RECEIPT)['status'] == ('pending' if mode == 'after' else 'verified')
            actions = w.action()
        result = actions.apply('1', dict(w.screen))
        assert w.spends == [(0,4),(4,6)] and w.clicks == ['lock','release','mark']
        assert result['level'] == 6 and result['trash'] and not result['lock']
        assert not work_needed(actions.rows['1'], w.cfg)
        assert actions.snapshot['discs'][0] == result and w.tiers[-2:] == [4,6]
        assert read(w.root/RECEIPT)['marked']
        if not mode:
            assert [r['target'] for r in latest_trials(w.root)] == [4,6]
            assert w.prepare_sources == ['warehouse', 'material-picker']
            assert w.warehouse_entries == w.finishes == 1
            assert all(read(w.root/RECEIPT)['after'][key] for key in ('readbackSource', 'controlsSource', 'prepareSource'))
    w = Warehouse(root/'focus', levels, interrupt='other')
    actions = w.action()
    expect(ValueError, '核对', lambda: actions.apply('1', dict(w.screen)))
    assert w.spends == [(0,4)] and read(w.root/RECEIPT)['status'] == 'pending' and w.clicks == ['lock']
    w.app.ctx.controller.game_win.is_win_active = False
    expect(ValueError, '失焦', lambda: actions.apply('1', dict(w.screen)))
    assert w.spends == [(0,4)] and read(w.root/RECEIPT)['status'] == 'pending'
    w = Warehouse(root/'chain-bad', levels, interrupt='other', chain=True)
    actions = w.action()
    expect(ValueError, '核对', lambda: actions.apply('1', dict(w.screen)))
    assert w.spends == [(0,4)] and w.finishes == 1 and w.prepare_sources == ['warehouse']
    assert read(w.root/RECEIPT)['status'] == 'pending'
    w = Warehouse(root/'chain-without-markers', levels, chain=True, apply_markers=False)
    result = w.action().apply('1', dict(w.screen))
    assert result['level'] == 6 and not result['lock'] and not result['trash']
    assert not w.clicks and w.warehouse_entries == w.finishes == 1
    assert w.prepare_sources == ['warehouse', 'material-picker']
    w = Warehouse(root/'chain-reviewed', levels, chain=True, review_at=4)
    result = w.action().apply('1', dict(w.screen))
    assert result['level'] == 4 and w.spends == [(0,4)] and w.clicks == ['lock']
    assert w.finishes == 1 and result['lockState'] == 'locked'
    w = Warehouse(root/'chain-cap', levels, chain=True)
    w.cfg['upgradeStepLimit'] = 1
    save(w.root/'config.json', w.cfg)
    actions = w.action()
    expect(TrialPaused, '档数上限', lambda: actions.apply('1', dict(w.screen)))
    assert w.spends == [(0,4)] and w.finishes == 1 and w.warehouse_entries == 1
    assert actions.shortage is None and not actions.deferred, 'a step limit is not a material shortage'
    result = w.action().apply('1', dict(w.screen))
    assert result['level'] == 6 and w.spends == [(0,4),(4,6)] and w.finishes == 2
    w = Warehouse(root/'chain-unchanged', levels, interrupt='after', chain=True)
    actions = w.action()
    expect(ValueError, 'interrupted', lambda: actions.apply('1', dict(w.screen)))
    w.screen = dict(read(w.root/RECEIPT)['before'])
    result = w.action().apply('1', dict(w.screen))
    assert result['level'] == 0 and w.spends == [(0,4)] and w.finishes == 1
    assert read(w.root/RECEIPT)['status'] == 'unchanged'
    # A confirmed shortage after one tier keeps that verified tier; the next tier waits without a spend.
    w = Warehouse(root/'short-after-tier', levels, chain=True)
    w.shortage_at = 1
    actions = w.action()
    result = actions.apply('1', dict(w.screen))
    assert result['level'] == 4 and result['lockState'] == 'locked' and w.spends == [(0,4)] and w.finishes == 1
    assert actions.deferred == {'1':actions.shortage} and '本档未扣料' in actions.shortage
    assert read(w.root/RECEIPT)['status'] == 'verified'
    # From now on this run only settles controls: no picker, no spend.
    again = actions.apply('1', dict(w.screen))
    assert again['level'] == 4 and w.prepare_sources == ['warehouse', 'material-picker'] and '1' in actions.deferred
    # Materials refilled: the next run continues at the verified +4, with exactly one more spend.
    w.shortage_at = None
    result = w.action().apply('1', dict(w.screen))
    assert result['level'] == 6 and w.spends == [(0,4),(4,6)] and w.finishes == 2
    w = Warehouse(root/'short-first', levels, chain=True)
    w.shortage_at = 0
    actions = w.action()
    result = actions.apply('1', dict(w.screen))
    assert result['level'] == 0 and result['lockState'] == 'locked' and not w.spends and w.clicks == ['lock']
    assert w.finishes == 1 and '1' in actions.deferred and not (w.root/RECEIPT).exists()
    # An unclear preview stops the run as an ordinary error; it never switches the run to controls only.
    w = Warehouse(root/'ocr', levels, chain=True)
    w.ocr_at = 0
    actions = w.action()
    expect(ValueError, '没读清', lambda: actions.apply('1', dict(w.screen)))
    assert actions.shortage is None and not actions.deferred and not w.spends and w.finishes == 1
    w = Warehouse(root/'finish', [piece(12,dict(crit_=4, hp=1, def_=1, pen=2)),
                                  piece(15,dict(crit_=5, hp=1, def_=1, pen=2))], minimum=3)
    actions = w.action()
    result = actions.apply('1', dict(w.screen))
    assert result['level'] == 15 and result['lock'] and not result['trash'] and actions.rows['1']['decision'] == '保留'
    assert w.clicks == ['lock'] and not work_needed(actions.rows['1'], w.cfg)
    for frozen, review in [(True, []), (False, ['待核套装'])]:
        w = Warehouse(root/f'hold-{frozen}', levels)
        actions = w.action()
        actions.rows['1'].update(frozenFifteen=frozen, review=review)
        actions.apply('1', dict(w.screen))
        assert not w.clicks and not w.spends
    # The server may apply a toggle before its second frame or its acknowledgement is saved.
    for mode in ('release', 'mark'):
        w = Warehouse(root/mode, levels, interrupt=mode)
        w.screen.update(lock=True, lockState='locked')
        def discard_action():
            actions = w.action()
            actions.rows['1'].update(decision='待复核', qualityDecision='弃置', reasons=[], checkForDiscard=True, upgrade=None)
            return actions
        expect(ValueError, 'toggle interrupted', lambda: discard_action().apply('1', dict(w.screen)))
        assert read(w.root/'markers.json')[fingerprint(w.screen)]['state'] == 'pending'
        actions = discard_action()
        result = actions.apply('1', dict(w.screen))
        assert result['trash'] and not result['lock'] and w.clicks == ['release', 'mark']
        assert not work_needed(actions.rows['1'], w.cfg) and not w.spends
    # Same panel, another physical disc: UID 99 left the warehouse with its fingerprint-keyed discard receipt.
    # UID 1 gets its own receipts under the twin key, through an interrupted mark and its recovery; 99's stays.
    departed = dict(state='marked', intended=None, inventory='old', time=1.0, uid='99')
    w = Warehouse(root/'twin-mark', levels, interrupt='mark')
    fp = fingerprint(w.screen)
    save(w.root/'markers.json', {fp: departed})
    def twin_discard():
        actions = w.action()
        actions.rows['1'].update(decision='待复核', qualityDecision='弃置', reasons=[], checkForDiscard=True, upgrade=None)
        return actions
    expect(ValueError, 'toggle interrupted', lambda: twin_discard().apply('1', dict(w.screen)))
    history = read(w.root/'markers.json')
    assert history[fp] == departed and history[f'{fp}@1']['state'] == 'pending' and history[f'{fp}@1']['uid'] == '1'
    result = twin_discard().apply('1', dict(w.screen))
    history = read(w.root/'markers.json')
    assert result['trash'] and w.clicks == ['mark'] and history.keys() == {fp, f'{fp}@1'}
    assert history[fp] == departed and history[f'{fp}@1']['state'] == 'marked' and history[f'{fp}@1']['uid'] == '1'
    # A tier that grows into a departed twin's fingerprint carries its spare lock to the twin key, then on.
    w = Warehouse(root/'twin-upgrade', levels, chain=True)
    grown = fingerprint(levels[1])
    save(w.root/'markers.json', {grown: departed})
    owned, recorded = [], w.tier
    def watched(uid, disc, row):
        history = read(w.root/'markers.json')
        owned.append(owns_spare(history.get(filed_key(history, fingerprint(disc), '1'), {}), disc['observedValues'], uid='1'))
        recorded(uid, disc, row)
    w.tier = watched
    result = w.action().apply('1', dict(w.screen))
    history = read(w.root/'markers.json')
    assert owned == [True, True] and w.spends == [(0,4),(4,6)] and w.clicks == ['lock','release','mark']
    assert history.keys() == {grown, fingerprint(levels[2])} and history[grown] == departed
    assert history[fingerprint(levels[2])]['state'] == 'marked' and result['trash']
    # An older receipt without a UID still protects the disc filed under its fingerprint, and stays as written.
    legacy = dict(state='manual-keep', time=1.0)
    w = Warehouse(root/'legacy', levels)
    save(w.root/'markers.json', {fingerprint(w.screen): legacy})
    actions = w.action()
    actions.apply('1', dict(w.screen))
    assert not w.clicks and not w.spends and actions.rows['1']['manualKeep']
    assert read(w.root/'markers.json') == {fingerprint(w.screen): legacy}
    # Within one settle, the readback verified after the last click stands in for the next pre-click or final read.
    # Every click still gets its own readback, and nothing carries past the settle.
    w = Warehouse(root/'reads', levels)
    w.screen.update(lock=True, lockState='locked')
    actions = w.action()
    actions.rows['1'].update(decision='待复核', qualityDecision='弃置', reasons=[], checkForDiscard=True, upgrade=None)
    reads, observe = [], actions.marker.detail
    def counted():
        reads.append(tuple(w.clicks))
        return observe()
    actions.marker.detail = counted
    result = actions.apply('1', dict(w.screen))
    assert result['trash'] and not result['lock'] and w.clicks == ['release', 'mark']
    assert reads == [(), ('release',), ('release', 'mark')], reads
    assert actions.marker._fresh is None and not actions.marker._settling
    w = Warehouse(root/'unknown', levels)
    w.screen['lockState'] = 'unknown'
    expect(ValueError, '未读清', lambda: w.action().apply('1', dict(w.screen)))
    assert not w.clicks and not w.spends
    ui = UpgradeUI.__new__(UpgradeUI); ui.frame = lambda: object(); ui.ocr = None; ui.target = 6; ui.stages = {}
    ui.before = dict(level=4)
    ui.check_piece = lambda _: None
    clock = iter(range(100))
    def previewed(pairs, counts):
        ui.shortage_seen = None
        frames = iter(pairs)
        with (patch('drive_disc_manager.upgrade_ui.stage_reading', side_effect=lambda *a: (next(frames), None)),
              patch('drive_disc_manager.upgrade_ui.tokens', return_value=[]),
              patch('drive_disc_manager.upgrade_ui.sleep'), patch('drive_disc_manager.upgrade_ui.monotonic', lambda: next(clock)),
              patch('drive_disc_manager.upgrade_ui.materials', side_effect=lambda _: next(counts))):
            return ui.preview()
    used = [(0,0,1,1),(0,0,2,1),(1,1,3,1)]
    expect(MaterialShortage, '镀剂仅够升到 +5', lambda: previewed([(4,5)]*2, iter([used]*2)))
    # Materials still being added, a misread current level, or a shortage seen only once are not shortages.
    assert previewed([(4,5)], iter([[(0,0,1,1),(0,2,2,1),(1,1,3,1)]])) == (4,5)
    assert previewed([(3,5)], iter([])) == (3,5)
    expect(ValueError, '没读清', lambda: previewed([(4,5)] + [None]*10, iter([used])))
    assert previewed([(4,5), (4,6)], iter([used])) == (4,6)
    ui.title = 'T'
    with patch('drive_disc_manager.upgrade_ui._panel_title', return_value=True), \
         patch('drive_disc_manager.upgrade_ui.stage', return_value=((1,1),(2,1))):
        ui.shortage_seen = None
        empty = [(0,0,1,1),(0,0,2,1),(0,0,3,1)]
        with patch('drive_disc_manager.upgrade_ui.materials', return_value=empty):
            assert ui._empty_stage([]) is None, 'one empty frame is not yet a shortage'
            expect(MaterialShortage, '均已用尽', lambda: ui._empty_stage([]))
        ui.shortage_seen = None
        with patch('drive_disc_manager.upgrade_ui.materials', side_effect=[empty, [(0,3,1,1),(0,0,2,1),(0,0,3,1)]]):
            assert ui._empty_stage([]) is None and ui._empty_stage([]) == (1,1)
print('PASS two tiers 0→4→6, discard or finished lock, pending and verified receipt recovery, wrong selection, focus loss, protected rows')
print('PASS a same-panel disc with another UID keeps its own mark, pending recovery and moved spare lock; a departed twin and a UID-less receipt stay')
print('PASS confirmed shortage keeps the verified tier and defers without a spend; refill resumes with one spend; OCR and step limit stay distinct')
