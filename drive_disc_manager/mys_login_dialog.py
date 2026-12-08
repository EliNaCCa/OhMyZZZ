"""Local UI for OneDragon's per-account MiYouShe session."""
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout
from qfluentwidgets import BodyLabel, LineEdit, PrimaryPushButton, PushButton


class MysLoginDialog(QDialog):
    finished_request = Signal(str, str)
    qr_update = Signal(str, object)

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

        self.session_dir = resolve_instance_mys_dir(account)
        self.controller = MysAccessController(session_dir=self.session_dir,
                                              http_send=RequestsHttpSend(), verifier_factory=make_verifier)
        self.qr_stop = Event()
        self.qr_running = False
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
        self.qr_image = QLabel()
        self.qr_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_image.setAccessibleName('米游社登录二维码')
        self.qr_image.hide()
        box.addWidget(self.qr_image)
        self.status = BodyLabel()
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        bar = QHBoxLayout()
        self.submit = PrimaryPushButton('登录')
        self.qr = PushButton('扫码登录')
        self.verify = PrimaryPushButton('打开官方验证')
        self.verify.hide()
        self.cancel = PushButton('关闭')
        for button in (self.qr, self.submit, self.verify, self.cancel):
            bar.addWidget(button)
        box.addLayout(bar)
        self.submit.clicked.connect(self.start_login)
        self.qr.clicked.connect(self.start_qr)
        self.qr_update.connect(self.show_qr_update)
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
        self.qr.hide()
        self.verify.hide()
        self.cancel.setText('完成')

    def set_busy(self, busy):
        self.busy = busy
        for widget in (self.username, self.password, self.submit, self.qr, self.cancel):
            widget.setEnabled(not busy)

    @Slot()
    def start_qr(self):
        if self.busy or self.verify_url or self.qr_running:
            return
        self.qr_stop.clear()
        self.qr_running = True
        self.qr.setEnabled(False)
        self.submit.setEnabled(False)
        self.password.clear()
        self.status.setText('正在生成二维码…')
        Thread(target=self.run_qr, name='OhMyZZZ MiYouShe QR', daemon=True).start()

    def run_qr(self):
        from .mys_qr import ScanRejected, verify_scan

        try:
            from mys_checkin.mys_login_backend import qr_create, qr_query

            image, _, ticket = qr_create()
            if not image or not ticket:
                raise ScanRejected('暂时无法生成米游社二维码。')
            if self.qr_stop.is_set():
                return
            self.qr_update.emit('image', image)
            deadline = monotonic() + 300
            while not self.qr_stop.wait(2.5) and monotonic() < deadline:
                result = qr_query(ticket)
                if self.qr_stop.is_set():
                    return
                state = result.get('status')
                if state == 'Scanned':
                    self.qr_update.emit('notice', '已扫码，请在手机上确认。')
                elif state == 'Confirmed':
                    self.qr_update.emit('checking', '已确认，正在核对绝区零养成读取…')
                    verified = verify_scan(result.get('cookies') or {}, self.session_dir, self.save_qr_session)
                    if verified:
                        self.qr_update.emit('success', '扫码登录成功，已核对角色养成。')
                    return
                elif state in ('Expired', 'Canceled', 'Cancelled'):
                    break
            if not self.qr_stop.is_set():
                self.qr_update.emit('error', '二维码已失效，请重新生成。')
        except ImportError:
            self.emit_qr_failure('扫码需要安装「米游社签到」插件。')
        except ScanRejected as exc:
            self.emit_qr_failure(str(exc))
        except Exception:
            self.emit_qr_failure('米游社扫码暂不可用，请稍后再试。')

    def emit_qr_failure(self, message):
        if not self.qr_stop.is_set():
            self.qr_update.emit('error', message)

    def save_qr_session(self, destination, cookies, role):
        from threading import Lock
        from one_dragon.mys.mys_session import SessionStore

        if self.qr_stop.is_set():
            return False
        store = SessionStore(destination, Lock())
        if not store.load_cookies() or store.is_expired():
            store.save_role(role)
            store.save_session_full(cookies)
        return True

    @Slot(str, object)
    def show_qr_update(self, state, payload):
        if self.qr_stop.is_set():
            return
        if state == 'image':
            image = QPixmap()
            if not image.loadFromData(payload, 'PNG'):
                self.qr_stop.set()
                self.qr_running = False
                self.qr.setEnabled(True)
                self.submit.setEnabled(True)
                self.status.setText('二维码无法显示，请重新生成。')
                return
            self.qr_image.setPixmap(image)
            self.qr_image.show()
            self.status.setText('请用米游社 App 扫码并确认。')
            return
        self.status.setText(payload)
        if state == 'notice':
            return
        self.qr_image.clear()
        self.qr_image.hide()
        if state == 'checking':
            self.set_busy(True)
            return
        self.qr_running = False
        self.set_busy(False)
        if state == 'success':
            self.show_success(payload)

    @Slot()
    def start_login(self):
        if self.busy or self.verify_url or self.qr_running or self.submit.isHidden():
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
            self.qr.setEnabled(False)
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
        self.qr_stop.set()
        self.qr_image.clear()
        self.timer.stop()
        if self.verify_url and self.verifier is not None:
            challenge = self.verifier.current_challenge()
            if challenge is not None:
                self.verifier.accept_ticket_payload(dict(session_id=challenge.session_id, cancelled=True))
        self.password.clear()
        self.username.clear()
        super().reject()
