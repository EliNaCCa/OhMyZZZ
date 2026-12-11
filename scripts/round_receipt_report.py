"""Render a UID-level Markdown receipt from one ranked round. Read-only; no game or network input.

The plan explains why a disc was kept or marked for salvage. UID receipts and tier history are the
only operation evidence. Before/after inventories are reconciliation evidence, never proof that the
plugin (or the player) performed an operation. Departed UIDs therefore remain unattributed here.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import sys
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.cn_export import same_export
from drive_disc_manager.disc_scoring import ceiling, score as weighted_score
from drive_disc_manager.disc_trace import opening_explanation
from drive_disc_manager.game_data import stat_label
from drive_disc_manager.store import digest, read
from drive_disc_manager.suit_effects import catalog_names
from drive_disc_manager.trial_history import summary as trial_summary
from scripts.lineup_stock_report import _disc, _reasons, _scenario_stats, _table


DEFERRED = '缺料/中断/待复核'
MISSING = '旧UID不在新库存'
ADDED = '新UID未纳入本轮'


def _uid_key(uid: str) -> tuple[int, Any]:
    return (0, int(uid)) if uid.isdecimal() else (1, uid)


def _uid(row: Mapping[str, Any]) -> str:
    value = row.get('exportUid') or row.get('id')
    if value is None or str(value) == '':
        raise ValueError('计划或库存中有驱动盘缺少 UID')
    return str(value)


def _inventory(value: Mapping[str, Any] | None, label: str) -> dict[str, Mapping[str, Any]]:
    if value is None:
        return {}
    discs = value.get('discs')
    if not isinstance(discs, list):
        raise ValueError(f'{label}缺少 discs 数组')
    result = {}
    for disc in discs:
        if not isinstance(disc, Mapping):
            raise ValueError(f'{label}含非对象盘面')
        uid = _uid(disc)
        if uid in result:
            raise ValueError(f'{label} UID 重复：{uid}')
        result[uid] = disc
    return result


def _path(value: Path | str | None) -> Path | None:
    return Path(value) if value is not None else None


def _load(value: Path | str | Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if value is None or isinstance(value, Mapping):
        return value
    return read(Path(value))


def _state(disc: Mapping[str, Any] | None, row: Mapping[str, Any], key: str) -> Any:
    if disc is not None:
        if key == 'marked':
            if disc.get('markState') in ('marked', 'unmarked'):
                return disc['markState'] == 'marked'
            if isinstance(disc.get('trash'), bool):
                return disc['trash']
        if key == 'locked':
            if disc.get('lockState') in ('locked', 'unlocked'):
                return disc['lockState'] == 'locked'
            if isinstance(disc.get('lock'), bool):
                return disc['lock']
        if key == 'level':
            return disc.get('level')
        if key == 'rolls' and isinstance(disc.get('substats'), list):
            return {str(item['key']): item['upgrades'] for item in disc['substats']}
        if key == 'set':
            return disc.get('setKey') or disc.get('exportSet')
        if key == 'slot':
            return disc.get('slotKey')
        if key == 'main':
            return disc.get('mainStatKey')
    if key == 'marked':
        return row.get('marked')
    if key == 'locked':
        state = row.get('scannedLock')
        return state == 'locked' if state in ('locked', 'unlocked') else None
    return row.get(key)


def _bool_text(value: Any, yes: str, no: str) -> str:
    return yes if value is True else no if value is False else '未读清'


def _changes(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> list[str]:
    if before is None or after is None:
        return []
    changes = []
    if before.get('level') != after.get('level'):
        changes.append(f"等级 +{before.get('level', '?')}→+{after.get('level', '?')}")
    old_lock, new_lock = _state(before, {}, 'locked'), _state(after, {}, 'locked')
    if old_lock != new_lock:
        changes.append('锁定 ' + _bool_text(old_lock, '已锁', '未锁') + '→' + _bool_text(new_lock, '已锁', '未锁'))
    old_mark, new_mark = _state(before, {}, 'marked'), _state(after, {}, 'marked')
    if old_mark != new_mark:
        changes.append('弃置 ' + _bool_text(old_mark, '已标', '未标') + '→' + _bool_text(new_mark, '已标', '未标'))
    if (before.get('location') or '') != (after.get('location') or ''):
        changes.append(f"穿戴 {before.get('location') or '仓库'}→{after.get('location') or '仓库'}")
    old_rolls, new_rolls = _state(before, {}, 'rolls'), _state(after, {}, 'rolls')
    if old_rolls != new_rolls and before.get('level') == after.get('level'):
        changes.append('同等级副词条变化')
    return changes


def _timing_text(timing: Any) -> str:
    if not isinstance(timing, Mapping):
        return ''
    parts = []
    for key, value in timing.items():
        if key == 'tiers' and isinstance(value, list):
            for index, tier in enumerate(value, 1):
                if not isinstance(tier, Mapping):
                    parts.append(f'第{index}档耗时记录格式不全')
                    continue
                detail = f"第{index}档目标 +{tier.get('target', '?')}，总耗时 {tier.get('total', '?')} 秒"
                if tier.get('shortage'):
                    detail += '，预览确认缺料，未扣料'
                if isinstance(tier.get('stages'), Mapping):
                    detail += '；分阶段 ' + '、'.join(f'{name} {seconds} 秒' for name, seconds in tier['stages'].items())
                parts.append(detail)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            label = '总耗时' if key == 'total' else key
            parts.append(f'{label} {value} 秒')
    return '耗时（仅回执记录）：' + '\n'.join(parts) if parts else 'timing 字段格式不全，未显示耗时'


def _round_receipts(round_dir: Path, plan_uids: set[str], warnings: list[str]) -> dict[str, Mapping[str, Any]]:
    receipts = {}
    for path in sorted(round_dir.glob('uid-*.json')):
        try:
            receipt = read(path)
            uid = str(receipt['uid'])
            if path.name != f'uid-{uid}.json' or uid not in plan_uids:
                raise ValueError('文件名、UID 或本轮计划不一致')
            receipts[uid] = receipt
        except (OSError, ValueError, KeyError, TypeError) as exc:
            warnings.append(f'{path.name} 未采用：{exc}')
    return receipts


def _add_tier(rows: dict[tuple[str, int], Mapping[str, Any]], value: Any, stamp: Any,
              plan_uids: set[str], start: int | None, end: int | None, warnings: list[str]) -> None:
    if not isinstance(value, Mapping):
        warnings.append('一条强化历史不是对象，未采用')
        return
    status = value.get('status')
    if status == 'pending':
        evidence = value.get('evidence') or {}
        warnings.append(f"UID {evidence.get('uid') or value.get('uid') or '未记录'} 有未对账强化，未记为实得档位")
        return
    if status not in ('verified', 'unchanged'):
        warnings.append(f'一条强化历史状态为 {status or "未记录"}，未采用')
        return
    if type(stamp) is not int or start is not None and stamp < start or end is not None and stamp > end:
        return
    evidence = value.get('evidence') or {}
    uid = evidence.get('uid') or value.get('uid')
    if uid is None or str(uid) not in plan_uids:
        if uid is None:
            warnings.append('一条本轮时间范围内的强化历史缺少 UID 实物证据，未采用')
        return
    uid = str(uid)
    after = evidence.get('after')
    complete = isinstance(after, Mapping)
    if status == 'verified':
        complete = bool(complete and after.get('level') == value.get('level') == value.get('target')
                        and value.get('before') is not None and value.get('change'))
    else:
        complete = bool(complete and value.get('before') == value.get('level'))
    row = dict(value, uid=uid, submittedNs=stamp, evidenceComplete=complete)
    key = uid, stamp
    previous = rows.get(key)
    if previous is not None and previous != row:
        warnings.append(f'UID {uid} 在同一 submittedNs 有冲突强化历史，两条均未采用')
        rows[key] = dict(row, evidenceComplete=False, conflict=True)
    else:
        rows[key] = row


def _tier_history(account_dir: Path | None, round_dir: Path, plan_uids: set[str], start: int | None,
                  receipts: Mapping[str, Mapping[str, Any]], audit: Mapping[str, Any] | None,
                  warnings: list[str]) -> dict[str, list[Mapping[str, Any]]]:
    rows: dict[tuple[str, int], Mapping[str, Any]] = {}
    audit_end = audit.get('finishedNs') if audit else None
    receipt_end = max((r.get('updatedNs', 0) for r in receipts.values()), default=0)
    end = audit_end if type(audit_end) is int else receipt_end or None
    parent = round_dir/'parent-evidence.json'
    if parent.is_file():
        try:
            evidence = read(parent)
            for stamp, row in evidence.get('spends', ()):
                # A revision carries its parent's already verified tiers; they legitimately predate this child round.
                _add_tier(rows, row, stamp, plan_uids, None, end, warnings)
        except (OSError, ValueError, TypeError) as exc:
            warnings.append(f'parent-evidence.json 未采用：{exc}')
    if account_dir is not None:
        history_dir = account_dir/'upgrade-runs'
        if history_dir.is_dir():
            for path in sorted(history_dir.glob('*.json')):
                try:
                    for row in read(path):
                        _add_tier(rows, row, row.get('submittedNs'), plan_uids, start, end, warnings)
                except (OSError, ValueError, TypeError, AttributeError) as exc:
                    warnings.append(f'{path.name} 强化历史未采用：{exc}')
        latest_path = account_dir/'upgrade-result.json'
        if latest_path.is_file():
            try:
                latest = read(latest_path)
                stamp = latest.get('submittedNs') or latest_path.stat().st_mtime_ns
                if latest.get('status') == 'pending':
                    if (start is None or stamp >= start) and (end is None or stamp <= end):
                        warnings.append(f"UID {latest.get('uid') or '未记录'} 有未对账强化，未记为实得档位")
                else:
                    current = trial_summary(latest, stamp)
                    _add_tier(rows, current, stamp, plan_uids, start, end, warnings)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                warnings.append(f'upgrade-result.json 未采用：{exc}')
    grouped = defaultdict(list)
    for (uid, _), row in sorted(rows.items(), key=lambda item: (item[0][1], _uid_key(item[0][0]))):
        grouped[uid].append(row)
    return grouped


def _main_stat_mismatch(row: Mapping[str, Any]) -> str:
    entries = []
    for use in row.get('ruleUses') or ():
        if not isinstance(use, (list, tuple)) or len(use) < 3:
            continue
        key, agent, outcome = use[:3]
        if '主属性不符' in str(outcome) or '只接受' in str(outcome):
            entries.append(f'{agent or "套装/个人规则"}：{outcome}（{key}）')
    return '；'.join(dict.fromkeys(entries))


def _crit_protection(row: Mapping[str, Any], current: Mapping[str, Any] | None) -> str:
    if '四词条双暴胚子' not in (row.get('reasons') or ()):
        return ''
    rolls = _state(current, row, 'rolls') or {}
    initial = (row.get('development') or {}).get('initial')
    complete = (_state(current, row, 'level') == 0 and initial == 4
                and {'crit_', 'crit_dmg_'} <= rolls.keys() and not row.get('ownedUses'))
    if complete:
        return '独立四词条双暴保护已生效：天然四词条、双暴、+0 且当前无适用用途；保留 +0，不占普通未来胚子名额'
    return '计划写有「四词条双暴胚子」，但天然四条/+0/双暴或无适用用途证据不全，保护结论待核'


def _coverage(plan: Mapping[str, Any]) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    result = {}
    for item in plan.get('reserveCoverage') or ():
        if isinstance(item, Mapping):
            result[(str(item.get('set')), str(item.get('slot')), str(item.get('main')))] = item
    return result


def _weights_text(weights: Mapping[str, Any]) -> str:
    return '、'.join(f'{stat_label(stat)} {weight/10:.1f}' for stat, weight in weights.items()) or '未记录'


def _quality(row: Mapping[str, Any], plan_row: Mapping[str, Any], current: Mapping[str, Any] | None,
             coverage: Mapping[tuple[str, str, str], Mapping[str, Any]]) -> str:
    rolls = _state(current, row, 'rolls') or {}
    level = _state(current, row, 'level')
    main = str(_state(current, row, 'main') or '')
    floors = row.get('upgradeFloor') or plan_row.get('upgradeFloor') or ()
    parts = []
    if isinstance(level, int) and isinstance(rolls, Mapping) and floors:
        group = (str(_state(current, row, 'set')), str(_state(current, row, 'slot')), main)
        seats = coverage.get(group)
        if seats:
            purposes = '、'.join(f"{p.get('purpose', '用途')} {p.get('covered', '?')}/{p.get('count', '不限')}"
                                  for p in seats.get('purposes') or ())
            parts.append(f"组内席位：{purposes or '未记录'}；适用代理人 {len(seats.get('agents') or ())} 位")
        else:
            parts.append('组内席位资料未记录')
        roles = row.get('ownedUses') or plan_row.get('ownedUses') or {}
        by_label = {role.get('label'): role for role in roles.values() if isinstance(role, Mapping)}
        for floor in floors:
            weights = floor.get('weights')
            if not isinstance(weights, Mapping) or not weights:
                parts.append(f"{floor.get('label', '用途')}：旧门槛缺少权重，不能重算当前实得/上界")
                continue
            actual = weighted_score(rolls, weights)
            top = ceiling(level, rolls, main, weights)
            minimum = floor.get('minimum')
            bar = f'{minimum/10:.1f}' if isinstance(minimum, (int, float)) else '未记录'
            seat = '席位已满，末位' if floor.get('full') else '席位未满/不限，质量门槛'
            source = floor.get('weightSource') or (by_label.get(floor.get('label')) or {}).get('weightSource') or '未记录'
            perfect = floor.get('perfect')
            limit = f'；理论极限 {perfect/10:.1f}' if isinstance(perfect, (int, float)) else ''
            parts.append(f"{floor.get('label', '用途')}：当前实得 {actual/10:.1f} / +15上界 {top/10:.1f} / "
                         f"{seat} {bar}{limit}；权重来源 {source}；每档权重 {_weights_text(weights)}")
    elif isinstance(level, int) and isinstance(rolls, Mapping) and row.get('ownedUses'):
        for role in row['ownedUses'].values():
            weights = role.get('weights')
            if not isinstance(weights, Mapping):
                parts.append(f"{role.get('label', '用途')}：词条权重未记录")
                continue
            actual = weighted_score(rolls, weights)
            top = ceiling(level, rolls, main, weights)
            parts.append(f"{role.get('label', '用途')}：当前实得 {actual/10:.1f} / +15上界 {top/10:.1f}；"
                         f"质量门槛/末位未随成品行保存；权重来源 {role.get('weightSource') or '未记录'}；"
                         f"每档权重 {_weights_text(weights)}")
    else:
        advice = row.get('upgrade') or plan_row.get('upgrade') or {}
        if advice.get('score') is not None or advice.get('ceiling') is not None:
            parts.append(f"计划当时记录：实得 {advice.get('score', '?')} / 上界 {advice.get('ceiling', '?')}；"
                         '没有完整权重，未冒充当前重算结果')
        else:
            parts.append('未记录可重算的质量门槛、实得分或上界；阵容/保护理由不以单盘分数代替')
    return '\n'.join(parts)


def _panel(uid: str, row: Mapping[str, Any], current: Mapping[str, Any] | None,
           names: Mapping[str, str]) -> str:
    source = dict(row)
    if current is not None:
        source.update(set=_state(current, row, 'set'), slot=_state(current, row, 'slot'),
                      main=_state(current, row, 'main'), level=_state(current, row, 'level'),
                      exportUid=uid)
    base = list(_disc(source, names))
    base[0] = uid
    rolls = _state(current, row, 'rolls') or {}
    substats = '、'.join(f'{stat_label(stat)}×{count}' for stat, count in rolls.items()) or '副词条未记录'
    source_note = '\n计划盘面，非实读盘' if current is None else ''
    return f"{base[1]} · {base[2]}号位 · {base[3]} · +{_state(current, row, 'level') if _state(current, row, 'level') is not None else '?'}\n{substats}{source_note}"


def _rule_text(row: Mapping[str, Any], current: Mapping[str, Any] | None, names: Mapping[str, str]) -> str:
    parts = [_reasons(row, names)]
    mismatch = _main_stat_mismatch(row)
    if mismatch:
        parts.append('主词条不符分组：' + mismatch)
    protection = _crit_protection(row, current)
    if protection:
        parts.append(protection)
    opening_row = row
    if not row.get('openingUses') and (row.get('upgrade') or {}).get('opening'):
        opening_row = dict(row, openingUses=[row['upgrade']['opening']])
    try:
        parts.extend(opening_explanation(opening_row))
    except (KeyError, TypeError, ValueError) as exc:
        parts.append(f'起手证据显示不全：{exc}')
    return '\n'.join(part for part in parts if part)


def _primary_group(plan_row: Mapping[str, Any], row: Mapping[str, Any],
                   receipt: Mapping[str, Any] | None, current: Mapping[str, Any] | None,
                   after_provided: bool, in_after: bool, held: bool) -> str:
    if after_provided and not in_after:
        return MISSING
    if plan_row.get('frozenFifteen'):
        return '轮初保护只读'
    if receipt and receipt.get('stage') in ('deferred', 'interrupted'):
        return DEFERRED
    if held or row.get('review') or row.get('ambiguous') or row.get('qualityDecision') == '待复核':
        return DEFERRED
    if _state(current, row, 'marked') is True:
        return '候拆（仍在场）'
    if row.get('checkForDiscard') or row.get('decision') in ('弃置候选', '已弃置'):
        return '弃置建议（标记待核）'
    if row.get('decision') == '保留' and row.get('upgrade'):
        return '保留当前档/待续强化'
    if _state(current, row, 'level') == 15 and row.get('decision') == '保留':
        return '保留 +15'
    if _state(current, row, 'level') == 0 and row.get('decision') == '保留':
        return '保留 +0'
    if row.get('decision') == '保留':
        return '保留（其他依据）'
    return DEFERRED


def _receipt_text(plan_row: Mapping[str, Any], row: Mapping[str, Any],
                  receipt: Mapping[str, Any] | None, before: Mapping[str, Any] | None,
                  after_disc: Mapping[str, Any] | None, current: Mapping[str, Any] | None,
                  tiers: list[Mapping[str, Any]], after_provided: bool) -> str:
    parts = []
    initial = before
    final = receipt.get('disc') if receipt and isinstance(receipt.get('disc'), Mapping) else None
    if receipt:
        stage = receipt.get('stage') or '未记录'
        rank = receipt.get('rank')
        parts.append(f"逐UID回执：{stage}" + (f'，获得顺序 #{rank}' if rank is not None else ''))
        timing = _timing_text(receipt.get('timing'))
        if timing:
            parts.append(timing)
        if stage == 'done' and final is None:
            parts.append('完成回执缺最终盘面，资料不全')
        elif stage == 'deferred':
            parts.append('缺料延后：' + str(receipt.get('reason') or '原因未记录'))
            if final is None:
                parts.append('本 UID 尚未保存现场盘面；不以计划盘冒充实读盘')
        elif stage in ('selected', 'tier', 'interrupted'):
            parts.append('不是完成回执，不能写成实机处理完成')
        if final is not None:
            changes = _changes(initial, final)
            if changes:
                parts.append('回执实得变化：' + '；'.join(changes))
            else:
                old = initial or plan_row
                changes = []
                old_mark, new_mark = _state(old, plan_row, 'marked'), _state(final, {}, 'marked')
                old_lock, new_lock = _state(old, plan_row, 'locked'), _state(final, {}, 'locked')
                if old_mark != new_mark:
                    changes.append('弃置 ' + _bool_text(old_mark, '已标', '未标') + '→' + _bool_text(new_mark, '已标', '未标'))
                if old_lock != new_lock:
                    changes.append('锁定 ' + _bool_text(old_lock, '已锁', '未锁') + '→' + _bool_text(new_lock, '已锁', '未锁'))
                old_level, new_level = _state(old, plan_row, 'level'), final.get('level')
                if old_level != new_level:
                    changes.append(f'等级 +{old_level}→+{new_level}')
                parts.append('回执实得变化：' + ('；'.join(changes) if changes else '未记录等级/锁定/弃置变化；核对不等于点击'))
    else:
        parts.append('无本 UID 逐UID实机回执；计划、final audit 或新库存均不能补写成插件操作')
    verified = [tier for tier in tiers if tier.get('status') == 'verified' and tier.get('evidenceComplete') and not tier.get('conflict')]
    unchanged = [tier for tier in tiers if tier.get('status') == 'unchanged' and tier.get('evidenceComplete')]
    incomplete = len(tiers) - len(verified) - len(unchanged)
    if verified:
        parts.append(f'UID绑定且字段完整的逐档强化 {len(verified)} 档，实际变化见「逐档真实变化」')
    if unchanged:
        parts.append(f'另有 {len(unchanged)} 次提交后复读无变化，不计作实得升档')
    if incomplete:
        parts.append(f'{incomplete} 条强化历史缺 UID 实物字段或存在冲突，未计入实得档数')
    if after_disc is not None:
        reference = final or before
        differences = _changes(reference, after_disc) if reference is not None else []
        if reference is None:
            parts.append('新库存仅用于对账；没有本轮前盘/回执可比较，不作操作归因')
        elif differences:
            parts.append(('回执' if final is not None else '轮初库存') + '与新库存不同：' + '；'.join(differences) + '；差异不归因，待核')
        else:
            parts.append('新库存与' + ('逐UID回执' if final is not None else '轮初库存') + '对账一致')
    elif after_provided:
        parts.append('新库存未见到此 UID；仅证明缺席，离库原因未证明，不记为插件或玩家拆解')
    else:
        parts.append('未提供完成后新库存，最终在场状态未对账')
    if _state(current, row, 'marked') is True and (not after_provided or after_disc is not None):
        decision = row.get('decision')
        if decision == '保留':
            parts.append('当前弃置标记仅表示候拆；规则判定保留但标记仍在，属于状态冲突，须核对取消，不写成已拆')
        else:
            parts.append('当前已标弃置，状态为候拆，不写成已拆解')
    return '\n'.join(parts)


def _startup_export_bound(source: Path | str | Mapping[str, Any] | None,
                          checkpoint: Mapping[str, Any] | None, plan: Mapping[str, Any],
                          started_ns: int | None) -> bool:
    if not checkpoint or isinstance(source, Mapping) or source is None:
        return False
    if checkpoint.get('inventory') != plan.get('inventory'):
        return False
    if started_ns is not None and checkpoint.get('startedNs') != started_ns:
        return False
    try:
        path = Path(source)
        expected = dict(exportFile=checkpoint['file'], exportWrittenNs=checkpoint['stamp'],
                        exportStamp=checkpoint.get('exportStamp'))
        return same_export(path, path.stat(), expected)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def render_round_report(round_dir: Path | str, *, account_dir: Path | str | None = None,
                        before_inventory: Path | str | Mapping[str, Any] | None = None,
                        after_inventory: Path | str | Mapping[str, Any] | None = None,
                        final_audit: Path | str | Mapping[str, Any] | None = None,
                        simulation_report: Path | str | Mapping[str, Any] | None = None,
                        startup_checkpoint: Path | str | Mapping[str, Any] | None = None) -> str:
    """Render evidence without executing or reconciling anything in the game/account."""
    round_dir = Path(round_dir)
    plan = read(round_dir/'plan.json')
    rows_list = plan.get('discs')
    if not isinstance(rows_list, list):
        raise ValueError('round/plan.json 缺少 discs 数组')
    plan_rows = {_uid(row): row for row in rows_list}
    if len(plan_rows) != len(rows_list):
        raise ValueError('本轮计划 UID 有重复')
    if account_dir is None and round_dir.parent.name == 'mark-actions':
        account_dir = round_dir.parent.parent
    account_dir = _path(account_dir)
    plan_digest = digest(plan)
    start = int(round_dir.name) if round_dir.name.isdecimal() else None
    warnings: list[str] = []
    checkpoint = _load(startup_checkpoint)
    if checkpoint is None and account_dir and (account_dir/'mark-checkpoint.json').is_file():
        candidate = read(account_dir/'mark-checkpoint.json')
        if start is None or candidate.get('startedNs') == start:
            checkpoint = candidate

    before_data = _load(before_inventory)
    after_data = _load(after_inventory)
    current_data = read(account_dir/'cn-inventory.json') if account_dir and (account_dir/'cn-inventory.json').is_file() else None
    working = round_dir/'working-inventory.json'
    if before_data is None and working.is_file():
        candidate = read(working)
        if digest(candidate) == plan.get('inventory'):
            before_data = candidate
    if before_data is None and current_data is not None and digest(current_data) == plan.get('inventory'):
        before_data = current_data
    export_bound = _startup_export_bound(before_inventory, checkpoint, plan, start)
    if before_data is not None and digest(before_data) != plan.get('inventory') and not export_bound:
        warnings.append('所给轮初库存摘要与 plan.inventory 不同，且未通过启动 checkpoint 文件戳绑定，未采用')
        before_data = None
    before = _inventory(before_data, '轮初库存')
    after = _inventory(after_data, '新库存')
    if before_data is None:
        warnings.append('未提供与本轮计划绑定的轮初库存；不可变逐UID计划仍可用于规则说明，但不补造轮初实物')
    if after_data is None:
        warnings.append('未提供完成后新库存；不能给出最终在场/离库对账')
    if before and set(before) != set(plan_rows):
        warnings.append(f'轮初库存与计划 UID 集合不同：计划外 {len(set(before)-set(plan_rows))}，计划内缺席 {len(set(plan_rows)-set(before))}')

    audit = _load(final_audit)
    audit_bound = False
    audit_after_match = False
    if audit:
        audit_bound = bool(audit.get('planDigest') == plan_digest
                           and (not round_dir.name.isdecimal() or audit.get('startedNs') == int(round_dir.name)))
        if not audit_bound:
            warnings.append('final audit 未绑定本轮 planDigest/startedNs；只展示其状态，不用它证明本轮')
        if after_data is not None and (audit.get('evidence') or {}).get('afterInventoryDigest'):
            audit_after_match = audit['evidence']['afterInventoryDigest'] == digest(after_data)
            if not audit_after_match:
                warnings.append('final audit 的后置库存摘要与所给新库存不同；验收状态不套用到这份库存')
        elif after_data is not None:
            warnings.append('final audit 未记录后置库存摘要，不能确认它验收的是这份新库存')

    simulation = _load(simulation_report)
    names = catalog_names() | (plan.get('names') or {})
    scenarios = plan.get('scenarios') or ()
    if simulation:
        if simulation.get('inventory') == plan.get('inventory'):
            names.update(simulation.get('names') or {})
            scenarios = simulation.get('scenarios') or scenarios
        else:
            warnings.append('模拟报告 inventory 与本轮计划不同，未合并其名称或场景')

    receipts = _round_receipts(round_dir, set(plan_rows), warnings)
    tiers = _tier_history(account_dir, round_dir, set(plan_rows), start, receipts,
                          audit if audit_bound else None, warnings)
    seats = _coverage(plan)
    held_uids = set(checkpoint.get('review') or ()) if (checkpoint and checkpoint.get('startedNs') == start
                                                     and checkpoint.get('inventory') == plan.get('inventory')) else set()
    current_rows = {}
    groups = defaultdict(list)
    for uid in sorted(set(plan_rows) | set(after), key=_uid_key):
        plan_row = plan_rows.get(uid)
        if plan_row is None:
            groups[ADDED].append(uid)
            continue
        receipt = receipts.get(uid)
        row = (receipt or {}).get('row') if isinstance((receipt or {}).get('row'), Mapping) else plan_row
        current = after.get(uid) or (receipt or {}).get('disc') or before.get(uid)
        group = _primary_group(plan_row, row, receipt, current, after_data is not None, uid in after, uid in held_uids)
        groups[group].append(uid)
        current_rows[uid] = row

    lines = ['# 全仓整理 · 逐UID实机回执', '',
             '> 本报告只读本地证据，不运行游戏、网络或账号操作。计划理由、实机回执和前后库存对账分列；'
             '缺回执时不把计划写成已执行。仍在场的弃置标记一律称为「候拆」，UID 离库不归因于插件或玩家。', '',
             '## 证据范围与验收', '']
    stage_counts = Counter(str(receipt.get('stage') or '未记录') for receipt in receipts.values())
    verified_count = sum(row.get('status') == 'verified' and row.get('evidenceComplete') and not row.get('conflict')
                         for entries in tiers.values() for row in entries)
    unchanged_count = sum(row.get('status') == 'unchanged' and row.get('evidenceComplete')
                          for entries in tiers.values() for row in entries)
    evidence_rows = [
        ['计划', f'{len(plan_rows)} UID；planDigest `{plan_digest}`', '规则与门槛来源，不是操作证明'],
        ['逐UID回执', f'{len(receipts)} / {len(plan_rows)}；' + '、'.join(f'{key} {value}' for key, value in sorted(stage_counts.items())),
         '完成、缺料、中断分别显示；缺最终盘面时明示'],
        ['逐档强化历史', f'UID绑定且字段完整：实得 {verified_count} 档；提交后无变化 {unchanged_count} 次',
         'pending、缺实物字段、冲突或轮次外记录不计实得'],
        ['轮初库存', f'{len(before)} UID' if before_data is not None else '缺失',
         '启动 export 文件戳已绑定' if export_bound else 'plan.inventory 摘要已绑定' if before_data is not None else '只按不可变计划说明规则，不补造实物'],
        ['完成后新库存', f'{len(after)} UID' if after_data is not None else '缺失', 'UID差只证明新增/缺席，不证明操作者或原因'],
    ]
    if audit:
        audit_use = audit_bound and (after_data is None or not (audit.get('evidence') or {}).get('afterInventoryDigest') or audit_after_match)
        evidence_rows.append(['final audit', f"{audit.get('status', '未记录')} · {audit.get('conclusion', '未记录')}",
                              '绑定本轮，可用于其验收范围' if audit_use else '未完整绑定本轮/新库存，不套用其验收结论'])
    else:
        evidence_rows.append(['final audit', '未提供', '没有最终验收结论'])
    _table(lines, ('证据', '记录', '本报告口径'), evidence_rows)
    if audit:
        lines.extend(['### final audit 明细', '',
                      f"- 状态：**{audit.get('status', '未记录')}**；{audit.get('conclusion', '未记录')}；阶段 {audit.get('stage', '未记录')}。",
                      f"- 绑定本轮：{'是' if audit_bound else '否'}；绑定所给新库存：{'是' if audit_after_match else '未证明'}。", ''])
        categories = audit.get('categories') or {}
        audit_rows = [[key, value.get('label', key), value.get('count', len(value.get('uids') or ())) ]
                      for key, value in categories.items() if isinstance(value, Mapping)]
        if audit_rows:
            _table(lines, ('类别键', '类别', '数量'), audit_rows)
        issues = audit.get('blockingIssues') or ()
        if issues:
            issue_rows = [[issue.get('code', '未命名'), issue.get('uids') or issue.get('missingUids') or issue.get('addedUids') or '详见 JSON']
                          for issue in issues if isinstance(issue, Mapping)]
            _table(lines, ('阻塞/未通过项', 'UID 或说明'), issue_rows)

    lines.extend(['## 规则分组索引', ''])
    mismatch_uids = [uid for uid, row in current_rows.items() if _main_stat_mismatch(row)]
    protection_uids = [uid for uid, row in current_rows.items()
                       if '四词条双暴胚子' in (row.get('reasons') or ())]
    full_seat_uids = [uid for uid, row in current_rows.items() if any(floor.get('full') for floor in row.get('upgradeFloor') or ())]
    no_receipt = [uid for uid in plan_rows if uid not in receipts]
    group_rows = [[group, len(uids), '、'.join(uids)] for group, uids in sorted(groups.items())]
    group_rows.extend([
        ['主词条不符（交叉分组）', len(mismatch_uids), '、'.join(mismatch_uids) or '无'],
        ['独立四词条双暴保护（交叉分组）', len(protection_uids), '、'.join(protection_uids) or '无'],
        ['组内席位已满（交叉分组）', len(full_seat_uids), '、'.join(full_seat_uids) or '无'],
        ['无逐UID回执（交叉分组）', len(no_receipt), f'{len(no_receipt)} 个；逐条状态见下表'],
    ])
    _table(lines, ('分组', '数量', 'UID'), group_rows)

    if scenarios:
        scenario_lines, _ = _scenario_stats(dict(plan, scenarios=scenarios), names)
        lines.extend(scenario_lines)
    else:
        lines.extend(['## 场景与门槛', '', '未提供与本计划 inventory 相同的场景报告；不补造阵容见证。', ''])

    lines.extend(['## 逐档真实变化', '',
                  '仅列本轮时间范围内、UID 属于计划的强化历史。verified 还需 after 实物、等级与变化字段完整才计实得；'
                  'unchanged 不计升档。回执中的 `change` 原样展示，不用最终盘面倒推每档结果。', ''])
    if not tiers:
        lines.extend(['没有可用的本轮逐档强化历史；这不等于证明没有强化，可能尚未运行或日志不全。', ''])
    for uid in sorted(tiers, key=_uid_key):
        plan_row = plan_rows[uid]
        lines.extend([f'### UID {uid} · {_panel(uid, current_rows[uid], after.get(uid) or (receipts.get(uid) or {}).get("disc") or before.get(uid), names)}', ''])
        tier_rows = []
        for index, tier in enumerate(tiers[uid], 1):
            evidence_state = '完整' if tier.get('evidenceComplete') and not tier.get('conflict') else '资料不全/冲突，未计实得'
            after_disc = (tier.get('evidence') or {}).get('after') or {}
            after_rolls = _state(after_disc, {}, 'rolls') if after_disc else {}
            roll_text = '、'.join(f'{stat_label(stat)}×{count}' for stat, count in (after_rolls or {}).items()) or '未记录'
            conclusion = '\n'.join(dict.fromkeys(tier[key] for key in ('decision', 'note') if tier.get(key)))
            tier_rows.append([index, tier.get('submittedNs'), tier.get('status'),
                              f"+{tier.get('before', '?')}→+{tier.get('level', '?')}（目标 +{tier.get('target', '?')}）",
                              tier.get('change') or '未记录', conclusion or '未记录',
                              evidence_state + '；档后词条 ' + roll_text])
        _table(lines, ('档', 'submittedNs', '状态', '等级', '实际词条变化', '当档结论', '实物证据'), tier_rows)
        if uid not in receipts:
            lines.extend(['**此 UID 有强化历史但没有逐UID完成回执，不能写成该盘已完成整理。**', ''])

    lines.extend(['## 逐UID留弃理由、实得与状态', '',
                  '每个 UID 仅在本主表出现一次；交叉分组见索引。盘面优先取新库存，其次逐UID回执、轮初库存；'
                  '没有实读盘时明确沿用计划。质量分按计划保存的每用途权重对当前盘面重算，缺权重时不补算。', ''])
    for group in sorted(groups):
        uids = groups[group]
        lines.extend([f'### {group}（{len(uids)}）', ''])
        detail_rows = []
        for uid in uids:
            if group == ADDED:
                current = after[uid]
                empty: Mapping[str, Any] = {}
                detail_rows.append([uid, _panel(uid, empty, current, names), '不在本轮计划，无本轮留弃规则或生效结论',
                                    '无本轮权重/门槛，不重算', '新库存新增 UID；不记为插件获得、强化或标记'])
                continue
            plan_row = plan_rows[uid]
            row = current_rows[uid]
            receipt = receipts.get(uid)
            current = after.get(uid) or (receipt or {}).get('disc') or before.get(uid)
            status = _receipt_text(plan_row, row, receipt, before.get(uid), after.get(uid), current,
                                   tiers.get(uid, []), after_data is not None)
            if uid in held_uids and not plan_row.get('frozenFifteen'):
                status += '\n本轮待复核清单保留此 UID。'
            detail_rows.append([
                uid, _panel(uid, row, current, names), _rule_text(row, current, names),
                _quality(row, plan_row, current, seats),
                status,
            ])
        _table(lines, ('UID', '盘面', '留弃规则与生效依据', '质量门槛 / 当前实得 / 上界 / 末位', '实机回执与对账状态'), detail_rows)

    lines.extend(['## 资料缺口与未采用记录', ''])
    if warnings:
        lines.extend(f'- {warning}' for warning in dict.fromkeys(warnings))
    else:
        lines.append('- 未发现额外的证据绑定或格式缺口；逐 UID 自身缺回执/缺盘面的状态已在主表标明。')
    lines.extend(['', '> 本报告不是 final audit，也不替代 final audit。即使 final audit 通过，逐 UID 的操作表述仍只来自对应实物回执。', ''])
    return '\n'.join(lines).rstrip() + '\n'


def write_round_report(output: Path | str, round_dir: Path | str, **kwargs: Any) -> Path:
    destination = Path(output)
    text = render_round_report(round_dir, **kwargs)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding='utf-8', newline='\n')
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('round_dir', type=Path, help='账号 mark-actions/<startedNs> 目录')
    parser.add_argument('--account-dir', type=Path, help='账号目录；默认从 round_dir 上推两级')
    parser.add_argument('--before-inventory', help='plan.inventory 对应的规范化库存，或启动 checkpoint 绑定的原始 export')
    parser.add_argument('--startup-checkpoint', help='启动时 mark-checkpoint.json；默认仅在 startedNs 相符时从账号目录读取')
    parser.add_argument('--after-inventory', help='实际运行完成后的完整库存 JSON')
    parser.add_argument('--final-audit', help='standalone_final_audit.py 保存的 JSON 回执')
    parser.add_argument('--simulation-report', help='现有逐盘与场景.json；仅 inventory 相同时合并场景/名称')
    parser.add_argument('-o', '--output', type=Path, required=True, help='Markdown 输出文件（勿把真实账号报告写入仓库）')
    args = parser.parse_args(argv)
    try:
        destination = write_round_report(args.output, args.round_dir, account_dir=args.account_dir,
                                         before_inventory=args.before_inventory, after_inventory=args.after_inventory,
                                         final_audit=args.final_audit, simulation_report=args.simulation_report,
                                         startup_checkpoint=args.startup_checkpoint)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'逐UID回执报告失败：{exc}', file=sys.stderr)
        return 2
    print(destination)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
