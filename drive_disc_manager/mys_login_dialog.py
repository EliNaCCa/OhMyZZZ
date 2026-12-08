"""Local UI for OneDragon's per-account MiYouShe session."""
from threading import Event, Thread

from PySide6.QtCore import QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLineEdit, QVBoxLayout
from qfluentwidgets import BodyLabel, LineEdit, PrimaryPushButton, PushButton


class MysLoginDialog(QDialog):
    finished_request = Signal(str, str)

    def __init__(self, account, parent):
        super().__init__(parent)
        from one_dragon.mys.aigis_verifier import AigisVerifier
        from one_dragon.mys.mys_http import RequestsHttpSend
        from zzz_od.backend.mcp.mys_tools import MysAccessController, resolve_instance_mys_dir

        self.verification_done = Event()
        self.verifier = None

        class Verifier(AigisVerifier):
            def close(verifier):
                super().close()
                self.verification_done.set()

        def make_verifier():
            self.verification_done.clear()
            self.verifier = Verifier()
            return self.verifier

        self.controller = MysAccessController(session_dir=resolve_instance_mys_dir(account),
                                              http_send=RequestsHttpSend(), verifier_factory=make_verifier)
        self.busy = False
        self.verify_url = ''
        self.setWindowTitle('米游社登录')
        self.setMinimumWidth(430)
        box = QVBoxLayout(self)
        box.addWidget(BodyLabel(f'一条龙账号 {account:02d}'))
        form = QFormLayout()
        self.username = LineEdit()
        self.username.setAccessibleName('米游社账号')
        self.password = LineEdit()
        self.password.setAccessibleName('米游社密码')
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('米游社账号', self.username)
        form.addRow('米游社密码', self.password)
        box.addLayout(form)
        self.status = BodyLabel()
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        bar = QHBoxLayout()
        self.submit = PrimaryPushButton('登录')
        self.verify = PrimaryPushButton('打开官方验证')
        self.verify.hide()
        self.cancel = PushButton('关闭')
        for button in (self.submit, self.verify, self.cancel):
            bar.addWidget(button)
        box.addLayout(bar)
        self.submit.clicked.connect(self.start_login)
        self.password.returnPressed.connect(self.start_login)
        self.verify.clicked.connect(self.open_verification)
        self.cancel.clicked.connect(self.reject)
        self.finished_request.connect(self.show_result)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.check_verification)
        if self.has_session():
            self.show_success('已复用一条龙的米游社登录，可以读取养成。')

    def has_session(self):
        store = self.controller.store
        return bool(store.load_cookies()) and not store.is_expired()

    def show_success(self, message):
        self.status.setText(message)
        self.username.clear()
        self.username.setEnabled(False)
        self.password.setEnabled(False)
        self.submit.hide()
        self.verify.hide()
        self.cancel.setText('完成')

    def set_busy(self, busy):
        self.busy = busy
        for widget in (self.username, self.password, self.submit, self.cancel):
            widget.setEnabled(not busy)

    @Slot()
    def start_login(self):
        if self.busy or self.verify_url or self.submit.isHidden():
            return
        username, password = self.username.text().strip(), self.password.text()
        if not username or not password:
            self.status.setText('请填写账号和密码。')
            return
        self.password.clear()
        self.set_busy(True)
        self.status.setText('正在登录…')
        Thread(target=self.login, args=(username, password), name='OhMyZZZ MiYouShe login', daemon=True).start()

    def login(self, username, password):
        try:
            result = self.controller.login(username, password)
            status = result['status']
            # The server error may contain account data. Only pass the local verification URL to the UI.
            url = (result.get('data') or {}).get('url', '') if status == 'verification_required' else ''
            self.finished_request.emit(status, url)
        except Exception:
            self.finished_request.emit('unavailable', '')

    @Slot(str, str)
    def show_result(self, status, url):
        self.set_busy(False)
        if status in ('success', 'already_logged_in'):
            self.show_success('米游社已登录，可以读取养成。')
        elif status == 'verification_required':
            self.verify_url = url
            self.submit.setEnabled(False)
            self.verify.show()
            self.status.setText('米游社要求人机验证。请打开官方验证并完成页面上的操作。')
            self.timer.start()
        else:
            self.status.setText('登录未成功。请核对账号和密码，稍后再试。' if status == 'error'
                                else '暂时无法登录米游社，请稍后再试。')

    def open_verification(self):
        if self.verify_url and not QDesktopServices.openUrl(QUrl(self.verify_url)):
            self.status.setText('无法打开浏览器，请重试打开官方验证。')

    def check_verification(self):
        if not self.verification_done.is_set():
            return
        self.timer.stop()
        self.verify_url = ''
        self.verify.hide()
        if self.has_session():
            self.show_success('米游社已登录，可以读取养成。')
        else:
            # A fresh controller clears any error from the old verification round.
            self.status.setText('验证已结束。请关闭窗口后重新打开登录。')
            self.submit.setEnabled(False)

    def reject(self):
        if self.busy:
            return
        self.timer.stop()
        if self.verify_url and self.verifier is not None:
            challenge = self.verifier.current_challenge()
            if challenge is not None:
                self.verifier.accept_ticket_payload(dict(session_id=challenge.session_id, cancelled=True))
        self.password.clear()
        self.username.clear()
        super().reject()
