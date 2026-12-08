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
    result = preview(root, wiki, snapshot=pinned, game_discards=discarded, expected_inventory=planned['inventory'])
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


def preview(root, wiki=None, refresh=True, *, snapshot=None, reuse_allocations=False, verified_game=False,
            cn_plan=None, field=None, game_discards=(), expected_inventory=None, triage_only=False, network_plan=None,
            daily=False, mys_targets=False):
    if daily and (verified_game or cn_plan is not None or network_plan is not None or field or game_discards):
        raise ValueError('增量 OCR 预览不能用于游戏操作')
    if any(item is not None and item.get('dailyOcrCount') for item in (cn_plan, network_plan)):
        raise ValueError('增量 OCR 待网络校准，不能用于游戏操作')
    cfg, rules, warnings = snapshot if snapshot is not None else rule_snapshot(root, refresh)
    warnings = list(warnings)
    inputs = dict(cfg, inventorySource='ocr') if verified_game else cfg
    canonical = read(snapshot_path(root, inputs))
    canonical_inventory = digest(canonical)
    if expected_inventory is not None and canonical_inventory != expected_inventory:
        raise ValueError('国服库存已更新，请重新整理')
    z = canonical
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
        def candidates(url, profile, discs, current):
            nonlocal endpoint
            if not discs:
                raise NoBuildCandidates('缺少适用的驱动盘')
            if not endpoint:
                endpoint = stack.enter_context(managed(root))
            return candidate_pool(endpoint, profile, discs, current)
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
                            if not endpoint:
                                endpoint = stack.enter_context(managed(root))
                            target = panel_target(endpoint, matches[0], names)
                        except (ValueError, KeyError, OSError) as exc:
                            warnings.append(f'{actor} · {exc}')
                        else:
                            profile = dict(profile, request=target, enabled=True)
                            profile.pop('needsTarget')
                            calibrated.add(profile['name'])
                resolved.append(profile)
            inspection_cfg = dict(cfg, profiles=resolved)
        report = plan(z,inspection_cfg,rules,names,candidates,
                      wiki=dictionary, known_owned=known_agents(root), history=history, comparison=comparison,
                      previous_preview=previous if reuse_allocations else None,
                      reserve_profiles=cfg['profiles'],
                      game_discards=game_discards, kept_builds=kept_builds if triage_only else None)
    report['configuration'] = digest(cfg)
    if cn_plan is not None:
        from .inventory_comparison import execution_plan
        from .loadout import fielded_profiles
        fielded = [p['name'] for p in fielded_profiles(cfg, field)] if field else []
        report = execution_plan(cn_plan, report, z, cfg=cfg, names=names, fielded=fielded)
    if network_plan is not None:
        from .inventory_comparison import network_marking_plan
        report = network_marking_plan(report, z, network_plan, read(snapshot_path(root, cfg)), names)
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
