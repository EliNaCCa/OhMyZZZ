"""Produce a read-only plan from one pinned inventory, configuration and rule revision."""
from collections import Counter, defaultdict
from .optimizer import as_disc, candidate_pool, STATS
from .allocation import assign_group, group_conflict, reusable_assignments
from .drive_disc_manager_const import PLUGIN_VERSION
from .store import digest, equipment_keys, fingerprint, inventory, is_pinned, pin_keys, roll_base
from .subscriptions import effective, current_conflicts, known_main_stats, matrix_keys, with_set_rankings, SLOT_MAIN
from .owned_stock import STOCK_REVISION
from .reserve_policy import assess_growth, plan_reserves
from .roster import compile_roster, explain, parse_main, preview_bindings, roster_catalog, scanner_agent_key
from .stat_reading import MAIN_STAT_NAMES, checked_values
from .team_sets import team_plan_inputs


FROZEN15 = '满级盘（+15）只读'


def hold_fifteen(rows, *, stock):
    """+15 discs from the round's start rank as peers, but no plan may act on them in the game."""
    for row in rows:
        if not row.get('frozenFifteen') or row['marked']:
            continue
        for key in ('checkForDiscard', 'outgrown', 'upgrade'):
            row.pop(key, None)
        if row['review']:
            continue
        reason = FROZEN15 if stock else '满级盘（+15）'
        if reason not in row['reasons']:
            row['reasons'].append(reason)
        row['decision'] = '保留'


def unequip_before_salvage(rows):
    """Physical IDs whose discard mark still requires the player to remove them before dismantling."""
    result = []
    for row in rows:
        needed = (not row.get('frozenFifteen') and row.get('ownerState') == 'worn' and row.get('location')
                  and row['decision'] in ('弃置候选', '已弃置'))
        if needed:
            row['needsUnequip'] = True
            result.append(row.get('exportUid', row['fp']))
        else:
            row.pop('needsUnequip', None)
    return result


def main_damage_roles(profiles, catalog, wiki):
    from .roster import agent_id
    from .team_core import agent_traits, canonical_agent
    from .team_sets import _catalog_actors, _reachable_leads

    actors = _catalog_actors(catalog, wiki)
    traits = agent_traits()
    lineups, seen = defaultdict(list), set()
    for profile in profiles:
        team = profile.get('nativeTeamId')
        if not team or (not profile.get('enabled', True) and not profile.get('needsTarget')):
            continue
        lineups[team].append(profile['request'].get('characterName', ''))
        for key, variant in (profile.get('nativeVariants') or {}).items():
            if (team, key) in seen:
                continue
            seen.add((team, key))
            if _reachable_leads(variant['roster'], profile.get('nativeCandidates', ()), profile.get('nativeLinkedSlots')):
                lineups[team, key] = variant['roster']
    sole, shared = set(), set()
    for names in lineups.values():
        if len(names) != 3:
            continue
        damage = set()
        for name in names:
            trait = traits.get(canonical_agent(name), {})
            item = actors.get(agent_id(name))
            if item and trait.get('profession') in {'强攻', '异常', '命破', '锋御'}:
                damage.add(item['key'])
        (sole if len(damage) == 1 else shared).update(damage)
    return sole - shared


def card_stock_members(profiles, catalog, wiki):
    """Catalog keys that can appear in a saved card, or None without cards."""
    from itertools import product
    from .roster import agent_id
    from .team_sets import _catalog_actors

    cards = defaultdict(list)
    for profile in profiles:
        if team := profile.get('nativeTeamId'):
            cards[team].append(profile)
    if not cards:
        return None
    actors = _catalog_actors(catalog, wiki)

    def key(name):
        ident = agent_id(name)
        return actors[ident]['key'] if ident in actors else ident

    members = set()
    for card in cards.values():
        candidates = next((p['nativeCandidates'] for p in card if p.get('nativeCandidates')), ())
        if len(candidates) == 3:
            first, second, third = ([key(name) for name in slot] for slot in candidates)
            pairs = zip(second, third) if any(p.get('nativeLinkedSlots') for p in card) else product(second, third)
            lineups = ((lead, *pair) for lead, pair in product(first, pairs))
        else:
            lineups = [tuple(key(p['request'].get('characterName', '')) for p in card)]
        for lineup in lineups:
            if len(lineup) == 3 and all(lineup) and len(set(lineup)) == 3:
                members.update(lineup)
    return members


