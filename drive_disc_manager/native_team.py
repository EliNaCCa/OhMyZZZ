"""Create and edit player-defined parties using the existing per-agent profiles."""
from copy import deepcopy
from itertools import permutations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QListView, QListWidget, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox, StrongBodyLabel

from .store import digest

# Equipment preferences that belong to one agent in one actual three-agent lineup.
LINEUP_FIELDS = ('discSetPlans', 'teamSlotMains', 'windows', 'windowsEnabled', 'mainWindow')
# Party-level fields: never copied from another party and never kept in an agent's saved preset.
TEAM_FIELDS = ('name', 'simultaneous', 'squad', 'lineupId', 'encounter', 'bangboo', 'nativeCreated',
               'nativeCandidates', 'nativeVariants')


def profile_agent(profile):
    return (profile.get('request') or {}).get('characterName') or profile.get('agentKey') or ''


def roster_key(names):
    """Stable key of an actual lineup, independent of slot order."""
    return digest(sorted(names))


def _reachable(roster, candidates):
    return len(roster) == len(candidates) and any(
        all(name in slot for name, slot in zip(order, candidates)) for order in permutations(roster))


def team_slots(profiles, canonical):
    """Return the party's active profiles in slot order and each slot's candidate agents.

    When members were changed outside this editor, slots keep their candidates and gain the member now in them.
    """
    names = [canonical(profile_agent(profile)) for profile in profiles]
    saved = next((profile['nativeCandidates'] for profile in profiles if profile.get('nativeCandidates')), None)
    if not (isinstance(saved, list) and len(saved) == len(profiles) and all(isinstance(slot, list) for slot in saved)):
        return list(profiles), [[name] for name in names]
    candidates = [[canonical(name) for name in slot if isinstance(name, str)] for slot in saved]
    for order in permutations(range(len(profiles))):
        if all(names[i] in slot for i, slot in zip(order, candidates)):
            return [profiles[i] for i in order], candidates
    return list(profiles), [list(dict.fromkeys([*slot, name])) for slot, name in zip(candidates, names)]


def native_team_indices(profiles, index, canonical):
    """Find the selected three-agent party without assuming that its simultaneous group has only one party."""
    if not 0 <= index < len(profiles):
        raise ValueError('请先选择要编辑的配队')
    selected = profiles[index]
    group = selected.get('simultaneous')
    if not group:
        raise ValueError('单人方案没有整队分组，请用「新建配队」选择三位代理人')
    group_indices = [i for i, profile in enumerate(profiles) if profile.get('simultaneous') == group]
    if len(group_indices) == 3:
        return group_indices
    wanted = [profile_agent(selected), *(row.get('agent', '') for row in selected.get('squad', []) if isinstance(row, dict))]
    indices = []
    for name in wanted:
        key = canonical(name)
        match = next((i for i in group_indices if i not in indices and canonical(profile_agent(profiles[i])) == key), None)
        if match is None:
            break
        indices.append(match)
    if len(indices) != 3:
        raise ValueError('无法从这一组识别所选的三人队伍，请先用「管理方案 → 队伍成员」核对成员')
    return indices


def _unique_name(names, group, agent):
    stem = f'{group} · {agent}'
    name = stem
    serial = 2
    while name in names:
        name = f'{stem}（{serial}）'
        serial += 1
    return name


