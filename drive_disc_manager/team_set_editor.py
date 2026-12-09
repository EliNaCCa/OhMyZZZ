"""Edit one profile's set plans, preferred main stats and saved W-Engine preferences."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout, QWidget)
from qfluentwidgets import BodyLabel, CheckBox, PrimaryPushButton, PushButton, ScrollArea, StrongBodyLabel

from .set_rule_editor import SetRuleEditor
from .store import equipment_key, equipment_keys
from .suit_effects import plan_tooltip, selected_effects, suit_tooltip


class SuitChoiceEditor(SetRuleEditor):
    """The subscription set picker, restricted to one checked suit."""

    def __init__(self, parent, title, names, recommended, selected):
        super().__init__(parent, title, 'only', names, recommended, selected)
        self.layout().itemAt(0).widget().setText('勾选一个套装。已选套装与规则推荐排在前面。悬停查看两件套和四件套效果。')
        for index in range(self.sets.count()):
            item = self.sets.item(index)
            key = item.data(Qt.ItemDataRole.UserRole)
            item.setToolTip(suit_tooltip(key, names.get(key, key)))
        self.sets.itemChanged.connect(self.keep_one)

    def keep_one(self, changed):
        if changed.checkState() != Qt.CheckState.Checked:
            return
        self.sets.blockSignals(True)
        try:
            for index in range(self.sets.count()):
                item = self.sets.item(index)
                if item is not changed:
                    item.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.sets.blockSignals(False)

    def accept(self):
        if len(self.values()) != 1:
            QMessageBox.warning(self, self.windowTitle(), '请勾选一个套装。')
            return
        super().accept()


class SuitPlanChoiceEditor(QDialog):
    """Select complete 4+2 pairs directly, including every current custom pair."""

    def __init__(self, parent, title, names, recommended, selected):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(560, 500)
        box = QVBoxLayout(self)
        note = BodyLabel('直接勾选完整的 4+2 组合。订阅的四件套与两件套推荐在这里组成可选项，不代表订阅为这些组合逐一排名。')
        note.setWordWrap(True)
        box.addWidget(note)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索套装中文名或订阅名称')
        self.search.setClearButtonEnabled(True)
        box.addWidget(self.search)
        self.plans = QListWidget()
        box.addWidget(self.plans)
        self.pairs = []
        selected_pairs = {(plan.get('four'), plan.get('two')) for plan in selected}
        recommended_pairs = {(plan.get('four'), plan.get('two')) for plan in recommended}
        for plan in [*selected, *recommended]:
            pair = plan.get('four', ''), plan.get('two', '')
            if not all(pair) or pair[0] == pair[1] or pair in self.pairs:
                continue
            self.pairs.append(pair)
            label = f'{names.get(pair[0], pair[0])} ＋ {names.get(pair[1], pair[1])}'
            if pair in recommended_pairs:
                label += '（订阅套装推荐）'
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, len(self.pairs) - 1)
            item.setToolTip(plan_tooltip(pair[0], pair[1], names))
            item.setCheckState(Qt.CheckState.Checked if pair in selected_pairs else Qt.CheckState.Unchecked)
            self.plans.addItem(item)
        self.search.textChanged.connect(self.filter)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        box.addWidget(actions)

    def filter(self, query):
        terms = query.casefold().split()
        for index in range(self.plans.count()):
            item = self.plans.item(index)
            text = (item.text() + ' ' + item.toolTip()).casefold()
            item.setHidden(not all(term in text for term in terms))

    def values(self):
        return [self.pairs[self.plans.item(index).data(Qt.ItemDataRole.UserRole)]
                for index in range(self.plans.count())
                if self.plans.item(index).checkState() == Qt.CheckState.Checked]

    def accept(self):
        if not self.values():
            QMessageBox.warning(self, self.windowTitle(), '请至少勾选一个完整的 4+2 组合。')
            return
        super().accept()


class WEngineChoiceEditor(QDialog):
    """Tick the account-wide W-Engines preferred for one agent."""

    def __init__(self, parent, title, options, selected):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 540)
        box = QVBoxLayout(self)
        note = BodyLabel('「当前使用」和「已拥有」只按库存或角色养成记录标注；没有标记不代表未拥有。'
                         '这些勾选保存这位代理人的账号级音擎偏好，所有阵容共用；当前计算配装不会据此更换音擎。')
        note.setWordWrap(True)
        box.addWidget(note)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索音擎名称或存盘键')
        self.search.setClearButtonEnabled(True)
        box.addWidget(self.search)
        self.engines = QListWidget()
        self.engines.setAccessibleName(title)
        box.addWidget(self.engines)
        for option in options:
            badges = ('（当前使用）' if option['equipped'] else '') + ('（已拥有）' if option['owned'] else '')
            item = QListWidgetItem(option['name'] + badges)
            item.setData(Qt.ItemDataRole.UserRole, option['key'])
            item.setToolTip(option['key'])
            item.setCheckState(Qt.CheckState.Checked if option['key'] in selected else Qt.CheckState.Unchecked)
            self.engines.addItem(item)
        self.search.textChanged.connect(self.filter)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        box.addWidget(actions)

    def filter(self, query):
        terms = query.casefold().split()
        for index in range(self.engines.count()):
            item = self.engines.item(index)
            text = (item.text() + ' ' + item.toolTip()).casefold()
            item.setHidden(not all(term in text for term in terms))

    def values(self):
        return [self.engines.item(index).data(Qt.ItemDataRole.UserRole) for index in range(self.engines.count())
                if self.engines.item(index).checkState() == Qt.CheckState.Checked]


class TeamSetRow(QWidget):
    def __init__(self, editor, plan, *, primary=False):
        super().__init__()
        self.editor = editor
        self.primary = primary
        self.four = plan.get('four', '')
        self.two = plan.get('two', '')
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        controls = QHBoxLayout()
        box.addLayout(controls)
        self.title = StrongBodyLabel()
        controls.addWidget(self.title)
        self.four_button = PushButton()
        self.two_button = PushButton()
        self.four_button.clicked.connect(lambda: self.choose('four'))
        self.two_button.clicked.connect(lambda: self.choose('two'))
        controls.addWidget(self.four_button, 1)
        controls.addWidget(self.two_button, 1)
        self.reserve = CheckBox('专门留盘')
        self.reserve.setChecked(primary or bool(plan.get('reserve', False)))
        self.reserve.setDisabled(primary)
        controls.addWidget(self.reserve)
        self.remove_button = PushButton('删除')
        self.remove_button.clicked.connect(lambda: editor.remove_alternative(self))
        self.remove_button.setVisible(not primary)
        controls.addWidget(self.remove_button)
        self.effects = BodyLabel()
        self.effects.setTextFormat(Qt.TextFormat.PlainText)
        self.effects.setWordWrap(True)
        self.effects.setAccessibleName('已选套装效果')
        box.addWidget(self.effects)
        self.show_plan()

    def show_plan(self):
        names = self.editor.names
        four = names.get(self.four, self.four) if self.four else '沿用原配置 / 请选择'
        two = names.get(self.two, self.two) if self.two else '沿用原配置 / 请选择'
        self.four_button.setText('四件套 · ' + four)
        self.two_button.setText('两件套 · ' + two)
        self.four_button.setToolTip(suit_tooltip(self.four, four) if self.four else four)
        self.two_button.setToolTip(suit_tooltip(self.two, two) if self.two else two)
        effects = selected_effects(self.four, self.two, names)
        self.effects.setText(effects)
        self.effects.setVisible(bool(effects))
        self.effects.setToolTip(plan_tooltip(self.four, self.two, names))
        self.effects.setAccessibleDescription(effects)

    def choose(self, kind):
        current = getattr(self, kind)
        title = ('主方案' if self.primary else self.title.text()) + (' · 四件套' if kind == 'four' else ' · 两件套')
        dialog = SuitChoiceEditor(self, title, self.editor.names, self.editor.recommended[kind],
                                  [current] if current else [])
        if not dialog.exec():
            return
        setattr(self, kind, dialog.values()[0])
        self.show_plan()

    def value(self):
        return dict(four=self.four, two=self.two, reserve=True if self.primary else self.reserve.isChecked())


class TeamSetEditor(QWidget):
    saved = Signal()
    canceled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        self.heading = StrongBodyLabel()
        box.addWidget(self.heading)
        note = BodyLabel('主方案始终专门留盘；备选默认只借用现有盘，勾选「专门留盘」后也计入备盘与试强化。')
        note.setWordWrap(True)
        box.addWidget(note)
        main_note = BodyLabel('同一套装方案优先匹配更多盘位的主属性。缺盘时可选其他主属性，配装目标的限制始终生效。')
        main_note.setWordWrap(True)
        box.addWidget(main_note)
        mains = QFormLayout()
        box.addLayout(mains)
        self.slot_mains = {}
        for slot in ('4', '5', '6'):
            label = f'{slot} 号位主属性偏好'
            combo = QComboBox()
            combo.setAccessibleName(label)
            mains.addRow(label, combo)
            self.slot_mains[slot] = combo
        engine_note = BodyLabel('音擎偏好按账号和代理人保存，所有阵容共用，仅作记录。当前优化器不读取这些勾选，计算配装仍沿用配装器目标里的音擎。')
        engine_note.setWordWrap(True)
        box.addWidget(engine_note)
        self.engine_button = PushButton('选择账号音擎偏好')
        self.engine_button.setAccessibleName('账号代理人音擎偏好')
        self.engine_button.clicked.connect(self.choose_engines)
        box.addWidget(self.engine_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        content = QWidget()
        self.rows_layout = QVBoxLayout(content)
        self.rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)
        box.addWidget(self.scroll, 1)
        plan_actions = QHBoxLayout()
        self.choose_plans_button = PushButton('勾选完整 4+2 组合')
        self.choose_plans_button.clicked.connect(self.choose_plans)
        self.add_button = PushButton('添加备选组合')
        self.add_button.clicked.connect(lambda: self.add_alternative())
        plan_actions.addWidget(self.choose_plans_button)
        plan_actions.addWidget(self.add_button)
        plan_actions.addStretch(1)
        box.addLayout(plan_actions)
        actions = QHBoxLayout()
        box.addLayout(actions)
        self.save_button = PrimaryPushButton('保存')
        self.cancel_button = PushButton('取消')
        self.default_button = PushButton('恢复配装器目标')
        self.default_button.clicked.connect(self.restore_target)
        self.save_button.clicked.connect(self.saved.emit)
        self.cancel_button.clicked.connect(self.canceled.emit)
        actions.addWidget(self.save_button)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.default_button)
        actions.addStretch(1)
        self.names = {}
        self.recommended = {'four': set(), 'two': set()}
        self.plan_recommendations = []
        self.engine_options = []
        self.selected_engines = set()
        self.primary = None
        self.alternatives = []
        self.inherited_plan = None
        self.inherit = False

    def canonical(self, value):
        if not isinstance(value, str) or not value.strip():
            return ''
        return equipment_key(value, self.names, equipment_keys(self.names))

    def clear(self):
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.primary = None
        self.alternatives.clear()

    def present(self, item, fields, overrides, names, *, wiki=None, inventory=None, roster=(),
                engine_preferences=None):
        from .optimizer import STATS
        from .stat_reading import MAIN_STAT_NAMES
        from .subscriptions import SLOT_MAIN
        from .team_sets import primary_set_plan, recommended_plans, recommended_suits
        from .wengines import engine_choices

        self.clear()
        self.inherit = False
        self.names = dict(names)
        four, two = recommended_suits(item, fields, overrides, names)
        self.recommended = {'four': set(four), 'two': set(two)}
        self.plan_recommendations = recommended_plans(item, fields, overrides, names)
        engine_item = item if engine_preferences is None else dict(item, teamWEngines=engine_preferences)
        self.engine_options, self.selected_engines = engine_choices(
            engine_item, wiki=wiki, inventory=inventory, roster=roster)
        self.show_engines()
        self.heading.setText(item['name'] + ' · 套装、主属性与音擎')
        request = item.get('request') or {}
        allowed = request.get('slotAllowedMainStats') or {}
        preferences = item.get('teamSlotMains', {})
        for slot, combo in self.slot_mains.items():
            combo.clear()
            combo.addItem('沿用配装目标', '')
            labels = {STATS[key][0]: MAIN_STAT_NAMES[key] for key in SLOT_MAIN[slot]}
            for key in SLOT_MAIN[slot]:
                combo.addItem(labels[STATS[key][0]], key)
            required = '、'.join(labels.get(kind, kind) for kind in allowed.get(slot, ()))
            restriction = '目标允许的主属性：' + (required or '不限')
            combo.setItemText(0, '沿用配装目标（' + (required or '不限') + '）')
            combo.setToolTip(restriction)
            combo.setAccessibleDescription(restriction)
            combo.setCurrentIndex(combo.findData(preferences.get(slot, '')))
        plans = item.get('discSetPlans') or []
        primary, plan_source = primary_set_plan(item, fields, overrides, names)
        if plan_source == 'subscription':
            self.heading.setText(self.heading.text() + ' · 订阅推荐')
        self.primary = TeamSetRow(self, primary or {}, primary=True)
        self.inherited_plan = None if plan_source == 'lineup' else self.primary.value()
        self.primary.title.setText('主方案')
        self.rows_layout.addWidget(self.primary)
        if plan_source == 'lineup':
            for plan in plans[1:]:
                self.add_alternative(plan)
        self.renumber()

    def show_engines(self):
        count = len(self.selected_engines)
        self.engine_button.setText(f'账号音擎偏好 · 已选 {count} 个' if count else '账号音擎偏好 · 未勾选')
        labels = {option['key']: option['name'] for option in self.engine_options}
        self.engine_button.setToolTip('、'.join(labels.get(key, key) for key in sorted(self.selected_engines))
                                      or '勾选并保存这位代理人的账号级音擎偏好，所有阵容共用')

    def choose_engines(self):
        options = sorted(self.engine_options,
                         key=lambda option: (option['key'] not in self.selected_engines, not option['owned'],
                                             option['name'].casefold(), option['key'].casefold()))
        dialog = WEngineChoiceEditor(self, self.heading.text().split(' · ', 1)[0] + ' · 账号音擎偏好',
                                     options, self.selected_engines)
        if not dialog.exec():
            return
        self.selected_engines = set(dialog.values())
        self.show_engines()

    def choose_plans(self):
        rows = [row for row in (self.primary, *self.alternatives) if row is not None]
        current = [row.value() for row in rows]
        dialog = SuitPlanChoiceEditor(self, self.heading.text().split(' · ', 1)[0] + ' · 完整 4+2 组合',
                                      self.names, self.plan_recommendations, current)
        if not dialog.exec():
            return
        selected = dialog.values()
        primary_pair = (self.primary.four, self.primary.two) if self.primary is not None else None
        if primary_pair in selected:
            selected.remove(primary_pair)
            selected.insert(0, primary_pair)
        saved = {(row.four, row.two): row.value() for row in rows}
        inherited = self.inherited_plan
        self.clear()
        self.inherited_plan = inherited
        for index, pair in enumerate(selected):
            plan = saved.get(pair, dict(four=pair[0], two=pair[1], reserve=index == 0))
            if index == 0:
                self.primary = TeamSetRow(self, plan, primary=True)
                self.primary.title.setText('主方案')
                self.rows_layout.addWidget(self.primary)
            else:
                self.add_alternative(plan)
        self.renumber()

    def add_alternative(self, plan=None):
        row = TeamSetRow(self, plan or {})
        self.alternatives.append(row)
        self.rows_layout.addWidget(row)
        self.renumber()
        return row

    def remove_alternative(self, row):
        if row not in self.alternatives:
            return
        self.alternatives.remove(row)
        self.rows_layout.removeWidget(row)
        row.deleteLater()
        self.renumber()

    def renumber(self):
        if self.primary is not None:
            self.primary.four_button.setAccessibleName('主方案 四件套')
            self.primary.two_button.setAccessibleName('主方案 两件套')
        for index, row in enumerate(self.alternatives, 1):
            row.title.setText(f'备选 {index}')
            row.four_button.setAccessibleName(f'备选 {index} 四件套')
            row.two_button.setAccessibleName(f'备选 {index} 两件套')
            row.reserve.setAccessibleName(f'备选 {index} 专门留盘')

    def restore_target(self):
        self.inherit = True
        try:
            self.saved.emit()
        finally:
            self.inherit = False

    def values(self):
        engines = sorted(self.selected_engines)
        if self.inherit:
            return dict(discSetPlans=[], teamSlotMains={}, teamWEngines=engines)
        plans = [row.value() for row in (self.primary, *self.alternatives)]
        if plans == [self.inherited_plan]:
            plans = []
        mains = {slot: combo.currentData() for slot, combo in self.slot_mains.items() if combo.currentData()}
        return dict(discSetPlans=plans, teamSlotMains=mains, teamWEngines=engines)
