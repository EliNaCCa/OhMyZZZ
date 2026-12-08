"""Edit one profile's set plans and preferred main stats for the active party."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CheckBox, PrimaryPushButton, PushButton, ScrollArea, StrongBodyLabel

from .set_rule_editor import SetRuleEditor
from .store import equipment_key, equipment_keys


class SuitChoiceEditor(SetRuleEditor):
    """The subscription set picker, restricted to one checked suit."""

    def __init__(self, parent, title, names, recommended, selected):
        super().__init__(parent, title, 'only', names, recommended, selected)
        self.layout().itemAt(0).widget().setText('勾选一个套装。已选套装与规则推荐排在前面。')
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


class TeamSetRow(QWidget):
    def __init__(self, editor, plan, *, primary=False):
        super().__init__()
        self.editor = editor
        self.primary = primary
        self.four = plan.get('four', '')
        self.two = plan.get('two', '')
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.title = StrongBodyLabel()
        box.addWidget(self.title)
        self.four_button = PushButton()
        self.two_button = PushButton()
        self.four_button.clicked.connect(lambda: self.choose('four'))
        self.two_button.clicked.connect(lambda: self.choose('two'))
        box.addWidget(self.four_button, 1)
        box.addWidget(self.two_button, 1)
        self.reserve = CheckBox('专门留盘')
        self.reserve.setChecked(primary or bool(plan.get('reserve', False)))
        self.reserve.setDisabled(primary)
        box.addWidget(self.reserve)
        self.remove_button = PushButton('删除')
        self.remove_button.clicked.connect(lambda: editor.remove_alternative(self))
        self.remove_button.setVisible(not primary)
        box.addWidget(self.remove_button)
        self.show_plan()

    def show_plan(self):
        names = self.editor.names
        four = names.get(self.four, self.four) if self.four else '沿用原配置 / 请选择'
        two = names.get(self.two, self.two) if self.two else '沿用原配置 / 请选择'
        self.four_button.setText('四件套 · ' + four)
        self.two_button.setText('两件套 · ' + two)
        self.four_button.setToolTip(self.four)
        self.two_button.setToolTip(self.two)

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
        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        content = QWidget()
        self.rows_layout = QVBoxLayout(content)
        self.rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)
        box.addWidget(self.scroll, 1)
        self.add_button = PushButton('添加备选组合')
        self.add_button.clicked.connect(lambda: self.add_alternative())
        box.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignLeft)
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
        self.primary = None
        self.alternatives = []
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

    def present(self, item, fields, overrides, names):
        from .optimizer import STATS
        from .stat_reading import MAIN_STAT_NAMES
        from .subscriptions import SLOT_MAIN
        from .team_sets import recommended_plan, recommended_suits

        self.clear()
        self.inherit = False
        self.names = dict(names)
        four, two = recommended_suits(item, fields, overrides, names)
        self.recommended = {'four': set(four), 'two': set(two)}
        self.heading.setText(item['name'] + ' · 套装与主属性偏好')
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
        if plans:
            primary = plans[0]
        else:
            primary = dict(four=self.canonical(request.get('required4Set')),
                           two=self.canonical(request.get('required2Set')), reserve=True)
            if item.get('nativeCreated') and not any(request.get(key) for key in ('required4Set', 'required2Set', 'required2Sets')):
                recommendation = recommended_plan(item, fields, overrides, names)
                if recommendation:
                    primary = recommendation
                    self.heading.setText(self.heading.text() + ' · 订阅推荐')
        self.primary = TeamSetRow(self, primary, primary=True)
        self.inherited_plan = None if plans else self.primary.value()
        self.primary.title.setText('主方案')
        self.rows_layout.addWidget(self.primary)
        for plan in plans[1:]:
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
        if self.inherit:
            return dict(discSetPlans=[], teamSlotMains={})
        plans = [row.value() for row in (self.primary, *self.alternatives)]
        if plans == [self.inherited_plan]:
            plans = []
        mains = {slot: combo.currentData() for slot, combo in self.slot_mains.items() if combo.currentData()}
        return dict(discSetPlans=plans, teamSlotMains=mains)
