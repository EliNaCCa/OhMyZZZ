"""Team cards on the native team board: three agents as portrait tiles."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QApplication, QHBoxLayout, QSizePolicy, QToolButton, QVBoxLayout, QWidget
from qfluentwidgets import CardWidget, FluentIcon, StrongBodyLabel, TransparentToggleToolButton, TransparentToolButton, isDarkTheme, themeColor

# A slot shows its active member and at most three more candidates; older saves may hold more.
SLOT_LIMIT = 4
# Corner radius of every portrait tile, its outlines and the dragged portrait.
PORTRAIT_RADIUS = 6
# Core passive extra ability of the team's fielded agents.
STATUS_TEXT = {'active': '当前阵容触发额外能力', 'inactive': '当前阵容未触发额外能力',
               'mixed': '更换候选会影响额外能力', 'unknown': '缺少额外能力规则'}
SLOT_ACTIONS = ('更换位置 1 的代理人', '更换位置 2 的代理人', '更换位置 3 的代理人')
LINK_TEXT = '二、三号位按候选顺序配对，拖动一边时另一边一起换'

_pixmaps = {}


def pixmap(image):
    """The portrait at `image` (a path), loaded once per process; None when there is none or it does not load."""
    if not image:
        return None
    key = str(image)
    if key not in _pixmaps:
        loaded = QPixmap(key)
        _pixmaps[key] = None if loaded.isNull() else loaded
    return _pixmaps[key]


def text_color(alpha=255):
    return QColor(255, 255, 255, alpha) if isDarkTheme() else QColor(0, 0, 0, alpha)


def draw_face(painter, target, name, image):
    """Fill `target` with the portrait cropped to cover it, or the name's first character when there is no portrait."""
    face = pixmap(image)
    if face is None:
        painter.fillRect(target, QColor(255, 255, 255, 24) if isDarkTheme() else QColor(0, 0, 0, 14))
        font = QFont(painter.font())
        font.setPixelSize(max(10, int(min(target.width(), target.height()) * 0.42)))
        font.setBold(True)
        painter.save()
        painter.setFont(font)
        painter.setPen(text_color(170))
        painter.drawText(target, Qt.AlignmentFlag.AlignCenter, (name or '?')[:1])
        painter.restore()
        return
    scale = max(target.width() / face.width(), target.height() / face.height())
    width, height = target.width() / scale, target.height() / scale
    painter.drawPixmap(target, face, QRectF((face.width() - width) / 2, (face.height() - height) / 2, width, height))


