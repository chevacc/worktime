"""Отчёты-экспорт, график, ручные отметки: сквозные проверки без GUI."""
import unittest
from datetime import date, datetime

import report_export
from database import TYPE_CHECKIN, Database
from schedule import Schedule, parse_pattern


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.p = self.db.add_person("Иван")
        self.dev = self.db.add_device("aa:bb:cc:dd:ee:01", self.p)
        self.db.conn.execute(
            "INSERT INTO sessions(device_id,start_ts,last_seen_ts,end_ts,closed) "
            "VALUES (?, '2026-12-01 09:00:00', '2026-12-01 18:00:00', '2026-12-01 18:00:00', 1)",
            (self.dev,))
        self.db.set_day_mark(self.p, "2026-12-02", "vacation", None, "отпуск")

    def test_timesheet_html_has_codes(self):
        html = report_export.build_html(self.db, "timesheet", [self.p], date(2026, 12, 1),
                                        date(2026, 12, 31), generated=datetime(2026, 12, 3))
        for token in ("Иван", ">Я<", ">ОТ<", "9:00", "Не является официальным"):
            self.assertIn(token, html)

    def test_months_and_detail(self):
        for kind in ("months", "detail"):
            html = report_export.build_html(self.db, kind, [self.p], date(2026, 1, 1),
                                            date(2026, 12, 31))
            self.assertIn("Иван", html)

    def test_csv(self):
        text = report_export.build_csv(self.db, [self.p], date(2026, 12, 1), date(2026, 12, 2))
        self.assertTrue(text.startswith("\ufeff"))           # BOM, чтобы Excel понял UTF-8
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("9,00", lines[1])

    def test_unfinished_today_is_not_shown_as_finished(self):
        import clock
        self.db.conn.execute(
            "INSERT INTO sessions(device_id,start_ts,last_seen_ts,end_ts,closed) "
            "VALUES (?, '2026-12-03 08:52:00', '2026-12-03 15:47:00', NULL, 0)", (self.dev,))
        clock.set_fixed(datetime(2026, 12, 3, 15, 47, 30))
        self.addCleanup(clock.set_fixed, None)
        d0, d1 = date(2026, 12, 3), date(2026, 12, 3)
        html = report_export.build_html(self.db, "detail", [self.p], d0, d1)
        self.assertIn(">сейчас<", html)
        self.assertIn(">идёт<", html)
        self.assertNotIn("15:47", html)
        row = report_export.build_csv(self.db, [self.p], d0, d1).strip().splitlines()[1]
        self.assertIn(";сейчас;", row)

    def test_html_escapes_names(self):
        p = self.db.add_person("<script>x</script>")
        html = report_export.build_html(self.db, "detail", [p], date(2026, 12, 1), date(2026, 12, 1))
        self.assertNotIn("<script>x", html)


class CheckinTest(unittest.TestCase):
    def test_stale_checkin_not_offered_for_closing(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        p = db.add_person("Я")
        db.add_manual_entry(p, "2026-12-01", "2026-12-01 09:00:00", type=TYPE_CHECKIN)
        self.assertIsNone(db.get_open_checkin(p, "2026-12-02"))
        self.assertIsNotNone(db.get_open_checkin(p, "2026-12-01"))

    def test_manual_entries_survive_device_removal(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        p = db.add_person("Я")
        d = db.add_device("aa:bb:cc:dd:ee:01", p)
        db.add_manual_entry(p, "2026-12-01", hours=2)
        db.delete_device(d)
        self.assertEqual(len(db.get_manual_entries("2026-12-01", "2026-12-01", p)), 1)


class ScheduleTest(unittest.TestCase):
    def test_parse_pattern(self):
        self.assertEqual(parse_pattern("12, 12 0;0"), [12, 12, 0, 0])
        for bad in ("", "25", "-1", "abc"):
            with self.assertRaises(ValueError):
                parse_pattern(bad)

    def test_json_roundtrip_and_defaults(self):
        s = Schedule(type="cycle", pattern=[24, 0, 0], anchor="2026-12-01", day_start=8)
        s2 = Schedule.from_json(s.to_json())
        self.assertEqual((s2.type, s2.pattern, s2.day_start), ("cycle", [24, 0, 0], 8))
        self.assertEqual(Schedule.from_json("not json").type, "calendar")
        self.assertEqual(Schedule.from_json('{"unknown": 1}').hours, 8.0)

    def test_follow_holidays(self):
        s = Schedule(type="cycle", pattern=[12], anchor="2026-01-01", follow_holidays=True)
        self.assertEqual(s.base_plan(date(2026, 1, 1), 1), 0.0)    # праздник в будний день
        self.assertEqual(s.base_plan(date(2026, 1, 3), 1), 12.0)   # суббота по циклу


if __name__ == "__main__":
    unittest.main()
