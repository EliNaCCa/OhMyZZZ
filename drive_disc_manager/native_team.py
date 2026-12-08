"""Create and edit player-defined parties using the existing per-agent profiles."""
from copy import deepcopy
from itertools import permutations
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout, QListView, QListWidget,
                               QListWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import BodyLabel, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox, StrongBodyLabel

from .store import digest

# Equipment preferences that belong to one agent in one actual three-agent lineup.
LINEUP_FIELDS = ('discSetPlans', 'teamSlotMains', 'windows', 'windowsEnabled', 'mainWindow')
# Fields that make a profile a member of one native party; a member leaving the party loses all of them.
PARTY_FIELDS = ('bangboo', 'nativeTeamId', 'nativeTeamName', 'nativeSlot', 'nativeCandidates',
                'nativeBangbooCandidates', 'nativeVariants')
# Party-level fields: never copied from another party and never kept in an agent's saved preset.
TEAM_FIELDS = ('name', 'simultaneous', 'squad', 'lineupId', 'encounter', 'nativeCreated', *PARTY_FIELDS)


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
    positions = [profile.get('nativeSlot') for profile in profiles]
    if all(type(slot) is int for slot in positions) and set(positions) == set(range(len(profiles))):
        ordered = sorted(zip(positions, profiles, names), key=lambda entry: entry[0])
        return [profile for _, profile, _ in ordered], [
            list(dict.fromkeys([*slot, name])) for slot, (_, _, name) in zip(candidates, ordered)]
    for order in permutations(range(len(profiles))):
        if all(names[i] in slot for i, slot in zip(order, candidates)):
            return [profiles[i] for i in order], candidates
    return list(profiles), [list(dict.fromkeys([*slot, name])) for slot, name in zip(candidates, names)]


def _squad_names(profile, canonical):
    return {canonical(row['agent']) for row in profile.get('squad', []) if isinstance(row, dict) and row.get('agent')}


def team_library(profiles, canonical):
    """Group the profiles into whole parties: lists of profile indices, ordered by their first profile.

    A native party is every profile sharing its nativeTeamId and simultaneous group, as long as its agents are
    distinct. A legacy party without an id is accepted only where it is unambiguous: the three id-less profiles of
    a group whose squads name no outsider, or three profiles of a bigger group whose squads name each other.
    Every other profile is its own single-profile entry.
    """
    names = [canonical(profile_agent(profile)) for profile in profiles]
    teams = []
    assigned = set()
    native = {}
    legacy = {}
    for index, profile in enumerate(profiles):
        group = profile.get('simultaneous')
        if group and profile.get('nativeTeamId'):
            native.setdefault((profile['nativeTeamId'], group), []).append(index)
        elif group and names[index]:
            legacy.setdefault(group, []).append(index)
    for members in native.values():
        roster = {names[i] for i in members}
        if len(members) <= 3 and all(roster) and len(roster) == len(members):
            teams.append(members)
            assigned.update(members)
    for members in legacy.values():
        roster = {names[i] for i in members}
        if len(members) == 3 and len(roster) == 3 and all(
                _squad_names(profiles[i], canonical) <= roster - {names[i]} for i in members):
            teams.append(members)
            assigned.update(members)
            continue
        by_name = {}
        for i in members:
            by_name.setdefault(names[i], []).append(i)
        for i in members:
            roster = {names[i], *_squad_names(profiles[i], canonical)}
            if i in assigned or len(roster) != 3 or any(len(by_name.get(name, ())) != 1 for name in roster):
                continue
            team = sorted(by_name[name][0] for name in roster)
            if all(j not in assigned and {names[j], *_squad_names(profiles[j], canonical)} == roster for j in team):
                teams.append(team)
                assigned.update(team)
    teams.extend([index] for index in range(len(profiles)) if index not in assigned)
    teams.sort(key=min)
    return teams


def team_label(profiles, indices, canonical):
    """Library caption: party name and slot-ordered agents, or the profile name of a single profile."""
    members = [profiles[i] for i in indices]
    if len(members) == 1 and not members[0].get('nativeTeamId'):
        return members[0]['name']
    ordered, _ = team_slots(members, canonical)
    title = next((p['nativeTeamName'] for p in members if p.get('nativeTeamName')), '') or members[0].get('simultaneous', '')
    return f"{title} · {' / '.join(canonical(profile_agent(profile)) for profile in ordered)}"


