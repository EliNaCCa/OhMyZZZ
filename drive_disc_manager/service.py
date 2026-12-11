import json
import os
import time
from contextlib import ExitStack
from csv import Error as CSVError
from http.client import HTTPException
from pathlib import Path
from .planner import plan
from .maintenance import Deferred, exclusive
from .store import config, digest, equipment_names, known_agents, read, save, snapshot_path, preview_path
from .subscriptions import sync


def daily_preview_inventory(root, z):
    from .daily_stock import overlay
    return overlay(root, z)


LINEUP_STOCK_FILE = 'lineup-stock.json'
LINEUP_CACHE_REVISION = 'daily-positive-witness-v1'


def _has_lineup_cards(cfg):
    return any(profile.get('nativeTeamId') for profile in cfg['profiles'])


def _lineup_mode(cfg):
    mode = cfg.get('lineupSimulationMode', 'daily')
    if mode not in ('daily', 'exhaustive'):
        raise ValueError(f'未知的留盘模拟模式 {mode}')
    return mode


def _lineup_training(roster):
    # Equipped discs and the observed panel are reconciliation data, never retention-quality inputs.
    return [{key:value for key, value in row.items() if key not in ('discs', 'properties')} for row in roster]


def lineup_algorithm_revision(mode):
    """The active solver and every algorithm that can change its per-disc evidence."""
    if mode not in ('daily', 'exhaustive'):
        raise ValueError(f'未知的留盘模拟模式 {mode}')
    from .agent_potentials import catalog
    from .lineup_goals import GOAL_REVISION
    from .lineup_trials import TRIAL_REVISION
    from .owned_stock import STOCK_REVISION
    from .suit_bonuses import SUIT_SCORE_REVISION
    revisions = [LINEUP_CACHE_REVISION, STOCK_REVISION, GOAL_REVISION, SUIT_SCORE_REVISION,
                 TRIAL_REVISION, catalog()]
    if mode == 'daily':
        from .lineup_cards import DAILY_SCENARIO_REVISION
        from .lineup_daily import DAILY_REVISION
        revisions.extend((DAILY_SCENARIO_REVISION, DAILY_REVISION))
    return digest(revisions)


def lineup_report_current(report, cfg):
    """Reject a saved normal-entry plan when its mode or solver core is no longer current."""
    if not _has_lineup_cards(cfg):
        return True
    mode = _lineup_mode(cfg)
    return (report.get('lineupSimulationMode') == mode
            and report.get('lineupAlgorithm') == lineup_algorithm_revision(mode))


def _lineup_cache_config(cfg, roster, names, wiki, known_owned=()):
    # The public config digest stays as planner expects; these are the solver's other quality inputs.
    mode = _lineup_mode(cfg)
    inputs = [cfg['profiles'], cfg.get('overrides', {}), cfg.get('rinaPenPriority', False),
              cfg.get('lineupPriorityAgents', []) if mode == 'daily' else [], mode,
              _lineup_training(roster), names, wiki, sorted(known_owned), lineup_algorithm_revision(mode)]
    return digest(inputs)


def _cached_lineup_stock(root, cfg, rules, inventory, roster, names, wiki, cache_path=None):
    from .lineup_trials import TRIAL_REVISION
    cached = read(cache_path or root/LINEUP_STOCK_FILE, {})
    if (cached.get('inventory') == inventory and cached.get('config') == digest(cfg['profiles'])
            and cached.get('rules') == digest(rules) and cached.get('trialRevision') == TRIAL_REVISION
            and cached.get('mode', 'exhaustive') == _lineup_mode(cfg)
            and cached.get('cacheConfig') == _lineup_cache_config(cfg, roster, names, wiki, known_agents(root))):
        return cached
    return None