def apply_native_team(profiles, original_indices, values, *, canonical, agent_key=None):
    """Atomically update one party, retaining each unchanged member's complete profile.

    Native-created profiles for removed members are deleted. An imported profile is only detached, so adopting
    an old party never destroys its target, output windows, or set plans. Each slot keeps its candidate agents.
    Before the lineup changes, every member's profile is saved under the old lineup; a member of a lineup seen
    before gets that lineup's equipment preferences back. A lineup seen for the first time starts from the
    staying members' current settings, an entering candidate's last saved profile in this party, or a complete
    target from another party; otherwise the new member stays disabled until the player chooses a real target.
    """
    if len(set(original_indices)) != len(original_indices) or any(not 0 <= i < len(profiles) for i in original_indices):
        raise ValueError('原配队已变化，请重新打开整队编辑')
    members = values.get('members', [])
    if len(members) != 3:
        raise ValueError('每队需要三位代理人')
    group = values.get('simultaneous', '').strip()
    if not group:
        raise ValueError('请填写同时出场组名称')
    bangboo = values.get('bangboo', '').strip()
    member_names = []
    member_ranks = {}
    for member in members:
        name = canonical(member.get('agent', '').strip())
        if not name:
            raise ValueError('请选择三位代理人')
        if name in member_names:
            raise ValueError('同一队伍不能重复选择代理人')
        rank = member.get('mindscape', 0)
        if type(rank) is not int or not 0 <= rank <= 6:
            raise ValueError('影画可选 0 到 6 影')
        member_names.append(name)
        member_ranks[name] = rank
    slots = values.get('candidates') or [[] for _ in member_names]
    if len(slots) != len(member_names):
        raise ValueError('每个位置需要一组候选代理人')
    candidates = [list(dict.fromkeys([*(canonical(other.strip()) for other in slot if isinstance(other, str) and other.strip()), name]))
                  for name, slot in zip(member_names, slots)]

    originals = [profiles[i] for i in original_indices]
    original_by_agent = {}
    for profile in originals:
        key = canonical(profile_agent(profile))
        if not key or key in original_by_agent:
            raise ValueError('原配队有重复或无法识别的代理人，请先核对队伍成员')
        original_by_agent[key] = profile

    original_set = set(original_indices)
    other_members = 0
    for index, profile in enumerate(profiles):
        if index in original_set or profile.get('simultaneous') != group:
            continue
        other_members += 1
        actor = canonical(profile_agent(profile))
        if actor in member_names:
            raise ValueError(f'同时出场组「{group}」已经有{actor}，请选择其他分组')
        if bangboo and profile.get('bangboo', '').strip().casefold() == bangboo.casefold():
            raise ValueError(f'同时出场组「{group}」已经使用邦布「{bangboo}」')
    if other_members + len(member_names) > 9:
        raise ValueError(f'同时出场组「{group}」最多容纳三队')

    variants = {}
    for profile in originals:
        variants.update(profile.get('nativeVariants') or {})
    if original_by_agent:
        old_key = roster_key(original_by_agent)
        variants.pop(old_key, None)
        variants[old_key] = dict(roster=sorted(original_by_agent), members={
            name: {key: value for key, value in profile.items() if key not in TEAM_FIELDS}
            for name, profile in original_by_agent.items()})
    new_key = roster_key(member_names)
    stored = (variants.get(new_key) or {}).get('members', {})
    taken = {profile['name'] for index, profile in enumerate(profiles) if index not in original_set}
    taken.update(profile['name'] for name, profile in original_by_agent.items()
                 if name in member_names or not profile.get('nativeCreated'))

    current = {}
    for name in member_names:
        old = original_by_agent.get(name)
        saved = stored.get(name)
        if old is not None:
            profile = dict(old)
            if saved is not None:
                for field in LINEUP_FIELDS:
                    if field in saved:
                        profile[field] = deepcopy(saved[field])
                    else:
                        profile.pop(field, None)
        else:
            seed = saved or next((entry['members'][name] for entry in reversed(variants.values())
                                  if name in entry.get('members', {})), None)
            donor = None if seed is not None else next(
                (profile for i, profile in enumerate(profiles)
                 if i not in original_set and canonical(profile_agent(profile)) == name
                 and profile.get('enabled', True) and not profile.get('needsTarget')
                 and (profile.get('request') or {}).get('characterName')), None)
            if seed is not None or donor is not None:
                profile = {key: deepcopy(value) for key, value in (seed or donor).items() if key not in TEAM_FIELDS}
            else:
                profile = dict(request=dict(characterName=name), enabled=False, needsTarget=True)
                key = agent_key(name) if agent_key is not None else None
                if key:
                    profile['agentKey'] = key
            profile.update(name=_unique_name(taken, group, name), nativeCreated=True)
            taken.add(profile['name'])
        profile['simultaneous'] = group
        profile['mindscape'] = member_ranks[name]
        if bangboo:
            profile['bangboo'] = bangboo
        else:
            profile.pop('bangboo', None)
        current[name] = profile

    # The active lineup lives in the profiles themselves; keep only other lineups the candidates can still form.
    variants = {key: entry for key, entry in variants.items()
                if key != new_key and _reachable(entry.get('roster', ()), candidates)}
    for name, profile in current.items():
        previous = {canonical(row.get('agent', '')): row for row in profile.get('squad', []) if isinstance(row, dict)}
        squad = []
        for other in member_names:
            if other == name:
                continue
            row = dict(previous.get(other, {}))
            row.update(agent=other, mindscape=member_ranks[other])
            squad.append(row)
        profile['squad'] = squad
        profile['nativeCandidates'] = candidates
        if variants:
            profile['nativeVariants'] = variants
        else:
            profile.pop('nativeVariants', None)

    updated = list(profiles)
    remaining = dict(current)
    removed = []
    for index, old in zip(original_indices, originals):
        key = canonical(profile_agent(old))
        if key in remaining:
            updated[index] = remaining.pop(key)
        elif old.get('nativeCreated'):
            updated[index] = None
            removed.append(old['name'])
        else:
            detached = {field: value for field, value in old.items()
                        if field not in ('bangboo', 'nativeCandidates', 'nativeVariants')}
            detached.update(simultaneous='', squad=[])
            updated[index] = detached
    updated = [profile for profile in updated if profile is not None]
    updated.extend(remaining[name] for name in member_names if name in remaining)

    from .allocation import group_conflict
    conflict = group_conflict(profile for profile in updated if profile.get('simultaneous') == group)
    if conflict:
        raise ValueError(conflict)
    return updated, removed, current[member_names[0]]['name']


