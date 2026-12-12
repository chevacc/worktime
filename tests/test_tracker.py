"""Логика сессий: склейка разрывов, бэкфилл по uptime, «слепые» периоды."""
import unittest
from datetime import datetime, timedelta

from database import Database
from router import RouterError
from tracker import PresenceTracker

MAC = "aa:bb:cc:dd:ee:ff"
T0 = datetime(2026, 12, 7, 9, 0, 0)


class FakeClient:
    def __init__(self):
        self.online = False
        self.uptime = 0
        self.fail = False
        self.name = ""

    def get_hosts(self):
        if self.fail:
            raise RouterError("нет связи")
        return [{"mac": MAC.upper(), "name": self.name or MAC.upper(), "online": self.online,
                 "uptime": self.uptime if self.online else 0}]


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, minutes):
        self.t += timedelta(minutes=minutes)


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.person = self.db.add_person("Тест")
        self.dev = self.db.add_device(MAC, self.person)
        self.client = FakeClient()
        self.clock = Clock(T0)
        self.tr = PresenceTracker(self.db, self.client, 15, now_fn=self.clock)

    def sessions(self):
        return [dict(r) for r in self.db.conn.execute("SELECT * FROM sessions ORDER BY id")]

    def step(self, minutes=1, online=None, uptime_add=True):
        """Сдвигает время и опрашивает. uptime растёт сам, пока онлайн."""
        self.clock.tick(minutes)
        if online is not None:
            if online and not self.client.online:
                self.client.uptime = 0
            self.client.online = online
        if self.client.online and uptime_add:
            self.client.uptime += minutes * 60
        return self.tr.poll()

    def test_open_with_uptime_backfill(self):
        # Телефон в сети уже 2 часа, когда ПК впервые опросил роутер.
        self.client.online, self.client.uptime = True, 7200
        res = self.tr.poll()
        s = self.sessions()
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["start_ts"], "2026-12-07 07:00:00")
        self.assertIn("пришёл", res.changes[0])

    def test_device_gets_router_name_once(self):
        self.tr.poll()                                       # имени в роутере нет: только MAC
        self.assertEqual(self.db.get_devices()[0]["label"], "")
        self.client.name = "Pixel 8"
        self.tr.poll()
        self.assertEqual(self.db.get_devices()[0]["label"], "Pixel 8")
        self.client.name = "Другое имя"                     # заданное имя не перетирается
        self.tr.poll()
        self.assertEqual(self.db.get_devices()[0]["label"], "Pixel 8")

    def test_short_gap_is_merged(self):
        self.step(0, online=True)
        for _ in range(30):
            self.step(1)
        self.step(10, online=False)          # пропал на 10 минут (лифт)
        self.step(2, online=True)            # вернулся с новым uptime
        self.assertEqual(len(self.sessions()), 1)
        self.assertEqual(self.sessions()[0]["closed"], 0)

    def test_long_gap_closes_at_last_seen(self):
        self.step(0, online=True)
        for _ in range(60):
            self.step(1)
        last_seen = self.sessions()[0]["last_seen_ts"]
        for _ in range(20):
            self.step(1, online=False)
        s = self.sessions()[0]
        self.assertEqual(s["closed"], 1)
        self.assertEqual(s["end_ts"], last_seen)   # не «в момент обнаружения»

    def test_router_down_is_not_offline(self):
        self.step(0, online=True)
        self.step(1)
        self.client.fail = True
        for _ in range(60):
            res = self.step(1)
            self.assertFalse(res.ok)
        self.assertEqual(self.sessions()[0]["closed"], 0)

    def test_blind_period_continuous_uptime_extends(self):
        # ПК уснул на 3 часа; телефон всё это время был подключён.
        self.step(0, online=True)
        self.step(1)
        self.step(180)
        s = self.sessions()
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["last_seen_ts"], self.clock.t.strftime("%Y-%m-%d %H:%M:%S"))

    def test_blind_period_with_reconnect_splits(self):
        # ПК уснул на 3 часа; телефон за это время уходил и вернулся 30 мин назад.
        self.step(0, online=True)
        self.step(1)
        last_seen = self.sessions()[0]["last_seen_ts"]
        self.clock.tick(180)
        self.client.uptime = 30 * 60
        self.tr.poll()
        s = self.sessions()
        self.assertEqual(len(s), 2)
        self.assertEqual(s[0]["end_ts"], last_seen)
        self.assertEqual(s[1]["start_ts"], (self.clock.t - timedelta(minutes=30))
                         .strftime("%Y-%m-%d %H:%M:%S"))

    def test_clock_jump_back_does_not_corrupt_session(self):
        self.step(0, online=True)
        for _ in range(120):
            self.step(1)
        self.step(-180)                      # часы ПК ушли на 3 часа назад
        s = self.sessions()[0]
        self.assertLessEqual(s["start_ts"], s["last_seen_ts"])
        self.assertEqual(s["last_seen_ts"], "2026-12-07 11:00:00")

    def test_untracked_device_ignored(self):
        self.db.update_device(self.dev, is_tracked=False)
        self.step(0, online=True)
        self.assertEqual(self.sessions(), [])

    def test_mac_format_tolerant(self):
        self.db.conn.execute("UPDATE devices SET mac='AA-BB-CC-DD-EE-FF'")
        self.step(0, online=True)
        self.assertEqual(len(self.sessions()), 1)


if __name__ == "__main__":
    unittest.main()
