"""Слой работы с SQLite: схема, миграции и запросы.

Таблицы:
  persons            люди и их графики работы (JSON, см. schedule.py);
  devices            устройства (MAC) человека; интервалы его устройств объединяются;
  sessions           «сырые» интервалы присутствия устройства в сети;
  manual_entries     ручные записи человека: часы, интервал, отметка прихода/ухода,
                     исключение;
  day_marks          личные отметки дней (отпуск, больничный, командировка…);
  prod_calendar      кэш производственного календаря (isdayoff.ru);
  calendar_overrides правки календаря пользователем (для всех), имеют приоритет
                     и не затираются перезагрузкой с isdayoff.

Сессии никогда не редактируются задним числом: любые поправки хранятся отдельными записями.
Так всегда видно, что намерил трекер, а что поправил человек.

Соединение используется только из одного (GUI) потока: сетевой опрос идёт в
фоне, а в базу пишет главный поток (см. app_gui.py).
"""
import sqlite3
from datetime import datetime

from paths import data_path

# Формат времени, в котором всё хранится в БД (локальное время, посекундно).
TS_FMT = "%Y-%m-%d %H:%M:%S"
DATE_FMT = "%Y-%m-%d"

DB_FILENAME = "work_time.db"
SCHEMA_VERSION = 4

# Особые типы ручных записей
TYPE_EXCLUDE = "исключение"     # вычесть интервал (телефон забыт в офисе)
TYPE_CHECKIN = "отметка"        # ручная отметка прихода/ухода (end_ts пуст, пока не ушёл)


def db_path():
    """Путь к файлу БД (см. paths.py)."""
    return data_path(DB_FILENAME)


def now_str():
    return datetime.now().strftime(TS_FMT)


def parse_ts(s):
    return datetime.strptime(s, TS_FMT)


