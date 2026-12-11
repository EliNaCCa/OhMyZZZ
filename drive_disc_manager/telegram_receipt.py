"""Telegram receipts for a completed production run, built only from durable live evidence.

The host calls ``send_production_receipt(app, invoked_ns)`` in its production-run finally block.
``invoked_ns`` is the time just before ``manage_inventory()`` was entered, not the round's start.
Sending is synchronous and Telegram-only so the returned/logged result describes real deliveries.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from time import time_ns
from typing import Any, Mapping

from .disc_scoring import ceiling, score
from .game_data import set_names, stat_label
from .store import digest, read, save
from .trial_history import summary as trial_summary


PRODUCTION_GROUP = 'one_dragon'
TELEGRAM_CHANNEL = 'TG'
TELEGRAM_MESSAGE_LIMIT = 4096
# The built-in channel supports sendMessage/sendPhoto, not sendDocument. A photo caption has a
# smaller limit, so long receipts are plain-text chunks instead of lossy images or truncated text.
CHUNK_CONTENT_LIMIT = 3500


@dataclass(frozen=True)
class RoundReceipt:
    account: str
    started_ns: int
    invoked_ns: int
    updated_ns: int
    plan_digest: str
    body: str
    upgraded_discs: int
    upgraded_tiers: int
    newly_marked: int
    deferred: int


@dataclass(frozen=True)
class ReceiptResult:
    ok: bool
    skipped: bool
    message: str
    chunks_sent: int = 0
    chunks_total: int = 0
    upgraded_discs: int = 0
    upgraded_tiers: int = 0
    newly_marked: int = 0
    deferred: int = 0


def _uid(row: Mapping[str, Any]) -> str:
    value = row.get('exportUid') or row.get('id')
    if value is None or str(value) == '':
        raise ValueError('本轮计划有驱动盘缺少 UID')
    return str(value)


def _uid_key(uid: str) -> tuple[int, Any]:
    return (0, int(uid)) if uid.isdecimal() else (1, uid)


def _units(text: str) -> int:
    """Conservative Telegram character count (astral characters occupy two UTF-16 units)."""
    return len(text.encode('utf-16-le')) // 2


def _chunks(text: str, limit: int = CHUNK_CONTENT_LIMIT) -> list[str]:
    """Split without dropping or rewording anything, preferring line boundaries."""
    if limit <= 0:
        raise ValueError('消息分段上限必须为正数')
    chunks, current, used = [], [], 0
    for line in text.splitlines(keepends=True):
        while line:
            remaining = limit - used
            if remaining <= 0:
                chunks.append(''.join(current))
                current, used = [], 0
                remaining = limit
            take = 0
            width = 0
            # Usually the whole line fits. Character stepping is only needed for an oversized line
            # or the tail of a chunk; no unbounded reason/list is ever truncated.
            if used + _units(line) <= limit:
                take = len(line)
                width = _units(line)
            else:
                for char in line:
                    amount = _units(char)
                    if width + amount > remaining:
                        break
                    take += 1
                    width += amount
                if take == 0:
                    chunks.append(''.join(current))
                    current, used = [], 0
                    continue
            piece = line[:take]
            # Prefer a newline already inside the fitting portion. splitlines supplies one in most cases.
            current.append(piece)
            used += width
            line = line[take:]
            if used == limit or line:
                chunks.append(''.join(current))
                current, used = [], 0
    if current or not chunks:
        chunks.append(''.join(current))
    return chunks


def _invocation(root: Path, invoked_ns: int) -> tuple[Mapping[str, Any], Mapping[str, Any], Path] | None:
    if type(invoked_ns) is not int or invoked_ns <= 0:
        raise ValueError('invoked_ns 必须是本次运行入口的 time_ns()')
    checkpoint = read(root/'mark-checkpoint.json', {})
    progress = read(root/'mark-inspect-progress.json', {})
    started = checkpoint.get('startedNs')
    updated = progress.get('updatedNs')
    if (type(started) is not int or type(updated) is not int or updated < invoked_ns
            or progress.get('startedNs') != started):
        return None
    if checkpoint.get('account') != root.name:
        raise ValueError('整理 checkpoint 与账号目录不符')
    round_dir = root/'mark-actions'/str(started)
    return checkpoint, progress, round_dir


def _plan(round_dir: Path, checkpoint: Mapping[str, Any]) -> tuple[Mapping[str, Any], dict[str, Mapping[str, Any]]]:
    plan = read(round_dir/'plan.json')
    rows = plan.get('discs')
    if not isinstance(rows, list) or plan.get('inventory') != checkpoint.get('inventory'):
        raise ValueError('本轮计划与整理 checkpoint 不符')
    result = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError('本轮计划含有无效驱动盘行')
        uid = _uid(row)
        if uid in result:
            raise ValueError('本轮计划 UID 有重复')
        result[uid] = row
    return plan, result


def _uid_receipts(round_dir: Path, plan_uids: set[str], started: int, end: int,
                  warnings: list[str]) -> dict[str, Mapping[str, Any]]:
    result = {}
    for path in sorted(round_dir.glob('uid-*.json')):
        try:
            receipt = read(path)
            uid = str(receipt['uid'])
            stamp = receipt['updatedNs']
            if path.name != f'uid-{uid}.json' or uid not in plan_uids or type(stamp) is not int:
                raise ValueError('文件名、UID 或时间戳不符')
            if started <= stamp <= end:
                result[uid] = receipt
        except (OSError, ValueError, KeyError, TypeError) as exc:
            warnings.append(f'{path.name} 未采用：{exc}')
    return result


def _tier_identity(row: Mapping[str, Any]) -> str:
    evidence = row['evidence']
    return digest([row['before'], row['target'], row['level'], row['change'], row.get('decision', ''),
                   evidence['uid'], evidence['after']])


def _tiers(root: Path, plan_uids: set[str], invoked: int, end: int,
           warnings: list[str]) -> dict[str, list[Mapping[str, Any]]]:
    rows: dict[tuple[str, int], Mapping[str, Any]] = {}
    conflicts = set()

    def add(value: Any) -> None:
        if not isinstance(value, Mapping):
            warnings.append('一条强化历史不是对象，未采用')
            return
        stamp = value.get('submittedNs')
        if type(stamp) is not int or stamp < invoked or stamp > end:
            return
        status = value.get('status')
        if status == 'pending':
            warnings.append(f"UID {value.get('uid') or '未记录'} 有未对账强化，未记为实得档位")
            return
        if status != 'verified':
            return
        evidence = value.get('evidence')
        if not isinstance(evidence, Mapping):
            warnings.append('一条本轮强化历史缺少 UID 实物证据，未采用')
            return
        uid = str(evidence.get('uid') or '')
        after = evidence.get('after')
        before, target, level = value.get('before'), value.get('target'), value.get('level')
        complete = (uid in plan_uids and isinstance(after, Mapping)
                    and all(type(v) is int for v in (before, target, level))
                    and 0 <= before < target == level <= 15 and after.get('level') == level
                    and bool(value.get('change')))
        if not complete:
            warnings.append(f'UID {uid or "未记录"} 的强化历史字段不完整，未计为实得档位')
            return
        row = dict(value, uid=uid, submittedNs=stamp)
        key = uid, stamp
        identity = _tier_identity(row)
        previous = rows.get(key)
        if previous is not None and _tier_identity(previous) != identity:
            conflicts.add(key)
        else:
            rows[key] = row

    history_dir = root/'upgrade-runs'
    if history_dir.is_dir():
        for path in sorted(history_dir.glob('*.json')):
            try:
                values = read(path)
                if not isinstance(values, list):
                    raise ValueError('强化历史不是数组')
                for value in values:
                    add(value)
            except (OSError, ValueError, TypeError) as exc:
                warnings.append(f'{path.name} 强化历史未采用：{exc}')
    latest_path = root/'upgrade-result.json'
    if latest_path.is_file():
        try:
            latest = read(latest_path)
            stamp = latest.get('submittedNs')
            if type(stamp) is int and invoked <= stamp <= end:
                if latest.get('status') == 'pending':
                    add(latest)
                elif latest.get('status') == 'verified':
                    add(trial_summary(latest, stamp))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            warnings.append(f'upgrade-result.json 未采用：{exc}')
    for key in conflicts:
        rows.pop(key, None)
        warnings.append(f'UID {key[0]} 在同一 submittedNs 有冲突强化历史，未计为实得档位')

    grouped = defaultdict(list)
    for (_, _), row in sorted(rows.items(), key=lambda item: (item[0][1], _uid_key(item[0][0]))):
        grouped[row['uid']].append(row)
    # Consecutive durable tiers must join by the actual after-disc fingerprint. Do not invent a chain
    # when two independently logged rows disagree; the unaffected rows remain visible.
    from .store import fingerprint
    for uid, values in grouped.items():
        previous = None
        for row in values:
            before_fp = row['evidence'].get('beforeFingerprint')
            if previous is not None and before_fp and before_fp != fingerprint(previous['evidence']['after']):
                row = dict(row, chainConflict=True)
                warnings.append(f'UID {uid} 的 +{row["before"]}→+{row["level"]} 与前一档实物链不符，未计为实得档位')
            if not row.get('chainConflict'):
                previous = row
        grouped[uid] = [row for row in values if not row.get('chainConflict')]
    return {uid: values for uid, values in grouped.items() if values}


def _mark_ns(value: Any) -> int | None:
    if type(value) not in (int, float):
        return None
    return int(value * 1e9)


def _new_marks(root: Path, plan: Mapping[str, Any], plan_uids: set[str], invoked: int, end: int,
               uid_receipts: Mapping[str, Mapping[str, Any]], warnings: list[str]) -> dict[str, Mapping[str, Any]]:
    history = read(root/'markers.json', {})
    if not isinstance(history, Mapping):
        raise ValueError('标记回执不是对象')
    latest = {}
    for entry in history.values():
        if not isinstance(entry, Mapping):
            continue
        uid = entry.get('uid')
        stamp = _mark_ns(entry.get('time'))
        if uid is None or str(uid) not in plan_uids or stamp is None or stamp > end:
            continue
        uid = str(uid)
        if uid not in latest or stamp >= latest[uid][0]:
            latest[uid] = stamp, entry
    result = {}
    for uid, (stamp, entry) in latest.items():
        if stamp < invoked:
            continue
        if not (entry.get('state') == 'marked' and entry.get('action') == 'mark'
                and (entry.get('result') or {}).get('mark') == 'marked'):
            continue
        if entry.get('inventory') != plan.get('inventory'):
            warnings.append(f'UID {uid} 的新标弃置与本轮库存摘要不同，未采用')
            continue
        receipt = uid_receipts.get(uid)
        if receipt and receipt['updatedNs'] >= stamp and isinstance(receipt.get('disc'), Mapping):
            disc = receipt['disc']
            if disc.get('markState') != 'marked' or disc.get('trash') is not True:
                warnings.append(f'UID {uid} 的新标弃置与同轮最终盘面冲突，未采用')
                continue
        result[uid] = entry
    return result


def _deferred(progress: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]],
              uid_receipts: Mapping[str, Mapping[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    if progress.get('stage') != 'materials-deferred':
        return [], ''
    entries = {}
    for item in progress.get('deferredUids') or ():
        if not isinstance(item, Mapping):
            continue
        uid = str(item.get('uid') or '')
        if uid in rows:
            entries[uid] = dict(item)
    for uid, receipt in uid_receipts.items():
        if receipt.get('stage') != 'deferred' or uid not in rows:
            continue
        row = receipt.get('row') if isinstance(receipt.get('row'), Mapping) else rows[uid]
        disc = receipt.get('disc') if isinstance(receipt.get('disc'), Mapping) else row
        entries.setdefault(uid, {})['uid'] = uid
        entries[uid].setdefault('rank', receipt.get('rank'))
        entries[uid].setdefault('level', disc.get('level'))
        entries[uid].setdefault('target', (row.get('upgrade') or {}).get('target'))
        entries[uid]['reason'] = receipt.get('reason') or entries[uid].get('reason')
    listed = sorted(entries.values(), key=lambda item: (item.get('rank') is None, item.get('rank') or 0,
                                                       _uid_key(str(item['uid']))))
    reasons = sorted({str(item['reason']) for item in listed if item.get('reason')})
    fallback = str(progress.get('error') or '').split('：本轮', 1)[0]
    reason = reasons[0] if len(reasons) == 1 else fallback
    return listed, reason or '镀剂不足，下一档未扣料'


def _rolls(disc: Mapping[str, Any] | None, row: Mapping[str, Any]) -> dict[str, int]:
    if disc and isinstance(disc.get('substats'), list):
        return {str(item['key']): int(item.get('upgrades', 0)) for item in disc['substats']
                if isinstance(item, Mapping) and item.get('key')}
    return {str(key): int(value) for key, value in (row.get('rolls') or {}).items()
            if type(value) is int}


def _final_disc(uid: str, tiers: Mapping[str, list[Mapping[str, Any]]],
                uid_receipts: Mapping[str, Mapping[str, Any]], warnings: list[str]) -> Mapping[str, Any] | None:
    candidates = []
    receipt = uid_receipts.get(uid)
    if receipt and isinstance(receipt.get('disc'), Mapping):
        candidates.append((receipt['updatedNs'], receipt['disc']))
    values = tiers.get(uid) or ()
    if values:
        latest = values[-1]
        candidates.append((latest['submittedNs'], latest['evidence']['after']))
    if not candidates:
        return None
    final = max(candidates, key=lambda item: item[0])[1]
    if values and final.get('level') != values[-1]['evidence']['after'].get('level'):
        warnings.append(f'UID {uid} 的最终盘面与最后一条已核实强化等级不同，请核对是否缺少逐档历史')
    return final


def _score(value: Any) -> str:
    return f'{value/10:.1f}' if type(value) in (int, float) else '未记录'


def _quality_lines(row: Mapping[str, Any], disc: Mapping[str, Any] | None) -> list[str]:
    rolls = _rolls(disc, row)
    level = disc.get('level') if disc else row.get('level')
    main = str((disc or {}).get('mainStatKey') or row.get('main') or '')
    lines = []
    for floor in row.get('upgradeFloor') or ():
        if not isinstance(floor, Mapping):
            continue
        label = str(floor.get('label') or '用途')
        weights = floor.get('weights')
        minimum = floor.get('minimum')
        bar = ('同类末位' if floor.get('full') else '质量下限') + f' {_score(minimum)}'
        if isinstance(weights, Mapping) and weights and type(level) is int:
            actual, top = score(rolls, weights), ceiling(level, rolls, main, weights)
            detail = f'{label}：当前实得 {_score(actual)} / +15 上界 {_score(top)} / {bar}'
        else:
            detail = f'{label}：{bar}；完整权重未记录，未重算当前分数'
        if floor.get('perfect') is not None:
            detail += f'；理论极限 {_score(floor.get("perfect"))}'
        detail += f'；权重来源 {floor.get("weightSource") or "未记录"}'
        lines.append(detail)
    advice = row.get('upgrade') or {}
    if not lines and advice:
        detail = f'下一档判断：{advice.get("reason") or "未记录文字理由"}'
        if advice.get('score') is not None or advice.get('ceiling') is not None:
            detail += f'；当时实得 {_score(advice.get("score"))} / +15 上界 {_score(advice.get("ceiling"))}'
        lines.append(detail)
    if not lines and isinstance(row.get('ownedUses'), Mapping):
        for use in row['ownedUses'].values():
            if not isinstance(use, Mapping) or not isinstance(use.get('weights'), Mapping) or type(level) is not int:
                continue
            weights = use['weights']
            lines.append(f'{use.get("label") or "用途"}：当前实得 {_score(score(rolls, weights))} / '
                         f'+15 上界 {_score(ceiling(level, rolls, main, weights))}；门槛未随该行保存')
    try:
        from .disc_trace import opening_explanation
        lines.extend(opening_explanation(dict(row, level=level if type(level) is int else row.get('level'))))
    except (KeyError, TypeError, ValueError) as exc:
        lines.append(f'起手门槛证据显示不全：{exc}')
    return lines


def _reason_lines(row: Mapping[str, Any], mark: Mapping[str, Any] | None) -> list[str]:
    decision = row.get('decision') or (mark or {}).get('decision') or '未记录'
    reasons = list(row.get('reasons') or (mark or {}).get('reasons') or ())
    lines = [f'留弃结论：{decision}', '依据：' + ('；'.join(map(str, reasons)) if reasons else '未记录额外文字理由')]
    explanation = [str(item) for item in row.get('explanation') or ()]
    if explanation:
        lines.append('评分说明：' + '；'.join(explanation))
    outcomes = []
    for use in row.get('ruleUses') or ():
        if isinstance(use, (list, tuple)) and len(use) >= 3:
            text = f'{use[1] or "套装规则"}：{use[2]}'
            if text not in outcomes:
                outcomes.append(text)
    if outcomes:
        lines.append('规则核对：' + '；'.join(outcomes))
    if row.get('review'):
        lines.append('待复核：' + '；'.join(map(str, row['review'])))
    return lines


def _main_and_subs(row: Mapping[str, Any], disc: Mapping[str, Any] | None) -> tuple[str, str]:
    main_key = str((disc or {}).get('mainStatKey') or row.get('main') or '未记录')
    main = stat_label(main_key)
    observed = (disc or {}).get('observedValues') or {}
    main_values = observed.get('main') or {}
    if main_key in main_values and type(main_values[main_key]) in (int, float):
        unit = '%' if main_key.endswith('_') or main_key == 'impact' else ''
        main += f' {main_values[main_key]:g}{unit}'
    rolls = _rolls(disc, row)
    values = observed.get('subs') or {}
    parts = []
    for key, count in rolls.items():
        text = f'{stat_label(key)}×{count}'
        if type(values.get(key)) in (int, float):
            unit = '%' if key.endswith('_') or key == 'impact' else ''
            text += f'（{values[key]:g}{unit}）'
        parts.append(text)
    return main, '、'.join(parts) or '副词条未记录'


def build_round_receipt(root: Path | str, invoked_ns: int) -> RoundReceipt | None:
    """Build one invocation's receipt; stale/non-ranked production paths return ``None``."""
    root = Path(root)
    invocation = _invocation(root, invoked_ns)
    if invocation is None:
        return None
    checkpoint, progress, round_dir = invocation
    started, end = checkpoint['startedNs'], progress['updatedNs']
    plan, rows = _plan(round_dir, checkpoint)
    plan_uids = set(rows)
    warnings: list[str] = []
    uid_receipts = _uid_receipts(round_dir, plan_uids, started, end, warnings)
    tiers = _tiers(root, plan_uids, invoked_ns, end, warnings)
    marks = _new_marks(root, plan, plan_uids, invoked_ns, end, uid_receipts, warnings)
    deferred, shortage = _deferred(progress, rows, uid_receipts)
    names = set_names() | (plan.get('names') or {})

    lines = ['OhMyZZZ 整理回执', f'账号 {root.name} · 轮次 {started} · 回执 {end}',
             f'实际强化：{len(tiers)} 张 / {sum(map(len, tiers.values()))} 档',
             f'新标弃置：{len(marks)} 张', f'缺料待强化：{len(deferred)} 张']
    native = progress.get('native')
    if native == 'handoff':
        lines.append('内置拆解：本轮范围已核对，交给一条龙执行。')
    elif native == 'skipped':
        lines.append('内置拆解：本轮跳过，后续日常照常。')
        if progress.get('nativeReason'):
            lines.append(str(progress['nativeReason']))
    relevant = sorted(set(tiers) | set(marks), key=_uid_key)
    for uid in relevant:
        receipt = uid_receipts.get(uid, {})
        row = receipt.get('row') if isinstance(receipt.get('row'), Mapping) else rows[uid]
        final = _final_disc(uid, tiers, uid_receipts, warnings)
        level = final.get('level') if final else row.get('level', '?')
        suit_key = row.get('set') or (final or {}).get('exportSet') or (final or {}).get('setKey') or '未记录'
        suit = names.get(suit_key, suit_key)
        slot = row.get('slot') or (final or {}).get('slotKey') or '?'
        main, substats = _main_and_subs(row, final)
        lines.extend(['', f'【UID {uid}】{suit} · {slot}号位 · {main} · +{level}',
                      f'最终副词条：{substats}'])
        values = tiers.get(uid) or ()
        if values:
            lines.append(f'实机逐档强化（{len(values)} 档）：')
            for tier in values:
                conclusion = '。'.join(dict.fromkeys(tier[key] for key in ('decision', 'note') if tier.get(key)))
                lines.append(f'  +{tier["before"]} → +{tier["level"]}：{tier["change"]}；'
                             f'{conclusion or "结果已复读"}')
        if uid in marks:
            lines.append('新标弃置：已复读为已标记（候拆，不记为已拆解）')
        lines.extend(_reason_lines(row, marks.get(uid)))
        quality = _quality_lines(row, final)
        if quality:
            lines.append('质量门槛 / 当前实得 / 上界：')
            lines.extend('  ' + line for line in quality)
    if deferred:
        lines.extend(['', '缺料原因：' + shortage, '以下盘面保留当前等级，本档未扣料；补料后按 UID 续升：'])
        for item in deferred:
            uid = str(item['uid'])
            reason = item.get('reason')
            suffix = f'；{reason}' if reason and reason != shortage else ''
            lines.append(f'  UID {uid}：+{item.get("level", "?")} → +{item.get("target", "?")}{suffix}')
    if warnings:
        lines.extend(['', '回执警示：'] + ['  ' + warning for warning in dict.fromkeys(warnings)])
    return RoundReceipt(root.name, started, invoked_ns, end, digest(plan), '\n'.join(lines).rstrip() + '\n',
                        len(tiers), sum(map(len, tiers.values())), len(marks), len(deferred))


