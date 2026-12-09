"""The native team board: team cards in two columns and a member chooser beside the card being edited."""
from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QGridLayout, QHBoxLayout, QSizePolicy,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CheckBox, FluentIcon, LineEdit, PrimaryPushButton, PushButton, ScrollArea,
                            SearchLineEdit, SimpleCardWidget, StrongBodyLabel, TransparentToggleToolButton, themeColor)

from .team_card import PORTRAIT_RADIUS, SLOT_ACTIONS, SLOT_LIMIT, NewTeamCard, TeamCard, draw_face, text_color

# Below this board width the cards stack in one column.
CARD_WIDTH = 300

# Official agent professions; empty string is the unfiltered tab.
PROFESSION_TABS = (
    ('', '全部职业', FluentIcon.APPLICATION),
    ('强攻', '强攻', FluentIcon.ASTERISK),
    ('击破', '击破', FluentIcon.CUT),
    ('异常', '异常', FluentIcon.LEAF),
    ('支援', '支援', FluentIcon.HEART),
    ('防护', '防护', FluentIcon.FINGERPRINT),
    ('命破', '命破', FluentIcon.ZOOM),
    ('锋御', '锋御', FluentIcon.FLAG),
)


def transparent(scroll, content, name):
    content.setObjectName(name)
    scroll.setFrameShape(ScrollArea.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setStyleSheet('QScrollArea{background: transparent; border: none}')
    content.setStyleSheet(f'#{name}{{background: transparent}}')
    scroll.setWidget(content)


class FaceButton(QAbstractButton):
    """Click the square portrait to add or remove this candidate."""
    SIZE = 72

    def __init__(self, name, image, parent=None):
        super().__init__(parent)
        self.name = name
        self.image = image
        self.chosen = False
        self.active = False
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(f'选择候选 · {name}')
        self.set_state(False, False)

    def set_state(self, chosen, active):
        self.chosen, self.active = chosen, active
        self.setAccessibleName(f'选择候选 · {self.name}')
        self.setAccessibleDescription('当前出场' if active else ('已选候选' if chosen else '未选候选'))
        self.update()

    def sizeHint(self):
        return QSize(self.SIZE, self.SIZE)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        accent = themeColor()
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        clip = QPainterPath()
        clip.addRoundedRect(rect, PORTRAIT_RADIUS, PORTRAIT_RADIUS)
        painter.save()
        painter.setClipPath(clip)
        draw_face(painter, rect, self.name, self.image)
        if self.underMouse() or self.isDown():
            painter.fillPath(clip, text_color(30 if self.isDown() else 18))
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.active or self.chosen:
            painter.setPen(QPen(accent, 3 if self.active else 1.5))
            painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), PORTRAIT_RADIUS + 1, PORTRAIT_RADIUS + 1)
        if self.hasFocus():
            painter.setPen(QPen(accent, 1.2, Qt.PenStyle.DotLine))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1),
                                    PORTRAIT_RADIUS + 2, PORTRAIT_RADIUS + 2)
        if self.active:
            font = QFont(self.font())
            font.setPixelSize(10)
            font.setBold(True)
            painter.setFont(font)
            pill = QRectF(rect.center().x() - 16, rect.bottom() - 13, 32, 15)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(pill, 7.5, 7.5)
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, '出场')

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()


class OptionTile(QWidget):
    """A compact, clickable candidate portrait with its name below."""

    WIDTH = 82

    def __init__(self, name, image, toggle, parent=None):
        super().__init__(parent)
        self.name = name
        self.setFixedWidth(self.WIDTH)
        box = QVBoxLayout(self)
        box.setContentsMargins(1, 1, 1, 1)
        box.setSpacing(2)
        self.portrait = FaceButton(name, image)
        self.portrait.clicked.connect(lambda _checked=False: toggle(name))
        box.addWidget(self.portrait, 0, Qt.AlignmentFlag.AlignHCenter)
        self.label = BodyLabel(name)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setText(self.label.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, self.WIDTH))
        self.label.setToolTip(name)
        box.addWidget(self.label)

    def set_state(self, chosen, active):
        self.portrait.set_state(chosen, active)


