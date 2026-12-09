"""Team cards on the native team board: three agents and a bangboo as portrait tiles."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QSizePolicy, QVBoxLayout
from qfluentwidgets import BodyLabel, CardWidget, FluentIcon, IconWidget, StrongBodyLabel, isDarkTheme, themeColor

# A slot shows its active member and at most three more candidates; older saves may hold more.
SLOT_LIMIT = 4
# Core passive extra ability of the agent in a slot.
STATUS_TEXT = {'active': '当前阵容触发额外能力', 'inactive': '当前阵容未触发额外能力',
               'mixed': '更换候选会影响额外能力', 'unknown': '缺少额外能力规则'}
SLOT_ACTIONS = ('更换位置 1 的代理人', '更换位置 2 的代理人', '更换位置 3 的代理人', '更换邦布')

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
    'mixed' draws the current member's face inside an amber ring."""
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


class SlotTile(QAbstractButton):
    """One position on a team card: the active member first, candidates split beside it, the name underneath."""
    LABEL = 20

    def __init__(self, index, members, status='', current='', parent=None, *, has_active=True):
        super().__init__(parent)
        self.index = index
        self.members = list(members)
        self.has_active = has_active and bool(self.members)
        self.status = status if status in STATUS_TEXT else ''
        self.current = current if current in STATUS_TEXT else ''
        self.editing = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(48, 48 + self.LABEL)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        names = [name for name, _ in self.members]
        active = names[0] if self.has_active else ('未选择邦布' if index == 3 else '未选择代理人')
        self.setText(active)
        extra = len(names) - SLOT_LIMIT
        tip = [f'{SLOT_ACTIONS[index]} · {active}']
        candidates = names[1:] if self.has_active else names
        if candidates:
            tip.append('候选：' + '、'.join(candidates))
        if extra > 0:
            tip.append(f'另有 {extra} 位候选未显示')
        if self.status:
            tip.append(status_text(self.status, self.current))
        self.setToolTip('\n'.join(tip))
        self.setAccessibleName(tip[0])
        self.setAccessibleDescription('；'.join(tip[1:]))

    def overflow(self):
        return max(0, len(self.members) - SLOT_LIMIT)

    def sizeHint(self):
        return QSize(72, 72 + self.LABEL)

    def set_editing(self, editing):
        self.editing = editing
        self.update()

    def face_rect(self):
        side = min(self.width() - 4, self.height() - self.LABEL - 4)
        return QRectF((self.width() - side) / 2, 2, side, side)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        accent = themeColor()
        rect = self.face_rect()
        clip = QPainterPath()
        clip.addRoundedRect(rect, 8, 8)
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
                    painter.drawRoundedRect(active, 4, 4)
                    painter.fillRect(QRectF(active.left(), active.bottom() - 3, active.width(), 3), accent)
            painter.restore()
        else:
            painter.setPen(QPen(text_color(90), 1.2, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 8, 8)
            icon = rect.width() * 0.36
            (FluentIcon.GAME if self.index == 3 else FluentIcon.ADD).render(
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
        if self.status:
            draw_status(painter, QPointF(rect.right() - 7, rect.top() + 7), 6.5, self.status, self.current)
        if self.editing or self.hasFocus():
            painter.setPen(QPen(accent, 2.5 if self.editing else 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 9, 9)
        label = QRectF(0, rect.bottom() + 2, self.width(), self.height() - rect.bottom() - 2)
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setBold(self.editing)
        painter.setFont(font)
        painter.setPen(text_color(230 if self.members else 140))
        text = self.text() + (f' +{self.overflow()}' if self.overflow() else '')
        painter.drawText(label, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))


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
    """A team in the library: its name over three agent tiles and a bangboo tile."""

    def __init__(self, card, select, choose, parent=None):
        super().__init__(select, parent)
        self.selected = False
        self.editing = None
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 10)
        box.setSpacing(6)
        title = card.get('title') or ''
        self.title = StrongBodyLabel(title)
        self.title.setToolTip(title)
        self.title.setMinimumWidth(0)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        box.addWidget(self.title)
        row = QHBoxLayout()
        row.setSpacing(6)
        box.addLayout(row)
        slots = [list(members) for members in card.get('slots', ())][:4]
        slots += [[] for _ in range(4 - len(slots))]
        statuses = list(card.get('statuses') or ())
        current = list(card.get('current_statuses') or ())
        self.slots = []
        for index, members in enumerate(slots):
            tile = SlotTile(index, members, statuses[index] if index < min(3, len(statuses)) else '',
                            current[index] if index < min(3, len(current)) else '',
                            has_active=index != 3 or card.get('bangboo_active', True))
            tile.clicked.connect(lambda _checked=False, slot=index: choose(slot))
            if index == 3:
                row.addSpacing(6)
            row.addWidget(tile, 1)
            self.slots.append(tile)
        names = [tile.text() for tile in self.slots]
        self.setAccessibleName(f'配队 · {title}')
        self.setAccessibleDescription('、'.join(names[:3]) + ' · 邦布 ' + names[3])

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


class NewTeamCard(ActionCard):
    """The board's last card: start a new team."""

    def __init__(self, create, parent=None):
        super().__init__(create, parent)
        self.setAccessibleName('新建配队')
        self.setToolTip('选择三位代理人和邦布，新建一支队伍')
        box = QHBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 10)
        box.addStretch(1)
        icon = IconWidget(FluentIcon.ADD)
        icon.setFixedSize(20, 20)
        box.addWidget(icon)
        box.addWidget(BodyLabel('新建配队'))
        box.addStretch(1)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(themeColor() if self.hasFocus() else text_color(70), 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), self.borderRadius, self.borderRadius)
