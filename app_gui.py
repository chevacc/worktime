"""GUI-приложение: трей, фоновый опрос роутера, окно.

Потоки: сетевой запрос к роутеру (до 5 с при недоступности) выполняется в
фоновом потоке, результат приходит сигналом в GUI-поток, который один владеет
соединением SQLite и пишет в базу. Окно никогда не «замерзает».
"""
import hashlib
import logging
import os
import sys
import threading

from PyQt6.QtCore import QLibraryInfo, QObject, QTimer, QTranslator, Qt, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon
from PyQt6.QtGui import QAction

import applog
import clock
import prod_calendar
import reports
from config import Config
from database import Database
from paths import app_dir
from router import KeeneticClient
from tracker import PresenceTracker
from ui_style import apply_theme, make_icon

log = logging.getLogger("app")
APP_ID = "WorkTimeTracker"


class Bridge(QObject):
    """Мост из фоновых потоков в GUI-поток (сигналы Qt потокобезопасны)."""
    fetched = pyqtSignal(object)
    calendarFetched = pyqtSignal(int, object)   # год, строка дней или текст ошибки


class Application:
    def __init__(self, args, app, demo=None):
        self.args = args
        self.app = app
        self.demo = demo
        self.bridge = Bridge()
        self.bridge.fetched.connect(self._on_fetched)
        self.bridge.calendarFetched.connect(self._on_calendar)
        self._poll_running = False
        self._cal_attempted = {}
        self._norm_notified = None
        self._first_poll = True

        if demo:
            self.config, self.db = demo.config, demo.db
        else:
            self.config = Config()
            self.db = Database(default_schedule_json=self.config.default_schedule_json())
        self.client = self._make_client()
        self.tracker = PresenceTracker(self.db, self.client, self.config.get("merge_gap_minutes"))

        from ui_main import MainWindow
        self.window = MainWindow(self.db, self.config)
        self.window.setWindowIcon(make_icon(None, False))
        self.window.settingsChanged.connect(self._on_settings_changed)
        self.window.dataChanged.connect(lambda: self._update_tray(None))
        self.window.periodChanged.connect(lambda y0, y1: self.ensure_calendar(range(y0, y1 + 1)))
        self.window.closeEvent = self._window_close_event

        self._build_tray()
        self.timer = QTimer()
        self.timer.timeout.connect(self.poll)
        self.timer.start(int(self.config.get("poll_interval_sec")) * 1000)
        self._really_quit = False

        today = clock.today()
        years = [today.year] + ([today.year + 1] if today.month == 12 else [])
        self.ensure_calendar(years)
        QTimer.singleShot(300, self.poll)

    # ------------------------------------------------------------- setup
    def _make_client(self):
        if self.demo:
            return self.demo.client
        return KeeneticClient(self.config.get("router_host"), self.config.get("router_login"),
                              self.config.router_password)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(make_icon(None, False))
        self.tray.setToolTip("Учёт рабочего времени")
        menu = QMenu()
        self.checkin_action = QAction("Отметить приход вручную", self.app)
        self.checkin_action.triggered.connect(self._tray_checkin)
        for text, slot in (("Открыть", self.show_window), ("Опросить сейчас", self.poll),
                           ("Настройки…", lambda: (self.show_window(), self.window.open_settings()))):
            a = QAction(text, self.app)
            a.triggered.connect(slot)
            menu.addAction(a)
        menu.addAction(self.checkin_action)
        menu.addSeparator()
        q = QAction("Выход", self.app)
        q.triggered.connect(self.quit)
        menu.addAction(q)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.show_window() if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    # ------------------------------------------------------------- window
    def show_window(self):
        self.window.show()
        self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized)
        self.window.raise_()
        self.window.activateWindow()
        self.window.refresh()

    def _window_close_event(self, event):
        if self._really_quit or not self.config.get("minimize_to_tray_on_close") \
                or not QSystemTrayIcon.isSystemTrayAvailable():
            event.accept()
            self.quit()
            return
        event.ignore()
        self.window.hide()
        if not getattr(self, "_hint_shown", False):
            self._hint_shown = True
            self.tray.showMessage("Учёт продолжается в фоне",
                                  "Окно свёрнуто в трей. Чтобы выйти, щёлкните значок правой кнопкой мыши.",
                                  QSystemTrayIcon.MessageIcon.Information, 3000)

    def _on_settings_changed(self):
        self.client = self._make_client()
        self.tracker.client = self.client
        self.tracker.set_merge_gap(self.config.get("merge_gap_minutes"))
        self.timer.start(int(self.config.get("poll_interval_sec")) * 1000)
        log.info("Настройки изменены: роутер %s, опрос %s с, склейка %s мин",
                 self.config.get("router_host"), self.config.get("poll_interval_sec"),
                 self.config.get("merge_gap_minutes"))
        self.poll()

    # ------------------------------------------------------------- polling
    def poll(self):
        """Запускает сетевой опрос в фоне; повторный вызов, пока идёт прошлый, игнорируется."""
        if self._poll_running:
            return
        if not self.db.get_devices(tracked_only=True):
            self.window.set_router_state("Нет отслеживаемых устройств. Добавьте телефон в настройках",
                                         None)
            return
        if self.config.router_password_lost:
            # опрос всё равно упадёт с «неверным паролем», поэтому сообщаем настоящую причину
            self.window.set_router_state("⚠ " + self.config.PASSWORD_LOST_TEXT, False)
            if not getattr(self, "_lost_shown", False):
                self._lost_shown = True
                log.warning(self.config.PASSWORD_LOST_TEXT)
                self.tray.showMessage("Нужно ввести пароль роутера", self.config.PASSWORD_LOST_TEXT,
                                      QSystemTrayIcon.MessageIcon.Warning, 8000)
            return
        self._poll_running = True
        threading.Thread(target=lambda: self.bridge.fetched.emit(self.tracker.fetch()),
                         daemon=True, name="poll").start()

    def _on_fetched(self, res):
        self._poll_running = False
        self.tracker.apply(res)
        for ch in res.changes:
            log.info(ch)
        if res.ok:
            self.window.set_router_state(
                f"Роутер {self.config.get('router_host')} · опрос {clock.now():%H:%M:%S} · "
                f"устройств в сети: {sum(1 for h in res.hosts if h['online'])}", True)
        else:
            log.warning("Опрос не удался: %s", res.error)
            self.window.set_router_state(f"⚠ {res.error}", False)
            if res.auth_error and self._first_poll:
                self.tray.showMessage("Нет доступа к роутеру", res.error,
                                      QSystemTrayIcon.MessageIcon.Warning, 6000)

        if self.window.isVisible():
            self.window.refresh()
        self.window.refresh_status()
        self._update_tray(res)
        self._first_poll = False

        # календарь: если год сменился, пока программа работала
        today = clock.today()
        self.ensure_calendar([today.year] + ([today.year + 1] if today.month == 12 else []))

    def tray_person_id(self):
        persons = self.db.get_persons()
        ids = [p["id"] for p in persons]
        want = self.config.get("tray_person_id")
        return want if want in ids else (ids[0] if ids else None)

    def _tray_checkin(self):
        pid = self.tray_person_id()
        if pid is not None:
            self.window.toggle_checkin(pid)

    def _update_tray(self, res=None):
        """Значок, подсказка и уведомления трея показываются по «своему» человеку (см. настройки)."""
        pid = self.tray_person_id()
        if pid is None:
            return
        st = reports.today_status(self.db, pid, self.window.settings)
        self.checkin_action.setText("Отметить уход" if st["checkin"] else "Отметить приход вручную")
        norm = st["norm"]
        progress = min(1.0, st["worked"] / norm) if norm else None
        self.tray.setIcon(make_icon(progress, st["in_office"]))
        tip = f"Сегодня {reports.fmt_hm(st['worked'])}" + (f" из {reports.fmt_hm(norm)}" if norm else "")
        if st["leave_at"]:
            tip += f"\nПлан дня будет выполнен в {st['leave_at']:%H:%M}"
        tip += f"\nБаланс месяца {reports.fmt_hm(st['month_balance'], plus=True)}"
        if res is not None and not res.ok:
            tip += "\n⚠ роутер недоступен"
        self.tray.setToolTip(tip)
        if res is None:
            return

        if res.changes and self.config.get("notify_events") and not self._first_poll:
            self.tray.showMessage("Учёт времени", "\n".join(res.changes),
                                  QSystemTrayIcon.MessageIcon.Information, 4000)
        today = clock.today()
        if norm and st["in_office"] and st["remaining"] <= 0 and self._norm_notified != today:
            if not self._first_poll and self.config.get("notify_norm_done"):
                self.tray.showMessage("План дня выполнен",
                                      f"Отработано сегодня: {reports.fmt_hm(st['worked'])}.",
                                      QSystemTrayIcon.MessageIcon.Information, 6000)
            self._norm_notified = today

    # ------------------------------------------------------------- calendar
    def ensure_calendar(self, years):
        """Подгружает недостающие годы календаря в фоне (не чаще раза в час на год)."""
        import time
        for y in years:
            if self.db.calendar_has_year(y) or self.demo:
                continue
            if time.time() - self._cal_attempted.get(y, 0) < 3600:
                continue
            self._cal_attempted[y] = time.time()

            def work(year=y):
                try:
                    body = prod_calendar.fetch_year_string(year)
                except prod_calendar.CalendarError as e:
                    body = e
                self.bridge.calendarFetched.emit(year, body)
            threading.Thread(target=work, daemon=True, name=f"calendar-{y}").start()

    def _on_calendar(self, year, body):
        if isinstance(body, Exception):
            log.info("Календарь %s: %s", year, body)
            return
        prod_calendar.store_year(self.db, year, body)
        log.info("Производственный календарь %s загружен", year)
        self.window.refresh()

    # ------------------------------------------------------------- lifecycle
    def quit(self):
        self._really_quit = True
        self.timer.stop()
        self.tray.hide()
        try:
            self.db.close()
        except Exception:
            pass
        self.app.quit()

    def start(self):
        first_run = not self.config.exists or not self.db.get_persons()
        if self.args.minimized and not first_run:
            log.info("Запуск свёрнутым в трей")
        else:
            self.window.show()
        if first_run and not self.demo:
            QTimer.singleShot(400, self._first_run)

    def _first_run(self):
        if not self.db.get_persons():   # сразу заводим «себя», остаётся выбрать телефон
            self.db.add_person("Я", self.config.default_schedule_json())
            self.window.reload_persons()
            self.window.refresh()
        QMessageBox.information(
            self.window, "Добро пожаловать",
            "Программа сама считает рабочее время по тому, когда ваш телефон в Wi-Fi "
            "рабочего роутера Keenetic.\n\n"
            "1. На вкладке «Роутер» укажите адрес, логин и пароль и нажмите «Проверить».\n"
            "2. На вкладке «Люди и графики» добавьте себя, выберите режим работы "
            "и свой телефон из списка устройств роутера.\n\n"
            "После этого программа работает в фоне, статус виден на значке в трее.")
        self.window.open_settings(tab=0)