class TeamPicker(SimpleCardWidget):
    """Choose up to SLOT_LIMIT candidates in click order; the first candidate is fielded."""

    def __init__(self, change, cancel, parent=None):
        super().__init__(parent)
        self.change = change
        self.cancel = cancel
        self.allow_text = False
        self.owned = frozenset()
        self.fielded = frozenset()
        self.professions = {}
        self.profession = ''
        self.legacy_overflow = False
        self.names = []
        self.checked = []
        self.tiles = {}
        self.setAccessibleName('选择成员')
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 10)
        box.setSpacing(6)
        self.heading = StrongBodyLabel()
        self.heading.setWordWrap(True)
        box.addWidget(self.heading)
        self.hint = BodyLabel()
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText('搜索名称')
        self.search.setAccessibleName('搜索候选')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        box.addWidget(self.search)
        self.profession_row = QWidget()
        self.profession_row.setAccessibleName('职业筛选')
        professions = QHBoxLayout(self.profession_row)
        professions.setContentsMargins(0, 0, 0, 0)
        professions.setSpacing(2)
        self.profession_group = QButtonGroup(self.profession_row)
        self.profession_group.setExclusive(True)
        self.profession_buttons = {}
        for profession, label, icon in PROFESSION_TABS:
            button = TransparentToggleToolButton(icon, self.profession_row)
            button.setProperty('profession', profession)
            button.setFixedSize(28, 28)
            button.setToolTip(label)
            button.setAccessibleName(f'职业筛选 · {label}')
            button.setAccessibleDescription('单选职业筛选，与搜索、已有和已上场筛选同时生效')
            self.profession_group.addButton(button)
            self.profession_buttons[profession] = button
            professions.addWidget(button)
        self.profession_buttons[''].setChecked(True)
        self.profession_group.buttonClicked.connect(self.select_profession)
        professions.addStretch(1)
        box.addWidget(self.profession_row)
        filters = QHBoxLayout()
        filters.setContentsMargins(0, 0, 0, 0)
        filters.setSpacing(8)
        self.owned_only = CheckBox('筛选已有代理人')
        self.owned_only.toggled.connect(self.reflow)
        filters.addWidget(self.owned_only)
        self.fielded_only = CheckBox('已上场角色')
        self.fielded_only.toggled.connect(self.reflow)
        filters.addWidget(self.fielded_only)
        filters.addStretch(1)
        box.addLayout(filters)
        self.entry_row = QWidget()
        entry = QHBoxLayout(self.entry_row)
        entry.setContentsMargins(0, 0, 0, 0)
        self.entry = LineEdit()
        self.entry.setPlaceholderText('列表里没有时输入名称')
        self.entry.setAccessibleName('输入名称添加候选')
        self.entry.returnPressed.connect(self.add_entry)
        entry.addWidget(self.entry, 1)
        self.add_button = PushButton('添加候选')
        self.add_button.clicked.connect(self.add_entry)
        entry.addWidget(self.add_button)
        self.clear_button = PushButton('清空候选')
        self.clear_button.setToolTip('移除全部候选，不设出场成员')
        self.clear_button.clicked.connect(self.clear_candidates)
        entry.addWidget(self.clear_button)
        box.addWidget(self.entry_row)
        self.scroll = ScrollArea()
        self.scroll.setMinimumHeight(144)
        self.options = QWidget()
        self.options.setAccessibleName('候选列表')
        self.flow = QGridLayout(self.options)
        self.flow.setSizeConstraint(QGridLayout.SizeConstraint.SetNoConstraint)
        self.flow.setContentsMargins(0, 0, 0, 0)
        self.flow.setHorizontalSpacing(6)
        self.flow.setVerticalSpacing(4)
        self.flow.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        transparent(self.scroll, self.options, 'teamPickerOptions')
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().installEventFilter(self)
        box.addWidget(self.scroll, 1)
        self.empty = BodyLabel('没有符合条件的候选')
        self.empty.hide()
        box.addWidget(self.empty)
        self.status = BodyLabel()
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        bar = QHBoxLayout()
        self.done_button = PrimaryPushButton('完成')
        self.done_button.setToolTip('关闭选择面板')
        self.done_button.clicked.connect(cancel)
        bar.addWidget(self.done_button)
        bar.addStretch(1)
        box.addLayout(bar)

    @property
    def active(self):
        return self.checked[0] if self.checked else ''

    def load(self, heading, options, selected, active, allow_text, owned, fielded, professions=None):
        self.heading.setText(heading)
        self.allow_text = allow_text
        self.owned = owned
        self.fielded = fielded
        self.professions = dict(professions or {})
        self.profession = ''
        with QSignalBlocker(self.profession_group):
            self.profession_buttons[''].setChecked(True)
        self.profession_row.setVisible(not allow_text and bool(self.professions))
        self.owned_only.setVisible(not allow_text)
        self.fielded_only.setVisible(not allow_text)
        self.hint.setText(f'点头像选择最多 {SLOT_LIMIT} 位候选，按选择顺序排列，第一位出场。' +
                          ('也可以输入名称添加，或清空候选。' if allow_text else ''))
        images = {}
        for name, image in options:
            if name:
                images.setdefault(name, image)
        self.checked = [name for name in dict.fromkeys([active, *selected]) if name]
        self.legacy_overflow = len(self.checked) > SLOT_LIMIT
        for name in self.checked:
            images.setdefault(name, None)
        self.names = list(images)
        for tile in self.tiles.values():
            self.flow.removeWidget(tile)
            tile.hide()
            tile.deleteLater()
        self.tiles = {}
        for name, image in images.items():
            self.add_tile(name, image)
        with QSignalBlocker(self.search):
            self.search.clear()
        self.entry.clear()
        self.entry_row.setVisible(allow_text)
        self.filter('')
        self.refresh()

    def add_tile(self, name, image):
        tile = OptionTile(name, image, self.toggle, self.options)
        self.tiles[name] = tile
        return tile

    def first_focus(self):
        """The widget keyboard focus starts on: the fielded member's portrait, else the search box."""
        tile = self.tiles.get(self.active)
        return tile.portrait if tile else self.search

    def select_profession(self, button):
        self.profession = button.property('profession')
        self.reflow()

    def set_fielded(self, names):
        self.fielded = frozenset(names)
        self.reflow()

    def filter(self, text):
        terms = text.casefold().split()
        gap = 6
        width = self.scroll.viewport().width() - 12
        columns = max(1, (width + gap) // (OptionTile.WIDTH + gap))
        self.flow.setHorizontalSpacing(gap)
        self.flow.setVerticalSpacing(gap)
        owned_only = not self.allow_text and self.owned_only.isChecked()
        fielded_only = not self.allow_text and self.fielded_only.isChecked()
        index = 0
        for name, tile in self.tiles.items():
            self.flow.removeWidget(tile)
            visible = ((not owned_only or name in self.owned) and
                       (not fielded_only or name in self.fielded) and
                       (not self.profession or self.professions.get(name) == self.profession) and
                       all(term in name.casefold() for term in terms))
            tile.setVisible(visible)
            if visible:
                self.flow.addWidget(tile, index // columns, index % columns)
                index += 1
        self.flow.invalidate()
        self.options.setMinimumHeight(self.flow.sizeHint().height())
        self.empty.setVisible(index == 0)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.scroll.viewport():
            QTimer.singleShot(0, self, self.reflow)
        return super().eventFilter(watched, event)

    def reflow(self):
        self.filter(self.search.text())

    def toggle(self, name):
        if name in self.checked:
            self.checked.remove(name)
        elif len(self.checked) >= SLOT_LIMIT:
            self.refresh(f'最多 {SLOT_LIMIT} 位候选，先取消一位。')
            return
        else:
            self.checked.append(name)
        self.refresh()
        self.notify_change()

    def notify_change(self):
        if len(self.checked) <= SLOT_LIMIT or self.legacy_overflow:
            self.change()

    def clear_candidates(self):
        self.checked.clear()
        self.refresh()
        self.notify_change()

    def add_entry(self):
        name = self.entry.text().strip()
        if not name:
            return
        if name not in self.tiles:
            self.names.append(name)
            self.add_tile(name, None)
            self.filter(self.search.text())
        self.entry.clear()
        if name not in self.checked:
            self.toggle(name)
        if name in self.checked:
            self.scroll.ensureWidgetVisible(self.tiles[name])

    def refresh(self, note=''):
        for name, tile in self.tiles.items():
            tile.set_state(name in self.checked, name == self.active)
        count = f'已选 {len(self.checked)}/{SLOT_LIMIT}'
        if len(self.checked) > SLOT_LIMIT:
            status = f'已选 {len(self.checked)} 位，最多 {SLOT_LIMIT} 位候选，请取消 {len(self.checked) - SLOT_LIMIT} 位。'
        elif self.active:
            status = f'出场：{self.active} · {count}'
        elif self.allow_text:
            status = f'不设出场 · {count}'
        else:
            status = f'点头像选定出场成员 · {count}'
        self.status.setText('　'.join(filter(None, (note, status))))
        self.clear_button.setEnabled(bool(self.checked))

    def result(self):
        """(active, selected): the first candidate is fielded; candidates retain click order."""
        return self.active, list(self.checked)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return
        super().keyPressEvent(event)


class TeamBoard(QWidget):
    """Team cards in two columns, a new-team card last. Choosing members for one card moves the cards into its
    column and opens the chooser in the other.

    select(row) runs when a card is clicked, choose(row, slot) when one of its tiles is (slot 3 is the bangboo),
    create(slot) for a position in the new-team card. The board never selects on its own."""

    def __init__(self, select, choose, create, parent=None, *, move, link, rename=None):
        super().__init__(parent)
        self.on_select, self.on_choose, self.on_create = select, choose, create
        self.on_move, self.on_link, self.on_rename = move, link, rename
        self.cards = []
        self.new_card = None
        self.selected = -1
        self.editing = None
        self.accept = None
        self.columns = 2
        self.setAccessibleName('配队库')
        self.box = QHBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(8)
        self.scroll = ScrollArea()
        self.content = QWidget()
        self.grid = QGridLayout(self.content)
        self.grid.setContentsMargins(2, 2, 2, 2)
        self.grid.setSpacing(6)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        transparent(self.scroll, self.content, 'teamBoardCards')
        self.box.addWidget(self.scroll, 1)
        self.picker = TeamPicker(self.picker_changed, self.close_picker)
        self.picker.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.picker.hide()
        self.box.addWidget(self.picker, 1)

    def populate(self, cards, selected=-1, *, show_new=True):
        """Show `cards` (dicts with title, slots and optional statuses/current_statuses) and select row `selected`.
        Closes the chooser."""
        focus = QApplication.focusWidget()
        refocus = self.editing if self.editing and focus is not None and self.picker.isAncestorOf(focus) else None
        self.close_picker()
        for widget in [*self.cards, self.new_card]:
            if widget is not None:
                self.grid.removeWidget(widget)
                widget.hide()
                widget.deleteLater()
        self.cards = [self.make_card(row, card) for row, card in enumerate(cards)]
        self.new_card = NewTeamCard(self.on_create, self.content) if show_new else None
        self.arrange()
        self.select_row(selected)
        if refocus and refocus[0] < len(self.cards):
            self.cards[refocus[0]].slots[refocus[1]].setFocus()

    def make_card(self, row, card):
        rename = None if self.on_rename is None else lambda: self.on_rename(row)
        return TeamCard(card, lambda: self.on_select(row),
                        lambda slot: self.on_choose(row, slot), self.content,
                        move=lambda *cells: self.on_move(row, *cells),
                        link=lambda: self.on_link(row), rename=rename)

    def update_card(self, row, card):
        """Replace one card without closing or moving the picker; picker focus and scroll stay untouched."""
        if not 0 <= row < len(self.cards):
            raise IndexError(row)
        focus = QApplication.focusWidget()
        focused_slot = next((slot for slot, tile in enumerate(self.cards[row].slots) if tile is focus), None)
        old = self.cards[row]
        self.grid.removeWidget(old)
        old.hide()
        old.deleteLater()
        new = self.make_card(row, card)
        self.cards[row] = new
        self.grid.addWidget(new, row // self.columns, row % self.columns)
        new.set_selected(row == self.selected)
        if self.editing is not None and self.editing[0] == row:
            new.set_editing(self.editing[1])
        if focused_slot is not None:
            new.slots[focused_slot].setFocus()

    def select_row(self, row):
        self.selected = row if 0 <= row < len(self.cards) else -1
        for index, card in enumerate(self.cards):
            card.set_selected(index == self.selected)
        self.reveal()

    def open_picker(self, row, slot, options, selected, active, accept, *, allow_text=False, owned=(), fielded=(),
                    professions=None):
        """Choose members for `slot` of card `row` from `options` ((name, image) pairs), starting from the
        `selected` candidates and the `active` one. Every applicable change calls accept(active, selected) —
        selected has active first — without closing the chooser. `professions` maps display names to official
        Chinese professions; with `allow_text` a name can be typed in and profession filtering is hidden."""
        if not 0 <= row < len(self.cards):
            raise IndexError(row)
        if self.editing and self.editing[0] < len(self.cards):
            self.cards[self.editing[0]].set_editing(None)
        column = row % self.fitting_columns()
        self.editing = (row, slot)
        self.accept = accept
        self.cards[row].set_editing(slot)
        self.box.removeWidget(self.picker)
        self.box.insertWidget(1 if column == 0 else 0, self.picker, 1)
        title = self.cards[row].title.text()
        self.picker.load(f"{SLOT_ACTIONS[slot]}{' · ' + title if title else ''}", options, selected, active,
                         allow_text, owned, fielded, professions)
        self.picker.show()
        self.arrange()
        self.reveal()
        self.picker.first_focus().setFocus()

    def close_picker(self):
        if self.editing is None:
            return
        row, slot = self.editing
        focus = QApplication.focusWidget()
        had_focus = focus is not None and self.picker.isAncestorOf(focus)
        self.editing = None
        self.accept = None
        self.picker.hide()
        if row < len(self.cards):
            self.cards[row].set_editing(None)
            if had_focus:
                self.cards[row].slots[slot].setFocus()
        self.arrange()

    def picker_changed(self):
        if self.editing is None:
            return
        active, selected = self.picker.result()
        self.accept(active, selected)

    def picker_column(self):
        """0 or 1 for the side the chooser is on, None when it is closed."""
        return None if self.editing is None else self.box.indexOf(self.picker)

    def fitting_columns(self):
        """Card columns at the board's width when the chooser is closed."""
        return 1 if self.width() < 2 * CARD_WIDTH + self.grid.spacing() else 2

    def arrange(self):
        columns = 1 if self.editing is not None else self.fitting_columns()
        self.columns = columns
        widgets = [*self.cards, self.new_card] if self.new_card is not None else self.cards
        for widget in widgets:
            self.grid.removeWidget(widget)
        for index, widget in enumerate(widgets):
            self.grid.addWidget(widget, index // columns, index % columns)
        for column in range(2):
            self.grid.setColumnStretch(column, 1 if column < columns else 0)

    def reveal(self):
        QTimer.singleShot(0, self, self.scroll_to_current)

    def scroll_to_current(self):
        row = self.editing[0] if self.editing else self.selected
        if 0 <= row < len(self.cards):
            self.scroll.ensureWidgetVisible(self.cards[row], 0, 8)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.editing is None and self.fitting_columns() != self.columns:
            self.arrange()