class Database:
    def __init__(self, path=None, default_schedule_json=None):
        self.path = path or db_path()
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")   # для WAL безопасно и меньше fsync
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._migrate(default_schedule_json or "{}")

    # ------------------------------------------------------------------ schema
    def _migrate(self, default_schedule_json):
        c = self.conn
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    mac         TEXT UNIQUE NOT NULL,
                    person_name TEXT NOT NULL,
                    is_tracked  INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id    INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
                    start_ts     TEXT NOT NULL,
                    last_seen_ts TEXT NOT NULL,
                    end_ts       TEXT,
                    closed       INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_device ON sessions(device_id, closed);
                CREATE INDEX IF NOT EXISTS idx_sessions_start  ON sessions(start_ts);
                CREATE TABLE IF NOT EXISTS manual_entries (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id INTEGER REFERENCES devices(id) ON DELETE CASCADE,
                    date      TEXT NOT NULL,
                    start_ts  TEXT,
                    end_ts    TEXT,
                    hours     REAL,
                    type      TEXT NOT NULL DEFAULT 'правка',
                    comment   TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_manual_date ON manual_entries(date);
                CREATE TABLE IF NOT EXISTS prod_calendar (
                    date       TEXT PRIMARY KEY,
                    day_type   INTEGER NOT NULL,
                    norm_hours REAL NOT NULL
                );
                """
            )
        if version < 2:
            c.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_sessions_dev_start ON sessions(device_id, start_ts);
                CREATE INDEX IF NOT EXISTS idx_sessions_open ON sessions(device_id) WHERE closed=0;
                """
            )
        if version < 3:
            # Люди как самостоятельная сущность (графики, отметки дней).
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS persons (
                    id       INTEGER PRIMARY KEY AUTOINCREMENT,
                    name     TEXT UNIQUE NOT NULL,
                    schedule TEXT NOT NULL DEFAULT '{}'
                );
                ALTER TABLE devices ADD COLUMN person_id INTEGER
                    REFERENCES persons(id) ON DELETE CASCADE;
                ALTER TABLE manual_entries ADD COLUMN person_id INTEGER
                    REFERENCES persons(id) ON DELETE CASCADE;
                CREATE TABLE IF NOT EXISTS day_marks (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id  INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
                    date       TEXT NOT NULL,
                    kind       TEXT NOT NULL,
                    plan_hours REAL,
                    comment    TEXT NOT NULL DEFAULT '',
                    UNIQUE(person_id, date)
                );
                CREATE TABLE IF NOT EXISTS calendar_overrides (
                    date     TEXT PRIMARY KEY,
                    day_type INTEGER NOT NULL,
                    comment  TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_manual_person_date ON manual_entries(person_id, date);
                """
            )
            # перенос: каждое уникальное имя устройства становится человеком
            for (name,) in c.execute(
                    "SELECT person_name FROM devices GROUP BY person_name ORDER BY MIN(id)"
            ).fetchall():
                c.execute("INSERT OR IGNORE INTO persons(name, schedule) VALUES (?, ?)",
                          (name, default_schedule_json))
            c.execute("UPDATE devices SET person_id = "
                      "(SELECT id FROM persons p WHERE p.name = devices.person_name)")
            c.execute("UPDATE manual_entries SET person_id = "
                      "(SELECT person_id FROM devices d WHERE d.id = manual_entries.device_id)")
            # в v3 записи принадлежат человеку: отвязываем от устройства, иначе
            # удаление старого телефона каскадом удалило бы ручные записи
            c.execute("UPDATE manual_entries SET device_id = NULL WHERE person_id IS NOT NULL")
        if version < 4:
            # имя устройства в роутере («Pixel 8 Алексея»), чтобы в настройках был не только MAC
            c.execute("ALTER TABLE devices ADD COLUMN label TEXT NOT NULL DEFAULT ''")
        if version < SCHEMA_VERSION:
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        c.commit()

    # ----------------------------------------------------------------- persons
    def add_person(self, name, schedule_json="{}"):
        name = name.strip()
        self.conn.execute("INSERT OR IGNORE INTO persons(name, schedule) VALUES (?, ?)",
                          (name, schedule_json))
        self.conn.commit()
        return self.conn.execute("SELECT id FROM persons WHERE name=?", (name,)).fetchone()["id"]

    def update_person(self, person_id, name=None, schedule_json=None):
        if name is not None:
            self.conn.execute("UPDATE persons SET name=? WHERE id=?", (name.strip(), person_id))
            self.conn.execute("UPDATE devices SET person_name=? WHERE person_id=?",
                              (name.strip(), person_id))
        if schedule_json is not None:
            self.conn.execute("UPDATE persons SET schedule=? WHERE id=?",
                              (schedule_json, person_id))
        self.conn.commit()

    def delete_person(self, person_id):
        self.conn.execute("DELETE FROM persons WHERE id=?", (person_id,))
        self.conn.commit()

    def get_persons(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM persons ORDER BY id")]

    def get_person(self, person_id):
        row = self.conn.execute("SELECT * FROM persons WHERE id=?", (person_id,)).fetchone()
        return dict(row) if row else None

    # ----------------------------------------------------------------- devices
    def add_device(self, mac, person_id, is_tracked=1, label=""):
        mac = normalize_mac(mac)
        p = self.get_person(person_id)
        self.conn.execute(
            "INSERT OR IGNORE INTO devices(mac, person_name, person_id, is_tracked, label) "
            "VALUES (?,?,?,?,?)",
            (mac, p["name"] if p else "", person_id, int(is_tracked), label or ""))
        self.conn.commit()
        row = self.conn.execute("SELECT id FROM devices WHERE mac=?", (mac,)).fetchone()
        return row["id"] if row else None

    def update_device(self, device_id, person_id=None, is_tracked=None, label=None):
        if person_id is not None:
            p = self.get_person(person_id)
            self.conn.execute("UPDATE devices SET person_id=?, person_name=? WHERE id=?",
                              (person_id, p["name"], device_id))
        if is_tracked is not None:
            self.conn.execute("UPDATE devices SET is_tracked=? WHERE id=?",
                              (int(is_tracked), device_id))
        if label is not None:
            self.conn.execute("UPDATE devices SET label=? WHERE id=?", (label, device_id))
        self.conn.commit()

    def delete_device(self, device_id):
        self.conn.execute("DELETE FROM devices WHERE id=?", (device_id,))
        self.conn.commit()

    def get_devices(self, tracked_only=False, person_id=None):
        q = ("SELECT d.id, d.mac, d.label, d.is_tracked, d.person_id, p.name AS person_name "
             "FROM devices d JOIN persons p ON p.id = d.person_id")
        cond, params = [], []
        if tracked_only:
            cond.append("d.is_tracked=1")
        if person_id is not None:
            cond.append("d.person_id=?")
            params.append(person_id)
        if cond:
            q += " WHERE " + " AND ".join(cond)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY d.id", params)]

    def device_ids_of(self, person_id):
        return [d["id"] for d in self.get_devices(person_id=person_id)]

    # ---------------------------------------------------------------- sessions
    def get_open_session(self, device_id):
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE device_id=? AND closed=0 "
            "ORDER BY start_ts DESC LIMIT 1", (device_id,)).fetchone()
        return dict(row) if row else None

    def open_session(self, device_id, start_ts, last_seen_ts=None):
        cur = self.conn.execute(
            "INSERT INTO sessions(device_id, start_ts, last_seen_ts, closed) VALUES (?,?,?,0)",
            (device_id, start_ts, last_seen_ts or start_ts))
        self.conn.commit()
        return cur.lastrowid

    def touch_session(self, session_id, ts):
        self.conn.execute("UPDATE sessions SET last_seen_ts=? WHERE id=?", (ts, session_id))
        self.conn.commit()

    def close_session(self, session_id, end_ts):
        self.conn.execute("UPDATE sessions SET end_ts=?, closed=1 WHERE id=?",
                          (end_ts, session_id))
        self.conn.commit()

    def get_all_sessions(self, start_ts, end_ts, device_ids=None):
        """Сессии, пересекающие [start_ts, end_ts). Для открытых конец = last_seen_ts."""
        q = "SELECT * FROM sessions WHERE start_ts < ? AND COALESCE(end_ts, last_seen_ts) > ?"
        params = [end_ts, start_ts]
        if device_ids is not None:
            if not device_ids:
                return []
            q += f" AND device_id IN ({','.join('?' * len(device_ids))})"
            params.extend(device_ids)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY start_ts", params)]

    # ----------------------------------------------------------- manual entries
    def add_manual_entry(self, person_id, date, start_ts=None, end_ts=None,
                         hours=None, type="правка", comment=""):
        cur = self.conn.execute(
            "INSERT INTO manual_entries(person_id, date, start_ts, end_ts, hours, type, comment) "
            "VALUES (?,?,?,?,?,?,?)", (person_id, date, start_ts, end_ts, hours, type, comment))
        self.conn.commit()
        return cur.lastrowid

    def update_manual_entry(self, entry_id, **fields):
        allowed = {"date", "start_ts", "end_ts", "hours", "type", "comment"}
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if not sets:
            return
        self.conn.execute(
            f"UPDATE manual_entries SET {', '.join(k + '=?' for k, _ in sets)} WHERE id=?",
            [v for _, v in sets] + [entry_id])
        self.conn.commit()

    def delete_manual_entry(self, entry_id):
        self.conn.execute("DELETE FROM manual_entries WHERE id=?", (entry_id,))
        self.conn.commit()

    def get_manual_entry(self, entry_id):
        row = self.conn.execute("SELECT * FROM manual_entries WHERE id=?", (entry_id,)).fetchone()
        return dict(row) if row else None

    def get_manual_entries(self, start_date, end_date, person_id):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM manual_entries WHERE person_id=? AND date >= ? AND date <= ? "
            "ORDER BY date, start_ts", (person_id, start_date, end_date))]

    def get_open_checkin(self, person_id, date):
        """Незакрытая ручная отметка прихода за учётный день date (вчерашние забытые
        отметки сюда не попадают: их правят в карточке дня, иначе «уход» сегодня
        засчитал бы сутки работы)."""
        row = self.conn.execute(
            "SELECT * FROM manual_entries WHERE person_id=? AND type=? AND end_ts IS NULL "
            "AND start_ts IS NOT NULL AND date=? ORDER BY start_ts DESC LIMIT 1",
            (person_id, TYPE_CHECKIN, date)).fetchone()
        return dict(row) if row else None

    # --------------------------------------------------------------- day marks
    def set_day_mark(self, person_id, date, kind, plan_hours=None, comment=""):
        self.conn.execute(
            "INSERT INTO day_marks(person_id, date, kind, plan_hours, comment) VALUES (?,?,?,?,?) "
            "ON CONFLICT(person_id, date) DO UPDATE SET kind=excluded.kind, "
            "plan_hours=excluded.plan_hours, comment=excluded.comment",
            (person_id, date, kind, plan_hours, comment))
        self.conn.commit()

    def clear_day_mark(self, person_id, date):
        self.conn.execute("DELETE FROM day_marks WHERE person_id=? AND date=?", (person_id, date))
        self.conn.commit()

    def get_day_marks(self, person_id, start_date, end_date):
        return {r["date"]: dict(r) for r in self.conn.execute(
            "SELECT * FROM day_marks WHERE person_id=? AND date >= ? AND date <= ?",
            (person_id, start_date, end_date))}

    # --------------------------------------------------------- prod calendar
    def upsert_calendar_day(self, date, day_type, norm_hours):
        self.conn.execute(
            "INSERT INTO prod_calendar(date, day_type, norm_hours) VALUES (?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET day_type=excluded.day_type, "
            "norm_hours=excluded.norm_hours", (date, day_type, norm_hours))

    def commit(self):
        self.conn.commit()

    def get_calendar_range(self, start_date, end_date):
        """{date: {day_type, overridden, comment}} с учётом правок пользователя."""
        out = {r["date"]: {"day_type": r["day_type"], "overridden": False, "comment": ""}
               for r in self.conn.execute(
                   "SELECT date, day_type FROM prod_calendar WHERE date >= ? AND date <= ?",
                   (start_date, end_date))}
        for r in self.conn.execute(
                "SELECT * FROM calendar_overrides WHERE date >= ? AND date <= ?",
                (start_date, end_date)):
            out[r["date"]] = {"day_type": r["day_type"], "overridden": True,
                              "comment": r["comment"]}
        return out

    def set_calendar_override(self, date, day_type, comment=""):
        self.conn.execute(
            "INSERT INTO calendar_overrides(date, day_type, comment) VALUES (?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET day_type=excluded.day_type, comment=excluded.comment",
            (date, day_type, comment))
        self.conn.commit()

    def clear_calendar_override(self, date):
        self.conn.execute("DELETE FROM calendar_overrides WHERE date=?", (date,))
        self.conn.commit()

    def calendar_has_year(self, year):
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM prod_calendar WHERE date >= ? AND date <= ?",
            (f"{year}-01-01", f"{year}-12-31")).fetchone()
        return row["n"] >= 365

    def close(self):
        self.conn.close()


def normalize_mac(mac):
    """'AA-BB-CC-DD-EE-FF' / 'aabbccddeeff' -> 'aa:bb:cc:dd:ee:ff'."""
    s = "".join(ch for ch in (mac or "").lower() if ch in "0123456789abcdef")
    if len(s) != 12:
        return (mac or "").strip().lower()
    return ":".join(s[i:i + 2] for i in range(0, 12, 2))


def is_valid_mac(mac):
    s = "".join(ch for ch in (mac or "").lower() if ch in "0123456789abcdef")
    return len(s) == 12