def reuse_lineup_stock(root, cfg, rules, inventory, names, wiki, *, cache_path=None):
    """Reuse the full-inventory simulation for live checks; never solve against a partial OCR view."""
    if not _has_lineup_cards(cfg):
        return None
    from .mys_roster import cached_roster
    cached = _cached_lineup_stock(root, cfg, rules, inventory, cached_roster(root), names, wiki, cache_path)
    if cached is not None:
        return cached
    return dict(inventory=inventory, config=digest(cfg['profiles']), rules=digest(rules),
                error='三队留盘模拟缓存已失效，请先用完整库存重新整理')


def _solve_lineup_stock(root, z, cfg, rules, names, wiki):
    from .mys_roster import cached_roster
    rows = cached_roster(root)
    cached = _cached_lineup_stock(root, cfg, rules, digest(z), rows, names, wiki)
    if cached is not None:
        return cached, cached.get('panelWarnings', [])

    from .lineup_cards import canonical
    from .native_team import profile_agent
    roster = {}
    for row in _lineup_training(rows):
        key = canonical(row.get('name'))
        if key:
            roster[key] = row
    wanted = set()
    for profile in cfg['profiles']:
        if not profile.get('nativeTeamId'):
            continue
        wanted.add(canonical(profile_agent(profile)))
        for candidates in profile.get('nativeCandidates', ()):
            wanted.update(canonical(name) for name in candidates)
        for variant in (profile.get('nativeVariants') or {}).values():
            wanted.update(canonical(name) for name in variant.get('roster', ()))
    wanted.discard('')

    from .mys_panel import official_target
    panels = {}
    for name in sorted(wanted):
        row = roster.get(name)
        if row is None:
            raise ValueError(f'{name} 缺少米游社养成缓存，请先读取角色养成')
        # Retention quality uses official training only; worn discs belong to safety and separate panel checks.
        panels[name] = official_target(row)
    mode = _lineup_mode(cfg)
    if mode == 'daily':
        from .lineup_daily import simulate_daily
        stock = simulate_daily(z, cfg, rules, names, roster, panels,
                               wiki=wiki, known_owned=known_agents(root))
    else:
        from .lineup_stock import simulate
        stock = simulate(z, cfg, rules, names, roster, panels, wiki=wiki, known_owned=known_agents(root))
    from .lineup_trials import TRIAL_REVISION
    stock.update(mode=mode, cacheConfig=_lineup_cache_config(cfg, rows, names, wiki, known_agents(root)),
                 cacheAlgorithm=lineup_algorithm_revision(mode), panelWarnings=[], panels=panels,
                 trialRevision=TRIAL_REVISION)
    save(root/LINEUP_STOCK_FILE, stock)
    return stock, []


def rule_snapshot(root, refresh=True):
    warnings = []
    if refresh and config(root)['auto_sync']:
        from . import game_data
        game_data.attach(root)
        game_data.sync_later(if_stale=True)
    if refresh and config(root)['auto_sync'] and time.time()-read(root/'rules.json',{}).get('updated',0) > 86400:
        try:
            sync(root)
        except (ValueError, OSError, CSVError, Deferred) as exc:
            message = '使用最近成功版本' if read(root/'rules.json', {}).get('fields') else '尚无可用规则快照'
            warnings.append(f'订阅失败，{message} · {exc}')
        # The tables that read the game's traffic are updated with the rules, on the same day's rhythm: they are
        # what lets a new game version be read before the plugin itself has a new release. When the download fails
        # nothing is said here: the tables already on disk are used, and most players never read the game's traffic
        # at all. It is said where it matters: when the listener meets a game version it has no table for.
        from .cn_live import sync_tables
        try:
            sync_tables(root)
        except (ValueError, OSError, HTTPException):
            pass
    # A player may edit local options while the upstream tables are downloading.
    with exclusive(root/'_rules'):
        return config(root), read(root/'rules.json',{}), warnings


