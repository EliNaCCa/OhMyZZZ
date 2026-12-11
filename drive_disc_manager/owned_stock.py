"""Rank completed discs by weighted substats, then compare a growing disc's +15 ceiling to those picks.

Scores are integer tenths (``disc_scoring``). Each agent weighs substats by its own subscription or manual rule,
else by its profession's default. A use's spare list takes +15 discs strictly above the quality floor while it has
free slots; once full, a newcomer has to strictly beat the lowest pick. A disc at the use's theoretical limit
always ties in, beyond the quota if need be.
"""
from collections import defaultdict

from .disc_scoring import QUALITY_FLOOR, ceiling, opening_evidence, perfect, score as weighted
from .game_data import stat_label
from .reserve_policy import DEFAULT_STATS, SELECTORS, matching_rules, max_useful_rolls, usable_stats


STOCK_REVISION = 6
EMBRYO = '备用 · 未强化胚子'
TRIAL = '试强化'
BLANKET = {'满级盘（+15）', '四词条双暴胚子'}
# A player's own purpose (偏暴击 and the like) lists its stats without ranking them: each counts as a top roll.
PURPOSE_WEIGHT = 10


def role_weights(role):
    """An ``ownedUses`` entry's weights. A report written before weights counts each listed stat as a top roll."""
    return role['weights'] if 'weights' in role else dict.fromkeys(role['stats'], PURPOSE_WEIGHT)


def role_weight_source(role):
    return role.get('weightSource') or ('旧报告词条（等权）' if 'weights' not in role else '角色规则（未标注）')


def use_opening(row, role, *, future=False):
    """One owned use's traceable +0 record; never infer an opening from developed lines."""
    if row['level'] != 0:
        raise ValueError('只能从真实 +0 盘面生成起手证据')
    evidence = opening_evidence(row['rolls'], row['main'], row['slot'], use_weights(row, role_weights(role)),
                                future=future, main_c=role.get('mainC', False))
    return dict(label=role['label'], weightSource=role_weight_source(role), level=0,
                initialRolls=dict(row['rolls']), **evidence)


def opening_note(label, evidence, source=None):
    priority = '、'.join(stat_label(stat) for stat in evidence['priorityStats']) or '无'
    hits = '、'.join(stat_label(stat) for stat in evidence['priorityHits']) or '无'
    note = (f"{label}起手 {evidence['score']/10:.1f}/{evidence['requiredScore']/10:.1f} 分、"
            f"有效 {evidence['hits']}/{evidence['requiredHits']} 条；优先词条 {priority}（命中 {hits}）；"
            f"权重来源 {source or '未标注'}")
    if (evidence['baseRequiredScore'] > evidence['standardRequiredScore']
            or evidence['baseRequiredHits'] > evidence['standardRequiredHits']):
        note += (f"；原规 {evidence['baseRequiredScore']/10:.1f} 分/{evidence['baseRequiredHits']} 条"
                 f"高于新标 {evidence['standardRequiredScore']/10:.1f} 分/{evidence['standardRequiredHits']} 条，取原规")
    return note


def future_crit_protected(row, cfg):
    """Extra protection for an unspent four-line double-crit disc with no current use."""
    return (cfg.get('protectNaturalCrit', True) and row['level'] == 0 and not row.get('ownedUses')
            and (row.get('development') or {}).get('initial') == 4
            and {'crit_', 'crit_dmg_'} <= row['rolls'].keys())


# Future uses of a suit whose main stat a suit rule recommends without naming an agent.
GENERIC_FUTURES = (('通用双暴', DEFAULT_STATS), ('通用异常', ('anomProf', 'atk_', 'pen')))


def use_weights(row, weights):
    """The weights this disc's main stat leaves possible as substats."""
    keys = set(usable_stats(row, weights))
    return {stat: weight for stat, weight in weights.items() if stat in keys and weight > 0}


