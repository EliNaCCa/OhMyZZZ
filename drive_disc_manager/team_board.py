"""The native team board: team cards in two columns and a member chooser beside the card being edited."""
from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, CheckBox, LineEdit, PrimaryPushButton, PushButton, ScrollArea,
                            SearchLineEdit, SimpleCardWidget, StrongBodyLabel, themeColor)

from .team_card import SLOT_ACTIONS, SLOT_LIMIT, NewTeamCard, TeamCard, draw_face, text_color

# Below this board width the cards stack in one column.
CARD_WIDTH = 300


def transparent(scroll, content, name):
    content.setObjectName(name)
    scroll.setFrameShape(ScrollArea.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setStyleSheet('QScrollArea{background: transparent; border: none}')
    content.setStyleSheet(f'#{name}{{background: transparent}}')
    scroll.setWidget(content)


class FaceButton(QAbstractButton):
    """Click the square portrait to field this member."""
    SIZE = 82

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
        self.setToolTip(f'设为出场 · {name}')
        self.set_state(False, False)

    def set_state(self, chosen, active):
        self.chosen, self.active = chosen, active
        self.setAccessibleName(f'设为出场 · {self.name}')
        self.setAccessibleDescription('当前出场' if active else ('已勾选候选' if chosen else '未勾选'))
        self.update()

    def sizeHint(self):
        return QSize(self.SIZE, self.SIZE)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        accent = themeColor()
        rect = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 6, 6)
        painter.save()
        painter.setClipPath(clip)
        draw_face(painter, rect, self.name, self.image)
        if self.underMouse() or self.isDown():
            painter.fillPath(clip, text_color(30 if self.isDown() else 18))
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.active or self.chosen:
            painter.setPen(QPen(accent, 3 if self.active else 1.5))
            painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 7, 7)
        if self.hasFocus():
            painter.setPen(QPen(accent, 1.2, Qt.PenStyle.DotLine))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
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
    """Click the portrait to field the member, or tick the checkbox to keep a candidate."""

    WIDTH = 98

    def __init__(self, name, image, activate, toggle, parent=None):
        super().__init__(parent)
        self.name = name
        self.setFixedWidth(self.WIDTH)
        box = QVBoxLayout(self)
        box.setContentsMargins(2, 2, 2, 2)
        box.setSpacing(2)
        self.portrait = FaceButton(name, image)
        self.portrait.clicked.connect(lambda _checked=False: activate(name))
        box.addWidget(self.portrait, 0, Qt.AlignmentFlag.AlignHCenter)
        self.check = CheckBox(name)
        label = self.check.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, self.WIDTH - 28)
        self.check.setText(label)
        self.check.setToolTip(name)
        self.check.setAccessibleName(f'候选 · {name}')
        self.check.setMinimumWidth(0)
        self.check.toggled.connect(lambda checked: toggle(name, checked))
        box.addWidget(self.check, 0, Qt.AlignmentFlag.AlignHCenter)

    def set_state(self, chosen, active, open_slot):
        with QSignalBlocker(self.check):
            self.check.setChecked(chosen)
        self.check.setEnabled(chosen or open_slot)
        self.portrait.set_state(chosen, active)