def reassign_discards(root, wiki, pinned, planned, observed):
    """Drop only UID-bound discards observed in this run, then reallocate every enabled group."""
    if planned.get('dailyOcrCount'):
        raise ValueError('增量 OCR 待网络校准，不能用于游戏操作')
    if observed.get('source') != 'OhMyZZZ CN' or observed.get('exportInventory') != planned['inventory']:
        raise ValueError('本轮读盘与国服库存不符')
    fresh = set(observed['audit']['verifiedUids']) if observed['audit'].get('incremental') else None
    discarded = {d['id'] for d in observed['discs'] if d.get('exportUid') == d['id']
                 and d.get('trash') is True and d.get('markState') == 'marked'
                 and (fresh is None or d['id'] in fresh)}
    selected = {uid for result in planned['assignments'].values() for uid in result.get('ids', ())}
    if selected.isdisjoint(discarded):
        return planned
    cfg, rules, _ = pinned
    dictionary = read(wiki) if wiki and Path(wiki).is_file() else {}
    names = equipment_names(dictionary)
    names.update(cfg.get('aliases', {}))
    stock = reuse_lineup_stock(root, cfg, rules, planned['inventory'], names, dictionary)
    result = preview(root, wiki, snapshot=pinned, game_discards=discarded, expected_inventory=planned['inventory'],
                     fifteen_at_start=round_fifteen(planned), lineup_stock=stock)
    if result['issues']:
        raise ValueError('排除已弃置盘后配装未配齐 · ' + ' / '.join(result['issues']))
    return result


def saved_build_discs(report, names):
    names = set(names) - set(report.get('mysPanelProfiles', ()))
    saved = report.get('savedBuildDiscs', report.get('keptBuildDiscs', {}))
    builds = {name:keys for name, keys in saved.items() if name in names}
    for name, result in report.get('assignments', {}).items():
        if name in names and result.get('ids') and not result.get('error'):
            ids = set(result['ids'])
            keys = {r.get('buildId', r['fp']):r['pinKeys'][0] for r in report['discs']
                    if r.get('buildId', r['fp']) in ids and r.get('pinKeys')}
            if keys.keys() == ids:
                builds[name] = [keys[i] for i in result['ids']]
    return builds


def round_fifteen(report):
    return {row['exportUid'] for row in report['discs'] if row.get('frozenFifteen')}