class NativeTeamEditor(QWidget):
    saved = Signal()
    canceled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.canonical = lambda name: name
        self.ranks = {}
        self.parties = []
        self.variants = {}
        self.active_key = None
        box = QVBoxLayout(self)
        self.heading = StrongBodyLabel()
        box.addWidget(self.heading)
        note = BodyLabel('每队三位代理人，每个位置可以保存几位候选，双击候选就换他出场。'
                         '套装和主属性按实际出场的三人分别保存，换回原阵容时恢复。'
                         '相同同时出场组会分开分配驱动盘；不同组之间可以借盘。')
        note.setWordWrap(True)
        box.addWidget(note)
        grid = QGridLayout()
        box.addLayout(grid)
        grid.addWidget(BodyLabel('常用队伍'), 0, 0)
        self.preset = ComboBox()
        self.preset.setAccessibleName('载入常用队伍')
        self.preset.currentIndexChanged.connect(self.load_party)
        grid.addWidget(self.preset, 0, 1, 1, 2)
        grid.addWidget(BodyLabel('同时出场组'), 1, 0)
        self.group = EditableComboBox()
        self.group.setAccessibleName('同时出场组')
        grid.addWidget(self.group, 1, 1, 1, 2)
        self.actors = []
        self.ranks_edit = []
        self.candidates = []
        self.candidate_add = []
        self.candidate_remove = []
        for row in range(3):
            line = 2 + row * 2
            grid.addWidget(BodyLabel(f'位置 {row + 1} 出场'), line, 0)
            actor = EditableComboBox()
            actor.setAccessibleName(f'位置 {row + 1} 出场代理人')
            rank = SpinBox()
            rank.setRange(0, 6)
            rank.setSuffix(' 影')
            rank.setAccessibleName(f'位置 {row + 1} 影画')
            actor.currentIndexChanged.connect(lambda _, slot=row: self.pick_actor(slot))
            actor.textChanged.connect(lambda _, slot=row: self.mark_active(slot))
            actor.editingFinished.connect(lambda slot=row: self.add_candidate(slot, self.actors[slot].currentText()))
            grid.addWidget(actor, line, 1)
            grid.addWidget(rank, line, 2)
            grid.addWidget(BodyLabel('候选'), line + 1, 0)
            choices = QListWidget()
            choices.setAccessibleName(f'位置 {row + 1} 候选代理人')
            choices.setToolTip('双击候选换他出场')
            choices.setFlow(QListView.Flow.LeftToRight)
            choices.setWrapping(True)
            choices.setResizeMode(QListView.ResizeMode.Adjust)
            choices.setSpacing(4)
            choices.setFixedHeight(64)
            choices.itemDoubleClicked.connect(lambda item, slot=row: self.switch_to(slot, item.text()))
            choices.currentItemChanged.connect(lambda *_, slot=row: self.mark_active(slot))
            add = QComboBox()
            add.setAccessibleName(f'位置 {row + 1} 添加候选')
            add.activated.connect(lambda index, slot=row: self.add_choice(slot, index))
            use = PushButton('换他出场')
            use.clicked.connect(lambda _checked=False, slot=row: self.switch_current(slot))
            remove = PushButton('移出候选')
            remove.clicked.connect(lambda _checked=False, slot=row: self.remove_candidate(slot))
            tools = QHBoxLayout()
            tools.addWidget(choices, 1)
            tools.addWidget(add)
            tools.addWidget(use)
            tools.addWidget(remove)
            grid.addLayout(tools, line + 1, 1, 1, 2)
            self.actors.append(actor)
            self.ranks_edit.append(rank)
            self.candidates.append(choices)
            self.candidate_add.append(add)
            self.candidate_remove.append(remove)
        grid.addWidget(BodyLabel('邦布'), 8, 0)
        self.bangboo = LineEdit()
        self.bangboo.setPlaceholderText('可选，手动填写邦布名称')
        self.bangboo.setAccessibleName('邦布')
        self.bangboo.setClearButtonEnabled(True)
        grid.addWidget(self.bangboo, 8, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        self.lineup_status = BodyLabel()
        self.lineup_status.setWordWrap(True)
        box.addWidget(self.lineup_status)
        bar = QHBoxLayout()
        box.addLayout(bar)
        for title, button_type, signal in [('保存整队', PrimaryPushButton, self.saved), ('取消', PushButton, self.canceled)]:
            button = button_type(title)
            button.clicked.connect(lambda _checked=False, target=signal: target.emit())
            bar.addWidget(button)
        bar.addStretch(1)
        box.addStretch(1)
        box.setAlignment(Qt.AlignmentFlag.AlignTop)

    def active_name(self, slot):
        return self.canonical(self.actors[slot].currentText().strip())

    def pick_actor(self, slot):
        self.ranks_edit[slot].setValue(self.ranks.get(self.active_name(slot), 0))
        self.add_candidate(slot, self.actors[slot].currentText())

    def switch_to(self, slot, name):
        self.actors[slot].setText(name)
        self.ranks_edit[slot].setValue(self.ranks.get(self.canonical(name), 0))

    def switch_current(self, slot):
        item = self.candidates[slot].currentItem()
        if item is not None:
            self.switch_to(slot, item.text())

    def add_candidate(self, slot, name):
        name = self.canonical(name.strip())
        choices = self.candidates[slot]
        if name and not any(self.canonical(choices.item(i).text()) == name for i in range(choices.count())):
            choices.addItem(name)
        self.mark_active(slot)

    def add_choice(self, slot, index):
        add = self.candidate_add[slot]
        if index > 0:
            self.add_candidate(slot, add.itemText(index))
        add.setCurrentIndex(0)

    def remove_candidate(self, slot):
        choices = self.candidates[slot]
        item = choices.currentItem()
        if item is not None and self.canonical(item.text()) != self.active_name(slot):
            choices.takeItem(choices.row(item))

    def mark_active(self, slot):
        active = self.active_name(slot)
        choices = self.candidates[slot]
        for i in range(choices.count()):
            item = choices.item(i)
            font = item.font()
            font.setBold(self.canonical(item.text()) == active)
            item.setFont(font)
        current = choices.currentItem()
        self.candidate_remove[slot].setEnabled(current is not None and self.canonical(current.text()) != active)
        self.show_lineup()

    def show_lineup(self):
        names = [self.active_name(slot) for slot in range(len(self.actors))]
        if not all(names) or len(set(names)) != len(names):
            self.lineup_status.setText('')
        elif self.active_key is None:
            self.lineup_status.setText('')
        elif (key := roster_key(names)) == self.active_key:
            self.lineup_status.setText('当前阵容：保存后沿用现在的套装和主属性设置。')
        elif key in self.variants:
            self.lineup_status.setText('换回保存过的阵容：保存后恢复这三人在该阵容的套装和主属性设置。')
        else:
            self.lineup_status.setText('新阵容：留队的代理人先沿用现在的设置，保存后在「成员配装」里单独调整，不影响原阵容。')

    def present(self, profiles, indices, choices, parties, groups, *, canonical, ranks):
        self.canonical = canonical
        self.ranks = ranks
        members, slots = team_slots([profiles[i] for i in indices], canonical)
        self.variants = {}
        for profile in members:
            self.variants.update(profile.get('nativeVariants') or {})
        self.active_key = roster_key([canonical(profile_agent(profile)) for profile in members]) if members else None
        self.heading.setText('编辑整队' if members else '新建配队')
        self.parties = []
        with QSignalBlocker(self.preset):
            self.preset.clear()
            self.preset.addItem('选择已保存的三人队伍（可选）')
            for party in parties:
                if not isinstance(party, (list, tuple)) or len(party) != 3 or not all(isinstance(name, str) for name in party):
                    continue
                names = [canonical(name.strip()) for name in party]
                if not all(names) or len(set(names)) != 3:
                    continue
                self.parties.append(names)
                self.preset.addItem(' / '.join(names))
        unique_choices = list(dict.fromkeys(canonical(name) for name in choices if isinstance(name, str) and name.strip()))
        group = members[0].get('simultaneous', '') if members else next(iter(groups), '')
        with QSignalBlocker(self.group):
            self.group.clear()
            self.group.addItems(list(dict.fromkeys([*(group for group in groups if group), *([group] if group else [])])))
            self.group.setText(group)
        for row, (actor, rank, listed, add) in enumerate(zip(self.actors, self.ranks_edit, self.candidates, self.candidate_add)):
            profile = members[row] if row < len(members) else {}
            name = canonical(profile_agent(profile)) if profile else ''
            with QSignalBlocker(actor):
                actor.clear()
                actor.addItems(unique_choices)
                actor.setText(name)
            with QSignalBlocker(listed):
                listed.clear()
                listed.addItems(slots[row] if row < len(slots) else [])
            add.clear()
            add.addItems(['添加候选…', *unique_choices])
            value = profile.get('mindscape', ranks.get(name, 0))
            rank.setValue(value if type(value) is int and 0 <= value <= 6 else 0)
            self.mark_active(row)
        self.bangboo.setText(next((profile.get('bangboo', '') for profile in members if profile.get('bangboo')), ''))

    def load_party(self, index):
        if not 0 < index <= len(self.parties):
            return
        for slot, name in enumerate(self.parties[index - 1]):
            self.switch_to(slot, name)
            self.add_candidate(slot, name)

    def values(self):
        return dict(simultaneous=self.group.currentText().strip(), bangboo=self.bangboo.text().strip(),
                    members=[dict(agent=actor.currentText().strip(), mindscape=rank.value())
                             for actor, rank in zip(self.actors, self.ranks_edit)],
                    candidates=[[listed.item(i).text() for i in range(listed.count())] for listed in self.candidates])
