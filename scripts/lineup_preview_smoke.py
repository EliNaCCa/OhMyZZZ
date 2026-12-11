"""Lineup preview cache ignores current disc wear while retaining official training inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.service import lineup_report_current, preview
from drive_disc_manager.store import config, digest, read, save


with TemporaryDirectory() as directory:
    root = Path(directory)
    z = dict(format='ZOD', version=1, dbVersion=2, source='zzz-drive-exporter', networkPreview=True,
             discs=[dict(id='1', setKey='TestSet', slotKey='4', mainStatKey='atk_', rarity='S', level=0,
                         substats=[dict(key=key, upgrades=1) for key in ('crit_', 'crit_dmg_', 'hp', 'def')],
                         lock=False, trash=False, location='')], characters=[], wengines=[])
    save(root/'cn-inventory.json', z)
    rules = dict(version='test', fields={})
    save(root/'rules.json', rules)
    profile = dict(name='card', nativeTeamId='card', request=dict(characterName='Alpha'),
                   nativeCandidates=[['Alpha']])
    save(root/'config.json', dict(config(root), inventorySource='cn_export', auto_sync=False,
                                  includeOwned=False, profiles=[profile], reserve=0))
    names = {'TestSet': 'Test Set'}
    full = [dict(pos=slot, set_name='First', main={}, subs=[]) for slot in range(1, 7)]
    swapped = [dict(disc, set_name='Second') for disc in full]
    training = dict(name='Alpha', mindscape_level=2, rank=6)
    variants = [dict(training, discs=full, properties=[dict(name_cn='生命值', final='10000')]),
                dict(training, discs=swapped, properties=[dict(name_cn='生命值', final='20000')]),
                dict(training),
                dict(training, discs=full[:1], properties=[])]
    current = [variants[0]]

    def official(row):
        assert 'discs' not in row and 'properties' not in row
        return dict(characterName='Alpha', baseCritRate=5.0, extraStats={})

    def simulate(_z, _cfg, _rules, _names, roster, panels, **kwargs):
        assert 'confirmed' not in kwargs
        assert roster == {'Alpha': training}
        assert panels == {'Alpha': dict(characterName='Alpha', baseCritRate=5.0, extraStats={})}
        mode = _cfg.get('lineupSimulationMode', 'daily')
        return dict(inventory=digest(z), config=digest([profile]), rules=digest(rules), mode=mode,
                    dailyRevision='test' if mode == 'daily' else None, scenarios=[dict(id=1)],
                    discs={'1': dict(lineupSelected=[[1, 'Alpha']], lineupCeilings={'Alpha': 42},
                                     lineupAssessed=mode == 'exhaustive')})

    reports = []
    with (patch('drive_disc_manager.mys_roster.cached_roster', side_effect=lambda _root: [current[0]]),
          patch('drive_disc_manager.mys_panel.official_target', side_effect=official) as target,
          patch('drive_disc_manager.mys_panel.panel_target', side_effect=AssertionError('used worn panel')),
          patch('drive_disc_manager.lineup_daily.simulate_daily', side_effect=simulate) as solved,
          patch('drive_disc_manager.lineup_stock.simulate', side_effect=simulate) as exhaustive,
          patch('drive_disc_manager.service.equipment_names', return_value=names)):
        for index, row in enumerate(variants):
            current[0] = row
            report = preview(root, refresh=False, triage_only=True)
            assert not report['issues'] and report['lineupSimulationMode'] == 'daily'
            reports.append(report)
            assert target.call_count == 1 and solved.call_count == 1 and not exhaustive.call_count, index
        # The incremental-OCR entry uses the same managed daily cache, not another solver call.
        preview(root, refresh=False, triage_only=True, daily=True)
        assert target.call_count == 1 and solved.call_count == 1 and not exhaustive.call_count
        with patch('drive_disc_manager.agent_potentials.catalog', return_value={'changed': {}}):
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 2 and solved.call_count == 2
        with patch('drive_disc_manager.owned_stock.STOCK_REVISION', 999):
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 3 and solved.call_count == 3
        with patch('drive_disc_manager.lineup_goals.GOAL_REVISION', 'changed'):
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 4 and solved.call_count == 4
        with patch('drive_disc_manager.suit_bonuses.SUIT_SCORE_REVISION', 'changed'):
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 5 and solved.call_count == 5
        with patch('drive_disc_manager.lineup_trials.TRIAL_REVISION', 'changed'):
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 6 and solved.call_count == 6
        with patch('drive_disc_manager.lineup_cards.DAILY_SCENARIO_REVISION', 999):
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 7 and solved.call_count == 7
        with patch('drive_disc_manager.lineup_daily.DAILY_REVISION', 'changed'):
            assert not lineup_report_current(report, config(root)), 'a saved preview must age with the daily algorithm'
            preview(root, refresh=False, triage_only=True)
            assert target.call_count == 8 and solved.call_count == 8
        save(root/'owned-agents.json', ['Beta'])
        preview(root, refresh=False, triage_only=True)
        assert target.call_count == 9 and solved.call_count == 9, 'known-owned inputs must age the cache'
        changed = dict(read(root/'config.json'), lineupPriorityAgents=['Beta', 'Alpha'])
        save(root/'config.json', changed)
        preview(root, refresh=False, triage_only=True)
        assert target.call_count == 10 and solved.call_count == 10 and not exhaustive.call_count
        # Only the explicit exhaustive setting may enter the old full enumerator.
        save(root/'config.json', dict(changed, lineupSimulationMode='exhaustive'))
        report = preview(root, refresh=False, triage_only=True)
        assert not report['issues'] and report['lineupSimulationMode'] == 'exhaustive'
        assert target.call_count == 11 and exhaustive.call_count == 1 and solved.call_count == 10
        assert lineup_report_current(report, config(root))
        assert not lineup_report_current(reports[-1], config(root)), 'a daily cache cannot serve exhaustive mode'
    fields = ('decision', 'qualityDecision', 'lineupSelected', 'lineupCeilings', 'lineupAssessed')
    signatures = [tuple(report['discs'][0].get(field) for field in fields) for report in reports]
    # The nested selection is a list; compare its JSON value rather than hashing it.
    assert all(digest(signature) == digest(signatures[0]) for signature in signatures[1:])
print('PASS daily/exhaustive entry split, worn-neutral managed-daily cache, config and algorithm invalidation')