def describe_stock(row, owned, all_sets):
    from .roster import agent_id, identifier
    agents = row.setdefault('ownedUses', {})
    by_key = {a['key']:a for a in owned}
    scoring = None
    for hint in row['recommendations']:
        if hint.startswith(('角色套装 · ', '角色攻略 · ')):
            key = agent_id(hint.split(' · ', 1)[1])
            if key in by_key:
                if scoring is None:
                    scoring = {entry[0].get('key'): entry[-1] for entries in all_sets.values() for entry in entries}
                found = scoring.get(key) or dict(weights={}, source=None)
                agents.setdefault(key, dict(label=by_key[key]['label'], stats=sorted(found['weights']),
                                            weights=dict(found['weights']), weightSource=found['source']))
    if not owned:
        row['review'].append('尚未读到已选代理人')
    if any(not use_weights(row, role_weights(role)) for role in agents.values()):
        row['review'].append('适用代理人的副词条规则待补齐')
    if agents or row['level'] != 0:
        return
    # Future-only protection has its own +0 evidence and embryo budget. It never creates spending advice.
    fixed = row['slot'] in ('1', '2', '3')
    futures = [(item['label'], found['weights'], found['source'])
               for item, _, slots, _, _, _, found in all_sets.get(identifier(row['set']), ())
               if fixed or any(row['main'] in stats for _, stats, _ in slots.get(row['slot'], ()))]
    if row['recommendations']:
        futures += [(label, dict.fromkeys(stats, PURPOSE_WEIGHT), '套装主属性规则（等权）')
                    for label, stats in GENERIC_FUTURES]
    best = None
    opening_uses = []
    for label, weights, source in futures:
        weights = use_weights(row, weights)
        if not weights:
            continue
        evidence = opening_evidence(row['rolls'], row['main'], row['slot'], weights, future=True)
        record = dict(label=label, weightSource=source or '角色规则（未标注）', level=0,
                      initialRolls=dict(row['rolls']), **evidence)
        opening_uses.append(record)
        if evidence['passes']:
            candidate = evidence['score'] - evidence['requiredScore'], evidence['score'], label
            if best is None or candidate > best[0]:
                best = candidate, record
    row['futureOpeningUses'] = opening_uses
    row['embryoScore'] = best[1]['score'] if best else 0
    if best:
        record = best[1]
        row['embryoUse'] = dict(record)
        row['explanation'].append(opening_note('未来用途 · '+record['label'], record, record['weightSource']))


def stock_count(base, users):
    if not users:
        return 0
    return None if base is None else (base * (users + 1) + 1) // 2


def stable_key(row):
    return row['level'], tuple(sorted(row['rolls'].items())), row['id']


def floors_and_picks(ready, uses, limit):
    """Give each agent a first pick when space permits, then fill shared slots by weighted score.

    ``uses`` maps a label to its weights. A +15 disc enters strictly above the quality floor, or at its use's
    theoretical limit. Every disc at a limit is kept even past the quota. Each use's floor is the score a growing
    disc has to strictly beat: the quality floor while slots are free, else the lowest pick.
    """
    if limit == 0 or not uses:
        return set(), []
    tops = {label: perfect('', weights) for label, weights in uses.items()}

    def points(row, label):
        return weighted(row['rolls'], uses[label])

    def qualifies(row, label):
        value = points(row, label)
        return value > QUALITY_FLOOR or value == tops[label] > 0

    picked = {}
    def pick(labels):
        candidates = [(max(points(row, label) for label in labels),
                       bool(row['reasons'] or row.get('managedSpareLock')), stable_key(row), row)
                      for row in ready if row['id'] not in picked and any(qualifies(row, label) for label in labels)]
        if not candidates:
            return False
        value, _, _, row = max(candidates, key=lambda item: item[:3])
        picked[row['id']] = value
        return True

    if limit is None:
        for row in ready:
            values = [points(row, label) for label in uses if qualifies(row, label)]
            if values:
                picked[row['id']] = max(values)
    else:
        if len(uses) <= limit:
            for label in sorted(uses):
                pick([label])
        while len(picked) < limit and pick(uses):
            pass
        for row in ready:
            limits = [points(row, label) for label in uses if points(row, label) == tops[label] > 0]
            if limits and row['id'] not in picked:
                picked[row['id']] = max(limits)
    full = limit is not None and len(picked) >= limit
    line = min(picked.values()) if full else QUALITY_FLOOR
    return set(picked), [dict(label=label, stats=sorted(weights), weights=weights, minimum=line,
                              perfect=tops[label], full=full) for label, weights in uses.items()]