class TeamPicker(SimpleCardWidget):
    """Choose up to SLOT_LIMIT candidates for one position and which of them is fielded."""

    def __init__(self, apply, cancel, parent=None):
        super().__init__(parent)
        self.cancel = cancel
        self.allow_text = False
        self.owned = frozenset()
        self.names = []
        self.checked = []
        self.active = ''
        self.tiles = {}
        self.setAccessibleName('选择成员')
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 12)
        box.setSpacing(8)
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
        self.owned_only = CheckBox('筛选已有代理人')
        self.owned_only.toggled.connect(self.reflow)
        box.addWidget(self.owned_only)
        self.entry_row = QWidget()
        entry = QHBoxLayout(self.entry_row)
        entry.setContentsMargins(0, 0, 0, 0)
        self.entry = LineEdit()
        self.entry.setPlaceholderText('列表里没有时输入名称')
        self.entry.setAccessibleName('输入名称添加候选')
        self.entry.returnPressed.connect(self.add_entry)
        entry.addWidget(self.entry, 1)
        self.add_button = PushButton('添加并出场')
        self.add_button.clicked.connect(self.add_entry)
        entry.addWidget(self.add_button)
        self.clear_button = PushButton('不设出场')
        self.clear_button.setToolTip('保留勾选的候选，暂不设出场成员')
        self.clear_button.clicked.connect(lambda: self.activate(''))
        entry.addWidget(self.clear_button)
        box.addWidget(self.entry_row)
        self.scroll = ScrollArea()
        self.scroll.setMinimumHeight(160)
        self.options = QWidget()
        self.options.setAccessibleName('候选列表')
        self.flow = QGridLayout(self.options)
        self.flow.setSizeConstraint(QGridLayout.SizeConstraint.SetNoConstraint)
        self.flow.setContentsMargins(0, 0, 0, 0)
        self.flow.setHorizontalSpacing(8)
        self.flow.setVerticalSpacing(6)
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
        self.apply_button = PrimaryPushButton('应用')
        self.apply_button.clicked.connect(apply)
        self.cancel_button = PushButton('取消')
        self.cancel_button.clicked.connect(cancel)
        bar.addWidget(self.apply_button)
        bar.addWidget(self.cancel_button)
        bar.addStretch(1)
        box.addLayout(bar)

    def load(self, heading, options, selected, active, allow_text, owned):
        self.heading.setText(heading)
        self.allow_text = allow_text
        self.owned = owned
        self.owned_only.setVisible(not allow_text)
        self.hint.setText(f'勾选最多 {SLOT_LIMIT} 位候选，点头像选定出场成员。' +
                          ('也可以输入名称添加，或不设出场。' if allow_text else ''))
        images = {}
        for name, image in options:
            if name:
                images.setdefault(name, image)
        self.checked = [name for name in dict.fromkeys([active, *selected]) if name]
        self.active = active or ''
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
        tile = OptionTile(name, image, self.activate, self.toggle, self.options)
        self.tiles[name] = tile
        return tile

    def first_focus(self):
        """The widget keyboard focus starts on: the fielded member's portrait, else the search box."""
        tile = self.tiles.get(self.active)
        return tile.portrait if tile else self.search

    def filter(self, text):
        terms = text.casefold().split()
        gap = 8
        width = self.scroll.viewport().width() - 12
        columns = max(1, (width + gap) // (OptionTile.WIDTH + gap))
        if columns > 1:
            gap = (width - columns * OptionTile.WIDTH) // (columns - 1)
        self.flow.setHorizontalSpacing(gap)
        self.flow.setVerticalSpacing(min(gap, 16))
        owned_only = not self.allow_text and self.owned_only.isChecked()
        index = 0
        for name, tile in self.tiles.items():
            self.flow.removeWidget(tile)
            visible = (not owned_only or name in self.owned) and all(term in name.casefold() for term in terms)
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

    def toggle(self, name, checked):
        if checked and name not in self.checked:
            if len(self.checked) >= SLOT_LIMIT:
                self.refresh(f'最多 {SLOT_LIMIT} 位候选，先取消勾选一位。')
                return
            self.checked.append(name)
        elif not checked and name in self.checked:
            self.checked.remove(name)
            if name == self.active:
                self.active = ''
        self.refresh()

    def activate(self, name):
        if name and name not in self.checked:
            if len(self.checked) >= SLOT_LIMIT:
                self.refresh(f'已勾选 {SLOT_LIMIT} 位，先取消勾选一位再选 {name} 出场。')
                return
            self.checked.append(name)
        self.active = name
        self.refresh()

    def add_entry(self):
        name = self.entry.text().strip()
        if not name:
            return
        if name not in self.tiles:
            self.names.append(name)
            self.add_tile(name, None)
            self.filter(self.search.text())
        self.entry.clear()
        self.activate(name)
        if self.active == name:
            self.scroll.ensureWidgetVisible(self.tiles[name])

    def valid(self):
        return len(self.checked) <= SLOT_LIMIT and (self.active in self.checked if self.active else self.allow_text)

    def refresh(self, note=''):
        open_slot = len(self.checked) < SLOT_LIMIT
        for name, tile in self.tiles.items():
            tile.set_state(name in self.checked, name == self.active, open_slot)
        count = f'已选 {len(self.checked)}/{SLOT_LIMIT}'
        if len(self.checked) > SLOT_LIMIT:
            status = f'已勾选 {len(self.checked)} 位，最多 {SLOT_LIMIT} 位候选，请取消勾选 {len(self.checked) - SLOT_LIMIT} 位。'
        elif self.active:
            status = f'出场：{self.active} · {count}'
        elif self.allow_text:
            status = f'不设出场 · {count}'
        else:
            status = f'点头像选定出场成员 · {count}'
        self.status.setText('　'.join(filter(None, (note, status))))
        self.apply_button.setEnabled(self.valid())
        self.clear_button.setEnabled(bool(self.active))

    def result(self):
        """(active, selected): the fielded name ('' when none) and the candidates with it first, in option order."""
        rest = [name for name in self.names if name in self.checked and name != self.active]
        return self.active, [self.active, *rest] if self.active else rest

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

    def __init__(self, select, choose, create, parent=None):
        super().__init__(parent)
        self.on_select, self.on_choose, self.on_create = select, choose, create
        self.cards = []
        self.new_card = None
        self.selected = -1
        self.editing = None
        self.accept = None
        self.columns = 2
        self.setAccessibleName('配队库')
        self.box = QHBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(12)
        self.scroll = ScrollArea()
        self.content = QWidget()
        self.grid = QGridLayout(self.content)
        self.grid.setContentsMargins(2, 2, 2, 2)
        self.grid.setSpacing(8)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        transparent(self.scroll, self.content, 'teamBoardCards')
        self.box.addWidget(self.scroll, 1)
        self.picker = TeamPicker(self.apply, self.close_picker)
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
        self.cards = [TeamCard(card, lambda row=row: self.on_select(row),
                               lambda slot, row=row: self.on_choose(row, slot), self.content)
                      for row, card in enumerate(cards)]
        self.new_card = NewTeamCard(self.on_create, self.content) if show_new else None
        self.arrange()
        self.select_row(selected)
        if refocus and refocus[0] < len(self.cards):
            self.cards[refocus[0]].slots[refocus[1]].setFocus()

    def select_row(self, row):
        self.selected = row if 0 <= row < len(self.cards) else -1
        for index, card in enumerate(self.cards):
            card.set_selected(index == self.selected)
        self.reveal()

    def open_picker(self, row, slot, options, selected, active, accept, *, allow_text=False, owned=frozenset()):
        """Choose members for `slot` of card `row` from `options` ((name, image) pairs), starting from the
        `selected` candidates and the `active` one. Apply calls accept(active, selected) — selected has active
        first — and closes the chooser when it returns true. Without `allow_text` an active member is required;
        with it a name can be typed in and the active one left blank."""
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
        self.picker.load(f"{SLOT_ACTIONS[slot]}{' · ' + title if title else ''}", options, selected, active, allow_text, owned)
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

    def apply(self):
        if self.editing is None or not self.picker.valid():
            return
        active, selected = self.picker.result()
        if self.accept(active, selected):
            self.close_picker()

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