def _state_path(round_dir: Path, invoked_ns: int) -> Path:
    return round_dir/f'telegram-receipt-{invoked_ns}.json'


def _log(level: str, message: str) -> None:
    try:
        from one_dragon.utils.log_utils import log
    except ImportError:
        return
    getattr(log, level)(message)


def _result(receipt: RoundReceipt, *, ok: bool, sent: int, total: int, detail: str = '') -> ReceiptResult:
    action = '已发送' if ok else '发送未完成'
    message = (f'Telegram 整理回执{action}：实际强化 {receipt.upgraded_discs} 张/{receipt.upgraded_tiers} 档，'
               f'新标弃置 {receipt.newly_marked} 张，缺料待强化 {receipt.deferred} 张；消息 {sent}/{total} 段')
    if detail:
        message += '；' + detail
    return ReceiptResult(ok, False, message, sent, total, receipt.upgraded_discs, receipt.upgraded_tiers,
                         receipt.newly_marked, receipt.deferred)


def send_production_receipt(app, invoked_ns: int) -> ReceiptResult:
    """Send the current ranked run's receipt to the host's one configured Telegram recipient.

    A successful chunk is persisted before the next is attempted. Repeating this call with the same
    ``app`` and ``invoked_ns`` sends only unsent chunks and reuses the frozen message snapshot. The
    unavoidable process-crash window between Telegram accepting a message and the local atomic save
    remains at-least-once; ordinary failures and retries are deduplicated.
    """
    if getattr(app, 'group', None) != PRODUCTION_GROUP:
        return ReceiptResult(True, True, '非正式一条龙任务组，不发送整理回执')
    root = Path(app.root)
    if root.name != str(app.account):
        raise ValueError('应用账号与账号目录不符')
    invocation = _invocation(root, invoked_ns)
    if invocation is None:
        return ReceiptResult(True, True, '没有本次正式整理的新回执')
    _, _, round_dir = invocation
    path = _state_path(round_dir, invoked_ns)
    state = read(path, {})
    if state:
        if (state.get('version') != 1 or state.get('account') != root.name
                or state.get('invokedNs') != invoked_ns or state.get('startedNs') != int(round_dir.name)):
            raise ValueError('Telegram 回执发送记录与本轮不符')
        receipt = RoundReceipt(root.name, state['startedNs'], invoked_ns, state['updatedNs'], state['planDigest'],
                               '', state['upgradedDiscs'], state['upgradedTiers'], state['newlyMarked'], state['deferred'])
    else:
        receipt = build_round_receipt(root, invoked_ns)
        if receipt is None:
            return ReceiptResult(True, True, '没有本次正式整理的新回执')
        bodies = _chunks(receipt.body)
        messages = [dict(title=f'OhMyZZZ 整理回执 · 账号 {root.name} · {index}/{len(bodies)}',
                         content=body, sent=False) for index, body in enumerate(bodies, 1)]
        for message in messages:
            if _units(message['title'] + '\n' + message['content']) > TELEGRAM_MESSAGE_LIMIT:
                raise ValueError('Telegram 消息分段超过长度上限')
        state = dict(version=1, account=root.name, startedNs=receipt.started_ns, invokedNs=invoked_ns,
                     updatedNs=receipt.updated_ns, planDigest=receipt.plan_digest,
                     upgradedDiscs=receipt.upgraded_discs, upgradedTiers=receipt.upgraded_tiers,
                     newlyMarked=receipt.newly_marked, deferred=receipt.deferred, messages=messages)
        save(path, state)
    messages = state['messages']
    total = len(messages)
    service = app.ctx.push_service
    for message in messages:
        if message.get('sent'):
            continue
        try:
            # Do not replace this with push_async: the host's run log must report the observed result.
            ok, _ = service.push(title=message['title'], content=message['content'], image=None,
                                 channel_id=TELEGRAM_CHANNEL)
        except Exception:
            # This external boundary must not mask the game result in the host's finally block. Never
            # propagate transport text: requests exceptions can include a credentialed bot URL.
            ok = False
        if not ok:
            result = _result(receipt, ok=False, sent=sum(bool(item.get('sent')) for item in messages), total=total,
                             detail='请核对 Telegram 配置或网络后，以同一 invoked_ns 重试；未发送段已保留')
            _log('error', result.message)
            return result
        message['sent'] = True
        message['sentAtNs'] = time_ns()
        save(path, state)
    result = _result(receipt, ok=True, sent=total, total=total)
    _log('info', result.message)
    return result
