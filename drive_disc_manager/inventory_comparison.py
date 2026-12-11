"""Match exported drive discs to this account's game readings."""
from collections import Counter, defaultdict

from .stat_reading import checked_values
from .store import digest, equipment_key, equipment_keys, inventory, roll_base


def attribute_key(disc, base, names, reverse):
    return (equipment_key(disc['setKey'], names, reverse), str(disc['slotKey']),
            disc['mainStatKey'], disc['level'], disc['rarity'],
            tuple(sorted((s['key'], 1 + s['upgrades'] - base) for s in disc['substats'])))


def match_export(snapshot, report, exported, planned, names):
    """Bind unique physical stat lines across the two snapshots of this run."""
    if (not exported.get('networkPreview') or not planned.get('networkPreview') or report.get('networkPreview')
            or digest(snapshot) != report['inventory'] or digest(exported) != planned['inventory']
            or planned['configuration'] != report['configuration'] or planned['rules'] != report['rules']):
        raise ValueError('库存或规则已更新，请重新整理')
    reverse = equipment_keys(names)
    def groups(source, base):
        result = defaultdict(list)
        for disc in source['discs']:
            result[attribute_key(disc, base, names, reverse)].append(disc)
        return result
    local_base, remote_base = roll_base(snapshot), roll_base(exported)
    local, remote = groups(snapshot, local_base), groups(exported, remote_base)
    if local.keys() != remote.keys() or any(len(group) != len(remote[key]) for key, group in local.items()):
        raise ValueError('网络库存与游戏里的驱动盘不同，请刷新库存')
    remote_rows = {row['id']:dict(row) for row in planned['discs']}
    matches = {}
    for key, group in local.items():
        if len(group) != 1:
            continue
        disc, other = group[0], remote[key][0]
        peer = remote_rows[other['id']]
        if peer.get('exportUid') and disc.get('exportUid') != peer['exportUid']:
            continue
        measured = checked_values(disc, local_base)
        if measured and measured == checked_values(other, remote_base):
            matches[disc['id']] = peer
    inspected_rows = {row['id']:row for row in report['discs']}
    for ident, peer in matches.items():
        live = inspected_rows[ident]
        if (live.get('managedSpareLock') and live.get('scannedLock') == 'locked' and
                peer.get('scannedLock') == 'locked'):
            # Marker verified/adopted this old lock before the trial loop matched the UID plan.
            peer['managedSpareLock'] = True
        if live.get('markConflict') and live.get('marked') is False and peer.get('marked'):
            # A verified restore is also a live fact; the old network mark must not veto its trial.
            peer['marked'] = False
            peer.pop('markConflict', None)
    return remote_rows, matches


def network_marking_plan(inspected, snapshot, planned, exported, names):
    """Keep network protections while retaining the scan's live facts and marker fingerprints."""
    _, matches = match_export(snapshot, inspected, exported, planned, names)
    rows = []
    for scanned in inspected['discs']:
        row = dict(scanned)
        rows.append(row)
        if row['marked'] or row['review']:
            continue
        peer = matches.get(row['id'])
        reason = ''
        if not peer:
            reason = '按词条和数值无法确认是哪张盘'
        elif (peer['marked'] or peer['scannedLock'] != row['scannedLock'] or
              (peer.get('ownerState'), peer.get('location')) != (row.get('ownerState'), row.get('location'))):
            reason = '穿戴、锁定或弃置状态已变化'
        elif peer['review'] or peer['decision'] == '待复核':
            reason = '网络库存里这张盘待复核'
        elif peer['decision'] == '保留':
            row['decision'] = '保留'
            row['reasons'] = list(dict.fromkeys([*peer['reasons'], *row['reasons']]))
            if 'ownedUses' in peer:
                row['baseReasons'] = list(dict.fromkeys([*peer.get('baseReasons', ()), *row.get('baseReasons', ())]))
            for flag in ('manualUnlock', 'manualKeep', 'keptBeforeReserves'):
                row[flag] = bool(row.get(flag) or peer.get(flag))
            row.pop('outgrown', None)
            if scanned['decision'] != '保留':
                row['explanation'] = list(peer['explanation'])
            protected = (row['manualUnlock'] or row['manualKeep'] or
                         any(r in ('手动保护', '已保存配装用盘') or r.startswith('配队 · ') for r in row['reasons']))
            if protected or not peer.get('upgrade') or 'upgradeFloor' not in peer:
                row.pop('upgradeFloor', None)
            if protected or not (peer.get('upgrade') and row.get('upgrade')):
                row.pop('upgrade', None)
                notes = {r['upgrade']['reason'] for r in (peer, scanned) if r.get('upgrade')}
                row['explanation'] = [s for s in row['explanation'] if s not in notes]
        if reason:
            row.update(decision='待复核', review=[reason])
            row.pop('upgrade', None)
    from .planner import unequip_before_salvage
    return dict(inspected, discs=rows, counts=dict(Counter(r['decision'] for r in rows)),
                unequipBeforeSalvage=unequip_before_salvage(rows),
                issues=list(dict.fromkeys([*planned['issues'], *inspected['issues']])),
                exportInventory=planned['inventory'])