# ===================================================================== single instance
def _server_name():
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    # hash() строк в Python рандомизирован между процессами, нужен стабильный md5
    digest = hashlib.md5(app_dir().lower().encode("utf-8")).hexdigest()[:10]
    return f"{APP_ID}-{user}-{digest}"


def _activate_existing():
    """Если программа уже запущена, просим её показать окно и выходим."""
    sock = QLocalSocket()
    sock.connectToServer(_server_name())
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


def install_excepthook(get_tray):
    """Необработанное исключение в обработчике Qt по умолчанию вызывает qFatal,
    и программа в трее молча закрылась бы. Вместо этого пишем в журнал, показываем
    уведомление (не чаще раза в 10 минут) и продолжаем работать."""
    import time
    import traceback
    last = {"t": 0.0}

    def hook(exc_type, exc, tb):
        log.error("Необработанная ошибка:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        tray = get_tray()
        if tray is not None and time.time() - last["t"] > 600:
            last["t"] = time.time()
            tray.showMessage("Внутренняя ошибка", f"{exc_type.__name__}: {exc}\n"
                             "Учёт продолжается. Подробности записаны в work_time.log.",
                             QSystemTrayIcon.MessageIcon.Warning, 8000)
    sys.excepthook = hook


def run(args):
    if sys.platform == "win32":
        try:   # своя иконка на панели задач, а не иконка python.exe
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_ID)
    tr = QTranslator(app)   # «Да/Нет/Отмена» в стандартных диалогах Qt по-русски
    if tr.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(tr)
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)

    demo = None
    if args.demo:
        import demo_data
        demo = demo_data.DemoEnv()
    else:
        applog.setup()
        if _activate_existing():
            return 0
        QLocalServer.removeServer(_server_name())   # хвост после аварийного завершения
        server = QLocalServer()
        server.listen(_server_name())
        log.info("Запуск, папка данных %s", app_dir())

    holder = {}
    install_excepthook(lambda: getattr(holder.get("app"), "tray", None))
    a = Application(args, app, demo)
    holder["app"] = a
    if not args.demo:
        server.newConnection.connect(lambda: (server.nextPendingConnection(), a.show_window()))
    a.start()
    if args.demo and args.screenshots:
        QTimer.singleShot(1200, lambda: demo_data.take_screenshots(a, args.screenshots))
    return app.exec()
