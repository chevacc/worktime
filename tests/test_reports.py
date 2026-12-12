"""Подсчёт часов: сутки, объединение, исключения, обед, графики, отметки, прогноз."""
import sqlite3
import unittest
from datetime import datetime

import reports
from database import TYPE_CHECKIN, TYPE_EXCLUDE, Database
from reports import ReportSettings, daily_breakdown, fmt_hm, period_summary, today_status
from schedule import Schedule

FAR = datetime(2030, 1, 1)   # «сейчас» далеко в будущем: все дни прошедшие


def add_session(db, dev, start, end, closed=True):
    db.conn.execute(
        "INSERT INTO sessions(device_id,start_ts,last_seen_ts,end_ts,closed) VALUES (?,?,?,?,?)",
        (dev, start, end, end if closed else None, int(closed)))
    db.conn.commit()


class Base(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.p = self.db.add_person("Я")
        self.dev = self.db.add_device("aa:bb:cc:dd:ee:01", self.p)

    def set_schedule(self, **kw):
        self.db.update_person(self.p, schedule_json=Schedule(**kw).to_json())

    def day(self, ymd, now=FAR):
        return daily_breakdown(self.db, self.p, ymd, ymd, now=now)[0]


class BasicsTest(Base):
    def test_session_split_at_midnight(self):
        add_session(self.db, self.dev, "2026-12-07 22:00:00", "2026-12-08 02:30:00")
        rows = daily_breakdown(self.db, self.p, "2026-12-07", "2026-12-08", now=FAR)
        self.assertAlmostEqual(rows[0]["auto"], 2.0)
        self.assertAlmostEqual(rows[1]["auto"], 2.5)

    def test_two_devices_are_unioned_not_summed(self):
        dev2 = self.db.add_device("aa:bb:cc:dd:ee:02", self.p)
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-07 18:00:00")
        add_session(self.db, dev2, "2026-12-07 10:00:00", "2026-12-07 19:00:00")
        self.assertAlmostEqual(self.day("2026-12-07")["total"], 10.0)

    def test_other_person_not_counted(self):
        other = self.db.add_person("Коллега")
        d = self.db.add_device("aa:bb:cc:dd:ee:09", other)
        add_session(self.db, d, "2026-12-07 09:00:00", "2026-12-07 18:00:00")
        self.assertEqual(self.day("2026-12-07")["total"], 0)

    def test_exclusion(self):
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-08 08:00:00")
        self.db.add_manual_entry(self.p, "2026-12-07", "2026-12-07 19:00:00",
                                 "2026-12-08 00:00:00", type=TYPE_EXCLUDE)
        r = self.day("2026-12-07")
        self.assertAlmostEqual(r["auto_raw"], 15.0)
        self.assertAlmostEqual(r["excluded"], 5.0)
        self.assertAlmostEqual(r["total"], 10.0)
        self.assertEqual(r["last_out"], datetime(2026, 12, 7, 19, 0))
        # карточка дня показывает сырой Wi-Fi и отдельно исключённое из него
        self.assertEqual(r["raw_intervals"], [(datetime(2026, 12, 7, 9), datetime(2026, 12, 8))])
        self.assertAlmostEqual(r["excluded_auto"], 5.0)

    def test_day_card_arithmetic_adds_up(self):
        """Wi-Fi − исключено + вручную − обед + зачтено = итого, как в карточке дня."""
        self.set_schedule(lunch_minutes=30)
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-07 23:00:00")
        self.db.add_manual_entry(self.p, "2026-12-07", "2026-12-07 18:00:00",
                                 "2026-12-07 23:00:00", type=TYPE_EXCLUDE)
        self.db.add_manual_entry(self.p, "2026-12-07", "2026-12-07 07:00:00",
                                 "2026-12-07 10:00:00", type="работа на выезде")
        self.db.add_manual_entry(self.p, "2026-12-07", None, None, 1.5, type="удалённо")
        r = self.day("2026-12-07")
        self.assertAlmostEqual(r["auto_raw"], 14.0)
        self.assertAlmostEqual(r["excluded_auto"], 5.0)
        self.assertAlmostEqual(r["auto_raw"] - r["excluded_auto"] + r["manual"] - r["lunch"]
                               + r["credited"], r["total"])
        self.assertAlmostEqual(r["total"], 11 - 0.5 + 1.5)

    def test_manual_range_is_unioned_with_wifi(self):
        # Телефон сел в 15:00, ушёл в 18:00, ручной интервал 14:00–18:00 частично
        # совпадает с Wi-Fi; час 14–15 не должен считаться дважды.
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-07 15:00:00")
        self.db.add_manual_entry(self.p, "2026-12-07", "2026-12-07 14:00:00",
                                 "2026-12-07 18:00:00", type="правка")
        r = self.day("2026-12-07")
        self.assertAlmostEqual(r["total"], 9.0)
        self.assertAlmostEqual(r["manual"], 3.0)

    def test_manual_hours_add(self):
        self.db.add_manual_entry(self.p, "2026-12-07", hours=3.5, type="командировка")
        self.assertAlmostEqual(self.day("2026-12-07")["total"], 3.5)

    def test_open_checkin_today_and_forgotten(self):
        self.db.add_manual_entry(self.p, "2026-12-07", "2026-12-07 09:00:00", type=TYPE_CHECKIN)
        now = datetime(2026, 12, 7, 12, 30)
        r = self.day("2026-12-07", now=now)
        self.assertAlmostEqual(r["total"], 3.5)
        self.assertTrue(r["in_progress"])
        r = self.day("2026-12-07")                 # день прошёл, уход не отмечен
        self.assertEqual(r["total"], 0)
        self.assertTrue(r["checkin_warn"])

    def test_lunch_deduction_threshold(self):
        self.set_schedule(lunch_minutes=60, lunch_min_presence=4)
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-07 18:00:00")
        add_session(self.db, self.dev, "2026-12-08 09:00:00", "2026-12-08 12:00:00")
        self.assertAlmostEqual(self.day("2026-12-07")["total"], 8.0)
        self.assertAlmostEqual(self.day("2026-12-08")["total"], 3.0)

    def test_night_hours(self):
        add_session(self.db, self.dev, "2026-12-07 20:00:00", "2026-12-07 23:30:00")
        self.assertAlmostEqual(self.day("2026-12-07")["night"], 1.5)


class CalendarTest(Base):
    def test_norm_from_calendar_and_setting(self):
        self.db.upsert_calendar_day("2026-12-30", 2, 7.0)
        self.db.upsert_calendar_day("2026-12-31", 1, 0.0)
        self.set_schedule(hours=7.2)
        self.assertAlmostEqual(self.day("2026-12-30")["plan"], 6.2)
        self.assertEqual(self.day("2026-12-31")["plan"], 0.0)
        self.assertEqual(self.day("2026-12-05")["plan"], 0.0)      # суббота, без календаря
        self.assertFalse(self.day("2026-12-05")["calendar_known"])

    def test_calendar_override_beats_isdayoff(self):
        self.db.upsert_calendar_day("2026-12-07", 0, 8.0)
        self.db.set_calendar_override("2026-12-07", 1, "корпоративный выходной")
        r = self.day("2026-12-07")
        self.assertEqual(r["plan"], 0)
        self.assertTrue(r["cal_overridden"])
        self.db.clear_calendar_override("2026-12-07")
        self.assertEqual(self.day("2026-12-07")["plan"], 8)

    def test_weekend_work(self):
        add_session(self.db, self.dev, "2026-12-05 10:00:00", "2026-12-05 13:00:00")  # сб
        r = self.day("2026-12-05")
        self.assertEqual(r["code"], "РВ")
        self.assertAlmostEqual(r["weekend_work"], 3.0)
        self.assertAlmostEqual(r["diff"], 3.0)

    def test_absent_code(self):
        self.assertEqual(self.day("2026-12-07")["code"], "НН")     # понедельник без явки


class MarksTest(Base):
    def test_vacation_zeroes_plan_and_prod_norm(self):
        self.db.set_day_mark(self.p, "2026-12-07", "vacation")
        r = self.day("2026-12-07")
        self.assertEqual((r["plan"], r["prod_norm"], r["code"]), (0.0, 0.0, "ОТ"))
        self.assertEqual(r["diff"], 0)

    def test_trip_credits_plan(self):
        self.db.set_day_mark(self.p, "2026-12-07", "trip")
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-07 11:00:00")
        r = self.day("2026-12-07")
        self.assertAlmostEqual(r["total"], 8.0)
        self.assertAlmostEqual(r["credited"], 6.0)
        self.assertEqual(r["code"], "К")

    def test_custom_workday(self):
        self.db.set_day_mark(self.p, "2026-12-05", "work", 6.0, "аврал")    # суббота
        self.assertEqual(self.day("2026-12-05")["plan"], 6.0)

    def test_mark_is_personal(self):
        other = self.db.add_person("Коллега")
        self.db.set_day_mark(other, "2026-12-07", "vacation")
        self.assertEqual(self.day("2026-12-07")["plan"], 8.0)


class ShiftTest(Base):
    def test_cycle_2_2(self):
        self.set_schedule(type="cycle", pattern=[12, 12, 0, 0], anchor="2026-12-01")
        rows = daily_breakdown(self.db, self.p, "2026-12-01", "2026-12-08", now=FAR)
        self.assertEqual([r["plan"] for r in rows], [12, 12, 0, 0, 12, 12, 0, 0])

    def test_24h_shift_with_day_boundary(self):
        # сутки через трое, смена 08:00→08:00 целиком в одном учётном дне
        self.set_schedule(type="cycle", pattern=[24, 0, 0, 0], anchor="2026-12-01", day_start=8)
        add_session(self.db, self.dev, "2026-12-01 07:55:00", "2026-12-02 08:05:00")
        rows = daily_breakdown(self.db, self.p, "2026-12-01", "2026-12-02", now=FAR)
        self.assertAlmostEqual(rows[0]["total"], 24 + 10 / 60)   # опоздания и задержки относятся к смене
        self.assertEqual(rows[1]["code"], "В")
        self.assertAlmostEqual(rows[0]["night"], 8.0)

    def test_summarized_accounting_vs_production_norm(self):
        self.set_schedule(type="cycle", pattern=[12, 12, 0, 0], anchor="2026-12-01")
        for d in ("01", "02", "05", "06"):
            add_session(self.db, self.dev, f"2026-12-{d} 08:00:00", f"2026-12-{d} 20:00:00")
        rows = daily_breakdown(self.db, self.p, "2026-12-01", "2026-12-07", now=FAR)
        s = period_summary(rows)
        self.assertAlmostEqual(s["balance"], 0.0)          # по графику всё отработано
        self.assertAlmostEqual(s["prod_norm"], 40.0)       # норма 40-часовой недели
        self.assertAlmostEqual(s["prod_balance"], 8.0)     # 48 − 40: переработка по ТК


class SummaryTest(Base):
    def test_balance_to_date(self):
        for d in range(1, 5):
            add_session(self.db, self.dev, f"2026-12-0{d} 09:00:00", f"2026-12-0{d} 18:00:00")
        rows = daily_breakdown(self.db, self.p, "2026-12-01", "2026-12-31",
                               now=datetime(2026, 12, 4, 20, 0))
        s = period_summary(rows)
        self.assertAlmostEqual(s["balance"], 4.0)
        self.assertGreater(s["plan"], s["plan_to_date"])

    def test_today_forecast(self):
        add_session(self.db, self.dev, "2026-12-07 09:00:00", "2026-12-07 13:00:00", closed=False)
        st = today_status(self.db, self.p, ReportSettings(), datetime(2026, 12, 7, 13, 0, 30))
        self.assertTrue(st["in_office"])
        self.assertAlmostEqual(st["remaining"], 4.0)
        self.assertEqual(st["leave_at"], datetime(2026, 12, 7, 17, 0))

    def test_monthly_summary(self):
        add_session(self.db, self.dev, "2026-11-02 09:00:00", "2026-11-02 18:00:00")
        months = reports.monthly_summary(self.db, self.p, "2026-10-01", "2026-12-31")
        self.assertEqual([m["month"] for m in months], [10, 11, 12])

    def test_fmt(self):
        self.assertEqual(fmt_hm(3.75), "3:45")
        self.assertEqual(fmt_hm(-0.5), "-0:30")
        self.assertEqual(fmt_hm(0.5, plus=True), "+0:30")
        self.assertEqual(fmt_hm(1.9999), "2:00")
        self.assertEqual(fmt_hm(-0.001), "0:00")


class MigrationTest(unittest.TestCase):
    def test_v2_database_migrates_to_persons(self):
        import os
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        c = sqlite3.connect(path)
        c.executescript("""
            CREATE TABLE devices (id INTEGER PRIMARY KEY AUTOINCREMENT, mac TEXT UNIQUE NOT NULL,
                person_name TEXT NOT NULL, is_tracked INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER NOT NULL,
                start_ts TEXT NOT NULL, last_seen_ts TEXT NOT NULL, end_ts TEXT,
                closed INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE manual_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER,
                date TEXT NOT NULL, start_ts TEXT, end_ts TEXT, hours REAL,
                type TEXT NOT NULL DEFAULT 'правка', comment TEXT NOT NULL DEFAULT '');
            CREATE TABLE prod_calendar (date TEXT PRIMARY KEY, day_type INTEGER NOT NULL,
                norm_hours REAL NOT NULL);
            INSERT INTO devices(mac, person_name) VALUES ('aa:aa:aa:aa:aa:01', 'Я'),
                ('aa:aa:aa:aa:aa:02', 'Я'), ('aa:aa:aa:aa:aa:03', 'Дима');
            INSERT INTO manual_entries(device_id, date, hours) VALUES (3, '2026-12-01', 2);
            PRAGMA user_version=2;
        """)
        c.commit()
        c.close()
        db = Database(path)
        persons = {p["name"]: p["id"] for p in db.get_persons()}
        self.assertEqual(set(persons), {"Я", "Дима"})
        self.assertEqual(len(db.device_ids_of(persons["Я"])), 2)
        self.assertEqual(len(db.get_manual_entries("2026-12-01", "2026-12-01", persons["Дима"])), 1)
        # v4: у старых устройств пустое имя, его потом подставит опрос роутера
        self.assertEqual({d["label"] for d in db.get_devices()}, {""})
        self.assertEqual(db.conn.execute("PRAGMA user_version").fetchone()[0], 4)
        db.close()

    def test_device_label(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        p = db.add_person("Я")
        d = db.add_device("aa:bb:cc:dd:ee:01", p, label="Pixel 8")
        self.assertEqual(db.get_devices()[0]["label"], "Pixel 8")
        db.update_device(d, label="Pixel 9")
        self.assertEqual(db.get_devices(person_id=p)[0]["label"], "Pixel 9")


if __name__ == "__main__":
    unittest.main()