def bind_observations(disc, observations, export_base, game_base):
    row = dict(disc, exportUid=disc['id'], exportSet=disc['setKey'], location='', ownerState='unknown', lockState='unknown',
               markState='unknown', observedGrade=None, observedValues=None)
    if observations:
        def controls(d):
            return (d.get('ownerState'), d.get('location', ''), d.get('lockState'), d.get('markState'))
        sample = observations[0]
        values = checked_values(sample, game_base)
        state, wearer, locked, marked = controls(sample)
        owner_known = (state == 'worn' and bool(wearer)) or (state == 'bag' and not wearer)
        if (values and owner_known
                and locked in ('locked', 'unlocked') and marked in ('marked', 'unmarked')
                and all(checked_values(d, game_base) == values and controls(d) == controls(sample)
                           and d.get('lock') is (locked == 'locked') and d.get('trash') is (marked == 'marked')
                           and d.get('observedGrade') == disc['rarity'] for d in observations)
                and (disc['rarity'] != 'S' or values == checked_values(disc, export_base))):
            row.update(setKey=sample['setKey'], observedValues=values, observedGrade=disc['rarity'])
            for field in ('ownerState', 'location', 'markState', 'lockState', 'lock', 'trash'):
                row[field] = sample[field]
            if 'mainStatValue' in sample:
                row['mainStatValue'] = sample['mainStatValue']
    return row


def verify_cn_inventory(exported, game, readings, names):
    """Keep the export's physical IDs. The scan supplies only observable controls and stats."""
    from .cn_export import SOURCE
    if exported.get('source') != SOURCE or exported.get('networkPreview') is not True:
        raise ValueError('请选择本账号的国服仓库导出文件')
    discs, _ = inventory(exported, preview_only=True)
    audit = game.get('audit') or {}
    if (game.get('source') != 'Zenless Optimizer' or game.get('networkPreview') or audit.get('partial')
            or type(audit.get('game_total')) is not int or audit['game_total'] != len(discs)):
        raise ValueError(f"游戏仓库 {audit.get('game_total', '未知')} 张，国服导出 {len(discs)} 张，请刷新导出文件")
    reverse = equipment_keys(names)
    groups = defaultdict(list)
    for disc in discs:
        groups[attribute_key(disc, roll_base(exported), names, reverse)].append(disc)
    evidence = defaultdict(list)
    for reading in readings:
        key = attribute_key(reading, roll_base(game), names, reverse)
        if key not in groups:
            raise ValueError('游戏里出现了导出文件里没有的盘，请刷新导出文件')
        evidence[key].append(reading)
    missing = sum(len(group) for key, group in groups.items() if key not in evidence)
    if missing:
        raise ValueError(f'还有 {missing} 张盘的属性未在游戏内对上，请刷新导出文件或重读游戏仓库')
    results = []
    for key, group in groups.items():
        observations = evidence[key]
        # A card can appear on overlapping pages. It can supply controls for one
        # UID only when the inventory itself says this attribute line is unique.
        for disc in group:
            results.append(bind_observations(disc, observations if len(group) == 1 else (),
                                             roll_base(exported), roll_base(game)))
    snapshot = dict(format='ZOD', version=1, dbVersion=2, source='OhMyZZZ CN', discs=results,
                    characters=game.get('characters', []), wengines=game.get('wengines', []),
                    exportInventory=digest(exported), exportFile=exported.get('exportFile'), exportWrittenNs=exported.get('exportWrittenNs'),
                    audit=dict(game_total=audit['game_total'], exported=len(results), delta=0,
                        scannerExported=audit.get('exported'), uidCount=len(discs),
                        verifiedControls=sum(d['markState'] != 'unknown' for d in results)))
    inventory(snapshot)
    return snapshot


