"""Values and sources used at planning time, shared across the inventory report."""
from .subscriptions import effective, field_tabs


def rule_book(rows, rules, overrides, conflicts):
    keys = {key for row in rows for key, _, _ in row['ruleUses']}
    book = {}
    for key in sorted(keys):
        remote = rules.get('fields', {}).get(key)
        local = overrides.get(key) or {}
        conflict = conflicts.get(key)
        book[key] = dict(remote=remote, mode=local.get('mode', 'inherit'), local=local.get('values'),
                         active=effective(remote, local), old=conflict['old'] if conflict else None,
                         conflict=bool(conflict), tabs=field_tabs(rules, key),
                         sourceCells=rules.get('sourceCells', {}).get(key, {}),
                         formerSource=key in rules.get('formerOrigins', {}))
        if conflict and conflict.get('cellChanges'):
            book[key]['cellChanges'] = conflict['cellChanges']
    return book


def teams_for_disc(report, row):
    teams = report.get('traceTeams', {})
    uses = {name:result for name, result in report.get('assignments', {}).items()
            if not result.get('error') and row.get('buildId', row['fp']) in result.get('ids', ())}
    if '已保存配装用盘' in row.get('reasons', ()):
        keys = set(row.get('pinKeys') or [row['fp']])
        for name, saved in report.get('keptBuildDiscs', {}).items():
            if not keys.isdisjoint(saved) and name not in uses:
                uses[name] = dict(reason='已保存配装用盘')
    return [(name, teams.get(name, {}), result) for name, result in uses.items()]


def main_stat_miss(row, fields, overrides):
    from .roster import stat_parts
    from .stat_reading import MAIN_STAT_NAMES
    uses = {}
    slot = row['slot']
    for key, agent, outcome in row['ruleUses']:
        if not agent or outcome != '主属性不符' or not key.endswith('/slot' + slot):
            continue
        values = effective(fields.get(key), overrides.get(key))
        stats, unknown = stat_parts('slot' + slot, values or [])
        if unknown or not stats.issubset(MAIN_STAT_NAMES):
            return ''
        if stats:
            uses.setdefault(agent, set()).update(stats)
    details = [agent + '推荐' + '、'.join(MAIN_STAT_NAMES[s] for s in sorted(stats))
               for agent, stats in uses.items()]
    if details:
        return f"{slot} 号位 · " + ' / '.join(details)
    if any(not agent and outcome in ('主属性不符', '个人「只接受」规则排除此主属性') for _, agent, outcome in row['ruleUses']):
        return '这项主属性不在当前套装规则里'
    return ''


def opening_explanation(row, *, needs_comparison=False):
    """Format the shared +0 evidence without deriving a score from a developed disc."""
    from .game_data import stat_label
    notes = []
    opening = list(row.get('openingUses', ()))
    if row['level'] == 0 and row.get('ownedUses'):
        # Quotas can leave no trial floor at all. The owned uses still have opening evidence to show.
        from .owned_stock import use_opening
        for role in row['ownedUses'].values():
            evidence = use_opening(row, role)
            if not any(use.get('label') == evidence['label']
                       and use.get('weightSource') == evidence['weightSource'] for use in opening):
                opening.append(evidence)
    for field, prefix in (('openingUses', ''), ('futureOpeningUses', '未来用途 · ')):
        for use in opening if field == 'openingUses' else row.get(field, ()):
            # Receipts may carry this evidence forward to a developed disc. A fresh reading at +3
            # has no such evidence, so its current rolls must never be presented as its opening.
            if use.get('level') != 0 or not use.get('initialRolls'):
                continue
            stats = '、'.join(
                f"{stat_label(item['stat'])} {item['score']/10:.1f} 分"
                f"（{item['rolls']} 档 × {item['weight']/10:.1f}）"
                for item in use['statScores']) or '无已出现词条'
            priority = '、'.join(stat_label(stat) for stat in use['priorityHits']) or '无'
            outcome = '达到起手门槛' if use['passes'] else '未达起手门槛'
            if needs_comparison and use['passes']:
                outcome += '，尚需与同类成品比较'
            notes.append(
                f"起手权重 · {prefix}{use['label']}｜{stats}"
                f"｜总分 {use['score']/10:.1f} / 门槛 {use['requiredScore']/10:.1f} 分"
                f"｜有效 {use['hits']} / {use['requiredHits']} 条"
                f"｜首要命中 {priority}（首要线 {use['priorityWeight']/10:.1f} 分/档）"
                f"｜权重来源 {use.get('weightSource') or '未记录'}｜{outcome}")
    if not notes and row['level'] > 0 and row.get('ownedUses'):
        notes.append(f"起手权重 · 缺少可追溯 +0 盘面，当前 +{row['level']} 分数不作为起手分")
    return notes


