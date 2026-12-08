"""Clickable team cards in the native team library."""
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout
from qfluentwidgets import CardWidget, FluentIcon, PushButton, TransparentPushButton


class TeamCard(CardWidget):
    def __init__(self, title, agents, images, bangboo, select, swap):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 8)
        self.title = TransparentPushButton(title)
        self.title.setToolTip(title)
        self.title.clicked.connect(lambda _checked=False: select())
        self.clicked.connect(lambda: select())
        layout.addWidget(self.title)
        slots = QHBoxLayout()
        layout.addLayout(slots)
        self.slots = []
        if len(agents) == 3:
            for slot, (name, image) in enumerate(zip(agents, images)):
                icon = QIcon(str(image)) if image else FluentIcon.PEOPLE
                self.add_slot(slots, slot, name, icon, f'更换位置 {slot + 1} 的代理人', swap)
            self.add_slot(slots, 3, bangboo or '选择邦布', FluentIcon.GAME, '更换邦布', swap)

    def add_slot(self, layout, index, name, icon, action, swap):
        button = PushButton(name, icon=icon)
        button.setIconSize(QSize(28, 28))
        button.setMinimumHeight(40)
        button.setMinimumWidth(0)
        button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        button.setToolTip(f'{action} · {name}')
        button.setAccessibleName(f'{action} · {name}')
        button.clicked.connect(lambda checked=False: swap(index))
        self.slots.append(button)
        layout.addWidget(button, 1)

    def set_selected(self, selected):
        self.title.setIcon(FluentIcon.ACCEPT if selected else QIcon())