def preview(root, wiki=None, refresh=True, *, snapshot=None, reuse_allocations=False, verified_game=False,
            cn_plan=None, field=None, game_discards=(), expected_inventory=None, triage_only=False, network_plan=None,
            daily=False, mys_targets=False, fifteen_at_start=None, lineup_stock=None, working_inventory=None):
    if daily and (verified_game or cn_plan is not None or network_plan is not None or field or game_discards
                  or working_inventory is not None):
        raise ValueError('增量 OCR 预览不能用于游戏操作')
    if any(item is not None and item.get('dailyOcrCount') for item in (cn_plan, network_plan)):
        raise ValueError('增量 OCR 待网络校准，不能用于游戏操作')
    cfg, rules, warnings = snapshot if snapshot is not None else rule_snapshot(root, refresh)
    warnings = list(warnings)
    inputs = dict(cfg, inventorySource='ocr') if verified_game else cfg
    canonical = read(snapshot_path(root, inputs))
    canonical_inventory = digest(canonical)
    if working_inventory is not None:
        if (inputs.get('inventorySource') != 'cn_export' or not isinstance(working_inventory, dict)
                or working_inventory.get('ocrBaseInventory') != canonical_inventory):
            raise ValueError('增量工作库存与当前国服基准不符')
        if (working_inventory.get('dailyOcrCount')
                or any(d.get('dailyOcr') for d in working_inventory.get('discs', []))):
            raise ValueError('未经锚点确认的增量 OCR 只能用于整理预览')
    planned_inventory = digest(working_inventory) if working_inventory is not None else canonical_inventory
    if expected_inventory is not None and planned_inventory != expected_inventory:
        raise ValueError('国服库存已更新，请重新整理')
    z = working_inventory if working_inventory is not None else canonical
    if daily and not verified_game and inputs.get('inventorySource') == 'cn_export':
        z = daily_preview_inventory(root, canonical)
    dictionary = read(wiki) if wiki and Path(wiki).is_file() else {}
    names = equipment_names(dictionary)
    names.update(cfg.get('aliases',{}))
    comparison = None
    game_stamp = None
    if inputs.get('inventorySource') == 'cn_export':
        from .inventory_comparison import compare_game_scan, compare_observations, saved_scan
        game_file = saved_scan(root)
        compare = compare_game_scan if game_file.name == 'inventory.json' else compare_observations
        try:
            with game_file.open(encoding='utf-8-sig') as game:
                game_stamp = os.fstat(game.fileno()).st_mtime_ns
                comparison = compare(canonical, json.load(game), names)
            comparison['gameStamp'] = game_stamp
        except FileNotFoundError:
            pass  # The export alone is enough to plan a build.
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            warnings.append('已按国服库存计算，上次扫描的穿戴记录不可用')
    history = read(root/'markers.json', {})
    from .optimizer import candidate_pool, NoBuildCandidates
    from .engine import managed
    with ExitStack() as stack:
        endpoint = cfg['optimizer_url']
        def ensure_endpoint():
            nonlocal endpoint
            if not endpoint:
                endpoint = stack.enter_context(managed(root))
            return endpoint
        def candidates(url, profile, discs, current):
            if not discs:
                raise NoBuildCandidates('缺少适用的驱动盘')
            return candidate_pool(ensure_endpoint(), profile, discs, current)
        # The UID plan applies each group's retain-all / quota setting. This pass adds game state.
        previous = read(preview_path(root, inputs), {}) if reuse_allocations or cfg['profiles'] else {}
        if previous.get('dailyOcrCount') and not z.get('dailyOcrCount'):
            previous = {}  # Provisional display allocations never seed an authoritative plan.
        profiles = {p['name']:p for p in cfg['profiles']}
        saved_builds = saved_build_discs(previous, profiles)
        for source in (network_plan, cn_plan):
            if source is not None:
                saved_builds.update(saved_build_discs(source, profiles))
        enabled = {name for name, profile in profiles.items() if profile.get('enabled', True)}
        kept_builds = {name:keys for name, keys in saved_builds.items() if name in enabled}
        inspection_cfg = cfg
        if cn_plan is not None:
            inspection_cfg = dict(cfg, profiles=[], reserve=0, reserve_rules=[], trimRecommended=True)
        elif triage_only:
            inspection_cfg = dict(cfg, profiles=[])
        calibrated = set()
        if mys_targets and not triage_only and not verified_game and cn_plan is None and network_plan is None:
            from .mys_panel import panel_target
            from .mys_roster import cached_roster
            from .roster import same_agent
            roster = cached_roster(root)
            resolved = []
            for profile in cfg['profiles']:
                if profile.get('nativeCreated') and profile.get('needsTarget'):
                    actor = profile['request']['characterName']
                    matches = [row for row in roster if same_agent(dictionary, actor, row['name'])]
                    if len(matches) == 1:
                        try:
                            target = panel_target(ensure_endpoint(), matches[0], names)
                        except (ValueError, KeyError, OSError) as exc:
                            warnings.append(f'{actor} · {exc}')
                        else:
                            note = target.pop('panelNote', None)
                            if note:
                                warnings.append(f'{actor} · {note}')
                            profile = dict(profile, request=target, enabled=True)
                            profile.pop('needsTarget')
                            calibrated.add(profile['name'])
                resolved.append(profile)
            inspection_cfg = dict(cfg, profiles=resolved)
        if lineup_stock is None and _has_lineup_cards(cfg):
            planned = cn_plan or network_plan
            if planned is not None:
                lineup_stock = reuse_lineup_stock(root, cfg, rules, planned['inventory'], names, dictionary)
            elif verified_game:
                inventory = z.get('exportInventory')
                lineup_stock = (reuse_lineup_stock(root, cfg, rules, inventory, names, dictionary) if inventory else
                                dict(error='现场库存缺少对应的三队留盘模拟，请先用完整库存重新整理'))
            else:
                try:
                    lineup_stock, panel_warnings = _solve_lineup_stock(root, z, cfg, rules, names, dictionary)
                    warnings.extend(panel_warnings)
                except Exception as exc:
                    # A missing team simulation must never turn into actionable single-disc scores.
                    lineup_stock = dict(inventory=digest(z), config=digest(cfg['profiles']), rules=digest(rules),
                                        error=f'三队留盘模拟失败 · {exc}')
        if cn_plan is not None and fifteen_at_start is None:
            fifteen_at_start = round_fifteen(cn_plan)
        report = plan(z,inspection_cfg,rules,names,candidates,
                      wiki=dictionary, known_owned=known_agents(root), history=history, comparison=comparison,
                      previous_preview=previous if reuse_allocations else None,
                      reserve_profiles=cfg['profiles'], fifteen_at_start=fifteen_at_start,
                      game_discards=game_discards, kept_builds=kept_builds if triage_only else None,
                      lineup_stock=lineup_stock)
    report['configuration'] = digest(cfg)
    if working_inventory is not None:
        report['ocrBaseInventory'] = canonical_inventory
        report['ocrLocalCount'] = sum(d.get('ocrLocal') is True for d in z['discs'])
    if cn_plan is not None:
        from .inventory_comparison import execution_plan
        from .loadout import fielded_profiles
        fielded = [p['name'] for p in fielded_profiles(cfg, field)] if field else []
        report = execution_plan(cn_plan, report, z, cfg=cfg, names=names, fielded=fielded)
    if network_plan is not None:
        from .inventory_comparison import network_marking_plan
        report = network_marking_plan(report, z, network_plan, read(snapshot_path(root, cfg)), names)
    if lineup_stock and lineup_stock.get('error') and lineup_stock['error'] not in report['issues']:
        report['issues'].append(lineup_stock['error'])
    if game_stamp is not None:
        report['gameStamp'] = game_stamp
        report['scanFile'] = game_file.name
    if comparison is not None:
        report['gameComparison'] = {key: value for key, value in comparison.items() if key != 'lastWorn'}
    if triage_only:
        report['triageOnly'] = True
    # Keep the last computed gear while a profile is disabled. Only enabled
    # profiles take part in today's locks, spares and per-disc team details.
    if calibrated:
        groups = {p.get('simultaneous') for p in profiles.values() if p['name'] in calibrated}
        report['mysPanelProfiles'] = sorted(p['name'] for p in profiles.values() if p.get('simultaneous') in groups)
    saved_builds.update(saved_build_discs(report, profiles))
    if calibrated:
        warnings.append('米游社配装按静态面板估算，战斗条件与音擎被动需另行核对。')
    if saved_builds:
        report['savedBuildDiscs'] = saved_builds
    kept_builds = {name:keys for name, keys in saved_builds.items() if name in enabled}
    if kept_builds:
        report['keptBuildDiscs'] = kept_builds
        for profile in cfg['profiles']:
            if profile['name'] in kept_builds:
                report['traceTeams'].setdefault(profile['name'], dict(
                    agent=(profile.get('request') or {}).get('characterName') or profile.get('agentKey'),
                    group=profile.get('simultaneous') or ''))
    daily_count = z.get('dailyOcrCount')
    if type(daily_count) is int and daily_count > 0:
        # Game actions and existing receipts keep using the verified CN digest.
        # The separate preview digest makes a changed OCR sidecar stale the page.
        report['previewInventory'] = report['inventory']
        report['inventory'] = canonical_inventory
        report['dailyOcrCount'] = daily_count
        warnings.append(f'增量 OCR 待网络校准 · {daily_count} 张新盘仅用于整理预览，不会自动标记、试强化或换装')
    report.update(warnings=warnings,generated=time.time(), mode='preview')
    save(preview_path(root, inputs),report)
    return report