def probe_trace(record, cfg, rules, wiki, known_owned, *, comparison=None):
    """Explain the last verified observation without fabricating an inventory or allocation."""
    from .optimizer import STATS
    from .planner import assess_rules
    from .roster import roster_catalog, compile_roster
    from .store import equipment_names, equipment_keys, equipment_key, fingerprint, is_pinned, pin_keys
    from .subscriptions import current_conflicts, with_set_rankings
    from .team_sets import team_plan_inputs
    if record.get('status') != 'verified':
        raise ValueError('需要先读一张盘')
    disc = record['disc']
    names = equipment_names(wiki) | cfg.get('aliases', {})
    reverse = equipment_keys(names)
    values = disc['observedValues']
    reasons = []
    if disc['lockState'] == 'locked' and not cfg.get('includeOwned', True):
        reasons.append('读取时游戏内已锁定')
    if not cfg.get('includeOwned', True) and cfg['protect15'] and disc['level'] == 15:
        reasons.append('满级盘（+15）')
    rolls = {}
    if disc['rarity'] == 'S':
        for key, quantity in values['subs'].items():
            step = STATS.get(key, (None, None))[1]
            if step and 1 <= round(quantity/step) <= 6 and abs(round(quantity/step)*step-quantity) < 1e-6:
                rolls[key] = round(quantity/step)
    row = dict(fp=disc['fingerprint'], set=equipment_key(disc['setKey'], names, reverse), slot=str(disc['slotKey']),
               level=disc['level'], main=next(iter(values['main'])), observedValues=values, rolls=rolls,
               reasons=reasons, recommendations=[], review=[], explanation=[], ruleUses=[],
               decision='单盘观察', marked=disc['markState']=='marked')
    # Older probes omitted the raw rolls. Only recover their aliases on an exact hash match.
    original = disc if 'substats' in disc else dict(disc, mainStatKey=row['main'],
                    substats=[dict(key=key, upgrades=n) for key, n in rolls.items()])
    if fingerprint(original) == row['fp']:
        # One observation with no inventory to count copies: the trace only explains a pin, it acts on nothing.
        row['pinKeys'] = pin_keys(original, names, reverse, row['fp'], unique=True)
    if is_pinned(row, cfg['pins']):
        reasons.append('手动保护')
    if 'ownerState' in disc:
        row.update(ownerState=disc['ownerState'], location=disc.get('location', ''))
    stock = cfg.get('includeOwned', True)
    if row['marked'] and not stock:
        row['reasons'] = ['读取时游戏已标记弃置']
    else:
        if disc.get('ownerState') == 'unknown':
            row['review'].append('穿戴者头像待复核')
        if disc['rarity'] == 'S' and len(rolls) == len(values['subs']):
            from .reserve_policy import assess_growth
            assess_growth(row, cfg)
        fields = with_set_rankings(rules.get('fields', {}), rules.get('sourceCells', {}))
        catalog = roster_catalog({'discs':[disc]}, fields, cfg, wiki, known_owned)
        _, targets, pen_targets = team_plan_inputs((), cfg['profiles'], catalog, fields, cfg['overrides'], names, wiki,
                                                   rina=cfg.get('rinaPenPriority'))
        if targets:
            catalog = [dict(item, selected=True, owned=True) if item['key'] in targets and not item['excluded']
                       else item for item in catalog]
        if cfg.get('includeOwned', True):
            row['ownedUses'] = {}
        from .subscriptions import matrix_keys
        assess_rules(row, cfg, fields, reverse, *compile_roster(catalog, fields, cfg['overrides'], reverse,
                                                                 set_targets=targets, pen_targets=pen_targets),
                     matrix=matrix_keys(fields), local_matrix=matrix_keys(cfg['overrides']))
        if cfg.get('includeOwned', True):
            from .owned_stock import BLANKET, apply_stock, describe_stock, future_crit_protected
            from .potential import group_key
            from .reserve_policy import normalized_rule
            all_sets, _, _ = compile_roster([dict(item, selected=True) for item in catalog], fields,
                                            cfg['overrides'], reverse, set_targets=targets, pen_targets=pen_targets)
            describe_stock(row, [item for item in catalog if item['selected'] and item['owned'] and not item['excluded']], all_sets)
            if row['level'] == 0 and row['ownedUses']:
                from .owned_stock import use_opening
                row['openingUses'] = [use_opening(row, use) for use in row['ownedUses'].values()]
            row['reasons'] = [r for r in row['reasons'] if r not in BLANKET]
            if future_crit_protected(row, cfg):
                row['reasons'].append('四词条双暴胚子')
                row['probeAdvice'] = '保留在 +0'
            if not row['review'] and not row['reasons'] and row.get('development'):
                if not row['ownedUses']:
                    row['probeAdvice'] = ('+0 候选胚子，等全仓比较' if row.get('embryoScore', 0) >= 2 else '当前代理人用不上')
                elif not comparison:
                    row['probeAdvice'] = '等完整库存比较同类成品'
                    from .reserve_policy import max_useful_rolls, usable_stats
                    for role in row['ownedUses'].values():
                        keys = usable_stats(row, role['stats'])
                        ceiling = max_useful_rolls(row['level'], rolls, keys)
                        row['explanation'].append(f"按{role['label']}的副词条，升满最多 {ceiling} 档")
                elif row['level'] < 15:
                    # Only completed peers set a trial's threshold. A single observation cannot set the global +0 budget.
                    peers = comparison[0].get(group_key(row), ())
                    candidates = [dict(peer) for peer in peers]
                    trial = dict(row, id='probe', ambiguous=False)
                    limits = dict(cfg, reserve_rules=[normalized_rule(r, reverse) for r in cfg['reserve_rules']])
                    apply_stock([trial, *candidates], limits)
                    row['explanation'] = trial['explanation']
                    for key in ('openingUses', 'futureOpeningUses'):
                        if key in trial:
                            row[key] = trial[key]
                    if trial.get('upgrade'):
                        row['trialUse'] = trial['upgrade']
                        row['probeAdvice'] = f"可试到 +{trial['upgrade']['target']}"
                    else:
                        row['probeAdvice'] = '建议弃置'
        elif (disc.get('ownerState') == 'bag' and disc['lockState'] == 'unlocked' and not disc.get('location')
                and disc.get('markState') == 'unmarked' and not row['review']
                and all(reason == '四词条双暴胚子' for reason in row['reasons'])):
            from .reserve_policy import matching_rules, normalized_rule, upgrade_advice
            quotas = [normalized_rule(rule, reverse) for rule in cfg['reserve_rules']]
            limits, _ = matching_rules(row, dict(cfg, reserve_rules=quotas))
            from .potential import probe_floor, verdict
            floor = probe_floor(row, limits, comparison) if comparison else []
            advice = upgrade_advice(row, limits, floor)
            if advice:
                row['trialUse'] = advice
                row['probeAdvice'] = f"可试到 +{advice['target']} · {advice['purpose']}"
                suffix = '，看第四条副词条' if len(rolls) == 3 else ''
                source = '按单盘词条' if comparison is None else '对照' + comparison[1]
                row['explanation'].append(source + '，' + advice['reason'] + suffix)
            elif comparison and (reason := verdict(row['level'], rolls, floor)):
                row['probeAdvice'] = '跳过试强化'
                row['explanation'].append(f'对照{comparison[1]}，{reason}，跳过试强化')
            elif comparison and upgrade_advice(row, limits):
                row['probeAdvice'] = '暂缓强化'
                row['explanation'].append(f'对照{comparison[1]}，暂缓强化')
            elif not row['recommendations'] and not row['reasons']:
                miss = main_stat_miss(row, fields, cfg['overrides'])
                if miss:
                    row['probeAdvice'] = '不建议试强化'
                    row['explanation'].append(miss)
    if row['marked'] and not stock:
        row['probeAdvice'] = '已弃置'
    elif disc.get('location') and row.get('probeAdvice') == '建议弃置':
        row['probeAdvice'] = '建议弃置 · 需卸下后拆解'
    elif disc['lockState'] == 'locked' and not stock:
        row['probeAdvice'] = '已锁定'
    elif '手动保护' in row['reasons']:
        row['probeAdvice'] = '手动保留'
    elif row['review']:
        row['probeAdvice'] = '待核对'
    if stock and row['marked']:
        row['explanation'].append('读取时游戏已标记弃置，按全仓排名核对是否需要取消弃置')
    opening = row.get('trialUse', {}).get('opening')
    if row['level'] == 0 and opening and not row.get('openingUses'):
        purpose = row['trialUse']['purpose']
        source = next((use.get('weightSource') for use in row.get('ownedUses', {}).values()
                       if use['label'] == purpose), '备用规则')
        row['openingUses'] = [dict(opening, label=purpose, weightSource=source)]
    row['explanation'].extend(note for note in opening_explanation(row, needs_comparison=comparison is None)
                              if note not in row['explanation'])
    return row, dict(rules=rules.get('version'), traceRules=rule_book([row], rules, cfg['overrides'],
                                                                     current_conflicts(rules,cfg['overrides'])))