def native_team_indices(profiles, index, canonical):
    """Return the profile indices of the party the selected profile belongs to."""
    if not 0 <= index < len(profiles):
        raise ValueError('请先选择要编辑的配队')
    selected = profiles[index]
    if not selected.get('simultaneous'):
        raise ValueError('单人方案没有整队分组，请用「新建配队」选择三位代理人')
    entry = next(team for team in team_library(profiles, canonical) if index in team)
    team_id = selected.get('nativeTeamId')
    if len(entry) == 1 and not (team_id and sum(p.get('nativeTeamId') == team_id for p in profiles) == 1):
        raise ValueError('无法从这一组识别所选的三人队伍，请先用「管理方案 → 队伍成员」核对成员')
    return entry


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
    team_name = values.get('name', '').strip() or group
    bangboo = values.get('bangboo', '').strip()
    bangboos = []
    for entry in [*(values.get('bangbooCandidates') or ()), bangboo]:
        entry = entry.strip() if isinstance(entry, str) else ''
        if entry and all(entry.casefold() != known.casefold() for known in bangboos):
            bangboos.append(entry)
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
    team_ids = {profile.get('nativeTeamId') for profile in originals}
    team_id = next(iter(team_ids)) if len(team_ids) == 1 else None
    if not team_id or any(profile.get('nativeTeamId') == team_id and profile.get('simultaneous') == group
                          for index, profile in enumerate(profiles) if index not in original_set):
        team_id = uuid4().hex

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
    for slot, name in enumerate(member_names):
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
            profile.update(name=_unique_name(taken, team_name, name), nativeCreated=True)
            taken.add(profile['name'])
        profile.update(simultaneous=group, mindscape=member_ranks[name], nativeTeamId=team_id, nativeTeamName=team_name)
        profile['nativeSlot'] = slot
        if bangboo:
            profile['bangboo'] = bangboo
        else:
            profile.pop('bangboo', None)
        if bangboos:
            profile['nativeBangbooCandidates'] = bangboos
        else:
            profile.pop('nativeBangbooCandidates', None)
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
            detached = {field: value for field, value in old.items() if field not in PARTY_FIELDS}
            detached.update(simultaneous='', squad=[])
            updated[index] = detached
    updated = [profile for profile in updated if profile is not None]
    updated.extend(remaining[name] for name in member_names if name in remaining)

    from .allocation import group_conflict
    conflict = group_conflict(profile for profile in updated if profile.get('simultaneous') == group)
    if conflict:
        raise ValueError(conflict)
    return updated, removed, current[member_names[0]]['name']


def _chips(name, tip):
    chips = QListWidget()
    chips.setAccessibleName(name)
    chips.setToolTip(tip)
    chips.setFlow(QListView.Flow.LeftToRight)
    chips.setWrapping(True)
    chips.setResizeMode(QListView.ResizeMode.Adjust)
    chips.setSpacing(4)
    chips.setFixedHeight(64)
    return chips


class CandidatePicker(QDialog):
    """Tick the candidates of one slot; a name missing from the list can be typed and added."""

    def __init__(self, parent, title, options, selected, *, locked=(), normalize=str.strip):
        super().__init__(parent)
        self.normalize = normalize
        self.setWindowTitle(title)
        self.resize(360, 440)
        box = QVBoxLayout(self)
        note = BodyLabel('勾选候选。列表里没有的名称，在下面输入后按回车或点「添加」。')
        note.setWordWrap(True)
        box.addWidget(note)
        entry = QHBoxLayout()
        self.search = LineEdit()
        self.search.setPlaceholderText('搜索或输入新名称')
        self.search.setAccessibleName('搜索或添加候选')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.add_typed)
        entry.addWidget(self.search, 1)
        add = PushButton('添加')
        add.clicked.connect(self.add_typed)
        entry.addWidget(add)
        box.addLayout(entry)
        self.names = QListWidget()
        self.names.setAccessibleName(title)
        box.addWidget(self.names)
        locked = {self.key(name) for name in locked}
        chosen = {self.key(name) for name in selected}
        for name in [*selected, *options]:
            name = normalize(name)
            if name and self.find(name) is None:
                item = self.add_item(name, self.key(name) in chosen or self.key(name) in locked)
                if self.key(name) in locked:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                    item.setToolTip('正在出场，不能移出候选')
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        box.addWidget(actions)

    def key(self, name):
        return self.normalize(name).casefold()

    def find(self, name):
        key = self.key(name)
        return next((self.names.item(i) for i in range(self.names.count()) if self.key(self.names.item(i).text()) == key), None)

    def add_item(self, name, checked):
        item = QListWidgetItem(name)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.names.addItem(item)
        return item

    def add_typed(self):
        name = self.normalize(self.search.text())
        if not name:
            return
        item = self.find(name) or self.add_item(name, True)
        item.setCheckState(Qt.CheckState.Checked)
        self.search.clear()
        self.names.scrollToItem(item)

    def filter(self, query):
        terms = query.casefold().split()
        for i in range(self.names.count()):
            item = self.names.item(i)
            item.setHidden(not all(term in item.text().casefold() for term in terms))

    def values(self):
        items = (self.names.item(i) for i in range(self.names.count()))
        return [item.text() for item in items if item.checkState() == Qt.CheckState.Checked]