def fill_spare_gaps(planned, rows, cfg, names):
    """An already discarded or otherwise protected pick cannot fill an extra bag slot."""
    from .reserve_policy import SELECTORS, apply_reserves, normalized_rule

    def group(row):
        return tuple(row[key] for key in SELECTORS)

    def spare_reason(reason):
        return reason.startswith('备用 · ') or reason == '插件备用锁'

    affected = set()
    for wanted in planned['discs']:
        row = rows[wanted['exportUid']]
        if any(spare_reason(reason) for reason in wanted['reasons']) and (
                row['marked'] or row['review'] or any(not spare_reason(reason) for reason in row['reasons'])):
            affected.add(group(row))
    if not affected:
        return planned['reserveCoverage']

    candidates = []
    for wanted in planned['discs']:
        row = rows[wanted['exportUid']]
        if group(row) in affected:
            # Rank with the export's rolls and character preferences. Game state
            # may add protection or require review, but cannot authorize a discard.
            reasons = [reason for reason in row['reasons'] if not spare_reason(reason)]
            candidates.append(dict(wanted, reasons=reasons, review=row['review'] or wanted['review'],
                                   marked=row['marked'], managedSpareLock=row['managedSpareLock'], explanation=[]))
    reverse = equipment_keys(names)
    limits = [normalized_rule(rule, reverse) for rule in cfg['reserve_rules']]
    coverage = apply_reserves(candidates, dict(cfg, reserve_rules=limits))
    for candidate in candidates:
        row = rows[candidate['exportUid']]
        if any(not spare_reason(reason) for reason in row['reasons']):
            row['reasons'] = [reason for reason in row['reasons'] if not spare_reason(reason)]
        extra = [r for r in candidate['reasons'] if spare_reason(r) and r not in row['reasons']]
        if extra:
            row['reasons'].extend(extra)
            row['decision'] = '保留'
            row['explanation'] = [r for r in row['explanation'] if r != '超出同类备用名额']
    by_group = {group(c):c for c in coverage}
    result = []
    for previous in planned['reserveCoverage']:
        key = group(previous)
        if key not in affected:
            result.append(previous)
        elif key in by_group:
            result.append(by_group[key])
        else:  # All discs in this group were already marked in the game.
            result.append(dict(previous, eligible=0, kept=0, fixedExtra=0, shared=0,
                               purposes=[dict(p, covered=0) for p in previous['purposes']]))
    return result


