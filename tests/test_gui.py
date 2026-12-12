"""Сквозной сценарий через настоящие окна (без показа на экране, QT_QPA_PLATFORM=offscreen).

Пропускается, если PyQt6 не установлен (headless-окружение).
"""
import os
import tempfile
import unittest
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PyQt6 не установлен")
class GuiScenarioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="wtt_gui_")
        os.environ["WTT_DATA_DIR"] = cls.tmp
        cls.app = QApplication.instance() or QApplication([])
        import clock
        clock.set_fixed(datetime(2026, 12, 9, 15, 0))

    @classmethod
    def tearDownClass(cls):
        import clock
        clock.set_fixed(None)
        os.environ.pop("WTT_DATA_DIR", None)

    def setUp(self):
        from config import Config
        from database import Database
        self.config = Config(os.path.join(self.tmp, f"{self.id()}.json"))
        self.db = Database(os.path.join(self.tmp, f"{self.id()}.db"))
        self.addCleanup(self.db.close)

    def window(self):
        from ui_main import MainWindow
        w = MainWindow(self.db, self.config)
        self.addCleanup(w.deleteLater)
        return w

    def test_full_scenario(self):
        import reports
        from database import TYPE_CHECKIN
        from schedule import PRESETS
        from ui_dialogs import DayDetailsDialog, ManualEntryDialog
        from ui_reports import ReportDialog, html_to_pdf
        from ui_settings import SettingsDialog

        w = self.window()
        self.assertIn("Нет ни одного человека", w.big_status.text())

        pid = self.db.add_person("Я", self.config.default_schedule_json())
        self.db.add_device("aa:bb:cc:dd:ee:01", pid)
        w.reload_persons()
        w.refresh()
        self.assertEqual(w.person_id(), pid)
        self.assertEqual(len(w.rows), 31)

        # отметка прихода / ухода кнопкой
        w.toggle_checkin()
        self.assertIsNotNone(self.db.get_open_checkin(pid, "2026-12-09"))
        self.assertIn("уход", w.checkin_btn.text())
        w.toggle_checkin()
        self.assertIsNone(self.db.get_open_checkin(pid, "2026-12-09"))
        entries = self.db.get_manual_entries("2026-12-09", "2026-12-09", pid)
        self.assertEqual(entries[0]["type"], TYPE_CHECKIN)

        # отпуск из контекстного меню
        w._apply_mark(["2026-12-14", "2026-12-15"], "vacation")
        row = next(r for r in w.rows if r["date"] == "2026-12-14")
        self.assertEqual((row["plan"], row["code"]), (0.0, "ОТ"))

        # ручная запись через диалог
        dlg = ManualEntryDialog(self.db, pid, w, "2026-12-08")
        dlg.comment.setText("телефон разрядился")
        dlg._save()
        self.assertEqual(dlg.result(), 1)
        r = reports.daily_breakdown(self.db, pid, "2026-12-08", "2026-12-08")[0]
        self.assertAlmostEqual(r["total"], 9.0)

        # карточка дня открывается и видит запись
        dd = DayDetailsDialog(self.db, pid, "Я", "2026-12-08", w.settings, w)
        self.assertTrue(any(it[4] == "телефон разрядился" for it in dd.items))
        dd.deleteLater()

        # смена графика в настройках на «сутки через трое»
        sd = SettingsDialog(self.db, self.config, w, start_tab=1)
        names = [n for n, _ in PRESETS]
        sd.people.preset.setCurrentIndex(names.index("Сутки через трое (24/72)"))
        sd._save()
        sch = reports.load_schedule(self.db, pid)
        self.assertEqual((sch.type, sch.pattern, sch.day_start), ("cycle", [24, 0, 0, 0], 8))

        # отчёт → PDF
        rd = ReportDialog(self.db, w.settings, pid, w)
        self.assertIn("Я", rd.html())
        pdf = os.path.join(self.tmp, "t.pdf")
        html_to_pdf(rd.html(for_pdf=True), pdf)
        self.assertGreater(os.path.getsize(pdf), 1000)
        rd.deleteLater()

    def test_settings_add_person_and_cancel_changes_nothing(self):
        from ui_settings import SettingsDialog
        w = self.window()
        sd = SettingsDialog(self.db, self.config, w, start_tab=1)
        sd.people.people.append({"id": None, "name": "Временный",
                                 "schedule": __import__("schedule").Schedule(), "devices": []})
        sd.reject()                                    # «Отмена»
        self.assertEqual(self.db.get_persons(), [])