class NativeTeamEditor(QWidget):
    saved = Signal()
    canceled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.canonical = lambda name: name
        self.ranks = {}
        self.parties = []
        self.choices = []
        self.bangboo_choices = []
        self.variants = {}
        self.active_key = None
        box = QVBoxLayout(self)
        self.heading = StrongBodyLabel()
        box.addWidget(self.heading)
        note = BodyLabel('每队三位代理人和一只邦布，每个位置可以勾选几位候选，双击候选就换他出场。'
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
        grid.addWidget(self.preset, 0, 1, 1, 3)
        grid.addWidget(BodyLabel('队伍名称'), 1, 0)
        self.team_name = LineEdit()
        self.team_name.setPlaceholderText('默认与同时出场组同名')
        self.team_name.setAccessibleName('队伍名称')
        self.team_name.setClearButtonEnabled(True)
        grid.addWidget(self.team_name, 1, 1, 1, 3)
        grid.addWidget(BodyLabel('同时出场组'), 2, 0)
        self.group = EditableComboBox()
        self.group.setAccessibleName('同时出场组')
        grid.addWidget(self.group, 2, 1, 1, 3)
        self.actors = []
        self.ranks_edit = []
        self.candidates = []
        self.candidate_pick = []
        for row in range(3):
            line = 3 + row * 2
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
            grid.addWidget(actor, line, 1, 1, 2)
            grid.addWidget(rank, line, 3)
            grid.addWidget(BodyLabel('候选'), line + 1, 0)
            choices = _chips(f'位置 {row + 1} 候选代理人', '双击候选换他出场')
            choices.itemDoubleClicked.connect(lambda item, slot=row: self.switch_to(slot, item.text()))
            use = PushButton('换他出场')
            use.clicked.connect(lambda _checked=False, slot=row: self.switch_current(slot))
            pick = PushButton('选择候选…')
            pick.setAccessibleName(f'位置 {row + 1} 选择候选')
            pick.clicked.connect(lambda _checked=False, slot=row: self.pick_candidates(slot))
            grid.addWidget(choices, line + 1, 1)
            grid.addWidget(use, line + 1, 2)
            grid.addWidget(pick, line + 1, 3)
            self.actors.append(actor)
            self.ranks_edit.append(rank)
            self.candidates.append(choices)
            self.candidate_pick.append(pick)
        grid.addWidget(BodyLabel('邦布'), 9, 0)
        self.bangboo = EditableComboBox()
        self.bangboo.setPlaceholderText('可选，选择或填写邦布名称')
        self.bangboo.setAccessibleName('出场邦布')
        self.bangboo.setClearButtonEnabled(True)
        self.bangboo.currentIndexChanged.connect(lambda _: self.add_bangboo(self.bangboo.currentText()))
        self.bangboo.textChanged.connect(lambda _: self.mark_bangboo())
        self.bangboo.editingFinished.connect(lambda: self.add_bangboo(self.bangboo.currentText()))
        grid.addWidget(self.bangboo, 9, 1, 1, 3)
        grid.addWidget(BodyLabel('候选'), 10, 0)
        self.bangboo_candidates = _chips('候选邦布', '双击候选换它出场')
        self.bangboo_candidates.itemDoubleClicked.connect(lambda item: self.bangboo.setText(item.text()))
        grid.addWidget(self.bangboo_candidates, 10, 1, 1, 2)
        self.bangboo_pick = PushButton('选择候选…')
        self.bangboo_pick.setAccessibleName('选择候选邦布')
        self.bangboo_pick.clicked.connect(self.pick_bangboos)
        grid.addWidget(self.bangboo_pick, 10, 3)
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
        listed = self.candidates[slot]
        self.set_candidates(slot, [*(listed.item(i).text() for i in range(listed.count())), name])

    def set_candidates(self, slot, names):
        """Replace a slot's candidates; the agent on the field always stays one of them."""
        active = self.active_name(slot)
        names = list(dict.fromkeys(name for name in (self.canonical(name.strip()) for name in [*names, active]) if name))
        listed = self.candidates[slot]
        with QSignalBlocker(listed):
            listed.clear()
            listed.addItems(names)
        self.mark_active(slot)

    def pick_candidates(self, slot):
        listed = self.candidates[slot]
        active = self.active_name(slot)
        picker = CandidatePicker(self, f'位置 {slot + 1} 候选代理人', self.choices,
                                 [listed.item(i).text() for i in range(listed.count())],
                                 locked=[active] if active else [], normalize=lambda name: self.canonical(name.strip()))
        if picker.exec():
            self.set_candidates(slot, picker.values())

    def mark_active(self, slot):
        self._bold(self.candidates[slot], self.active_name(slot))
        self.show_lineup()

    def add_bangboo(self, name):
        self.set_bangboo_candidates([*self.bangboo_values(), name])

    def set_bangboo_candidates(self, names):
        """Replace the candidate Bangboo; the one on the field always stays one of them."""
        kept = []
        for name in [*names, self.bangboo.currentText()]:
            name = name.strip()
            if name and all(name.casefold() != known.casefold() for known in kept):
                kept.append(name)
        with QSignalBlocker(self.bangboo_candidates):
            self.bangboo_candidates.clear()
            self.bangboo_candidates.addItems(kept)
        self.mark_bangboo()

    def pick_bangboos(self):
        active = self.bangboo.currentText().strip()
        picker = CandidatePicker(self, '候选邦布', self.bangboo_choices, self.bangboo_values(),
                                 locked=[active] if active else [])
        if picker.exec():
            self.set_bangboo_candidates(picker.values())

    def mark_bangboo(self):
        self._bold(self.bangboo_candidates, self.bangboo.currentText().strip(), key=str.casefold)

    def bangboo_values(self):
        return [self.bangboo_candidates.item(i).text() for i in range(self.bangboo_candidates.count())]

    def _bold(self, listed, active, key=None):
        key = key or self.canonical
        active = key(active)
        for i in range(listed.count()):
            item = listed.item(i)
            font = item.font()
            font.setBold(key(item.text()) == active)
            item.setFont(font)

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

    def present(self, profiles, indices, choices, parties, groups, *, canonical, ranks, bangboos=()):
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
        self.choices = list(dict.fromkeys(canonical(name) for name in choices if isinstance(name, str) and name.strip()))
        self.team_name.setText(next((p['nativeTeamName'] for p in members if p.get('nativeTeamName')), ''))
        group = members[0].get('simultaneous', '') if members else next(iter(groups), '')
        with QSignalBlocker(self.group):
            self.group.clear()
            self.group.addItems(list(dict.fromkeys([*(group for group in groups if group), *([group] if group else [])])))
            self.group.setText(group)
        for row, (actor, rank, listed) in enumerate(zip(self.actors, self.ranks_edit, self.candidates)):
            profile = members[row] if row < len(members) else {}
            name = canonical(profile_agent(profile)) if profile else ''
            with QSignalBlocker(actor):
                actor.clear()
                actor.addItems(self.choices)
                actor.setText(name)
            with QSignalBlocker(listed):
                listed.clear()
                listed.addItems(slots[row] if row < len(slots) else [])
            value = profile.get('mindscape', ranks.get(name, 0))
            rank.setValue(value if type(value) is int and 0 <= value <= 6 else 0)
            self.mark_active(row)
        saved = []
        for profile in profiles:
            saved.extend(profile.get('nativeBangbooCandidates') or ())
            saved.append(profile.get('bangboo', ''))
        known = {}
        for name in [*bangboos, *saved]:
            if isinstance(name, str) and name.strip():
                known.setdefault(name.strip().casefold(), name.strip())
        self.bangboo_choices = list(known.values())
        active = next((profile['bangboo'] for profile in members if profile.get('bangboo')), '')
        with QSignalBlocker(self.bangboo):
            self.bangboo.clear()
            self.bangboo.addItems(self.bangboo_choices)
            self.bangboo.setText(active)
        self.set_bangboo_candidates(next((profile['nativeBangbooCandidates'] for profile in members
                                          if profile.get('nativeBangbooCandidates')), []))

    def load_party(self, index):
        if not 0 < index <= len(self.parties):
            return
        for slot, name in enumerate(self.parties[index - 1]):
            self.switch_to(slot, name)
            self.add_candidate(slot, name)

    def values(self):
        return dict(name=self.team_name.text().strip(), simultaneous=self.group.currentText().strip(),
                    bangboo=self.bangboo.currentText().strip(), bangbooCandidates=self.bangboo_values(),
                    members=[dict(agent=actor.currentText().strip(), mindscape=rank.value())
                             for actor, rank in zip(self.actors, self.ranks_edit)],
                    candidates=[[listed.item(i).text() for i in range(listed.count())] for listed in self.candidates])