def face_cells(rect, count):
    """Fill the tile with one portrait, stacked rows for two or three, or a 2×2 grid."""
    if count == 4:
        w, h = rect.width() / 2, rect.height() / 2
        return [QRectF(rect.left() + w * (i % 2), rect.top() + h * (i // 2), w, h) for i in range(4)]
    h = rect.height() / max(1, count)
    return [QRectF(rect.left(), rect.top() + h * i, rect.width(), h) for i in range(max(1, count))]


def status_color(status):
    if status == 'active':
        return QColor('#6ccb5f') if isDarkTheme() else QColor('#0f7b0f')
    return QColor(150, 150, 150)


def draw_status(painter, center, radius, status, current):
    """A face badge: smiling when the extra ability triggers, flat when it does not, '?' without a rule.
    'mixed' draws the current team's face inside an amber ring."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    shown = current if status == 'mixed' else status
    color = status_color(shown)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(32, 32, 32) if isDarkTheme() else QColor(255, 255, 255))
    painter.drawEllipse(center, radius + 1.5, radius + 1.5)
    ring = QColor('#f7a600') if status == 'mixed' else color
    painter.setPen(QPen(ring, 1.6))
    painter.setBrush(color if shown == 'active' else Qt.BrushStyle.NoBrush)
    painter.drawEllipse(center, radius, radius)
    ink = QColor(255, 255, 255) if shown == 'active' else color
    if shown in ('active', 'inactive'):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        eye = radius * 0.32
        for side in (-1, 1):
            painter.drawEllipse(QPointF(center.x() + side * eye, center.y() - radius * 0.22), radius * 0.13, radius * 0.13)
        painter.setPen(QPen(ink, max(1.0, radius * 0.16), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        mouth = QRectF(center.x() - radius * 0.45, center.y() - radius * 0.3, radius * 0.9, radius * 0.9)
        if shown == 'active':
            painter.drawArc(mouth, 200 * 16, 140 * 16)
        else:
            y = center.y() + radius * 0.35
            painter.drawLine(QPointF(center.x() - radius * 0.38, y), QPointF(center.x() + radius * 0.38, y))
    else:
        font = QFont(painter.font())
        font.setPixelSize(max(8, int(radius * 1.4)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(ink)
        painter.drawText(QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2),
                         Qt.AlignmentFlag.AlignCenter, '?')
    painter.restore()


def status_text(status, current=''):
    if status == 'mixed' and current in STATUS_TEXT and current != 'mixed':
        return f"{STATUS_TEXT['mixed']} · 当前：{STATUS_TEXT[current]}"
    return STATUS_TEXT.get(status, '')


class StatusBadge(QWidget):
    """The team's extra-ability face in the card heading; its tooltip lists each fielded agent."""
    RADIUS = 7

    def __init__(self, status, current, tip, parent=None):
        super().__init__(parent)
        self.status = status if status in STATUS_TEXT else ''
        self.current = current if current in STATUS_TEXT else ''
        text = tip or status_text(self.status, self.current)
        self.setFixedSize(2 * self.RADIUS + 6, 2 * self.RADIUS + 6)
        self.setToolTip(text)
        self.setAccessibleName('额外能力')
        self.setAccessibleDescription(text.replace('\n', '；'))
        self.setVisible(bool(self.status))

    def paintEvent(self, _event):
        draw_status(QPainter(self), QRectF(self.rect()).center(), self.RADIUS, self.status, self.current)


class SlotTile(QAbstractButton):
    """One position on a team card: the active member first, candidates split beside it, the name underneath.
    With a `host` card a portrait can be dragged onto another one of the card."""
    LABEL = 16

    def __init__(self, index, members, parent=None, *, host=None):
        super().__init__(parent)
        self.index = index
        self.members = list(members)
        self.has_active = bool(self.members)
        self.host = host
        self.editing = False
        self.press = None
        self.dragging = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(44, 90 + self.LABEL)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        names = [name for name, _ in self.members]
        active = names[0] if self.has_active else '未选择代理人'
        self.setText(active)
        extra = len(names) - SLOT_LIMIT
        tip = [f'{SLOT_ACTIONS[index]} · {active}']
        candidates = names[1:] if self.has_active else names
        if candidates:
            tip.append('候选：' + '、'.join(candidates))
        if extra > 0:
            tip.append(f'另有 {extra} 位候选未显示')
        if host is not None and self.members:
            tip.append('拖动头像可换位置或调整候选顺序')
        self.setToolTip('\n'.join(tip))
        self.setAccessibleName(tip[0])
        self.setAccessibleDescription('；'.join(tip[1:]))

    def overflow(self):
        return max(0, len(self.members) - SLOT_LIMIT)

    def sizeHint(self):
        return QSize(90, 90 + self.LABEL)

    def set_editing(self, editing):
        self.editing = editing
        self.update()

    def face_rect(self):
        side = min(self.width(), self.height() - self.LABEL)
        return QRectF((self.width() - side) / 2, 0, side, side)

    def cells(self):
        return face_cells(self.face_rect(), len(self.members[:SLOT_LIMIT]))

    def cell_at(self, pos):
        """The shown member under `pos` (tile coordinates), clamped into the portrait; 0 for an empty slot."""
        rect = self.face_rect()
        point = QPointF(min(max(pos.x(), rect.left()), rect.right() - 0.5),
                        min(max(pos.y(), rect.top()), rect.bottom() - 0.5))
        return next((i for i, cell in enumerate(self.cells()) if cell.contains(point)), 0)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        pos = event.position()
        draggable = self.host is not None and self.members and event.button() == Qt.MouseButton.LeftButton
        self.press = (pos, self.cell_at(pos)) if draggable and self.face_rect().contains(pos) else None

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self.press and not self.dragging and event.buttons() & Qt.MouseButton.LeftButton and \
                (pos - self.press[0]).manhattanLength() >= QApplication.startDragDistance():
            self.dragging = True
            self.setDown(False)
            self.host.drag_start(self, self.press[1])
        if self.dragging:
            self.host.drag_move(self.mapTo(self.host, pos.toPoint()))
            return
        super().mouseMoveEvent(event)

    def end_drag(self, pos):
        """Finish a drag at `pos` (tile coordinates), or cancel it when `pos` is None."""
        self.press = None
        if not self.dragging:
            return False
        self.dragging = False
        self.host.drag_finish(None if pos is None else self.mapTo(self.host, pos.toPoint()))
        return True

    def mouseReleaseEvent(self, event):
        if self.end_drag(event.position()):
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.end_drag(None):
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        self.end_drag(None)
        super().focusOutEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        accent = themeColor()
        rect = self.face_rect()
        clip = QPainterPath()
        clip.addRoundedRect(rect, PORTRAIT_RADIUS, PORTRAIT_RADIUS)
        shown = self.members[:SLOT_LIMIT]
        if self.underMouse() or self.isDown():
            painter.fillPath(clip, text_color(14 if self.isDown() else 9))
        if shown:
            painter.save()
            painter.setClipPath(clip)
            cells = face_cells(rect, len(shown))
            for cell, (name, image) in zip(cells, shown):
                draw_face(painter, cell, name, image)
            if len(shown) > 1:
                painter.setPen(QPen(QColor(32, 32, 32) if isDarkTheme() else QColor(255, 255, 255), 1.5))
                if len(shown) < 4:
                    for cell in cells[1:]:
                        painter.drawLine(cell.topLeft(), cell.topRight())
                else:
                    painter.drawLine(QPointF(rect.left(), rect.center().y()), QPointF(rect.right(), rect.center().y()))
                    painter.drawLine(QPointF(rect.center().x(), rect.top()), QPointF(rect.center().x(), rect.bottom()))
                if self.has_active:
                    active = cells[0].adjusted(1, 1, -1, -1)
                    painter.setPen(QPen(accent, 2))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRoundedRect(active, PORTRAIT_RADIUS - 2, PORTRAIT_RADIUS - 2)
                    painter.fillRect(QRectF(active.left(), active.bottom() - 3, active.width(), 3), accent)
            painter.restore()
        else:
            painter.setPen(QPen(text_color(90), 1.2, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), PORTRAIT_RADIUS - 1, PORTRAIT_RADIUS - 1)
            icon = rect.width() * 0.36
            FluentIcon.ADD.render(
                painter, QRectF(rect.center().x() - icon / 2, rect.center().y() - icon / 2, icon, icon).toRect())
        if self.overflow():
            badge = f'+{self.overflow()}'
            font = QFont(self.font())
            font.setPixelSize(11)
            font.setBold(True)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(badge) + 8
            pill = QRectF(rect.right() - width - 2, rect.bottom() - 18, width, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 170))
            painter.drawRoundedRect(pill, 8, 8)
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, badge)
        if self.editing or self.hasFocus():
            painter.setPen(QPen(accent, 2.5 if self.editing else 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, PORTRAIT_RADIUS, PORTRAIT_RADIUS)
        label = QRectF(0, rect.bottom() + 1, self.width(), self.height() - rect.bottom() - 1)
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setBold(self.editing)
        painter.setFont(font)
        painter.setPen(text_color(230 if self.members else 140))
        text = self.text() + (f' +{self.overflow()}' if self.overflow() else '')
        painter.drawText(label, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))


class DragLayer(QWidget):
    """Drawn over a team card while a portrait is dragged: the dimmed source, the drop target and the portrait."""
    GHOST = 36

    def __init__(self, card):
        super().__init__(card)
        self.card = card
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def cell(self, slot, index):
        tile = self.card.slots[slot]
        cells = tile.cells() if tile.members else [tile.face_rect()]
        return cells[min(index, len(cells) - 1)].translated(QPointF(tile.pos()))

    def paintEvent(self, _event):
        card = self.card
        if card.dragging is None:
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        slot, index = card.dragging
        painter.fillRect(self.cell(slot, index), QColor(0, 0, 0, 110))
        if card.drop_target is not None and card.accepts(slot, index, *card.drop_target):
            accent = themeColor()
            fill = QColor(accent)
            fill.setAlpha(50)
            painter.setBrush(fill)
            painter.setPen(QPen(accent, 2))
            painter.drawRoundedRect(self.cell(*card.drop_target).adjusted(1, 1, -1, -1), PORTRAIT_RADIUS, PORTRAIT_RADIUS)
        if card.pointer is not None:
            name, image = card.slots[slot].members[index]
            ghost = QRectF(card.pointer.x() - self.GHOST / 2, card.pointer.y() - self.GHOST / 2, self.GHOST, self.GHOST)
            clip = QPainterPath()
            clip.addRoundedRect(ghost, PORTRAIT_RADIUS, PORTRAIT_RADIUS)
            painter.save()
            painter.setOpacity(0.85)
            painter.setClipPath(clip)
            draw_face(painter, ghost, name, image)
            painter.restore()
            painter.setPen(QPen(themeColor(), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(ghost, PORTRAIT_RADIUS, PORTRAIT_RADIUS)


class ActionCard(CardWidget):
    """A card that runs `action` when clicked or when Enter/Space is pressed while it has focus."""

    def __init__(self, action, parent=None):
        super().__init__(parent)
        self.action = action
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(action)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.action()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()


class TeamCard(ActionCard):
    """A team in the library: its name, link toggle and extra-ability face over three agent tiles.

    `card` holds title, slots ((name, image) lists, active first), and optionally status,
    current_status, status_tip and linked. select() runs when the card is clicked, choose(slot) when a tile is.
    With `move`, dragging a portrait onto another one of the card (or onto an empty slot) calls
    move(source_slot, source_index, target_slot, target_index).
    With `link`, the heading shows the slot 2/3 link toggle and link() runs when it is clicked.
    With `delete`, the heading shows a delete button that runs delete() when clicked."""

    class SuitButton(QToolButton):
        def __init__(self, count, name, image, parent):
            super().__init__(parent)
            self.count = count
            self.setText(name if count else '选套装')
            fallback = FluentIcon.ALBUM if count else FluentIcon.ADD
            self.setIcon(QIcon(str(image)) if image else fallback.icon())
            self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            self.setIconSize(QSize(24, 24))
            self.setFixedHeight(52)
            self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.setAutoRaise(True)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        def paintEvent(self, _event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.underMouse() or self.isDown() or self.hasFocus():
                painter.setPen(QPen(themeColor()) if self.hasFocus() else Qt.PenStyle.NoPen)
                painter.setBrush(text_color(20 if self.isDown() else 10))
                painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), PORTRAIT_RADIUS, PORTRAIT_RADIUS)
            self.icon().paint(painter, (QRectF(self.width() / 2 - 12, 1, 24, 24)).toRect())
            painter.setPen(text_color())
            flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWrapAnywhere
            painter.drawText(QRectF(1, 26, self.width() - 2, self.height() - 26), int(flags), self.text())
            if self.count is not None:
                badge = QRectF(self.width() / 2 + 5, 1, 12, 12)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor('#30343b'))
                painter.drawRoundedRect(badge, 4, 4)
                font = painter.font()
                font.setPixelSize(9)
                painter.setFont(font)
                painter.setPen(QColor('white'))
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(self.count))

    def __init__(self, card, select, choose, parent=None, *, move=None, link=None, rename=None, delete=None, equip=None):
        super().__init__(select, parent)
        self.selected = False
        self.editing = None
        self.move = move
        self.dragging = None
        self.drop_target = None
        self.pointer = None
        box = QVBoxLayout(self)
        box.setContentsMargins(6, 4, 6, 6)
        box.setSpacing(2)
        heading = QHBoxLayout()
        heading.setSpacing(2)
        box.addLayout(heading)
        title = card.get('title') or ''
        self.title = StrongBodyLabel(title)
        self.title.setToolTip(title)
        self.title.setMinimumWidth(0)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        heading.addWidget(self.title, 1)
        if rename is not None:
            self.rename_button = TransparentToolButton(FluentIcon.EDIT, self)
            self.rename_button.setFixedSize(24, 24)
            self.rename_button.setIconSize(QSize(14, 14))
            self.rename_button.setToolTip('更改队名')
            self.rename_button.setAccessibleName('更改队名')
            self.rename_button.clicked.connect(lambda _checked=False: rename())
            heading.addWidget(self.rename_button)
        linked = bool(card.get('linked'))
        self.link_button = TransparentToggleToolButton(FluentIcon.SYNC, self)
        self.link_button.setFixedSize(24, 24)
        self.link_button.setIconSize(QSize(14, 14))
        self.link_button.setChecked(linked)
        self.link_button.setToolTip(f"{'已联动' if linked else '未联动'}：{LINK_TEXT}\n点击{'取消' if linked else ''}联动")
        self.link_button.setAccessibleName('联动二、三号位')
        self.link_button.setAccessibleDescription(LINK_TEXT)
        self.link_button.setVisible(link is not None)
        if link is not None:
            self.link_button.clicked.connect(lambda _checked=False: link())
        heading.addWidget(self.link_button)
        self.badge = StatusBadge(card.get('status', ''), card.get('current_status', ''), card.get('status_tip', ''), self)
        heading.addWidget(self.badge)
        if delete is not None:
            self.delete_button = TransparentToolButton(FluentIcon.DELETE, self)
            self.delete_button.setFixedSize(24, 24)
            self.delete_button.setIconSize(QSize(14, 14))
            self.delete_button.setToolTip('删除配队')
            self.delete_button.setAccessibleName('删除配队')
            self.delete_button.clicked.connect(lambda _checked=False: delete())
            heading.addWidget(self.delete_button)
        row = QHBoxLayout()
        row.setSpacing(2)
        box.addLayout(row)
        slots = [list(members) for members in card.get('slots', ())][:3]
        slots += [[] for _ in range(3 - len(slots))]
        self.slots = []
        equipment = card.get('equipment', ())
        for index, members in enumerate(slots):
            tile = SlotTile(index, members, self, host=self if move is not None else None)
            tile.clicked.connect(lambda _checked=False, slot=index: choose(slot))
            column = QVBoxLayout()
            column.setSpacing(0)
            column.addWidget(tile)
            if index < len(equipment) and equip is not None:
                icons, tip = equipment[index]
                summary = QHBoxLayout()
                summary.setSpacing(2)
                for count, name, image in icons or [(None, '待选', None)]:
                    button = self.SuitButton(count, name, image, self)
                    button.setToolTip(tip)
                    label = f'{count}件 {name}' if count else name
                    button.setAccessibleName(f'{members[0][0]}的主选套装 · {label}')
                    button.clicked.connect(lambda _checked=False, slot=index: equip(slot))
                    summary.addWidget(button, 1)
                column.addLayout(summary)
            row.addLayout(column, 1)
            self.slots.append(tile)
        self.layer = DragLayer(self)
        names = [tile.text() for tile in self.slots]
        self.setAccessibleName(f'配队 · {title}')
        description = '、'.join(names)
        if self.badge.status:
            description += ' · ' + self.badge.accessibleDescription()
        self.setAccessibleDescription(description)
        self.setFixedHeight(194)

    def accepts(self, source_slot, source_index, target_slot, target_index):
        """Whether the member at `source_index` of `source_slot` can go to `target_index` of `target_slot`."""
        if not (0 <= source_slot < len(self.slots) and 0 <= target_slot < len(self.slots)):
            return False
        if (source_slot, source_index) == (target_slot, target_index):
            return False
        return 0 <= source_index < len(self.slots[source_slot].members) and \
            0 <= target_index < max(1, len(self.slots[target_slot].members))

    def drop(self, source_slot, source_index, target_slot, target_index):
        """Hand a move to the board as a finished drag does; returns whether it was accepted."""
        if self.move is None or not self.accepts(source_slot, source_index, target_slot, target_index):
            return False
        self.move(source_slot, source_index, target_slot, target_index)
        return True

    def target_at(self, pos):
        """(slot, index) under `pos` (card coordinates), or None outside every tile."""
        tile = next((tile for tile in self.slots if tile.geometry().contains(pos)), None)
        return None if tile is None else (tile.index, tile.cell_at(QPointF(pos - tile.pos())))

    def drag_start(self, tile, index):
        self.dragging = (tile.index, index)
        self.drop_target = None
        self.pointer = None
        self.layer.setGeometry(self.rect())
        self.layer.raise_()
        self.layer.show()

    def drag_move(self, pos):
        self.pointer = QPointF(pos)
        self.drop_target = self.target_at(pos)
        accepted = self.drop_target is not None and self.accepts(*self.dragging, *self.drop_target)
        self.slots[self.dragging[0]].setCursor(
            Qt.CursorShape.ClosedHandCursor if accepted else Qt.CursorShape.ForbiddenCursor)
        self.layer.update()

    def drag_finish(self, pos):
        """End the drag; drop at `pos` (card coordinates), or cancel when it is None."""
        source = self.dragging
        target = None if pos is None else self.target_at(pos)
        self.slots[source[0]].setCursor(Qt.CursorShape.PointingHandCursor)
        self.dragging = self.drop_target = self.pointer = None
        self.layer.hide()
        if target is not None:
            self.drop(*source, *target)

    def set_selected(self, selected):
        self.selected = selected
        self.update()

    def set_editing(self, slot):
        self.editing = slot
        for index, tile in enumerate(self.slots):
            tile.set_editing(index == slot)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not (self.selected or self.editing is not None or self.hasFocus()):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = themeColor()
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self.editing is not None:
            tint = QColor(accent)
            tint.setAlpha(28)
            painter.setBrush(tint)
            painter.setPen(QPen(accent, 2.5))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(accent, 2 if self.selected else 1, Qt.PenStyle.SolidLine if self.selected else Qt.PenStyle.DotLine))
        painter.drawRoundedRect(rect, self.borderRadius, self.borderRadius)


class NewTeamCard(TeamCard):
    """An empty formation with three direct entry points."""

    def __init__(self, create, parent=None):
        super().__init__({'title': '新建配队'}, lambda: create(0), create, parent)
        self.setAccessibleName('新建配队')
        for slot, tile in enumerate(self.slots):
            name = f'选择代理人 {slot + 1}'
            tile.setText(name)
            tile.setToolTip(name)
            tile.setAccessibleName(name)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(themeColor() if self.hasFocus() else text_color(70), 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), self.borderRadius, self.borderRadius)
