"""Edit one profile's set plans, preferred main stats and saved W-Engine preferences."""
from functools import lru_cache

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QLineEdit, QListView, QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout, QWidget)
from qfluentwidgets import BodyLabel, CheckBox, PrimaryPushButton, PushButton, StrongBodyLabel

from .store import equipment_key, equipment_keys
from .suit_effects import catalog_names, plan_tooltip, selected_effects, suit_icon, suit_tooltip
from .team_sets import plan_twos


@lru_cache(maxsize=None)
def _suit_icon(key):
    path = suit_icon(key)
    return QIcon(str(path)) if path else QIcon()


@lru_cache(maxsize=None)
def _plan_icon(four, two):
    paths = suit_icon(four), suit_icon(two)
    if not any(paths):
        return QIcon()
    image = QPixmap(88, 44)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    for index, path in enumerate(paths):
        if path is None:
            continue
        source = QPixmap(str(path))
        if source.isNull():
            continue
        scaled = source.scaled(QSize(40, 40), Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        painter.drawPixmap(index * 44 + (40 - scaled.width()) // 2, (44 - scaled.height()) // 2, scaled)
    painter.end()
    return QIcon(image)


def _grid(list_widget, grid_size, icon_size):
    """Use one compact, wrapping icon grid; the list itself is the only scroll surface."""
    list_widget.setViewMode(QListView.ViewMode.IconMode)
    list_widget.setMovement(QListView.Movement.Static)
    list_widget.setResizeMode(QListView.ResizeMode.Adjust)
    list_widget.setWrapping(True)
    list_widget.setWordWrap(True)
    list_widget.setUniformItemSizes(True)
    list_widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    list_widget.setGridSize(grid_size)
    list_widget.setIconSize(icon_size)
    list_widget.setSpacing(4)


def _with_twos(plan, twos):
    """Keep the saved shape compact: legacy `two` for zero/one, `twos` for alternatives."""
    result = dict(plan)
    result.pop('two', None)
    result.pop('twos', None)
    twos = list(dict.fromkeys(two for two in twos if two))
    if len(twos) <= 1:
        result['two'] = twos[0] if twos else ''
    else:
        result['twos'] = twos
    return result


class SuitChoiceEditor(QDialog):
    """A compact suit grid; the two-piece variant accepts several alternatives."""

    def __init__(self, parent, title, names, recommended, selected, *, multi=False, excluded=(), replacing=()):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(620, 540)
        self.multi = multi
        box = QVBoxLayout(self)
        text = ('可为同一四件套勾选多个两件套，每个选项都会成为备选组合。' if multi
                else '勾选一个套装。')
        if replacing:
            text += '选中本行已有的两件套后，会将它改为四件套，并从两件套备选中移除。'
        note = BodyLabel(text + '已选套装与订阅推荐排在前面，悬停可查看官方两件套和四件套效果。')
        note.setWordWrap(True)
        box.addWidget(note)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索套装中文名、订阅名称或效果')
        self.search.setClearButtonEnabled(True)
        box.addWidget(self.search)
        self.sets = QListWidget()
        self.sets.setAccessibleName(title)
        _grid(self.sets, QSize(138, 96), QSize(42, 42))
        box.addWidget(self.sets)
        selected = set(selected)
        recommended = set(recommended)
        replacing = set(replacing)
        keys = (set(names) | recommended | selected) - set(excluded)
        for key in sorted(keys, key=lambda key: (key not in selected, key not in recommended,
                                                names.get(key, key), key)):
            label = names.get(key, key)
            badge = '\n当前两件套' if key in replacing else '\n订阅推荐' if key in recommended else ''
            item = QListWidgetItem(_suit_icon(key), label + badge)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(suit_tooltip(key, label))
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            item.setCheckState(Qt.CheckState.Checked if key in selected else Qt.CheckState.Unchecked)
            self.sets.addItem(item)
        self.search.textChanged.connect(self.filter)
        if not multi:
            self.sets.itemChanged.connect(self.keep_one)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        box.addWidget(actions)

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

    def filter(self, query):
        terms = query.casefold().split()
        for index in range(self.sets.count()):
            item = self.sets.item(index)
            text = (item.text() + ' ' + item.toolTip()).casefold()
            item.setHidden(not all(term in text for term in terms))

    def values(self):
        return [self.sets.item(index).data(Qt.ItemDataRole.UserRole) for index in range(self.sets.count())
                if self.sets.item(index).checkState() == Qt.CheckState.Checked]

    def accept(self):
        if (self.multi and not self.values()) or (not self.multi and len(self.values()) != 1):
            QMessageBox.warning(self, self.windowTitle(),
                                '请至少勾选一个两件套。' if self.multi else '请勾选一个套装。')
            return
        super().accept()


class SuitPlanChoiceEditor(QDialog):
    """Select complete 4+2 pairs directly, including every current custom pair."""

    def __init__(self, parent, title, names, recommended, selected):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(700, 560)
        box = QVBoxLayout(self)
        note = BodyLabel('新增组合各占一行。要让多个两件套同优先级，请在同一行的两件套选择器里多选。')
        note.setWordWrap(True)
        box.addWidget(note)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索套装中文名、订阅名称或效果')
        self.search.setClearButtonEnabled(True)
        box.addWidget(self.search)
        self.plans = QListWidget()
        self.plans.setAccessibleName(title)
        _grid(self.plans, QSize(220, 112), QSize(88, 44))
        box.addWidget(self.plans)
        self.pairs = []
        selected_pairs = {(plan.get('four'), two) for plan in selected for two in plan_twos(plan)}
        recommended_pairs = {(plan.get('four'), two) for plan in recommended for two in plan_twos(plan)}
        ordered_pairs = dict.fromkeys((plan['four'], two) for plan in [*selected, *recommended]
                                      for two in plan_twos(plan) if plan['four'] and two and plan['four'] != two)
        keys = sorted(names, key=names.get)
        ordered_pairs.update(dict.fromkeys((four, two) for four in keys for two in keys if four != two))
        self.selected_pairs = selected_pairs
        self.recommended_pairs = recommended_pairs
        self.pairs = tuple(ordered_pairs)
        self.names = names
        self.four_filter = QComboBox()
        self.four_filter.setAccessibleName('筛选四件套')
        for key in dict.fromkeys(four for four, _ in self.pairs):
            self.four_filter.addItem(names.get(key, key), key)
        box.insertWidget(2, self.four_filter)
        self.four_filter.currentIndexChanged.connect(self.load_pairs)
        self.plans.itemChanged.connect(self.remember_pair)
        self.load_pairs()
        self.search.textChanged.connect(self.filter)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        box.addWidget(actions)

    def load_pairs(self):
        self.plans.clear()
        selected_four = self.four_filter.currentData()
        for index, pair in enumerate(self.pairs):
            four, two = pair
            if four != selected_four:
                continue
            label = f'{self.names.get(four, four)}\n＋ {self.names.get(two, two)}'
            if pair in self.recommended_pairs:
                label += '\n订阅套装推荐'
            item = QListWidgetItem(_plan_icon(four, two), label)
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setToolTip(plan_tooltip(four, two, self.names))
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            item.setCheckState(Qt.CheckState.Checked if pair in self.selected_pairs else Qt.CheckState.Unchecked)
            self.plans.addItem(item)
        self.filter(self.search.text())

    def remember_pair(self, item):
        pair = self.pairs[item.data(Qt.ItemDataRole.UserRole)]
        if item.checkState() == Qt.CheckState.Checked:
            self.selected_pairs.add(pair)
        else:
            self.selected_pairs.discard(pair)

    def filter(self, query):
        terms = query.casefold().split()
        for index in range(self.plans.count()):
            item = self.plans.item(index)
            text = (item.text() + ' ' + item.toolTip()).casefold()
            item.setHidden(not all(term in text for term in terms))

    def values(self):
        return [pair for pair in self.pairs if pair in self.selected_pairs]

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
        self.twos = list(dict.fromkeys(plan_twos(plan)))
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        controls = QHBoxLayout()
        box.addLayout(controls)
        self.title = StrongBodyLabel()
        controls.addWidget(self.title)
        controls.addStretch(1)
        self.effect_toggle = PushButton('显示套装效果')
        self.effect_toggle.setCheckable(True)
        self.effect_toggle.toggled.connect(self.toggle_effects)
        controls.addWidget(self.effect_toggle)
        self.reserve = CheckBox('专门留盘')
        self.reserve.setChecked(primary or bool(plan.get('reserve', False)))
        self.reserve.setDisabled(primary)
        controls.addWidget(self.reserve)
        self.remove_button = PushButton('删除')
        self.remove_button.clicked.connect(lambda: editor.remove_alternative(self))
        self.remove_button.setVisible(not primary)
        controls.addWidget(self.remove_button)
        choices = QHBoxLayout()
        choices.setSpacing(4)
        box.addLayout(choices)
        self.four_button = PushButton()
        self.two_button = PushButton()
        self.four_button.setIconSize(QSize(24, 24))
        self.two_button.setIconSize(QSize(24, 24))
        self.four_button.clicked.connect(lambda: self.choose('four'))
        self.two_button.clicked.connect(lambda: self.choose('two'))
        choices.addWidget(self.four_button, 1)
        choices.addWidget(self.two_button, 1)
        self.effects = BodyLabel()
        self.effects.setTextFormat(Qt.TextFormat.PlainText)
        self.effects.setWordWrap(True)
        self.effects.setAccessibleName('已选套装效果')
        box.addWidget(self.effects)
        self.show_plan()

    def show_plan(self):
        names = self.editor.names
        four = names.get(self.four, self.four) if self.four else '沿用原配置 / 请选择'
        two_names = [names.get(two, two) for two in self.twos]
        two = two_names[0] if len(two_names) == 1 else (f'{two_names[0]} 等 {len(two_names)} 套' if two_names
                                                        else '请选择' if self.four else '沿用原配置 / 请选择')
        self.four_button.setText('四件套 · ' + four)
        self.two_button.setText('两件套 · ' + two)
        self.four_button.setIcon(_suit_icon(self.four))
        self.two_button.setIcon(_suit_icon(self.twos[0] if self.twos else ''))
        self.four_button.setToolTip(suit_tooltip(self.four, four) if self.four else four)
        self.two_button.setToolTip('\n\n'.join(suit_tooltip(key, names.get(key, key)) for key in self.twos) or two)
        effect_groups = [selected_effects(self.four, two, names) for two in self.twos]
        if len(effect_groups) > 1:
            effect_groups = [f'组合 {index} · {names.get(two, two)}\n{effects}'
                             for index, (two, effects) in enumerate(zip(self.twos, effect_groups), 1)]
        effects = '\n\n'.join(effect_groups)
        self.effects.setText(effects)
        self.effects.setVisible(self.effect_toggle.isChecked() and bool(effects))
        self.effects.setToolTip('\n\n'.join(plan_tooltip(self.four, two, names) for two in self.twos))
        self.effects.setAccessibleDescription(effects)
        self.effect_toggle.setVisible(bool(effects))

    def toggle_effects(self, visible):
        self.effect_toggle.setText('收起套装效果' if visible else '显示套装效果')
        self.effects.setVisible(visible and bool(self.effects.text()))

    def choose(self, kind):
        title = ('主方案' if self.primary else self.title.text()) + (' · 四件套' if kind == 'four' else ' · 两件套（可多选）')
        if kind == 'four':
            dialog = SuitChoiceEditor(self, title, self.editor.names, self.editor.recommended['four'],
                                      [self.four] if self.four else [], replacing=self.twos)
        else:
            dialog = SuitChoiceEditor(self, title, self.editor.names, self.editor.recommended['two'], self.twos,
                                      multi=True, excluded=[self.four] if self.four else ())
        if not dialog.exec():
            return
        if kind == 'four':
            self.four = dialog.values()[0]
            if self.four in self.twos:
                self.twos.remove(self.four)
        else:
            self.twos = dialog.values()
        self.show_plan()

    def value(self):
        return _with_twos(dict(four=self.four, reserve=True if self.primary else self.reserve.isChecked()), self.twos)


class TeamSetEditor(QWidget):
    saved = Signal()
    canceled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setSpacing(6)
        self.heading = StrongBodyLabel()
        self.heading.setWordWrap(True)
        box.addWidget(self.heading)
        note = BodyLabel('主方案始终专门留盘；同一四件套可勾选多个两件套备选。备选默认只借用现有盘，'
                         '勾选「专门留盘」后也计入备盘与试强化。')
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
        self.copy_plan = QComboBox()
        self.copy_plan.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.copy_plan.setMinimumContentsLength(12)
        self.copy_plan.setAccessibleName('复制已有驱动盘配装')
        self.copy_plan.setToolTip('选取同一代理人的已保存方案，复制到当前编辑草稿')
        self.copy_plan.activated.connect(self.copy_disc_setup)
        box.addWidget(self.copy_plan)
        content = QWidget()
        self.rows_layout = QVBoxLayout(content)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(8)
        self.rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        box.addWidget(content, 1)
        plan_actions = QHBoxLayout()
        self.choose_plans_button = PushButton('批量勾选 4+2 组合')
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
                engine_preferences=None, disc_sources=()):
        from .optimizer import STATS
        from .stat_reading import MAIN_STAT_NAMES
        from .subscriptions import SLOT_MAIN
        from .team_sets import primary_set_plan, recommended_plans, recommended_suits
        from .wengines import engine_choices

        self.clear()
        self.inherit = False
        self.names = catalog_names() | names
        four, two = recommended_suits(item, fields, overrides, names)
        self.recommended = {'four': set(four), 'two': set(two)}
        self.plan_recommendations = recommended_plans(item, fields, overrides, names)
        engine_item = item if engine_preferences is None else dict(item, teamWEngines=engine_preferences)
        self.engine_options, self.selected_engines = engine_choices(
            engine_item, wiki=wiki, inventory=inventory, roster=roster)
        self.show_engines()
        self.heading.setText(item['name'] + ' · 套装、主属性与音擎')
        self.disc_sources = tuple(disc_sources)
        self.copy_plan.clear()
        self.copy_plan.addItem('复制已有驱动盘配装…')
        self.copy_plan.addItems([label for label, _ in self.disc_sources])
        self.copy_plan.setVisible(bool(self.disc_sources))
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
        selected_pairs = set(selected)
        plans = []
        for plan in current:
            four = plan['four']
            twos = [two for two in plan_twos(plan) if (four, two) in selected_pairs]
            if twos:
                plans.append(_with_twos(plan, twos))
                selected_pairs.difference_update((four, two) for two in twos)
        plans.extend(dict(four=four, two=two, reserve=False)
                     for four, two in selected if (four, two) in selected_pairs)
        self.load_plan_rows(plans)

    def copy_disc_setup(self, index):
        if index <= 0:
            return
        _, source = self.disc_sources[index - 1]
        self.copy_plan.setCurrentIndex(0)
        self.load_plan_rows(source.get('discSetPlans') or [self.inherited_plan or {}])
        for slot, combo in self.slot_mains.items():
            combo.setCurrentIndex(combo.findData(source.get('teamSlotMains', {}).get(slot, '')))

    def load_plan_rows(self, plans):
        self.clear()
        self.primary = TeamSetRow(self, plans[0], primary=True)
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
            self.primary.two_button.setAccessibleName('主方案 两件套（可多选）')
            self.primary.effect_toggle.setAccessibleName('主方案 显示或收起套装效果')
        for index, row in enumerate(self.alternatives, 1):
            row.title.setText(f'备选 {index}')
            row.four_button.setAccessibleName(f'备选 {index} 四件套')
            row.two_button.setAccessibleName(f'备选 {index} 两件套（可多选）')
            row.reserve.setAccessibleName(f'备选 {index} 专门留盘')
            row.effect_toggle.setAccessibleName(f'备选 {index} 显示或收起套装效果')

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
