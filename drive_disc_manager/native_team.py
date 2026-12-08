"""Create and edit player-defined parties using the existing per-agent profiles."""
from copy import deepcopy

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox, StrongBodyLabel


def profile_agent(profile):
    return (profile.get('request') or {}).get('characterName') or profile.get('agentKey') or ''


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


def _unique_name(profiles, group, agent):
    names = {profile['name'] for profile in profiles}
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
    an old party never destroys its target, output windows, or set plans. New members copy an existing complete
    target when one is available; otherwise they stay disabled until the player chooses a real target.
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

    current = {}
    for name in member_names:
        old = original_by_agent.get(name)
        if old is not None:
            profile = dict(old)
        else:
            donor = next((profile for i, profile in enumerate(profiles)
                          if i not in original_set and canonical(profile_agent(profile)) == name
                          and profile.get('enabled', True) and not profile.get('needsTarget')
                          and (profile.get('request') or {}).get('characterName')), None)
            if donor is not None:
                profile = deepcopy(donor)
                for field in ('name', 'simultaneous', 'squad', 'lineupId', 'encounter', 'bangboo'):
                    profile.pop(field, None)
            else:
                profile = dict(request=dict(characterName=name), enabled=False, needsTarget=True)
                key = agent_key(name) if agent_key is not None else None
                if key:
                    profile['agentKey'] = key
            profile.update(name=_unique_name(profiles, group, name), nativeCreated=True)
        profile['simultaneous'] = group
        profile['mindscape'] = member_ranks[name]
        if bangboo:
            profile['bangboo'] = bangboo
        else:
            profile.pop('bangboo', None)
        current[name] = profile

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
            detached = dict(old, simultaneous='', squad=[])
            detached.pop('bangboo', None)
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
        box = QVBoxLayout(self)
        self.heading = StrongBodyLabel()
        box.addWidget(self.heading)
        note = BodyLabel('每队三位代理人。相同同时出场组会分开分配驱动盘；不同组之间可以借盘。')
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
        for row in range(3):
            grid.addWidget(BodyLabel(f'代理人 {row + 1}'), row + 2, 0)
            actor = EditableComboBox()
            actor.setAccessibleName(f'代理人 {row + 1}')
            rank = SpinBox()
            rank.setRange(0, 6)
            rank.setSuffix(' 影')
            rank.setAccessibleName(f'代理人 {row + 1} 影画')
            actor.currentIndexChanged.connect(lambda _, combo=actor, spin=rank: self.use_account_rank(combo, spin))
            self.actors.append(actor)
            self.ranks_edit.append(rank)
            grid.addWidget(actor, row + 2, 1)
            grid.addWidget(rank, row + 2, 2)
        grid.addWidget(BodyLabel('邦布'), 5, 0)
        self.bangboo = LineEdit()
        self.bangboo.setPlaceholderText('可选，手动填写邦布名称')
        self.bangboo.setAccessibleName('邦布')
        self.bangboo.setClearButtonEnabled(True)
        grid.addWidget(self.bangboo, 5, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        bar = QHBoxLayout()
        box.addLayout(bar)
        for title, button_type, signal in [('保存整队', PrimaryPushButton, self.saved), ('取消', PushButton, self.canceled)]:
            button = button_type(title)
            button.clicked.connect(lambda _checked=False, target=signal: target.emit())
            bar.addWidget(button)
        bar.addStretch(1)
        box.addStretch(1)
        box.setAlignment(Qt.AlignmentFlag.AlignTop)

    def use_account_rank(self, actor, rank):
        rank.setValue(self.ranks.get(self.canonical(actor.currentText().strip()), 0))

    def present(self, profiles, indices, choices, parties, groups, *, canonical, ranks):
        self.canonical = canonical
        self.ranks = ranks
        selected = [profiles[i] for i in indices]
        self.heading.setText('编辑整队' if selected else '新建配队')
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
        group = selected[0].get('simultaneous', '') if selected else next(iter(groups), '')
        with QSignalBlocker(self.group):
            self.group.clear()
            self.group.addItems(list(dict.fromkeys([*(group for group in groups if group), *([group] if group else [])])))
            self.group.setText(group)
        for row, (actor, rank) in enumerate(zip(self.actors, self.ranks_edit)):
            profile = selected[row] if row < len(selected) else {}
            name = canonical(profile_agent(profile)) if profile else ''
            with QSignalBlocker(actor):
                actor.clear()
                actor.addItems(unique_choices)
                actor.setText(name)
            value = profile.get('mindscape', ranks.get(name, 0))
            rank.setValue(value if type(value) is int and 0 <= value <= 6 else 0)
        self.bangboo.setText(next((profile.get('bangboo', '') for profile in selected if profile.get('bangboo')), ''))

    def load_party(self, index):
        if not 0 < index <= len(self.parties):
            return
        for actor, rank, name in zip(self.actors, self.ranks_edit, self.parties[index - 1]):
            actor.setText(name)
            rank.setValue(self.ranks.get(name, 0))

    def values(self):
        return dict(simultaneous=self.group.currentText().strip(), bangboo=self.bangboo.text().strip(),
                    members=[dict(agent=actor.currentText().strip(), mindscape=rank.value())
                             for actor, rank in zip(self.actors, self.ranks_edit)])