@unittest.skipUnless(HAVE_QT, "PyQt6 не установлен")
class AppLevelTest(unittest.TestCase):
    """Приложение целиком: фоновый опрос → запись в БД → окно и трей."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        import clock
        clock.set_fixed(None)

    def test_poll_cycle_with_demo_router(self):
        import time

        import app_gui
        import demo_data
        from main import parse_args
        demo = demo_data.DemoEnv()
        a = app_gui.Application(parse_args(["--demo"]), self.app, demo)
        before = demo.db.conn.execute("SELECT MAX(last_seen_ts) FROM sessions").fetchone()[0]
        import clock
        clock.set_fixed(demo.now.replace(minute=demo.now.minute + 1))
        a._poll_running = False
        a.poll()
        deadline = time.time() + 5
        while a._poll_running and time.time() < deadline:
            self.app.processEvents()
        self.assertFalse(a._poll_running, "опрос не завершился")
        after = demo.db.conn.execute("SELECT MAX(last_seen_ts) FROM sessions").fetchone()[0]
        self.assertGreater(after, before)                 # сессия продлена
        self.assertIn("Сегодня", a.tray.toolTip())
        self.assertTrue(a.window.router_state[1])
        a.timer.stop()
        a.window.deleteLater()

    def test_password_from_other_pc_is_reported(self):
        """config.json перенесли на сервер: DPAPI-пароль не расшифровывается →
        не опрашиваем впустую и просим ввести пароль, а не пишем «неверный пароль»."""
        import app_gui
        import demo_data
        from main import parse_args
        demo = demo_data.DemoEnv()
        a = app_gui.Application(parse_args(["--demo"]), self.app, demo)
        a.timer.stop()
        demo.config._data["router_password_enc"] = "dpapi:QUJDRA=="   # чужой блоб
        self.assertTrue(demo.config.router_password_lost)
        a._poll_running = False
        a.poll()
        self.assertFalse(a._poll_running, "опрос не должен запускаться")
        self.assertIn("Введите его заново", a.window.router_state[0])
        self.assertFalse(a.window.router_state[1])
        demo.config.router_password = "demo"                           # ввели заново
        self.assertFalse(demo.config.router_password_lost)
        a.window.deleteLater()

    def test_excepthook_keeps_app_alive(self):
        import sys

        from PyQt6.QtCore import QTimer

        import app_gui
        old = sys.excepthook
        self.addCleanup(lambda: setattr(sys, "excepthook", old))
        app_gui.install_excepthook(lambda: None)
        flag = []

        def boom():
            raise RuntimeError("тестовая ошибка в слоте")
        QTimer.singleShot(0, boom)
        QTimer.singleShot(10, lambda: flag.append(1))
        import time
        deadline = time.time() + 2
        while not flag and time.time() < deadline:
            self.app.processEvents()
        self.assertEqual(flag, [1])                       # процесс жив, события идут


class SafetyTest(unittest.TestCase):
    def test_tooltip_escapes_user_text(self):
        if not HAVE_QT:
            self.skipTest("PyQt6 не установлен")
        from datetime import datetime as dt

        import reports
        from database import Database
        db = Database(":memory:")
        self.addCleanup(db.close)
        p = db.add_person("Я")
        db.add_manual_entry(p, "2026-12-01", hours=1, comment="<img src=x>")
        from ui_timeline import day_tooltip
        row = reports.daily_breakdown(db, p, "2026-12-01", "2026-12-01", now=dt(2030, 1, 1))[0]
        self.assertNotIn("<img", day_tooltip(row))

    def test_csv_formula_injection_guard(self):
        from datetime import date

        import report_export
        from database import Database
        db = Database(":memory:")
        self.addCleanup(db.close)
        p = db.add_person("=HYPERLINK(\"http://x\")")
        db.add_manual_entry(p, "2026-12-01", hours=1, comment="+cmd")
        text = report_export.build_csv(db, [p], date(2026, 12, 1), date(2026, 12, 1))
        self.assertNotIn("\n=HYPERLINK", text)
        self.assertIn("'=HYPERLINK", text)


if __name__ == "__main__":
    unittest.main()
