"""Render and audit the Chinese inventory report for the three-team simulation."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys
from tempfile import gettempdir
from typing import Any, Mapping

DEFAULT_OUTPUT_DIR = Path(gettempdir())/'OhMyZZZ-留盘核对'/'当前库存三队模拟'
REPORT_NAME = '留盘核对.md'
DISCARD = '已标弃置待拆'
FINISHED = '合格+15'
EMBRYO = '无人适用高潜+0'
PROTECTED = '轮初保护'
TRIAL = '待强化'
REVIEW = '待复核'
CATEGORIES = (DISCARD, FINISHED, EMBRYO, PROTECTED, TRIAL, REVIEW)
ACTION_NAMES = ('强化', '锁定', '标记弃置', '撤销弃置并锁定')
STAT_NAMES = {
    'hp': '生命值', 'atk': '攻击力', 'def': '防御力',
    'hp_': '生命值', 'atk_': '攻击力', 'def_': '防御力',
    'crit_': '暴击率', 'crit_dmg_': '暴击伤害', 'anomProf': '异常精通',
    'pen': '穿透值', 'pen_': '穿透率', 'impact': '冲击力',
    'energyRegen_': '能量自动回复', 'anomMas_': '异常掌控',
    'physical_dmg_': '物理伤害加成', 'fire_dmg_': '火属性伤害加成',
    'ice_dmg_': '冰属性伤害加成', 'electric_dmg_': '电属性伤害加成',
    'ether_dmg_': '以太伤害加成', 'wind_dmg_': '风属性伤害加成',
    'lumiflux_dmg_': '流光伤害加成',
}


def _uid(row: Mapping[str, Any]) -> str:
    value = row.get('exportUid') or row.get('id')
    if value is None or str(value) == '':
        raise ValueError('库存中有驱动盘缺少 UID')
    return str(value)


def _cell(value: Any) -> str:
    return str(value).replace('|', '\\|').replace('\r', ' ').replace('\n', '<br>')


def _table(lines: list[str], headers: tuple[str, ...], rows: list[list[Any]]) -> None:
    lines.append('| ' + ' | '.join(headers) + ' |')
    lines.append('| ' + ' | '.join('---' for _ in headers) + ' |')
    if rows:
        lines.extend('| ' + ' | '.join(_cell(value) for value in row) + ' |' for row in rows)
    else:
        lines.append('| ' + ' | '.join(['无', *('—' for _ in headers[1:])]) + ' |')
    lines.append('')


def _suit(value: Any, names: Mapping[str, str]) -> str:
    if isinstance(value, (list, tuple)):
        return '、'.join(_suit(item, names) for item in value)
    key = '' if value is None else str(value)
    return names.get(key, key) or '未记录'


def _disc(row: Mapping[str, Any], names: Mapping[str, str]) -> tuple[str, str, str, str]:
    return (_uid(row), _suit(row.get('set') or row.get('setKey'), names),
            str(row.get('slot') or row.get('slotKey') or '?'),
            STAT_NAMES.get(str(row.get('main') or row.get('mainStatKey') or ''),
                           str(row.get('main') or row.get('mainStatKey') or '未记录')))


def _selected(row: Mapping[str, Any]) -> list[tuple[Any, str]]:
    result = []
    for item in row.get('lineupSelected') or ():
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            result.append((item[0], str(item[1])))
        elif isinstance(item, Mapping):
            result.append((item.get('scenario', item.get('id', '?')), str(item.get('agent', '?'))))
    return result


def _window_selected(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    selected = row.get('lineupWindowSelected') or ()
    if isinstance(selected, Mapping):
        return [selected]
    return [item for item in selected if isinstance(item, Mapping)]


BUFF_STAT_NAMES = {
    'CRIT_RATE': '暴击率', 'CRIT_DMG': '暴击伤害', 'ATK_PERCENT': '攻击力%',
    'ATK_FLAT': '攻击力', 'HP_PERCENT': '生命值%', 'HP_FLAT': '生命值',
    'DEF_PERCENT': '防御力%', 'DEF_FLAT': '防御力', 'DEF_DOWN': '防御力降低',
    'PEN_RATIO': '穿透率', 'PEN_FLAT': '穿透值', 'IMPACT': '冲击力',
    'ANOMALY_PROFICIENCY': '异常精通', 'ANOMALY_MASTERY': '异常掌控',
    'ENERGY_REGEN': '能量自动回复', 'ULTIMATE_DMG': '终结技伤害',
}


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).rstrip('%'))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _goal_passed(goal: Mapping[str, Any]) -> bool | None:
    target = _number(goal.get('target'))
    if target is None:
        return None
    for key in ('met', 'passed', 'ok'):
        if isinstance(goal.get(key), bool):
            return goal[key]
    value = _number(goal.get('value'))
    return None if value is None else value >= target


def _buff_goal_text(goal: Mapping[str, Any]) -> str:
    label = goal.get('label', '增益/说明')
    window = goal.get('window') or '未记录'
    entries = []
    for buff in goal.get('buffs') or ():
        source = buff.get('source') or '未记录来源'
        member = f" → {buff['member']}" if buff.get('member') else ''
        stat = BUFF_STAT_NAMES.get(str(buff.get('stat') or ''), str(buff.get('stat') or '效果'))
        value = '待核' if buff.get('value') is None else buff['value']
        buff_window = buff.get('window') or window
        entry = f'{source}{member}：{stat} 计入值 {value}，触发窗口 {buff_window}'
        if buff.get('condition'):
            entry += f"，触发条件 {buff['condition']}"
        if buff.get('confirmed') is False:
            entry += '，来源未确认'
        entries.append(entry)
    if not entries:
        source = goal.get('source') or goal.get('note') or '无额外说明'
        value = '' if goal.get('value') is None else f"，计入值 {goal['value']}"
        entries.append(f'{source}{value}，触发窗口 {window}')
    if goal.get('note') and goal.get('note') != goal.get('source') and (goal.get('buffs') or goal.get('source')):
        entries.append(str(goal['note']))
    return f"{label}（触发窗口 {window}）：" + '；'.join(entries)


def _goal_text(goals: Any) -> str:
    parts = []
    for goal in goals or ():
        if not isinstance(goal, Mapping):
            parts.append('说明 · ' + str(goal))
            continue
        label = goal.get('label', '目标')
        if _number(goal.get('target')) is not None:
            value = '待核' if goal.get('value') is None else goal['value']
            passed = _goal_passed(goal)
            state = '达成' if passed is True else '未达成' if passed is False else '待核'
            text = f"门槛 · {label} {value} / 目标 {goal['target']}（{state}）"
            if goal.get('window'):
                text += f"，窗口 {goal['window']}"
            if goal.get('missing'):
                text += f"，资料缺口 {goal['missing']}"
            parts.append(text)
        elif goal.get('missing') or goal.get('kind') == 'missing':
            detail = goal.get('missing') or goal.get('note') or goal.get('source') or '已知门槛数值待补'
            parts.append(f'缺失已知门槛/资料 · {label}：{detail}')
        else:
            parts.append('增益/说明 · ' + _buff_goal_text(goal))
    return '；'.join(parts) or '无数值门槛、增益或缺资料说明'


def _set_window_text(item: Mapping[str, Any], names: Mapping[str, str]) -> str:
    selected = item.get('setWindow') or (item.get('window') if isinstance(item.get('window'), Mapping) else {}) or {}
    suit = _suit(item.get('set') or item.get('setKey') or item.get('four'), names)
    mode = item.get('mode') or item.get('state') or selected.get('key') or item.get('key') or '窗口见证'
    raw_window = item.get('window')
    window = (raw_window if isinstance(raw_window, str) else None) or selected.get('name') or item.get('name') or '未记录窗口'
    parts = [f'{suit} · {mode} · 窗口 {window}']
    conditions = (item.get('condition') or item.get('windowConditions') or item.get('conditions')
                  or selected.get('conditions') or ())
    if isinstance(conditions, str):
        conditions = (conditions,)
    if conditions:
        parts.append('触发条件 ' + '、'.join(str(condition) for condition in conditions))
    triggers = item.get('windowTriggers') or item.get('triggers') or selected.get('triggers') or ()
    for trigger in triggers:
        if isinstance(trigger, Mapping):
            source = trigger.get('source') or trigger.get('key') or '未记录触发来源'
            member = f" → {trigger['member']}" if trigger.get('member') else ''
            kind = f"（{trigger['kind']}）" if trigger.get('kind') else ''
            parts.append(f'触发器 {source}{member}{kind}')
        else:
            parts.append(f'触发器 {trigger}')
    if item.get('ids'):
        parts.append('六盘 ' + '、'.join(str(uid) for uid in item['ids']))
    if item.get('setScore') is not None:
        parts.append(f"套装计入分 {item['setScore']}")
    buffs = item.get('buffs') or item.get('teamBuffs') or item.get('teamEffects') or item.get('effects') or ()
    if buffs:
        parts.append(_buff_goal_text(dict(item, buffs=buffs, label=item.get('label') or f'{suit} · {mode}',
                                          window=window)))
    goals = item.get('goals') or ()
    if goals:
        parts.append(_goal_text(goals))
    for requirement in item.get('requirements') or ():
        if requirement.get('target') is not None:
            parts.append(_goal_text([requirement]))
        elif requirement.get('gte') is not None:
            stat = BUFF_STAT_NAMES.get(str(requirement.get('stat') or ''), str(requirement.get('stat') or '面板'))
            parts.append(f"窗口门槛 {requirement.get('source') or '套装'}：{stat} ≥ {requirement['gte']}")
    if item.get('unknown'):
        unknown = item['unknown']
        if isinstance(unknown, (list, tuple)):
            parts.append('窗口待核 ' + '、'.join(str(value) for value in unknown))
        elif unknown is not True:
            parts.append(f'窗口待核 {unknown}')
        else:
            parts.append('窗口有未量化触发，收益待核')
    if item.get('note'):
        parts.append(str(item['note']))
    return '；'.join(parts)


def _build_windows_text(build: Mapping[str, Any], names: Mapping[str, str]) -> str:
    if build.get('setWindow') or isinstance(build.get('window'), Mapping):
        selected = dict(build, set=build.get('set') or build.get('four'),
                        buffs=build.get('buffs') or build.get('teamBuffs') or build.get('teamEffects'),
                        goals=build.get('windowGoals') or ())
        return _set_window_text(selected, names)
    windows = build.get('setWindows') or ()
    if isinstance(windows, Mapping):
        windows = (windows,)
    return '；'.join(_set_window_text(item, names) for item in windows if isinstance(item, Mapping))


def _suit_witness_text(witness: Mapping[str, Any], names: Mapping[str, str]) -> str:
    raw_window = witness.get('window')
    label = ((raw_window.get('name') or raw_window.get('key')) if isinstance(raw_window, Mapping)
             else raw_window) or witness.get('name') or witness.get('key') or '套装窗口'
    parts = [f'窗口 {label}']
    for key, text in (('baselineValue', '基准值'), ('sceneValue', '场景值'), ('gain', '提升')):
        if witness.get(key) is not None:
            parts.append(f'{text} {witness[key]}')
    builds = witness.get('builds') or witness.get('assignment') or {}
    if builds and (isinstance(raw_window, Mapping) or witness.get('teamBuffs') or witness.get('windowConditions')):
        first = next(iter(builds.values()))
        parts.append(_set_window_text(dict(witness, set=first.get('set') or first.get('four'),
                                           buffs=witness.get('buffs') or witness.get('teamBuffs')), names))
    for agent, build in builds.items():
        ids = '、'.join(str(uid) for uid in build.get('ids') or ()) or '未记录'
        detail = (f"{agent}：六盘 {ids}；{_suit(build.get('four'), names)} + {_suit(build.get('two'), names)}")
        windows = _build_windows_text(build, names)
        if windows:
            detail += '；' + windows
        parts.append(detail)
    if not builds:
        parts.append(_set_window_text(witness, names))
    return '；'.join(parts)


def _window_selection_text(item: Mapping[str, Any], names: Mapping[str, str]) -> str:
    prefix = f"场景 {item.get('scenario', '?')} · {item.get('agent', '未记录代理人')}"
    return prefix + '：' + _set_window_text(item, names)


def _trial_text(row: Mapping[str, Any], names: Mapping[str, str]) -> str:
    trial = row.get('lineupTrial')
    if not isinstance(trial, Mapping):
        return ''
    parts = [f"场景 {trial.get('scenario', '?')} · {trial.get('agent', '未记录代理人')}：整套 +15 替换见证"]
    if trial.get('four') is not None or trial.get('two') is not None:
        parts.append(f"四件套 {_suit(trial.get('four'), names)}，两件套 {_suit(trial.get('two'), names)}")
    if trial.get('rolls'):
        rolls = trial['rolls']
        if isinstance(rolls, Mapping):
            parts.append('+15 副词条 ' + '、'.join(f'{STAT_NAMES.get(str(key), key)} {value} 档'
                                               for key, value in rolls.items()))
        else:
            parts.append(f'+15 副词条 {rolls}')
    if trial.get('ceiling') is not None:
        parts.append(f"上界 {trial['ceiling']}")
    if trial.get('setWindow') or trial.get('window'):
        parts.append('强化窗口见证 ' + _set_window_text(trial, names))
    if trial.get('goals'):
        parts.append(_goal_text(trial['goals']))
    if trial.get('ids'):
        parts.append('更换后六盘 ' + '、'.join(str(uid) for uid in trial['ids']))
    for agent, build in (trial.get('assignment') or {}).items():
        ids = '、'.join(str(uid) for uid in build.get('ids') or ()) or '未记录'
        parts.append(f"同场复验 {agent}：六盘 {ids}；"
                     f"{_suit(build.get('four'), names)} + {_suit(build.get('two'), names)}；"
                     f"{_goal_text(build.get('goals'))}")
        windows = _build_windows_text(build, names)
        if windows:
            parts.append(f'同场套装窗口 {agent}：{windows}')
    return '；'.join(parts)


def _reasons(row: Mapping[str, Any], names: Mapping[str, str]) -> str:
    selected = _selected(row)
    notes = ['场景 ' + '、'.join(f'{scenario} · {agent}' for scenario, agent in selected)] if selected else []
    notes.extend('条件窗口入选 · ' + _window_selection_text(item, names) for item in _window_selected(row))
    trial = _trial_text(row, names)
    if trial:
        notes.append(trial)
    for key in ('reasons', 'explanation', 'review'):
        values = row.get(key) or ()
        if isinstance(values, str):
            values = (values,)
        notes.extend(str(value) for value in values)
    if not notes:
        decision = row.get('qualityDecision') or row.get('decision')
        if decision:
            notes.append(str(decision))
    return '；'.join(dict.fromkeys(notes)) or '按三队模拟结论执行'


def _review(row: Mapping[str, Any]) -> bool:
    return bool(row.get('review') or row.get('ambiguous')
                or row.get('qualityDecision') == REVIEW
                or (row.get('decision') == REVIEW and not row.get('checkForDiscard')))


def _category(row: Mapping[str, Any]) -> str:
    if _review(row):
        return REVIEW
    if row.get('frozenFifteen'):
        return PROTECTED
    if row.get('qualityDecision') == '试强化' or row.get('upgrade'):
        return TRIAL
    decision = row.get('decision')
    quality = row.get('qualityDecision')
    if decision in ('弃置候选', '已弃置') or row.get('checkForDiscard'):
        return DISCARD
    if row.get('marked') and decision != '保留':
        return DISCARD
    if int(row.get('level', -1)) == 15 and (quality == '成品' or decision == '保留'
                                            or _selected(row) or _window_selected(row)):
        return FINISHED
    if int(row.get('level', -1)) == 0 and quality == '备用 · 未强化胚子':
        return EMBRYO
    return REVIEW


def _actions(rows: list[Mapping[str, Any]], work_uids=None) -> dict[str, list[Mapping[str, Any]]]:
    actions = {name: [] for name in ACTION_NAMES}
    for row in rows:
        if ((work_uids is not None and _uid(row) not in work_uids) or row.get('frozenFifteen') or _review(row)
                or row.get('manualKeep') or row.get('manualUnlock') or row.get('dailyOcr')):
            continue
        trial = (bool(row.get('upgrade')) and int(row['level']) < 15
                 and row.get('ownerState') != 'worn' and not row.get('location'))
        keep = row.get('decision') == '保留'
        marked = bool(row.get('marked'))
        if trial:
            actions['强化'].append(row)
        if keep and marked:
            actions['撤销弃置并锁定'].append(row)
        elif keep:
            lock_state = row.get('scannedLock')
            unlocked = lock_state == 'unlocked' or (lock_state is None and row.get('lock') is False)
            if unlocked:
                actions['锁定'].append(row)
        discard = row.get('decision') == '弃置候选' or bool(row.get('checkForDiscard'))
        if discard and not marked and not trial and not keep:
            actions['标记弃置'].append(row)
    return actions


def _selected_uids(data: Mapping[str, Any], rows: list[Mapping[str, Any]]) -> set[str]:
    selected = {_uid(row) for row in rows if _selected(row) or _window_selected(row)}
    for scenario in data.get('scenarios') or ():
        for build in (scenario.get('builds') or {}).values():
            selected.update(str(uid) for uid in build.get('ids') or ())
            windows = build.get('setWindows') or ()
            if isinstance(windows, Mapping):
                windows = (windows,)
            for item in windows:
                if isinstance(item, Mapping):
                    selected.update(str(uid) for uid in item.get('ids') or ())
        witnesses = scenario.get('suitWindows') or ()
        if isinstance(witnesses, Mapping):
            witnesses = (witnesses,)
        for witness in witnesses:
            if not isinstance(witness, Mapping):
                continue
            for build in (witness.get('builds') or witness.get('assignment') or {}).values():
                selected.update(str(uid) for uid in build.get('ids') or ())
    return selected


def validate_report(data: Mapping[str, Any]) -> None:
    """Reject contradictory action lists or an incomplete inventory partition."""
    if not isinstance(data, Mapping) or not isinstance(data.get('discs'), list):
        raise ValueError('输入必须包含 discs 数组')
    if not isinstance(data.get('scenarios', []), list):
        raise ValueError('scenarios 必须是数组')
    rows = data['discs']
    uids = [_uid(row) for row in rows]
    duplicates = sorted(uid for uid, count in Counter(uids).items() if count > 1)
    if duplicates:
        raise ValueError('库存 UID 重复：' + '、'.join(duplicates))
    work = data.get('workUids')
    if work is not None and (len(set(work)) != len(work) or set(work) - set(uids)):
        raise ValueError('执行队列里有重复或未知的盘号')
    actions = _actions(rows, None if work is None else set(work))
    frozen = {_uid(row) for row in rows if row.get('frozenFifteen')}
    selected = _selected_uids(data, rows)
    errors = []
    for name, entries in actions.items():
        acted = {_uid(row) for row in entries}
        illegal = sorted(acted & frozen)
        if illegal:
            errors.append(f"轮初 +15 出现在「{name}」动作：" + '、'.join(illegal))
    illegal = sorted({_uid(row) for row in actions['标记弃置']} & selected)
    if illegal:
        errors.append('场景入选盘出现在「标记弃置」动作：' + '、'.join(illegal))
    counts = Counter(_category(row) for row in rows)
    if sum(counts.values()) != len(rows) or set(counts) - set(CATEGORIES):
        errors.append(f'库存分类合计 {sum(counts.values())}，库存总数 {len(rows)}')
    if errors:
        raise ValueError('；'.join(errors))


def _scenario_stats(data: Mapping[str, Any], names: Mapping[str, str]) -> tuple[list[str], Counter]:
    lines = ['## 场景与门槛', '']
    details = []
    summaries = []
    totals = Counter()
    scenarios = data.get('scenarios') or ()
    for index, scenario in enumerate(scenarios, 1):
        scenario_id = scenario.get('id', index)
        teams = scenario.get('teams') or ()
        builds = scenario.get('builds') or {}
        agents = [str(name) for team in teams for name in team]
        filled = 0
        met = unknown = missing = info = 0
        goal_count = 0
        for agent in agents:
            build = builds.get(agent) or {}
            filled += len(build.get('ids') or ()) == 6
            for goal in build.get('goals') or ():
                if isinstance(goal, Mapping) and _number(goal.get('target')) is not None:
                    goal_count += 1
                    passed = _goal_passed(goal)
                    met += passed is True
                    unknown += passed is None
                elif isinstance(goal, Mapping) and (goal.get('missing') or goal.get('kind') == 'missing'):
                    missing += 1
                else:
                    info += 1
        full = filled == len(agents)
        totals['full'] += full
        totals['positions'] += len(agents)
        totals['filled'] += filled
        totals['goals'] += goal_count
        totals['met'] += met
        totals['unknown'] += unknown
        totals['missing'] += missing
        totals['info'] += info
        team_text = ' / '.join('、'.join(str(name) for name in team) for team in teams) or '未记录队伍'
        summaries.append([scenario_id, team_text, f'{filled}/{len(agents)}', f'{met}/{goal_count}', missing,
                          '填满' if full else '未填满'])
        for agent in agents:
            build = builds.get(agent) or {}
            ids = build.get('ids') or ()
            detail = (f"- 场景 {scenario_id} · {agent}：{_suit(build.get('four'), names)} + "
                      f"{_suit(build.get('two'), names)}；六盘 {len(ids)}/6；{_goal_text(build.get('goals'))}")
            windows = _build_windows_text(build, names)
            if windows:
                detail += f'；套装 OFF/ON/分层窗口：{windows}'
            details.append(detail)
        witnesses = scenario.get('suitWindows') or ()
        if isinstance(witnesses, Mapping):
            witnesses = (witnesses,)
        for witness in witnesses:
            if isinstance(witness, Mapping):
                details.append(f"- 场景 {scenario_id} · OFF/ON/分层见证：{_suit_witness_text(witness, names)}")
        if agents or witnesses:
            details.append('')
    lines.extend([f"共 {len(scenarios)} 个场景；填满 {totals['full']} 个，未填满 {len(scenarios) - totals['full']} 个；"
                  f"配装位置填满 {totals['filled']}/{totals['positions']}；"
                  f"数值门槛达成 {totals['met']}/{totals['goals']}"
                  + (f"，其中 {totals['unknown']} 项结果待核" if totals['unknown'] else '')
                  + f"；缺失已知门槛/资料 {totals['missing']} 项、增益/说明 {totals['info']} 项（均不计入门槛分母）。",
                  ''])
    _table(lines, ('场景', '队伍', '填满位置', '数值门槛达成', '缺失门槛/资料', '结论'), summaries)
    lines.extend(details)
    return lines, totals


def _single_quality(value: Any) -> str:
    if isinstance(value, Mapping):
        for key in ('qualityDecision', 'decision', 'label', 'quality'):
            if value.get(key) is not None:
                return str(value[key])
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return '' if value is None else str(value)


def render_markdown(data: Mapping[str, Any]) -> str:
    rows = data['discs']
    names = data.get('names') or {}
    categories = {_uid(row): _category(row) for row in rows}
    work = data.get('workUids')
    actions = _actions(rows, None if work is None else set(work))
    lines = ['# 当前库存三队模拟 · 留盘核对', '',
             '> 本报告仅用于核对；实机操作仍须逐张确认 UID、实物和当前状态。',
             '> 口径盲点：「已标弃置待拆」是完成本轮动作后的预计分类，包含当前已标记和本轮拟标记的盘；'
             '「标记弃置」清单只列尚需改变标记的实物，所以动作张数不等于当前已标记张数。', '']
    scenario_lines, _ = _scenario_stats(data, names)
    lines.extend(scenario_lines)

    lines.extend(['## 最终库存分布', '',
                  '最终三类与轮初保护、待强化、待复核互斥计数；每张库存盘只计入一类。', ''])
    counts = Counter(categories.values())
    descriptions = {
        DISCARD: '操作完成后保持弃置，等待拆解', FINISHED: '正式使用或达到备盘质量要求的满级盘',
        EMBRYO: '当前无人适用、为未来用途保留的 +0 胚子', PROTECTED: '本轮开始即 +15，全程只读',
        TRIAL: '单盘评分或整套配装支持试强化，实际处理范围见动作清单', REVIEW: '待取得判断依据',
    }
    _table(lines, ('类别', '数量', '说明'), [[category, counts[category], descriptions[category]]
                                                for category in CATEGORIES])
    already_discard = sum(categories[_uid(row)] == DISCARD and bool(row.get('marked')) for row in rows)
    lines.extend([f'**合计：{sum(counts.values())} / 库存 {len(rows)} 张。**',
                  f'弃置口径：{counts[DISCARD]} 张中，当前已标记 {already_discard} 张，'
                  f'本轮拟新增标记 {len(actions["标记弃置"])} 张；另有 '
                  f'{len(actions["撤销弃置并锁定"])} 张当前已标记盘拟撤销弃置。', ''])

    retained = defaultdict(Counter)
    all_suits = set()
    for row in rows:
        suit = _suit(row.get('set') or row.get('setKey'), names)
        all_suits.add(suit)
        if categories[_uid(row)] in (FINISHED, EMBRYO, PROTECTED, TRIAL):
            retained[suit][str(row.get('slot') or row.get('slotKey') or '?')] += 1
    lines.extend(['## 各套装各号位留盘数', '',
                  '计入合格+15、高潜 +0、轮初保护和待强化；弃置与待复核不计入。', ''])
    suit_rows = []
    for suit in sorted(all_suits):
        values = [retained[suit][str(slot)] for slot in range(1, 7)]
        suit_rows.append([suit, *values, sum(values)])
    _table(lines, ('套装', '1 号位', '2 号位', '3 号位', '4 号位', '5 号位', '6 号位', '合计'), suit_rows)

    for category in (PROTECTED, TRIAL, REVIEW):
        lines.extend([f'## {category}（{counts[category]} 张）', ''])
        entries = [row for row in rows if categories[_uid(row)] == category]
        detail_rows = []
        for row in entries:
            reason = '轮初 +15，全程只读' if category == PROTECTED else _reasons(row, names)
            if category == REVIEW and not (row.get('review') or row.get('ambiguous')):
                reason = _reasons(row, names) + '；现有结论不属于最终三类，需人工核对'
            detail_rows.append([*_disc(row, names), row.get('level', '?'), reason])
        _table(lines, ('UID', '套装', '号位', '主属性', '等级', '理由'), detail_rows)

    conditional = [row for row in rows if _window_selected(row) and not _selected(row)]
    lines.extend([f'## 仅条件窗口入选的盘（{len(conditional)} 张）', '',
                  '这些盘没有常态整套入选记录；须按所列 OFF/ON/分层窗口及触发条件复验，不能当作无条件成品。', ''])
    conditional_rows = [[*_disc(row, names),
                         '；'.join(_window_selection_text(item, names) for item in _window_selected(row))]
                        for row in conditional]
    _table(lines, ('UID', '套装', '号位', '主属性', '窗口入选依据'), conditional_rows)

    differences = []
    for row in rows:
        if 'singleQuality' not in row:
            continue
        before = _single_quality(row.get('singleQuality'))
        after = str(row.get('qualityDecision') or categories[_uid(row)])
        if before != after:
            differences.append([*_disc(row, names), before, after, _reasons(row, names)])
    lines.extend([f'## 与单盘评分结论的差异（{len(differences)} 张）', ''])
    _table(lines, ('UID', '套装', '号位', '主属性', '单盘评分', '三队模拟', '差异依据'), differences)

    lines.extend(['## 实机动作清单', '',
                  '同一待强化盘可同时出现在「锁定」和「强化」中；动作数不能作为库存分类合计。', ''])
    for action in ACTION_NAMES:
        entries = actions[action]
        lines.extend([f'### {action}（{len(entries)} 张）', ''])
        action_rows = []
        for row in entries:
            reason = _reasons(row, names)
            if action == '撤销弃置并锁定':
                reason = '三队模拟判定保留，撤销现有弃置标记并锁定；' + reason
            action_rows.append([*_disc(row, names), reason])
        _table(lines, ('UID', '套装', '号位', '主属性', '理由'), action_rows)
    return '\n'.join(lines).rstrip() + '\n'


def render_report(data: Mapping[str, Any], output_dir: Path | str = DEFAULT_OUTPUT_DIR) -> Path:
    """Validate one simulation payload and write its Markdown report."""
    validate_report(data)
    text = render_markdown(data)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / REPORT_NAME
    destination.write_text(text, encoding='utf-8', newline='\n')
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='生成当前库存三队模拟的中文留盘核对报告')
    parser.add_argument('input', nargs='?', default='-', help='输入 JSON 文件；省略或 - 表示 stdin')
    parser.add_argument('-o', '--output', type=Path, default=DEFAULT_OUTPUT_DIR, help='报告输出目录')
    args = parser.parse_args(argv)
    try:
        if args.input == '-':
            data = json.load(sys.stdin)
        else:
            with Path(args.input).open(encoding='utf-8-sig') as source:
                data = json.load(source)
        destination = render_report(data, args.output)
    except (OSError, ValueError, TypeError) as exc:
        print(f'留盘核对失败：{exc}', file=sys.stderr)
        return 2
    print(destination)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
