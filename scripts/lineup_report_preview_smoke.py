"""Synthetic completed report: reject stale/tampered caches and reuse the valid import twice."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.cn_export import normalize
from drive_disc_manager.lineup_goals import GOAL_REVISION
from drive_disc_manager.lineup_stock import simulate
from drive_disc_manager.lineup_trials import TRIAL_REVISION
from drive_disc_manager.planner import plan
from drive_disc_manager.store import config, digest, read, save
from drive_disc_manager.suit_bonuses import SUIT_SCORE_REVISION
from scripts.lineup_report_preview import import_report, run, verify_preview

AGENTS = ('Alpha', 'Bravo', 'Charlie')
MAINS = {'1': 'hp', '2': 'atk', '3': 'def', '4': 'atk_', '5': 'fire_dmg_', '6': 'atk_'}


def disc(uid, slot):
    return dict(id=str(uid), setKey='TestSet' if slot <= 4 else 'OtherSet', slotKey=str(slot),
                mainStatKey=MAINS[str(slot)], rarity='S', level=15 if uid == 1 else 0,
                substats=[dict(key=key, upgrades=count) for key, count in
                          zip(('crit_', 'crit_dmg_', 'def_', 'pen'), (3, 2, 2, 2) if uid == 1 else (1, 1, 1, 1))],
                lock=False, trash=False, location='')


def profile(index):
    agent = AGENTS[index]
    return dict(name=agent, nativeCreated=True, nativeTeamId='card', nativeTeamName='card', nativeSlot=index,
                simultaneous='group', request=dict(characterName=agent), mindscape=0,
                squad=[dict(agent=other, mindscape=0) for other in AGENTS if other != agent],
                nativeCandidates=[[name] for name in AGENTS],
                discSetPlans=[dict(four='TestSet', two='OtherSet', reserve=True)], teamSlotMains={})


with TemporaryDirectory() as directory:
    root = Path(directory)
    profiles = [profile(index) for index in range(3)]
    cfg = dict(config(root), inventorySource='cn_export', auto_sync=False, includeOwned=False,
               reserve=0, profiles=profiles, lineupSimulationMode='exhaustive')
    save(root/'config.json', cfg)
    fields = {}
    for agent in AGENTS:
        fields.update({f'build/{agent}/sets4':['TestSet'], f'build/{agent}/sets2':['OtherSet'],
                       f'build/{agent}/slot4':['ATK%'], f'build/{agent}/slot5':['Fire DMG%'],
                       f'build/{agent}/slot6':['ATK%'], f'build/{agent}/subs':['CR, CD']})
    rules = dict(version='fixture', fields=fields)
    save(root/'rules.json', rules)
    z = normalize(dict(format='ZOOD', version=1, source='zzz-drive-exporter',
                       discs=[disc(base + slot, slot) for base in (0, 6, 12) for slot in range(1, 7)]))
    save(root/'cn-inventory.json', z)
    names = {'TestSet':'测试套装', 'OtherSet':'另一套装'}
    potentials = [dict(pos=index, is_unlocked=False) for index in range(1, 7)]
    roster = {agent:dict(name=agent, level=60, rank=0, mindscape_level=0, skills=[], potentials=potentials)
              for agent in AGENTS}
    save(root/'mys-roster.json', list(roster.values()))
    panels = {agent:dict(characterName=agent, roleSystem='ATTACK', characterElement='FIRE',
                         baseCritRate=5.0, baseCritDmg=50.0, extraStats={}) for agent in AGENTS}
    with patch('scripts.lineup_report_preview.official_target', side_effect=lambda row:panels[row['name']]):
        evidence = simulate(z, cfg, rules, names, roster, panels, wiki={}, known_owned=set(AGENTS))
    assert len(evidence['scenarios']) == 1
    planned = plan(z, dict(cfg, profiles=[]), rules, names, wiki={}, known_owned=set(AGENTS), history={},
                   reserve_profiles=profiles, fifteen_at_start={'1'}, lineup_stock=evidence)
    assert not planned['issues']
    report = dict(scenarios=evidence['scenarios'], discs=planned['discs'], names=names, panels=panels,
                  inventory=digest(z), config=digest(profiles), rules=digest(rules), roster=digest(roster),
                  roundStart=digest(['1']), goalRevision=GOAL_REVISION, suitScoreRevision=SUIT_SCORE_REVISION,
                  trialRevision=TRIAL_REVISION)
    save(root/'report.json', report)
    start = dict(discs=[dict(id='1', level=15)])
    save(root/'start.json', start)
    save(root/'wiki.json', {})
    with patch('scripts.lineup_report_preview.official_target', side_effect=lambda row:panels[row['name']]):
        stock = import_report(root, root/'report.json', root/'start.json', {}, names)
    assert set(stock['discs']) == {str(i) for i in range(1, 19)}
    before = read(root/'lineup-stock.json')
    for mutate in (lambda bad:bad.update(trialRevision='stale'),
                   lambda bad:bad['discs'][0].update(lineupSelected=[])):
        bad = deepcopy(report)
        mutate(bad)
        try:
            with patch('scripts.lineup_report_preview.official_target', side_effect=lambda row:panels[row['name']]):
                import_report(root, bad, start, {}, names)
        except ValueError:
            pass
        else:
            raise AssertionError('tampered report was imported')
        assert read(root/'lineup-stock.json') == before
    with patch('drive_disc_manager.service.equipment_names', return_value=names):
        result = verify_preview(root, root/'wiki.json', stock)
    assert len(result['discs']) == 18
    assert {row['exportUid'] for row in result['discs'] if row.get('frozenFifteen')} == {'1'}
    with (patch('scripts.lineup_report_preview.official_target', side_effect=lambda row:panels[row['name']]),
          patch('scripts.lineup_report_preview.equipment_names', return_value=names),
          patch('drive_disc_manager.service.equipment_names', return_value=names)):
        summary = run(root, root/'report.json', root/'start.json', root/'wiki.json')
    assert summary['discs'] == 18 and summary['scenarios'] == 1 and summary['protected'] == 1
    assert summary['mode'] == 'exhaustive' and not summary['reviewOnly'] and not summary['inPlace']

    # The foreground report defaults to the account's daily mode and never removes an exhaustive checkpoint.
    from drive_disc_manager.lineup_cards import DAILY_SCENARIO_REVISION
    from drive_disc_manager.lineup_daily import DAILY_REVISION
    from scripts.lineup_stock import report as build_report
    save(root/'config.json', dict(cfg, lineupSimulationMode='daily', lineupPriorityAgents=['Alpha']))
    output = root/'output'
    checkpoint = output/'逐盘与场景.checkpoint'
    checkpoint.mkdir(parents=True)
    sentinel = checkpoint/'keep.txt'
    sentinel.write_text('unfinished exhaustive run', encoding='utf-8')
    with (patch('scripts.lineup_stock.official_target', side_effect=lambda row:panels[row['name']]),
          patch('scripts.lineup_stock.equipment_names', return_value=names)):
        build_report(root, root/'start.json', output)
    daily_data = read(output/'逐盘与场景.json')
    assert daily_data['mode'] == daily_data['lineupSimulationMode'] == 'daily'
    assert daily_data['reviewOnly'] and daily_data['lineupPriorityAgents'] == ['Alpha']
    assert daily_data['scenarioRevision'] == DAILY_SCENARIO_REVISION
    assert daily_data['dailyRevision'] == DAILY_REVISION and sentinel.is_file()

    # Daily evidence is validated but not installed as a complete cache.
    before_daily = read(root/'lineup-stock.json')
    with patch('scripts.lineup_report_preview.official_target', side_effect=lambda row:panels[row['name']]):
        daily_stock = import_report(root, daily_data, root/'start.json', {}, names)
    assert daily_stock['reviewOnly'] and read(root/'lineup-stock.json') == before_daily

    # A parallel worker's legacy evidence remains an exhaustive report even when the account defaults to daily.
    with (patch('scripts.lineup_stock.official_target', side_effect=lambda row:panels[row['name']]),
          patch('scripts.lineup_stock.equipment_names', return_value=names)):
        build_report(root, root/'start.json', output, evidence=evidence)
    exhaustive_data = read(output/'逐盘与场景.json')
    assert exhaustive_data['mode'] == exhaustive_data['lineupSimulationMode'] == 'exhaustive'
    assert not exhaustive_data['reviewOnly'] and not checkpoint.exists()

    # Daily uses the normal service preview to create its cache; exhaustive import overrides only the in-memory mode.
    with (patch('scripts.lineup_report_preview.official_target', side_effect=lambda row:panels[row['name']]),
          patch('drive_disc_manager.mys_panel.official_target', side_effect=lambda row:panels[row['name']]),
          patch('scripts.lineup_report_preview.equipment_names', return_value=names),
          patch('drive_disc_manager.service.equipment_names', return_value=names)):
        daily_summary = run(root, daily_data, root/'start.json', root/'wiki.json')
        exhaustive_summary = run(root, exhaustive_data, root/'start.json', root/'wiki.json')
    assert daily_summary['mode'] == 'daily' and daily_summary['reviewOnly']
    assert exhaustive_summary['mode'] == 'exhaustive' and not exhaustive_summary['reviewOnly']
    assert daily_summary['discs'] == exhaustive_summary['discs'] == 18
    print('PASS report validation, daily/exhaustive entries, review-only import, checkpoints and cached previews')