def execution_plan(planned, inspected, snapshot, *, cfg, names, fielded=()):
    """Translate the UID plan for the game UI. Game observations can add protection."""
    from .planner import FROZEN15, hold_fifteen, unequip_before_salvage
    if (not planned.get('networkPreview') or planned['inventory'] != snapshot.get('exportInventory')
            or inspected['inventory'] != digest(snapshot) or inspected.get('networkPreview')
            or planned['rules'] != inspected['rules'] or planned['configuration'] != inspected['configuration']):
        raise ValueError('国服库存或配装规则已变化，请重新计算')
    targets = {r['exportUid']:r for r in planned['discs']}
    rows = {r['exportUid']:r for r in inspected['discs']}
    if targets.keys() != rows.keys():
        raise ValueError('国服驱动盘编号已变化，请刷新仓库')
    for uid, row in rows.items():
        wanted = targets[uid]
        if wanted.get('frozenFifteen'):
            # The UID plan owns the round boundary. A fresh inspection sees only current levels.
            row['frozenFifteen'] = True
        elif row.pop('frozenFifteen', False):
            row['reasons'] = [reason for reason in row['reasons'] if reason not in (FROZEN15, '满级盘（+15）')]
            if row['decision'] == '保留' and not row['reasons']:
                row['decision'] = '待复核' if row['review'] else '弃置候选'
        if wanted['decision'] == '保留' and not row['marked']:
            reasons = [reason for reason in wanted['reasons'] if reason != '游戏内已锁定' or row.get('scannedLock') == 'locked']
            row['reasons'] = list(dict.fromkeys([*reasons, *row['reasons']]))
            if not row['reasons']:
                row['decision'] = '待复核'
                row['review'].append('游戏内已解除锁定')
                continue
            row['decision'] = '保留'
            row['explanation'] = [note for note in row['explanation'] if note != '超出同类备用名额']
            if any(reason.startswith('配队 · ') for reason in reasons):
                # The inspection pass omits the optimizer. The selected team is
                # itself a keep rule, regardless of subscription coverage.
                rule_checks = row.get('ruleReview', [])
                row['explanation'].extend(note for note in rule_checks if note not in row['explanation'])
                row['review'] = [note for note in row['review'] if note not in rule_checks]
                row['keptBeforeReserves'] = True
        elif row['decision'] == '弃置候选' and not wanted.get('checkForDiscard'):
            row['decision'] = '待复核'
        if row['marked'] and any(reason.startswith('配队 · ') for reason in wanted['reasons']):
            raise ValueError('配队用盘在游戏内已标记弃置，请刷新配装')
    assignments = {}
    for name, result in planned['assignments'].items():
        pieces = [rows[uid] for uid in result.get('ids', [])]
        if name in fielded and any(r['ambiguous'] or r['marked'] or not r['observedValues'] or r.get('ownerState') not in ('bag','worn')
                                   or r['review'] for r in pieces):
            raise ValueError(f'「{name}」的方案用盘还缺穿戴或实物核对')
        assignments[name] = dict(result, ids=[r['fp'] for r in pieces])
    if planned.get('ownedStock'):
        from .owned_stock import apply_stock
        from .reserve_policy import normalized_rule
        verified = set(snapshot['audit']['verifiedUids']) if snapshot['audit'].get('incremental') else None
        for uid, row in rows.items():
            wanted = targets[uid]
            if wanted['marked'] and not row['marked']:
                row['review'].append('游戏与库存的弃置标记不同')
            if 'lineupAssessed' in wanted:
                row.update((key, value) for key, value in wanted.items() if key.startswith('lineup'))
            row['ownedUses'] = wanted.get('ownedUses', {})
            row['embryoScore'] = wanted.get('embryoScore', 0)
            row['baseReasons'] = list(dict.fromkeys([*row.get('baseReasons', ()),
                *(r for r in wanted.get('baseReasons', ()) if r != '游戏内已锁定' or row['scannedLock'] == 'locked')]))
            row['review'] = list(dict.fromkeys([*row['review'], *wanted['review']]))
            if verified is not None and uid not in verified and not row['observedValues'] and not wanted['review']:
                row['rankFromExport'] = True
        reverse = equipment_keys(names)
        limits = dict(cfg, reserve_rules=[normalized_rule(rule, reverse) for rule in cfg['reserve_rules']])
        coverage = apply_stock(rows.values(), limits)
        hold_fifteen(rows.values(), stock=True)
        for uid, row in rows.items():
            if row['decision'] == '弃置候选' and not targets[uid].get('checkForDiscard'):
                row['decision'] = '待复核'
                row['review'].append('等网络库存更新后重新比较')
            if row.get('upgrade') and not targets[uid].get('upgrade'):
                row.pop('upgrade')
        inspected.update(ownedStock=True, assignments=assignments, traceTeams=planned['traceTeams'],
                         previewBindings=planned['previewBindings'], reserveCoverage=coverage,
                         unequipBeforeSalvage=unequip_before_salvage(rows.values()),
                         qualityCounts=dict(Counter(r['qualityDecision'] for r in rows.values())),
                         counts=dict(Counter(r['decision'] for r in rows.values())),
                         issues=list(dict.fromkeys([*planned['issues'], *inspected['issues']])))
        if planned.get('keptBuildDiscs'):
            inspected['keptBuildDiscs'] = planned['keptBuildDiscs']
        return inspected
    coverage = fill_spare_gaps(planned, rows, cfg, names)
    from .reserve_policy import kept_coverage, normalized_rule, refresh_upgrade
    reverse = equipment_keys(names)
    limits = dict(cfg, reserve_rules=[normalized_rule(r, reverse) for r in cfg['reserve_rules']])
    for row in rows.values():
        refresh_upgrade(row, limits)
    from .potential import evaluate
    evaluate(list(rows.values()), limits)
    hold_fifteen(rows.values(), stock=False)
    for row in rows.values():
        if row.get('outgrown') and not targets[row['exportUid']].get('checkForDiscard'):
            row.update(decision='待复核', upgradeFloor=[])
    inspected.update(assignments=assignments, traceTeams=planned['traceTeams'], previewBindings=planned['previewBindings'],
                     reserveCoverage=kept_coverage(coverage, rows.values()),
                     unequipBeforeSalvage=unequip_before_salvage(rows.values()),
                     counts=dict(Counter(r['decision'] for r in rows.values())),
                     issues=list(dict.fromkeys([*planned['issues'], *inspected['issues']])))
    if planned.get('keptBuildDiscs'):
        inspected['keptBuildDiscs'] = planned['keptBuildDiscs']
    return inspected