def assess_rules(row, cfg, fields, reverse, by_set, unresolved, excluded, *, matrix, local_matrix):
    identity = 'matrix/'+row['set']+'/'+row['slot']
    override_key = local_matrix.get(identity, identity)
    key = matrix.get(identity, override_key)
    main = row['main']
    fixed = {'1':'hp','2':'atk','3':'def'}.get(row['slot']) == main
    fixed_field = 'matrix/'+row['set']+'/4'
    verified_fixed = fixed and fixed_field in matrix
    if verified_fixed:
        row['recommendations'].append('已知套装固定主属性')
        stat = MAIN_STAT_NAMES[{'1': 'hp', '2': 'atk', '3': 'def'}[row['slot']]]
        row['ruleUses'].append((matrix[fixed_field], '', f'表里有这套盘，{row["slot"]} 号位固定为{stat}'))
    override = cfg['overrides'].get(override_key) or {}
    allowed = effective(fields.get(key),override)
    known = known_main_stats(row['slot'], fields.get(key+'/known',[]))
    excluded_locally = (key in fields and override.get('mode') == 'only'
                        and row['slot'] in ('4','5','6') and main in SLOT_MAIN[row['slot']] and main not in (allowed or ()))
    row['field'] = key
    if main in (allowed or []):
        row['recommendations'].append('套装主词条规则 · '+key)
    if row['slot'] in '456' or key in fields or override_key in cfg['overrides']:
        if excluded_locally:
            outcome = '个人「只接受」规则排除此主属性'
            row['explanation'].append(outcome)
        elif main in (allowed or []):
            outcome = '主属性符合'
        else:
            outcome = '主属性不符' if main in known else '该主属性缺少明确规则'
        row['ruleUses'].append((key, '', outcome))
    explain(row, by_set, unresolved, excluded)
    for agent in cfg['roster']:
        if row['set'] not in {reverse.get(s, s) for s in agent.get('sets',[])}:
            continue
        if verified_fixed:
            row['recommendations'].append('角色套装 · '+agent['name'])
            continue
        field = 'guide/'+agent['name']+'/slot'+row['slot']
        local = cfg['overrides'].get(field) or {}
        values = effective(fields.get(field), local) or []
        mappings = agent.get('mainMap') or {}
        direct, unknown = parse_main([value for value in values if value not in mappings])
        mapped = {stat for value in values if value in mappings for stat in mappings[value]}
        if main in direct or main in mapped:
            row['recommendations'].append('角色攻略 · '+agent['name'])
        elif not values and local.get('mode') != 'only':
            row['review'].append('角色用途待核 · '+agent['name'])
        elif unknown and any(value not in mappings for value in values):
            row['review'].append('角色词条映射待核 · '+agent['name'])
        row['ruleUses'].append((field, agent['name'], '个人套装与主属性映射'))
    if main not in known and not excluded_locally and not (row['recommendations'] or row['reasons']):
        row['review'].append('缺少明确规则')


