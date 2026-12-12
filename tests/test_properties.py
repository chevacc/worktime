"""Инварианты на случайных данных: сотни сценариев вместо подобранных руками примеров.

Если тест упал, в сообщении есть seed, сценарий воспроизводится.
"""
import random
import unittest
from datetime import datetime, timedelta

import reports
from database import TS_FMT, TYPE_EXCLUDE, Database
from reports import ReportSettings, daily_breakdown, merge_intervals, total_seconds
from router import RouterError
from schedule import Schedule
from tracker import PresenceTracker

BASE = datetime(2026, 12, 1)
FAR = datetime(2030, 1, 1)
EPS = 1e-6


def rnd_dt(r, days=10):
    return BASE + timedelta(minutes=r.randrange(days * 24 * 60))


def fill(db, r, pid, devs):
    """Случайные сессии, ручные интервалы, часы и исключения."""
    for _ in range(r.randint(0, 12)):
        s = rnd_dt(r)
        e = s + timedelta(minutes=r.randint(1, 20 * 60))
        db.conn.execute("INSERT INTO sessions(device_id,start_ts,last_seen_ts,end_ts,closed) "
                        "VALUES (?,?,?,?,1)", (r.choice(devs), s.strftime(TS_FMT),
                                               e.strftime(TS_FMT), e.strftime(TS_FMT)))
    for _ in range(r.randint(0, 4)):
        s = rnd_dt(r)
        e = s + timedelta(minutes=r.randint(10, 23 * 60))
        typ = r.choice(["правка", "работа на выезде", TYPE_EXCLUDE])
        db.add_manual_entry(pid, s.date().isoformat(), s.strftime(TS_FMT), e.strftime(TS_FMT),
                            type=typ)
    for _ in range(r.randint(0, 2)):
        db.add_manual_entry(pid, rnd_dt(r).date().isoformat(), hours=r.choice([1, 2.5, 8]))
    db.conn.commit()


class ReportInvariants(unittest.TestCase):
    def scenario(self, seed, schedule=None):
        r = random.Random(seed)
        db = Database(":memory:")
        self.addCleanup(db.close)
        pid = db.add_person("Я", (schedule or Schedule()).to_json())
        devs = [db.add_device(f"aa:bb:cc:dd:ee:0{i}", pid) for i in range(r.randint(1, 3))]
        fill(db, r, pid, devs)
        return db, pid

    def test_total_formula_and_bounds(self):
        for seed in range(150):
            db, pid = self.scenario(seed, Schedule(lunch_minutes=random.Random(seed).choice([0, 60])))
            for row in daily_breakdown(db, pid, "2026-12-01", "2026-12-10", now=FAR):
                msg = f"seed={seed} {row['date']}"
                self.assertAlmostEqual(row["total"], row["auto"] + row["manual"] - row["lunch"]
                                       + row["credited"], places=6, msg=msg)
                self.assertGreaterEqual(row["total"], -EPS, msg)
                self.assertLessEqual(row["auto"], row["auto_raw"] + EPS, msg)
                self.assertLessEqual(row["auto_raw"], 24 + 1 + EPS, msg)   # сутки + допуск хвоста
                self.assertLessEqual(row["night"], row["total"] + row["lunch"] + EPS, msg)

    def test_days_sum_to_union_of_sessions(self):
        st = ReportSettings(edge_tolerance_minutes=0)
        for seed in range(150):
            db, pid = self.scenario(seed)
            rows = daily_breakdown(db, pid, "2026-11-25", "2026-12-20", st, now=FAR)
            sess = [(datetime.strptime(a, TS_FMT), datetime.strptime(b, TS_FMT))
                    for a, b in db.conn.execute("SELECT start_ts, end_ts FROM sessions")]
            union = total_seconds(merge_intervals(sess)) / 3600
            self.assertAlmostEqual(sum(r["auto_raw"] for r in rows), union, places=6,
                                   msg=f"seed={seed}")

    def test_period_equals_sum_of_single_days(self):
        """Отчёт за период и по одному дню обязаны совпадать (никаких эффектов границ)."""
        for seed in range(60):
            sch = Schedule(type="cycle", pattern=[24, 0, 0], anchor="2026-12-01",
                           day_start=random.Random(seed).choice([0, 8, 20]))
            db, pid = self.scenario(seed, sch)
            whole = daily_breakdown(db, pid, "2026-12-01", "2026-12-09", now=FAR)
            for row in whole:
                single = daily_breakdown(db, pid, row["date"], row["date"], now=FAR)[0]
                for key in ("total", "auto", "manual", "excluded", "night", "plan"):
                    self.assertAlmostEqual(row[key], single[key], places=6,
                                           msg=f"seed={seed} {row['date']} {key}")

    def test_manual_range_equal_to_session_adds_nothing(self):
        for seed in range(50):
            db, pid = self.scenario(seed)
            row = db.conn.execute("SELECT start_ts, end_ts FROM sessions LIMIT 1").fetchone()
            if not row:
                continue
            before = daily_breakdown(db, pid, "2026-11-30", "2026-12-12", now=FAR)
            day = reports.accounting_date(datetime.strptime(row[0], TS_FMT)).isoformat()
            db.add_manual_entry(pid, day, row[0], row[1], type="правка")
            after = daily_breakdown(db, pid, "2026-11-30", "2026-12-12", now=FAR)
            self.assertAlmostEqual(sum(r["total"] for r in before),
                                   sum(r["total"] for r in after), places=6, msg=f"seed={seed}")


class FlakyRouter:
    def __init__(self, r, macs):
        self.r, self.macs = r, macs
        self.state = {m: [False, 0] for m in macs}

    def get_hosts(self):
        if self.r.random() < 0.1:
            raise RouterError("сбой")
        hosts = []
        for m in self.macs:
            st = self.state[m]
            if self.r.random() < 0.15:
                st[0] = not st[0]
                st[1] = 0
            elif st[0]:
                st[1] += self.r.randint(30, 600)
            hosts.append({"mac": m, "online": st[0], "uptime": st[1] if st[0] else 0})
        return hosts


class TrackerInvariants(unittest.TestCase):
    def test_random_walk(self):
        for seed in range(40):
            r = random.Random(seed)
            db = Database(":memory:")
            self.addCleanup(db.close)
            pid = db.add_person("Я")
            macs = [f"aa:bb:cc:dd:ee:1{i}" for i in range(2)]
            devs = [db.add_device(m, pid) for m in macs]
            t = [BASE]
            tr = PresenceTracker(db, FlakyRouter(r, macs), r.choice([0, 5, 15]), now_fn=lambda: t[0])
            for _ in range(300):
                t[0] += timedelta(minutes=r.choice([1, 1, 1, 2, 5, 30, 180]))
                tr.poll()
            for dev in devs:
                rows = db.conn.execute("SELECT * FROM sessions WHERE device_id=? ORDER BY start_ts",
                                       (dev,)).fetchall()
                self.assertLessEqual(sum(1 for x in rows if not x["closed"]), 1, f"seed={seed}")
                prev_end = None
                for x in rows:
                    self.assertLessEqual(x["start_ts"], x["last_seen_ts"], f"seed={seed}")
                    if x["closed"]:
                        self.assertEqual(x["end_ts"], x["last_seen_ts"], f"seed={seed}")
                    if prev_end:
                        self.assertGreaterEqual(x["start_ts"], prev_end,
                                                f"seed={seed}: сессии пересекаются")
                    prev_end = x["end_ts"] or x["last_seen_ts"]


if __name__ == "__main__":
    unittest.main()
