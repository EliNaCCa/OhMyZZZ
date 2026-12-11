"""Validate daily/exhaustive reports, import only exhaustive evidence, and verify cached previews."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import game_data
from drive_disc_manager.lineup_cards import canonical, card_lineups, scenarios
from drive_disc_manager.lineup_goals import GOAL_REVISION
from drive_disc_manager.lineup_trials import TRIAL_REVISION
from drive_disc_manager.mys_panel import official_target
from drive_disc_manager.mys_roster import cached_roster
from drive_disc_manager.service import LINEUP_STOCK_FILE, _cached_lineup_stock, _lineup_cache_config, preview
from drive_disc_manager.store import (config, digest, equipment_key, equipment_keys, equipment_names,
                                     known_agents, read, save)
from drive_disc_manager.suit_bonuses import SUIT_SCORE_REVISION

ACCOUNT_FILES = ('config.json', 'rules.json', 'cn-inventory.json', 'mys-roster.json', 'markers.json',
                 'owned-agents.json', 'challenge-preferences.json')
LINEUP_KEYS = ('lineupSelected', 'lineupWindowSelected', 'lineupTrial', 'lineupTrialCases',
               'lineupCeilings', 'lineupAssessed', 'lineupOrigin')


def _uid(row):
    return str(row.get('exportUid', row['id']))


def _frozen(start):
    rows = start['discs']
    marked = {_uid(row) for row in rows if row.get('frozenFifteen')}
    return marked or {str(row['id']) for row in rows if row.get('level') == 15}


def _check_build(agent, build, catalogue, names, reverse):
    ids = [str(uid) for uid in build.get('ids', ())]
    if len(ids) != 6 or len(set(ids)) != 6 or any(uid not in catalogue for uid in ids):
        raise ValueError(f'{agent} 的配装不是六张不同的库存实物')
    if {catalogue[uid]['slotKey'] for uid in ids} != set('123456'):
        raise ValueError(f'{agent} 的配装号位不完整')
    suits = Counter(equipment_key(catalogue[uid]['setKey'], names, reverse) for uid in ids)
    four, two = build.get('four'), build.get('two')
    if four == two or suits[four] != 4 or suits[two] != 2:
        raise ValueError(f'{agent} 的配装不是有效的 4+2')
    return ids


def _check_trial_reference(ref, scene_ids, catalogue):
    scenario = ref.get('scenario')
    if scenario not in scene_ids:
        raise ValueError('试强化证据引用了不存在的场景')
    if ref.get('agent') not in scene_ids[scenario]:
        raise ValueError('试强化证据引用了不在场景中的代理人')
    if any(str(uid) not in catalogue for uid in ref.get('ids', ())):
        raise ValueError('试强化证据引用了未知实物')


def import_report(root, report, round_start, wiki, names):
    """Validate a report; only exhaustive evidence is imported as a complete-stock cache."""
    root = Path(root)
    data = read(report) if isinstance(report, (str, Path)) else report
    start = read(round_start) if isinstance(round_start, (str, Path)) else round_start
    mode = data.get('mode', data.get('lineupSimulationMode', 'exhaustive'))
    if mode not in ('daily', 'exhaustive') or data.get('lineupSimulationMode', mode) != mode:
        raise ValueError('报告的留盘模拟模式无效或互相冲突')
    if data.get('reviewOnly', False) is not (mode == 'daily'):
        raise ValueError('日常报告必须明确标为仅供核对，完整报告不能标为仅供核对')
    cfg = dict(config(root), lineupSimulationMode=mode)
    rules, z = read(root/'rules.json'), read(root/'cn-inventory.json')
    if data.get('account') not in (None, root.name):
        raise ValueError('正式报告属于另一个账号')
    from drive_disc_manager.service import lineup_algorithm_revision
    expected = dict(inventory=digest(z), config=digest(cfg['profiles']), rules=digest(rules),
                    goalRevision=GOAL_REVISION, suitScoreRevision=SUIT_SCORE_REVISION,
                    trialRevision=TRIAL_REVISION)
    if mode == 'daily':
        from drive_disc_manager.lineup_cards import DAILY_SCENARIO_REVISION
        from drive_disc_manager.lineup_daily import DAILY_REVISION
        expected.update(scenarioRevision=DAILY_SCENARIO_REVISION, dailyRevision=DAILY_REVISION)
        if data.get('lineupPriorityAgents') != list(cfg.get('lineupPriorityAgents', [])):
            raise ValueError('日常报告的优先核心与当前账号不符')
    for key, value in expected.items():
        if data.get(key) != value:
            raise ValueError(f'正式报告 {key} 与当前账号或算法版本不符')
    if 'lineupAlgorithm' in data and data['lineupAlgorithm'] != lineup_algorithm_revision(mode):
        raise ValueError('正式报告的留盘算法版本已失效')
    roster = {canonical(row['name']):row for row in cached_roster(root)}
    if data.get('roster') != digest(roster) or data.get('names') != names:
        raise ValueError('正式报告的养成或名称输入摘要已变化')
    frozen = _frozen(start)
    if not frozen or data.get('roundStart') != digest(sorted(frozen)):
        raise ValueError('正式报告的轮初 +15 保护范围不符')

    cards = card_lineups(cfg, z, rules, names, roster, wiki, known_agents(root))
    if mode == 'daily':
        from drive_disc_manager.lineup_cards import daily_scenarios
        fields = daily_scenarios(cards, cfg)
    else:
        fields = scenarios(cards)
    expected_scenes = [(index, [[role['name'] for role in team] for team in field])
                       for index, field in enumerate(fields, 1)]
    published = data.get('scenarios')
    if not isinstance(published, list) or len(published) != len(expected_scenes):
        raise ValueError('日常报告的代表场景不完整' if mode == 'daily' else '完整报告的场景数量不完整')
    panels = data.get('panels', {})
    expected_agents = {name for _, teams in expected_scenes for team in teams for name in team}
    if set(panels) != expected_agents:
        raise ValueError('正式报告的官方面板集合不完整')
    for name, target in panels.items():
        if target != official_target(roster[name]):
            raise ValueError(f'{name} 的官方面板输入已变化')

    catalogue = {str(disc['id']):disc for disc in z['discs']}
    rows = data.get('discs')
    if not isinstance(rows, list) or {_uid(row) for row in rows} != set(catalogue) or len(rows) != len(catalogue):
        raise ValueError('正式报告的逐盘清单与库存不一致')
    protected = {_uid(row) for row in rows if row.get('frozenFifteen')}
    if protected != frozen:
        raise ValueError('正式报告逐盘保护标记没有覆盖同一轮初集合')
    for row in rows:
        if _uid(row) in protected and any(row.get(key) for key in ('upgrade', 'checkForDiscard', 'outgrown', 'markConflict')):
            raise ValueError(f'轮初保护盘 {_uid(row)} 带有动作指令')

    reverse = equipment_keys(names)
    selected = defaultdict(set)
    window_selected = defaultdict(set)
    scene_ids = {}
    for (index, teams), scene in zip(expected_scenes, published, strict=True):
        agents = [name for team in teams for name in team]
        if scene.get('id') != index or scene.get('teams') != teams:
            raise ValueError(f'场景 {index} 的顺序或阵容不完整')
        scene_ids[index] = set(agents)
        windows = scene.get('suitWindows') or []
        if not windows or len({(w.get('window') or {}).get('key') for w in windows}) != len(windows):
            raise ValueError(f'场景 {index} 缺少完整窗口列表')
        off = next((w for w in windows if (w.get('window') or {}).get('key') == 'OFF'), None)
        if off is None or scene.get('builds') != off.get('builds'):
            raise ValueError(f'场景 {index} 的 OFF 基线与发布配装不一致')
        for window in windows:
            occupied = set()
            key = window['window']['key']
            builds = window.get('builds', {})
            if set(builds) != set(agents):
                raise ValueError(f'场景 {index} 窗口 {key} 未配齐代理人')
            for agent, build in builds.items():
                ids = _check_build(agent, build, catalogue, names, reverse)
                clash = occupied & set(ids)
                if clash:
                    raise ValueError(f'场景 {index} 同场重复使用实物 {sorted(clash)}')
                occupied.update(ids)
                for uid in ids:
                    selected[uid].add((index, agent))
                    if key != 'OFF':
                        window_selected[uid].add((index, agent, build['four'], build['two']))

    stock_rows = {}
    for row in rows:
        uid = _uid(row)
        expected_selected = {(item[0], str(item[1])) for item in row.get('lineupSelected', ())}
        if expected_selected != selected[uid]:
            raise ValueError(f'编号 {uid} 的同场入选关联与场景证据不一致')
        actual_windows = {(item.get('scenario'), item.get('agent'), item.get('four'), item.get('two'))
                          for item in row.get('lineupWindowSelected', ())}
        if actual_windows != window_selected[uid]:
            raise ValueError(f'编号 {uid} 的条件窗口关联与场景证据不一致')
        if row.get('lineupTrial'):
            _check_trial_reference(row['lineupTrial'], scene_ids, catalogue)
        for case in row.get('lineupTrialCases', ()):
            if any(scene not in scene_ids or case.get('agent') not in scene_ids[scene]
                   for scene in case.get('scenarios', ())):
                raise ValueError(f'编号 {uid} 的试强化案例关联无效')
        if not isinstance(row.get('lineupAssessed'), bool):
            raise ValueError(f'编号 {uid} 缺少逐盘评估标记')
        origin = row.get('lineupOrigin')
        if origin is not None and str(origin.get('uid')) != uid:
            raise ValueError(f'编号 {uid} 的原始盘面关联错误')
        stock_rows[uid] = {key:row[key] for key in LINEUP_KEYS if key in row}

    stock = dict(**expected, mode=mode, cacheAlgorithm=lineup_algorithm_revision(mode),
                 discs=stock_rows, scenarios=published, panels=panels, panelWarnings=[],
                 roster=data['roster'], roundStart=data['roundStart'], protectedUids=sorted(frozen),
                 cacheConfig=_lineup_cache_config(cfg, cached_roster(root), names, wiki, known_agents(root)))
    if mode == 'daily':
        return dict(stock, reviewOnly=True)
    save(root/LINEUP_STOCK_FILE, stock)
    if _cached_lineup_stock(root, cfg, rules, digest(z), cached_roster(root), names, wiki) != stock:
        raise ValueError('写入的正式缓存未通过预览输入校验')
    return stock


def verify_preview(root, wiki, stock):
    frozen = set(stock['protectedUids'])
    mode = stock.get('mode', 'exhaustive')
    cfg = dict(config(root), lineupSimulationMode=mode)
    snapshot = (cfg, read(Path(root)/'rules.json'), [])
    kwargs = dict(refresh=False, triage_only=True, fifteen_at_start=frozen, snapshot=snapshot)
    if mode == 'daily':
        # Imported daily evidence is review-only. The normal service path creates the usable cache.
        first = preview(root, wiki, **kwargs)
        cache = read(Path(root)/LINEUP_STOCK_FILE, {})
        if cache.get('mode') != 'daily' or cache.get('cacheConfig') != stock['cacheConfig']:
            raise ValueError('日常预览没有生成与核对输入一致的缓存')
        with (patch('drive_disc_manager.lineup_daily.simulate_daily', side_effect=AssertionError('意外重新求解')),
              patch('drive_disc_manager.mys_panel.official_target', side_effect=AssertionError('意外重建面板'))):
            second = preview(root, wiki, **kwargs)
    else:
        cache = read(Path(root)/LINEUP_STOCK_FILE)
        with (patch('drive_disc_manager.lineup_stock.simulate', side_effect=AssertionError('意外重新求解')),
              patch('drive_disc_manager.mys_panel.official_target', side_effect=AssertionError('意外重建面板'))):
            first = preview(root, wiki, **kwargs)
            second = preview(root, wiki, **kwargs)
    for report in (first, second):
        if report['issues']:
            raise ValueError(' / '.join(report['issues']))
        if len(report['discs']) != len(stock['discs']):
            raise ValueError('预览盘数与正式缓存不一致')
        if {_uid(row) for row in report['discs'] if row.get('frozenFifteen')} != frozen:
            raise ValueError('预览没有保留同一轮初保护集合')
    if read(Path(root)/LINEUP_STOCK_FILE) != cache:
        raise ValueError('第二次预览改变了已核对的缓存')
    return first


def run(account, report, round_start, wiki=None, in_place=False):
    account = Path(account).resolve()
    home = account.parents[2]
    wiki = Path(wiki) if wiki else home/'plugin_data/wiki_data/zzz_translation.json'
    if not wiki.is_file():
        wiki = home/'plugins/inventory_scan/assets/wiki_data/zzz_translation.json'
    with ExitStack() as stack:
        if in_place:
            root = account
        else:
            root = Path(stack.enter_context(TemporaryDirectory(prefix='_lineup-import-', dir=account.parent)))
            for name in ACCOUNT_FILES:
                if (account/name).is_file():
                    copy2(account/name, root/name)
        game_data.attach(root)
        dictionary = read(wiki, {})
        cfg = config(root)
        names = equipment_names(dictionary)
        names.update(cfg.get('aliases', {}))
        stock = import_report(root, report, round_start, dictionary, names)
        result = verify_preview(root, wiki, stock)
        return dict(discs=len(result['discs']), scenarios=len(stock['scenarios']), mode=stock['mode'],
                    reviewOnly=stock.get('reviewOnly', False), protected=len(stock['protectedUids']),
                    cache=str(root/LINEUP_STOCK_FILE), inPlace=in_place)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('round_start', type=Path)
    parser.add_argument('--wiki', type=Path)
    parser.add_argument('--in-place', action='store_true', help='Write the validated cache and previews to the account; default uses a private temporary copy.')
    args = parser.parse_args()
    print(json.dumps(run(args.account, args.report, args.round_start, args.wiki, args.in_place), ensure_ascii=False))