def plan(z,cfg,rules,names,fetch_candidates=candidate_pool,*,wiki=None,known_owned=(),history=None,previous_preview=None,comparison=None,game_discards=(),kept_builds=None,reserve_profiles=None,
         fifteen_at_start=None, lineup_stock=None):
    """``fifteen_at_start``: IDs or fingerprints of discs already at +15 when this round began.
    None means every +15 disc in ``z`` (correct when ``z`` is the round's first reading)."""
    ds, _ = inventory(z, preview_only=True)
    stats_only = z.get('networkPreview') is True and z.get('source') == 'zzz-drive-exporter'
    if game_discards:
        if not stats_only or not set(game_discards) <= {d['id'] for d in ds}:
            raise ValueError('弃置盘与本次国服导出不符')
        ds = [dict(d, trash=True, markState='marked') if d['id'] in game_discards else d for d in ds]
    showcase = z.get('showcase') or {}
    shown = showcase.get('owners', {}) if stats_only and showcase.get('uid') == cfg.get('showcaseUid') else {}
    if shown:
        ds = [dict(d, location=shown[d['id']], ownerState='worn', ownerSource='showcase')
              if d['id'] in shown and not d.get('location') else d for d in ds]
    reader_owners = {}
    if z.get('networkPreview') is True and wiki:
        for raw in {d['location'] for d in ds if d.get('location')}:
            key = scanner_agent_key(wiki, raw)
            if key and key != raw:
                reader_owners[raw] = key
        ds = [dict(d, location=reader_owners[d['location']]) if d.get('location') in reader_owners else d for d in ds]
    from .marks import marker_for, owns_spare, scanned_identities, uid_index
    history = history or {}
    by_uid = uid_index(history)
    keys, counts = scanned_identities(ds, names)
    reverse = equipment_keys(names)
    def set_key(disc):
        return keys[disc['setKey']]

    # The scanner can export a Chinese title when its dictionary lacks a new set.
    # Live actions and marker history still use the raw scanner fingerprint.
    optimizer_names = {d['setKey']:names[set_key(d)] for d in ds if set_key(d) in names}
    base = roll_base(z)
    fields = with_set_rankings(rules.get('fields', {}), rules.get('sourceCells', {}))
    matrix, local_matrix = matrix_keys(fields), matrix_keys(cfg['overrides'])
    catalog = roster_catalog(z, fields, cfg, wiki or {}, known_owned)
    profiles, targets, pen_targets = team_plan_inputs(cfg['profiles'], reserve_profiles, catalog, fields,
                                                      cfg['overrides'], names, wiki or {}, rina=cfg.get('rinaPenPriority'))
    if targets:
        catalog = [dict(item, selected=True, owned=True) if item['key'] in targets and not item['excluded']
                   else item for item in catalog]
    if cfg.get('includeOwned', True):
        stock_profiles = cfg['profiles'] if reserve_profiles is None else reserve_profiles
        main_cs = main_damage_roles(stock_profiles, catalog, wiki or {})
        catalog = [dict(item, mainC=True) if item['key'] in main_cs else item for item in catalog]
        members = card_stock_members(stock_profiles, catalog, wiki or {})
        if members is not None:
            catalog = [dict(item, selected=item['key'] in members and not item['excluded'],
                            owned=item['owned'] or item['key'] in members) for item in catalog]
    by_set, unresolved, excluded = compile_roster(catalog, fields, cfg['overrides'], reverse,
                                                  set_targets=targets, pen_targets=pen_targets)
    stock = cfg.get('includeOwned', True)
    owned = [item for item in catalog if item['owned'] and item['selected'] and not item['excluded']]
    if stock:
        # An unused disc may still have a known build on a character outside the account.
        all_sets, _, _ = compile_roster([dict(item, selected=True) for item in catalog], fields,
                                        cfg['overrides'], reverse, set_targets=targets, pen_targets=pen_targets)
    if stats_only:
        slots = Counter((d['location'], d['slotKey']) for d in ds if d.get('location') and d.get('ownerSource') != 'showcase')
        if any(count > 1 for count in slots.values()):
            raise ValueError('同一代理人的一个号位有两张盘，请核对导出文件')
        ds = [dict(d, location='', ownerState='unknown', ownerSource='')
              if d.get('ownerSource') == 'showcase' and (d['location'], d['slotKey']) in slots else d for d in ds]
    last_worn = comparison['lastWorn'] if stats_only and comparison else {}
    owner_labels = {agent.get('code') or (agent.get('EN') or '').replace(' ', ''): agent['CHS']
                    for agent in (wiki or {}).get('character', {}).values() if agent.get('CHS')}
    by_piece = {}
    inputs = {}
    pending_groups = defaultdict(list)
    for profile in profiles:
        if profile.get('nativeCreated') and profile.get('needsTarget') and profile.get('simultaneous'):
            pending_groups[profile['simultaneous']].append(profile['request']['characterName'])
    enabled = [p for p in profiles if p.get('enabled', True) and p.get('simultaneous') not in pending_groups]
    for d in ds:
        fp = fingerprint(d)
        daily = d.get('dailyOcr') is True
        piece = d['id'] if stats_only and not daily else fp
        by_piece[piece] = d
        usable = counts[fp] == 1 and d.get('markState') != 'unknown' and d.get('ownerState') != 'unknown'
        if enabled and not d.get('trash') and ((stats_only and (not daily or counts[fp] == 1)) or usable):
            candidate = as_disc(d, optimizer_names, base)
            if candidate and stats_only:
                candidate['id'] = piece
            inputs[piece] = candidate
    assignments, groups, issues = {}, defaultdict(list), []
    for group, actors in pending_groups.items():
        reason = '缺少配装目标 · ' + '、'.join(actors)
        issues.append(group + ' · ' + reason)
        assignments.update((p['name'], {'error': reason}) for p in profiles if p.get('simultaneous') == group)
    used_by = defaultdict(list)
    if len({p['name'] for p in enabled}) != len(enabled):
        raise ValueError('配队方案名称重复')
    bindings = preview_bindings(enabled, wiki or {})
    binding_errors = {}
    labels = None
    planned_actors = set()
    baselines = {}
    for p in enabled:
        name = p['name']
        owner = bindings[name]
        if p.get('agentKey') and p['agentKey'] != owner:
            binding_errors[name] = f'「{name}」的角色绑定与当前扫描器字典不一致，请更新所选配队'
        if p.get('simultaneous'):
            # The game roster may already know a character while the icon scanner lags.
            # Identify the build for planning only. Physical ownership still needs the scanner key.
            from .challenge import agent_labels
            from .roster import agent_id
            if not owner and labels is None:
                try:
                    labels = agent_labels(wiki or {})
                except ModuleNotFoundError as exc:
                    if exc.name != 'zzz_od':
                        raise
                    labels = {}
            actor = owner or labels.get(agent_id(p['request'].get('characterName', '')))
            if actor and not owner:
                actor = scanner_agent_key(wiki or {}, actor) or actor
            if not actor:
                binding_errors[name] = f'「{name}」的角色名无法识别，请核对配装目标'
            elif (p['simultaneous'], actor) in planned_actors:
                binding_errors[name] = f'同一出场组里有两套{actor}的配装'
            planned_actors.add((p['simultaneous'], actor))
        # Unnamed (mutually exclusive) profiles cannot collide with a named group.
        group = ('group',p['simultaneous']) if p.get('simultaneous') else ('solo',name)
        current = {piece for piece, d in by_piece.items() if owner and d.get('location') == owner}
        if stats_only:
            # Use one observation for all six slots; never fill its gaps from older scans.
            direct = {piece for piece in current if by_piece[piece].get('ownerSource') != 'showcase'}
            if direct:
                source, current = 'export', direct
            elif current:
                source = 'showcase'
            else:
                source = 'scan'
                current = {piece for piece, actor in last_worn.items() if owner and actor == owner and not by_piece[piece].get('location')}
            if len(current) != 6 or {str(by_piece[piece]['slotKey']) for piece in current} != set('123456'):
                current = set()
            baselines[name] = source if current else 'unknown'
        groups[group].append((dict(p, agentKey=owner, discSetNames=names) if p.get('discSetPlans')
                              else dict(p, agentKey=owner), current))
    pool = [disc for disc in inputs.values() if disc and not disc['discarded']]
    inventory_hash = digest(z)
    allocation_key = digest([PLUGIN_VERSION, 'full-crit', inventory_hash, enabled, bindings, optimizer_names, reader_owners, last_worn, shown, cfg['optimizer_url']]) if enabled else None
    if allocation_key and game_discards:
        allocation_key = digest([allocation_key, sorted(game_discards)])
    saved = reusable_assignments(previous_preview, allocation_key, groups, pool)
    for (_,group_name), members in groups.items():
        try:
            errors = [binding_errors[p['name']] for p, _ in members if p['name'] in binding_errors]
            if errors:
                raise ValueError(' / '.join(errors))
            conflict = group_conflict(p for p, _ in members)
            if conflict:
                raise ValueError(conflict)
            results = ([(p, saved[p['name']]) for p, _ in members] if saved is not None else
                       assign_group(members, pool, cfg['optimizer_url'], fetch_candidates))
            for profile,result in results:
                name = profile['name']
                assignments[name] = dict(result, baselineSource=baselines[name]) if stats_only else result
                for fp in result['ids']:
                    used_by[fp].append('配队 · '+name)
        except Exception as exc:
            issues.append(group_name+' · '+str(exc))
            for profile,_ in members:
                assignments[profile['name']] = {'error':str(exc)}
    rows = []
    pins = set(cfg['pins'])
    saved_build_keys = {key for keys in (kept_builds or {}).values() for key in keys}
    for d in ds:
        fp = fingerprint(d)
        daily = d.get('dailyOcr') is True
        local = d.get('ocrLocal') is True
        piece = d['id'] if stats_only and not daily else fp
        why = list(used_by[piece])
        values = checked_values(d, base)
        uid = None if daily else (d['id'] if stats_only else d.get('exportUid'))
        disc_keys = pin_keys(d, names, reverse, fp, unique=counts[fp] == 1)
        # One record per physical disc, under the spelling of any reader and, with an export UID, any fingerprint.
        entry = marker_for(history, disc_keys, uid, by_uid)
        states = set(entry.get('conflict') or (entry.get('state'),))
        has_spare_receipt = ((counts[fp] == 1 or local) and d.get('lockState') == 'locked' and d.get('lock') is True
                             and owns_spare(entry, values, uid=uid))
        # The CN export can establish a lock's origin for ranking. Only game
        # controls can authorize its release, through a separate inspection plan.
        managed = has_spare_receipt and (stats_only or (d.get('markState') == 'unmarked' and d.get('trash') is False))
        if not stock and d.get('lock') is True and not managed:
            why.append('游戏内已锁定')
        manual_unlock = 'manual-unlock' in states
        if manual_unlock:
            why.append('手动解锁后保留')
        if 'manual-keep' in states:
            why.append('手动撤销弃置后保留')
        frozen = cfg['protect15'] and d['level'] == 15 and (
            fifteen_at_start is None or d['id'] in fifteen_at_start or fp in fifteen_at_start)
        if frozen and not stock:
            why.append('满级盘（+15）')
        row = dict(fp=fp, id=d['id'], set=set_key(d), slot=str(d['slotKey']), main=d['mainStatKey'],
                   level=d['level'], location=d.get('location',''), rolls={s['key']:1+s['upgrades']-base for s in d['substats']}, reasons=why, recommendations=[], explanation=[], review=[], ruleUses=[])
        row['rarity'] = d['rarity']
        if daily:
            row['dailyOcr'] = True
            row['explanation'].append('增量 OCR 待网络校准 · 仅参与整理预览')
        if local:
            # The shared execution machinery keys rows by exportUid; keep the OCR-only domain explicit so
            # receipts never present this persistent local identity as a network UID.
            row['ocrLocal'] = True
            row['localUid'] = d['id']
            row['explanation'].append('增量 OCR 本地编号 · 待网络校准')
        row['pinKeys'] = disc_keys
        if (stats_only or z.get('source') == 'OhMyZZZ CN') and not daily:
            row['exportUid'] = d['id']
            if not local:
                row['pinKeys'].insert(0, 'cn-uid/' + d['id'])
        if stats_only:
            row['buildId'] = d['id'] if daily and counts[fp] > 1 else piece
            if d.get('location'):
                row['ownerSource'] = d.get('ownerSource') or 'export'
            elif piece in last_worn:
                row['lastScanOwner'] = last_worn[piece]
                row['lastScanOwnerLabel'] = owner_labels.get(last_worn[piece], last_worn[piece])
        if d.get('location'):
            row['ownerLabel'] = owner_labels.get(d['location'], d['location'])
        if is_pinned(row, pins):
            why.append('手动保护')
        if is_pinned(row, saved_build_keys):
            why.append('已保存配装用盘')
        row['marked'] = d.get('trash') is True
        if frozen:
            row['frozenFifteen'] = True
        if 'ownerState' in d:
            row['ownerState'] = d['ownerState']
            if d['ownerState'] == 'unknown' and not stats_only:
                row['review'].append('穿戴者头像待复核')
        row['observedValues'] = values
        row['scannedLock'] = d.get('lockState', 'unknown')
        row['managedSpareLock'] = managed
        row['manualUnlock'] = manual_unlock
        row['manualKeep'] = 'manual-keep' in states
        if states & {'released', 'pending'}:
            row['review'].append('上轮标记操作等待现场对账')
        if 'conflict' in entry:
            row['review'].append('不同读法的标记记录不一致，留待复核')
        if managed:
            row['explanation'].append('锁定来源 · OhMyZZZ 备用名额')
        if 'observedValues' in d and not row['observedValues']:
            row['review'].append('本次扫描未核实完整的主副词条数值')
        if enabled and not row['marked'] and d['rarity'] == 'S' and piece in inputs and inputs[piece] is None:
            if d['setKey'] not in optimizer_names:
                row['review'].append('配装器缺少套装译名 · '+d['setKey'])
            elif d.get('mainStatValue') is None and d['level'] < 15 and not values:
                row['review'].append('配装器缺少主属性数值，请重新扫描')
            else:
                row['review'].append('主副词条无法用于配装搜索')
        if not stats_only and d.get('markState')=='unknown':
            row['review'].append('现场弃置状态待核')
        if not stats_only and d.get('lockState')=='unknown':
            row['review'].append('现场锁定状态待核')
        row['ambiguous'] = counts[fp] > 1 and not local
        if row['ambiguous'] and 'scanCell' in d:
            row['explanation'].append(f'本轮有 {counts[fp]} 张同属性实物盘，整组跳过换装和标记')
        if d.get('setKey')=='Unknown':
            # Kept on purpose (cn_equip.to_zood): the plugin does not know this suit yet, so it leaves the disc alone.
            suit = d.get('suitId') or '?'
            row['review'].append(f'插件还不认识这套驱动盘（套装编号 {suit}），更新游戏数据后请重新读取仓库')
            row['explanation'].append('套装不认识，这张盘不动')
        elif (row['ambiguous'] and not stats_only) or d['rarity']!='S' or not 3<=len(row['rolls'])<=4:
            row['review'].append('身份、品级或副词条待核')
        unknown = [stat for stat in row['rolls'] if stat not in STATS or STATS[stat][1] is None]
        if unknown:
            row['review'].append('无法识别的副词条 · '+'、'.join(unknown))
        unknown_main = row['main'] not in STATS or STATS[row['main']][2] is None
        if unknown_main:
            row['review'].append('无法识别的主词条 · '+row['main'])
        elif row['main'] not in SLOT_MAIN[row['slot']]:
            row['review'].append(f"{row['slot']} 号位不能出现此主属性 · {row['main']}")
        if row['main'] in row['rolls']:
            row['review'].append('主副词条重复')
        if d['rarity']=='S':
            assess_growth(row, cfg)
        rows.append(row)
    for row in rows:
        if row['rarity'] in ('A', 'B'):
            if row.get('frozenFifteen'):
                row.update(decision='待复核', qualityDecision='待复核')
                continue
            row.update(decision='交由内置拆解', qualityDecision='交由内置拆解', review=[])
            row['explanation'].append('按内置拆解的品级设置处理')
            continue
        if row['marked'] and not stock:
            if row['ambiguous']:
                row.update(decision='待复核',reasons=['游戏已标记弃置，实物属性重复'])
            elif any(key.startswith('prop') for key in (row['main'], *row['rolls'])) or row['set'] == 'Unknown':
                row.update(decision='待复核',reasons=['游戏已标记弃置，盘面数据待核'])
            else:
                row.update(decision='已弃置',reasons=['游戏已标记弃置'],review=[])
            continue
        checks = len(row['review'])
        if stock:
            row['ownedUses'] = {}
        assess_rules(row, cfg, fields, reverse, by_set, unresolved, excluded, matrix=matrix, local_matrix=local_matrix)
        if stock:
            from .owned_stock import describe_stock
            describe_stock(row, owned, all_sets)
        rule_checks = row['review'][checks:]
        if rule_checks:
            row['ruleReview'] = rule_checks
            if any(reason.startswith('配队 · ') for reason in row['reasons']):
                row['explanation'].extend(rule_checks)
                del row['review'][checks:]
        if issues:
            row['review'].append('有启用配队尚未完成计算')
    lineup_mode = cfg.get('lineupSimulationMode', 'daily') if lineup_stock is not None else None
    lineup_algorithm = lineup_stock.get('cacheAlgorithm') if lineup_stock is not None else None
    if lineup_stock is not None:
        error = lineup_stock.get('error')
        if not error:
            source = inventory_hash if stats_only else z.get('exportInventory')
            selected_profiles = cfg['profiles'] if reserve_profiles is None else reserve_profiles
            mode = lineup_stock.get('mode', 'exhaustive')
            if mode != lineup_mode:
                error = '整套模拟模式与当前设置不符'
            elif mode == 'exhaustive' and lineup_stock.get('partial'):
                error = '局部场景/窗口重评不能作为全仓整理依据'
            elif (lineup_stock.get('inventory') != source or lineup_stock.get('rules') != digest(rules)
                    or lineup_stock.get('config') != digest(selected_profiles)):
                error = '整套模拟与当前库存或配队规则不符'
            else:
                studied = lineup_stock['discs']
                if any(row.get('exportUid', row['id']) not in studied for row in rows):
                    error = '整套模拟缺少本次库存实物'
        if error:
            issues.append(error)
            for row in rows:
                row['review'].append(error)
        else:
            for row in rows:
                row.update(studied[row.get('exportUid', row['id'])], lineupMode=mode)
            if mode == 'exhaustive':
                # Exhaustive report imports may carry scenes without their derived per-disc review field.
                from .lineup_stock import add_review_only_evidence
                add_review_only_evidence(rows, lineup_stock.get('scenarios', []))
    coverage = plan_reserves([row for row in rows if row['rarity'] not in ('A', 'B')], cfg, reverse, stats_only=stats_only)
    hold_fifteen(rows, stock=stock)
    if lineup_stock is not None and error:
        for row in rows:
            row['decision'] = row['qualityDecision'] = '待复核'
            for key in ('upgrade', 'checkForDiscard', 'outgrown', 'markConflict'):
                row.pop(key, None)
    for row in rows:
        if row.get('dailyOcr'):
            # Provisional rows may rank and protect through their canonical fingerprint,
            # but none of these fields may authorize a later game action.
            for key in ('checkForDiscard', 'upgrade', 'upgradeFloor', 'spendingFloors', 'outgrown'):
                row.pop(key, None)
    from .disc_trace import rule_book
    evidence = rule_book(rows, rules, cfg['overrides'], current_conflicts(rules, cfg['overrides']))
    teams = {p['name']:dict(agent=(p.get('request') or {}).get('characterName') or p.get('agentKey'),
                            group=p.get('simultaneous') or '') for p in enabled}
    return dict(managerVersion=PLUGIN_VERSION, stockRevision=STOCK_REVISION, ownedStock=stock, fullCritPriority=True, networkPreview=z.get('networkPreview') is True, readerOwners=reader_owners,
                lineupSimulationMode=lineup_mode, lineupAlgorithm=lineup_algorithm,
                inventory=inventory_hash, rules=rules.get('version'), configuration=digest(cfg), assignments=assignments,
                previewBindings=bindings, allocationKey=allocation_key, reusedAssignments=saved is not None,
                traceRules=evidence, traceTeams=teams,
                issues=issues, roster=[a for a in catalog if a['selected']], reserveCoverage=coverage,
                unequipBeforeSalvage=unequip_before_salvage(rows),
                qualityCounts=dict(Counter(r['qualityDecision'] for r in rows)) if stock else {},
                counts=dict(Counter(r['decision'] for r in rows)), discs=rows)