def saved_scan(root):
    # Prefer the complete scan, which may already have physical UIDs bound.
    complete = root/'inventory.json'
    return complete if complete.is_file() else root/'scan-observations.json'


def compare_observations(exported, record, names):
    rows, total = record['rows'], record['total']
    if not isinstance(rows, list) or type(total) is not int or total < 1 or not rows:
        raise ValueError('缺少扫描记录')
    stamp = record['at']
    if type(stamp) not in (int, float) or not 0 < stamp < 32_503_680_000:
        raise ValueError('缺少扫描时间')
    # Keep every observed attribute group for duplicate detection. Only a
    # measured, grade-checked one-to-one match can supply a past wearer.
    result = _compare_rows(exported, rows, 1, False, names, partial=True)
    return dict(result, gameTotal=total, observedRows=len(rows), observedAt=stamp)


def compare_game_scan(exported, scanned, names):
    game_discs, _ = inventory(scanned)
    result = _compare_rows(exported, game_discs, roll_base(scanned), scanned.get('source') == 'OhMyZZZ CN', names)
    if 'observedAt' in scanned:
        result['observedAt'] = scanned['observedAt']
    return result


def _compare_rows(exported, game_discs, game_base, bound_ids, names, *, partial=False):
    reverse = equipment_keys(names)

    def group(discs, base):
        groups = defaultdict(list)
        for disc in discs:
            key = attribute_key(disc, base, names, reverse)
            groups[key].append(disc)
        return groups

    if bound_ids:
        # A previously bound ID is authoritative. A newly dropped lookalike
        # cannot inherit the departed disc's old owner from that scan.
        observed = {d['exportUid']:[d] for d in game_discs if d.get('exportUid') == d['id']}
        imported = {d['id']:[d] for d in exported['discs']}
    else:
        observed = group(game_discs, game_base)
        imported = group(exported['discs'], roll_base(exported))
    owner_slots = Counter((d.get('location'), str(d['slotKey'])) for d in game_discs if d.get('ownerState') == 'worn')
    matched = measured = 0
    last_worn = {}
    # An identical stat line can occur on multiple physical pieces. Count the
    # common copies, but attribute an old wearer only for a one-to-one match.
    for key in observed.keys() & imported.keys():
        old, new = observed[key], imported[key]
        if bound_ids and (
                attribute_key(old[0], game_base, names, reverse) !=
                attribute_key(new[0], roll_base(exported), names, reverse)):
            continue
        matched += min(len(old), len(new))
        if len(old) != 1 or len(new) != 1:
            continue
        if partial and old[0].get('observedGrade') != new[0]['rarity']:
            continue
        values = checked_values(old[0], game_base)
        if values is None or values != checked_values(new[0], roll_base(exported)):
            continue
        measured += 1
        owner = old[0].get('location')
        if old[0].get('ownerState') == 'worn' and owner and owner_slots[(owner, str(old[0]['slotKey']))] == 1:
            last_worn[new[0]['id']] = owner
    return dict(gameTotal=len(game_discs), exportTotal=len(exported['discs']), matched=matched,
                measured=measured, lastWorn=last_worn)