def _weighted_chance(row, use):
    """(passes, margin, failure note, advice fields, +0 evidence) for one weighted use."""
    weights, label, line = use['weights'], use['label'], use['minimum']
    source = use.get('weightSource')
    evidence = None
    if row['level'] == 0:
        evidence = opening_evidence(row['rolls'], row['main'], row['slot'], weights,
                                    main_c=use.get('mainC', False))
        if not evidence['passes']:
            margin = min(evidence['hits'] - evidence['requiredHits'],
                         evidence['score'] - evidence['requiredScore'], len(evidence['priorityHits']) - 1)
            return False, margin, None, None, evidence
    top = ceiling(row['level'], row['rolls'], row['main'], weights)
    current = weighted(row['rolls'], weights)
    if not (top > line or top == use['perfect'] > 0):
        bar = f"同类末位 {line/10:.1f} 分" if use['full'] else f"质量下限 {line/10:.1f} 分"
        return False, top - line, f"{label}升满最高 {top/10:.1f} 分，需要超过{bar}", None, evidence
    target = (row['level'] // 3 + 1) * 3
    bar = '可并列理论满分' if top == use['perfect'] and top <= line else f"需超过 {line/10:.1f} 分"
    reason = f"{label}现有 {current/10:.1f} 分，升满最高 {top/10:.1f} 分，{bar}，试到 +{target}"
    if evidence is not None:
        reason = opening_note(label, evidence, source) + '；' + reason
    advice = dict(target=target, purpose=label, stats=use['stats'], score=current, ceiling=top,
                  rolls=sum(count for stat, count in row['rolls'].items() if stat in weights), reason=reason)
    opening = (dict(label=label, weightSource=source or '未标注', level=0, initialRolls=dict(row['rolls']), **evidence)
               if evidence is not None else (row.get('upgrade') or {}).get('opening'))
    if opening is None:
        opening = next((item for item in row.get('openingUses', ()) if item['label'] == label), None)
    if opening is not None:
        advice['opening'] = opening
    return True, top - line, '', advice, evidence


def _rolls_chance(row, use):
    """A pre-weight receipt can finish an existing tier, but can never authorize a new +0 trial."""
    if row['level'] == 0:
        return False, -10**9, f"{use['label']}旧门槛缺少权重，请重新整理", None, None
    maximum = max_useful_rolls(row['level'], row['rolls'], use['stats'])
    if maximum < use['minimum']:
        return False, maximum - use['minimum'], f"{use['label']}最多 {maximum} 档有效词条，入选需要 {use['minimum']} 档", None, None
    target = (row['level'] // 3 + 1) * 3
    good = sum(row['rolls'].get(stat, 0) for stat in use['stats'])
    return True, maximum - use['minimum'], '', dict(
        target=target, purpose=use['label'], stats=use['stats'], rolls=good, score=good,
        reason=f"{use['label']}最多 {maximum} 档，入选需要 {use['minimum']} 档，试到 +{target}"), None


def trial_result(row, floor):
    """Re-judge one disc against its plan's floors after any read: (advice for the next tier, or None; why not).

    Only this disc's score and +15 ceiling are recomputed; the floors stay those of the plan that started it.
    A +0 disc also has to reach every part of its use's opening gate. Existing +0 evidence is retained on
    later tiers, but a developed disc without that history never has an opening reconstructed for it.
    """
    if row['level'] == 0 and 'ownedUses' in row and floor and not any('weights' in use for use in floor):
        row['openingUses'] = []
        note = '旧试强化门槛缺少权重，请按当前库存重新整理；本盘不作弃置依据'
        if note not in row.setdefault('review', []):
            row['review'].append(note)
        return None, ''
    chances = [(_weighted_chance if 'weights' in use else _rolls_chance)(row, use) for use in floor]
    if row['level'] == 0:
        row['openingUses'] = [dict(label=use['label'], weightSource=use.get('weightSource') or '未标注', level=0,
                                   initialRolls=dict(row['rolls']), **chance[4])
                              for use, chance in zip(floor, chances) if chance[4] is not None]
    if not chances:
        return None, '这类盘没有备用名额'
    winning = [chance for chance in chances if chance[0]]
    if not winning:
        index = max(range(len(chances)), key=lambda i:chances[i][1])
        chance = chances[index]
        reason = chance[2]
        if reason is None and chance[4] is not None:
            use = floor[index]
            reason = opening_note(use['label'], chance[4], use.get('weightSource'))
        return None, reason or ''
    if row['level'] == 15:
        return None, ''
    return max(winning, key=lambda chance: (chance[3]['score'], chance[1]))[3], ''


def apply_lineup(row):
    """Overlay joint witnesses on the independent quality ladder, including on a bag reinspection.

    Daily scenes provide positive witnesses only. Their limited coverage never removes an independent
    spare/trial decision and never adds a discard reason; only the exhaustive solver may disprove one.
    """
    row['review'] = [note for note in row['review'] if not note.startswith(('四件套收益待核 · ', '日常代表场景未覆盖 · '))]
    row['singleQuality'] = row['qualityDecision']
    selected = row.get('lineupSelected') or row.get('lineupWindowSelected')
    if row['level'] == 15:
        row.pop('lineupTrial', None)
        row.pop('upgrade', None)
    trial = row.get('lineupTrial')
    daily = row.get('lineupMode') == 'daily'
    if not row['lineupAssessed'] and not daily:
        row['decision'] = row['qualityDecision'] = '待复核'
        row['review'].append('整套模拟未识别盘面')
    elif selected or trial:
        row.pop('outgrown', None)
        row['decision'] = '保留'
        if selected:
            row['reasons'].append('同场整套入选')
        if trial:
            row['qualityDecision'] = TRIAL
            row['reasons'].append('升满可进入同场整套')
            opening = trial.get('opening')
            if opening is None:
                opening = next((item for item in row.get('openingUses', ()) if item['label'] == trial['agent']), None)
            if row['level'] == 0 and opening is None:
                row.update(decision='待复核', qualityDecision='待复核')
                row['review'].append('整套试强化缺少可追溯 +0 评分，请重新计算')
                row.pop('upgrade', None)
            elif not row['review'] and not row.get('dailyOcr'):
                reason = f"升满有机会进入场景 {trial['scenario']} · {trial['agent']}"
                if opening is not None:
                    reason = opening_note(trial['agent'], opening, opening.get('weightSource')) + '；' + reason
                advice = dict(target=(row['level']//3+1)*3, purpose=trial['agent'],
                              rolls=sum(row['rolls'].values()), ceiling=trial['ceiling'], reason=reason)
                if opening is not None:
                    advice['opening'] = opening
                row['upgrade'] = advice
                row.setdefault('upgradeFloor', [])
        elif row['level'] == 15:
            row['qualityDecision'] = '成品'
        elif not daily or row['qualityDecision'] != TRIAL:
            row['qualityDecision'] = '待复核'
            row['review'].append('当前同场用盘，升档起手或提升空间不足')
    if not trial and not daily:
        row.pop('upgrade', None)
        if not selected and row['qualityDecision'] == TRIAL:
            row['reasons'] = [r for r in row['reasons'] if r != TRIAL]
            row['qualityDecision'] = row['decision'] = '待复核'
            row['review'].append('单盘试强化达标，尚无同场整套提升见证')
    coverage = row.get('lineupCoverage') or {}
    potential = coverage.get('potential') or {}
    uncovered = sorted(set(coverage.get('unrepresented', ())) & potential.keys())
    # A matching, above-floor use outside the representative scenes is not an independent failure.
    # Keep it for review rather than risking a mode-only discard of a previously witnessed disc.
    uncovered_potential = daily and not row.get('outgrown') and any(
        potential[name] > QUALITY_FLOOR for name in uncovered)
    if not selected and not trial and (row.get('lineupReviewOnly') or uncovered_potential):
        # An unpriced/uncovered use protects an independent discard in either mode. In daily mode it
        # must not demote an already proven spare or trial merely because representative scenes missed it.
        if not daily or row['decision'] == '弃置候选':
            row.update(decision='待复核', qualityDecision='待复核')
            for key in ('checkForDiscard', 'outgrown', 'upgrade'):
                row.pop(key, None)
            for use in row.get('lineupReviewOnly', ()):
                note = (f"四件套收益待核 · {use['agent']} · {use['suit']} · {use['name']}；"
                        f"{use['reason']}")
                if note not in row['review']:
                    row['review'].append(note)
            if uncovered_potential:
                names = '、'.join(name for name in uncovered if potential[name] > QUALITY_FLOOR)
                row['review'].append(f'日常代表场景未覆盖 · {names}；匹配用途达到单盘质量线，待全量复核')


def apply_stock(rows, cfg, *, stats_only=False, finished_elsewhere=0):
    groups = defaultdict(list)
    embryos, coverage = [], []
    finished = finished_elsewhere
    for row in rows:
        if row.get('rarity') in ('A', 'B'):
            continue
        row['reasons'] = [r for r in row.get('baseReasons', row['reasons']) if r not in BLANKET]
        row['baseReasons'] = list(row['reasons'])
        for key in ('upgradeFloor', 'upgrade', 'outgrown', 'checkForDiscard', 'markConflict'):
            row.pop(key, None)
        row.setdefault('baseExplanation', list(row['explanation']))
        row['explanation'] = list(row['baseExplanation'])
        row['keptBeforeReserves'] = bool(row['reasons'])
        row['decision'] = '保留' if row['reasons'] else '待复核' if row['review'] else '弃置候选'
        row['qualityDecision'] = '待复核' if row['review'] and not row.get('rankFromExport') else '弃置'
        if row.get('managedSpareLock') and not cfg.get('rotateSpareLocks'):
            row['reasons'].append('插件备用锁')
            row['decision'] = '保留'
        groups[tuple(row[k] for k in SELECTORS)].append(row)
    for key, group in groups.items():
        criteria = dict(zip(SELECTORS, key))
        agents = group[0]['ownedUses']
        usable = [row for row in group if row.get('development') and (not row['review'] or row.get('rankFromExport'))]
        ready = [row for row in usable if row['level'] == 15]
        own = {role['label']: use_weights(group[0], role_weights(role)) for role in agents.values()}
        by_label = {role['label']:role for role in agents.values()}
        picks, purposes, floors = defaultdict(list), [], []
        for purpose, (_, base, stats) in matching_rules(criteria, cfg)[0].items():
            count = stock_count(base, len(agents))
            if purpose == '通用' and stats is DEFAULT_STATS:
                uses = own
            else:
                uses = {purpose: use_weights(group[0], dict.fromkeys(stats, PURPOSE_WEIGHT))} if agents else {}
            chosen, thresholds = floors_and_picks(ready, {label: w for label, w in uses.items() if w}, count)
            for threshold in thresholds:
                role = by_label.get(threshold['label']) if purpose == '通用' and stats is DEFAULT_STATS else None
                threshold['weightSource'] = role_weight_source(role) if role is not None else '玩家备用用途（等权）'
                if role is not None and role.get('mainC'):
                    threshold['mainC'] = True
            floors.extend(thresholds)
            for ident in chosen:
                picks[ident].append('备用 · '+purpose)
            purposes.append(dict(purpose=purpose, count=count, covered=len(chosen)))
        for row in usable:
            if row['id'] in picks:
                row['reasons'].extend(picks[row['id']]); row['decision'] = '保留'
            if row['level'] == 15:
                assigned = any(r.startswith('配队 · ') or r == '已保存配装用盘' for r in row['baseReasons'])
                if assigned or row['id'] in picks:
                    row['qualityDecision'] = '成品'
                    finished += 1
                else:
                    row['explanation'].append('超出同类成品名额' if agents else '当前代理人用不上')
                continue
            if agents:
                advice, reason = trial_result(row, floors)
                row['upgradeFloor'] = floors
                if advice:
                    row['qualityDecision'] = TRIAL
                    if not row['baseReasons']:
                        row.update(decision='保留', upgrade=advice)
                        row['reasons'].append(TRIAL)
                    row['explanation'].append(advice['reason'])
                else:
                    if not row['reasons'] and not row['review']:
                        row['outgrown'] = True
                    if reason:
                        row['explanation'].append(reason)
            elif future_crit_protected(row, cfg):
                row.update(decision='保留', qualityDecision=EMBRYO)
                row['reasons'].append('四词条双暴胚子')
            elif row['level'] == 0 and row.get('embryoScore', 0) > 0:
                embryos.append(row)
            else:
                row['explanation'].append('当前代理人用不上')
        coverage.append(dict(**criteria, agents=sorted(a['label'] for a in agents.values()), trimRecommended=True,
                             eligible=len(ready), kept=len(picks), fixedExtra=0, purposes=purposes,
                             shared=sum(len(v) > 1 for v in picks.values())))
    limit = finished // 3
    for index, row in enumerate(sorted(embryos, key=lambda r:(r['embryoScore'], len(r['rolls']),
                                        bool(r.get('managedSpareLock')), stable_key(r)), reverse=True)):
        if index < limit:
            row['decision'] = '保留'; row['reasons'].append(EMBRYO)
            row['qualityDecision'] = EMBRYO
        row['explanation'].append(f'+0 胚子名额 {limit} 张（可用满级盘 {finished} 张）')
    for group in groups.values():
        for row in group:
            if 'lineupAssessed' in row:
                apply_lineup(row)
            if row['marked']:
                if row['decision'] == '保留':
                    row['markConflict'] = True
                    row['explanation'].append('现有弃置标记与保留判定冲突')
                if row['review'] or row.get('ambiguous'):
                    row['decision'] = '待复核'
                elif row['decision'] == '弃置候选':
                    row.update(decision='已弃置', reasons=['游戏已标记弃置'])
            elif stats_only and row['decision'] == '弃置候选':
                row.update(checkForDiscard=True, decision='待复核')
            if row.get('rankFromExport'):
                # The export is enough for the ladder, but these controls have not been verified.
                row['decision'] = '待复核'
                for key in ('checkForDiscard', 'upgrade', 'outgrown'):
                    row.pop(key, None)
    return coverage
