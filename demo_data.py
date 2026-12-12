"""Демо-режим: выдуманные данные во временной папке + съёмка скриншотов.

    py main.py --demo                          посмотреть интерфейс без роутера
    py main.py --demo --screenshots docs/img   сохранить скриншоты и выйти

Рабочая база и config.json не затрагиваются. Время «заморожено» (clock.set_fixed),
данные генерируются с фиксированным seed, поэтому скриншоты воспроизводимы.

Три выдуманных человека с разными режимами работы:
  Алексей: пятидневка 40 ч (командировка, выезд, забытый в офисе телефон, суббота);
  Марина:  2/2 по 12 ч, дневные смены, отпуск;
  Сергей:  сутки через трое, учётные сутки с 08:00, больничный.
"""
import atexit
import os
import random
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta

import clock
import prod_calendar
from config import Config
from database import TS_FMT, TYPE_EXCLUDE, Database
from paths import data_path
from schedule import PRESETS, Schedule

MAC_ALEX, MAC_MARINA, MAC_SERGEY = "3a:5f:0c:91:7e:22", "7c:2f:80:4d:19:e3", "a8:6b:ad:02:88:c4"


def _demo_now():
    """Последний будний день не позже сегодняшнего, 15:47."""
    d = datetime.now().replace(hour=15, minute=47, second=12, microsecond=0)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


class DemoClient:
    """Подставной «роутер»: кто сейчас на смене, тот в сети, плюс офисная техника."""

    def __init__(self, arrivals):
        self.arrivals = arrivals    # mac -> datetime прихода (если сейчас на месте)

    def get_hosts(self):
        now = clock.now()

        def H(mac, name, hn, online, upt=0):
            return {"mac": mac, "name": name, "hostname": hn,
                    "ip": "192.168.1.%d" % (int(mac[-2:], 16) % 200 + 20),
                    "active": online, "link": "up" if online else "down", "online": online,
                    "uptime": upt, "rssi": -55}

        def person(mac, name, hn):
            t = self.arrivals.get(mac)
            return H(mac, name, hn, t is not None, int((now - t).total_seconds()) if t else 0)

        return [
            person(MAC_ALEX, "Pixel 8 Алексея", "Pixel-8"),
            person(MAC_MARINA, "iPhone Марины", "iPhone"),
            person(MAC_SERGEY, "Galaxy Сергея", "Galaxy-S23"),
            H("b4:2e:99:10:aa:01", "Ноутбук бухгалтерии", "BUH-NB", True, 26_400),
            H("f0:9f:c2:33:51:7a", "Принтер HP", "HP-LaserJet", True, 1_380_000),
            H("00:11:32:aa:bb:cc", "NAS", "nas", True, 2_592_000),
            H("d8:3a:dd:5e:61:0f", "Redmi Note", "Redmi-Note-12", False),
            H("4c:cc:6a:ae:11:32", "Телевизор переговорной", "LG-webOS-TV", False),
        ]


class DemoEnv:
    def __init__(self):
        self.now = _demo_now()
        clock.set_fixed(self.now)
        self.dir = tempfile.mkdtemp(prefix="wtt_demo_")
        self.config = Config(os.path.join(self.dir, "config.json"))
        self.config.update(router_host="192.168.1.1", router_login="worktime",
                           notify_events=False, notify_norm_done=False)
        self.config.router_password = "demo"
        self.config.save()
        self.db = Database(os.path.join(self.dir, "work_time.db"))
        self.arrivals = generate(self.db, self.now)
        self.client = DemoClient(self.arrivals)
        atexit.register(self.cleanup)

    def cleanup(self):
        try:
            self.db.close()
        except Exception:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)


# ---------------------------------------------------------------- данные
def _load_calendar(db, year):
    """Календарь: из рабочей базы (если есть), иначе из сети, иначе по будням."""
    path = data_path("work_time.db")
    if os.path.exists(path):
        try:
            src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            rows = src.execute("SELECT date, day_type, norm_hours FROM prod_calendar "
                               "WHERE date LIKE ?", (f"{year}-%",)).fetchall()
            src.close()
            if len(rows) >= 365:
                for r in rows:
                    db.upsert_calendar_day(*r)
                db.commit()
                return
        except sqlite3.Error:
            pass
    try:
        prod_calendar.ensure_year(db, year)
    except prod_calendar.CalendarError:
        pass


def _preset(name, **extra):
    params = dict(PRESETS[[n for n, _ in PRESETS].index(name)][1])
    params.update(extra)
    return Schedule(preset=name, **params).to_json()


class _Gen:
    def __init__(self, db, rnd, device_id):
        self.db, self.rnd, self.dev = db, rnd, device_id

    def at(self, day, h, m, jitter=0):
        return datetime.combine(day, datetime.min.time()) + timedelta(
            hours=h, minutes=m + self.rnd.randint(-jitter, jitter), seconds=self.rnd.randint(0, 59))

    def sess(self, start, end, closed=True):
        self.db.conn.execute(
            "INSERT INTO sessions(device_id,start_ts,last_seen_ts,end_ts,closed) VALUES (?,?,?,?,?)",
            (self.dev, start.strftime(TS_FMT), end.strftime(TS_FMT),
             end.strftime(TS_FMT) if closed else None, int(closed)))


def generate(db, now):
    """Заполняет базу; возвращает {mac: время прихода} для тех, кто сейчас на месте."""
    rnd = random.Random(42)
    _load_calendar(db, now.year)
    if now.month == 1:
        _load_calendar(db, now.year - 1)
    cal = {k: v["day_type"] for k, v in db.get_calendar_range("0000", "9999").items()}
    ctype = lambda d: cal.get(d.isoformat(), prod_calendar.fallback_day_type(d))
    month_start = now.date().replace(day=1)
    start = (month_start - timedelta(days=1)).replace(day=1)     # с прошлого месяца
    arrivals = {}

    # ---------------- Алексей: пятидневка
    alex = db.add_person("Алексей", _preset("5/2, 40 ч"))
    g = _Gen(db, rnd, db.add_device(MAC_ALEX, alex, label="Pixel 8 Алексея"))
    workdays = [d for d in (month_start + timedelta(days=i) for i in range(31))
                if d < now.date() and d.month == month_start.month and ctype(d) != 1]
    special = {}
    if len(workdays) >= 7:
        special = {workdays[1]: "forgot", workdays[3]: "trip", workdays[4]: "field",
                   workdays[5]: "lunch"}
    sats = [d for d in (month_start + timedelta(days=i) for i in range(10))
            if d.weekday() == 5 and d < now.date()]
    if sats:
        special[sats[0]] = "saturday"
    day = start
    while day <= now.date():
        kind = special.get(day)
        if day == now.date():
            arrivals[MAC_ALEX] = g.at(day, 8, 52)
            g.sess(arrivals[MAC_ALEX], now, closed=False)
        elif kind == "saturday":
            g.sess(g.at(day, 11, 10, 10), g.at(day, 14, 25, 10))
        elif ctype(day) == 1:
            pass
        elif kind == "trip":
            db.set_day_mark(alex, day.isoformat(), "trip", None, "монтаж у заказчика, Казань")
        elif kind == "field":
            g.sess(g.at(day, 8, 47, 5), g.at(day, 12, 58, 5))
            db.add_manual_entry(alex, day.isoformat(), f"{day} 13:40:00", f"{day} 18:10:00",
                                type="работа на выезде", comment="приёмка объекта")
        elif kind == "forgot":
            g.sess(g.at(day, 8, 55, 5), g.at(day + timedelta(days=1), 8, 49))
            db.add_manual_entry(alex, day.isoformat(), f"{day} 18:20:00",
                                f"{day + timedelta(days=1)} 00:00:00", type=TYPE_EXCLUDE,
                                comment="телефон забыт в офисе")
            nd = day + timedelta(days=1)
            db.add_manual_entry(alex, nd.isoformat(), f"{nd} 00:00:00", f"{nd} 08:49:00",
                                type=TYPE_EXCLUDE, comment="телефон забыт в офисе")
            day = nd
            g.sess(g.at(day, 8, 49), g.at(day, 18, 5, 15))
        else:
            short = ctype(day) == 2
            fri = day.weekday() == 4
            s = g.at(day, 8, 50, 18)
            e = g.at(day, 17 if (fri or short) else 18, 5 if fri else 15, 35)
            if kind == "lunch" or rnd.random() < 0.3:       # вышел на обед, телефон ушёл из сети
                l1 = g.at(day, 12, 40, 15)
                l2 = l1 + timedelta(minutes=rnd.randint(35, 55))
                g.sess(s, l1)
                g.sess(l2, e)
            else:
                g.sess(s, e)
        day += timedelta(days=1)

    # ---------------- Марина: 2/2 по 12 часов, дневные смены
    anchor = start
    marina = db.add_person("Марина", _preset("2/2 по 12 ч, дневные (08–20)",
                                             anchor=anchor.isoformat()))
    g = _Gen(db, rnd, db.add_device(MAC_MARINA, marina, label="iPhone Марины"))
    vac = {month_start + timedelta(days=i) for i in range(14, 21)}
    for d in sorted(vac):
        db.set_day_mark(marina, d.isoformat(), "vacation", None, "ежегодный отпуск")
    day = start
    while day <= now.date():
        if (day - anchor).days % 4 < 2 and day not in vac:
            s = g.at(day, 7, 52, 6)
            if day == now.date():
                arrivals[MAC_MARINA] = s
                g.sess(s, now, closed=False)
            else:
                g.sess(s, g.at(day, 20, 6, 8))
        day += timedelta(days=1)

    # ---------------- Сергей: сутки через трое, сутки с 08:00
    anchor = start + timedelta(days=1)
    sergey = db.add_person("Сергей", _preset("Сутки через трое (24/72)",
                                             anchor=anchor.isoformat()))
    g = _Gen(db, rnd, db.add_device(MAC_SERGEY, sergey, label="Galaxy Сергея"))
    sick = month_start + timedelta(days=(anchor - month_start).days % 4 + 4)
    db.set_day_mark(sergey, sick.isoformat(), "sick", None, "больничный лист")
    day = start
    while day <= now.date():
        if (day - anchor).days % 4 == 0 and day != sick:
            s = g.at(day, 7, 50, 6)
            e = s + timedelta(hours=24, minutes=rnd.randint(8, 20))
            if e > now:
                arrivals[MAC_SERGEY] = s
                g.sess(s, now, closed=False)
            else:
                g.sess(s, e)
        day += timedelta(days=1)

    db.commit()
    return arrivals


# ---------------------------------------------------------------- скриншоты
def take_screenshots(a, out_dir):
    """Снимает основные экраны в PNG. a: app_gui.Application."""
    from PyQt6.QtGui import QColor, QPainter, QPixmap
    from PyQt6.QtWidgets import QApplication

    import ui_dialogs
    import ui_reports
    import ui_settings
    from ui_style import make_icon

    os.makedirs(out_dir, exist_ok=True)
    w = a.window
    app = QApplication.instance()

    def settle():
        for _ in range(5):
            app.processEvents()

    def shot(widget, name):
        settle()
        widget.grab().save(os.path.join(out_dir, name))
        print("saved", name)

    def select_person(name):
        w.person_box.setCurrentIndex(w.person_box.findText(name))
        settle()

    select_person("Алексей")
    w.resize(1080, 820)
    w.tabs.setCurrentIndex(0)
    shot(w, "01_main_timeline.png")
    w.tabs.setCurrentIndex(1)
    shot(w, "02_main_table.png")
    w.tabs.setCurrentIndex(0)
    w.resize(1080, 780)
    shot(w, "00_main_small.png")

    pid = w.person_id()
    rows = w.rows
    forgot = next((r for r in rows if r["exclusions"] and r["intervals"]
                   and r["intervals"][0][0].hour >= 6), None)
    field = next((r for r in rows if r["manual_ranges"] and r["intervals"]), None)
    for r, name in ((forgot, "03_day_details.png"), (field, "04_day_field.png")):
        if r:
            dlg = ui_dialogs.DayDetailsDialog(a.db, pid, "Алексей", r["date"], w.settings, w)
            dlg.resize(780, 10)
            dlg.show()
            dlg.adjustSize()
            shot(dlg, name)
            dlg.close()

    d = datetime.strptime(forgot["date"], "%Y-%m-%d") if forgot else a.demo.now
    dlg = ui_dialogs.ManualEntryDialog(a.db, pid, w, d.strftime("%Y-%m-%d"), True,
                                       (d.replace(hour=18, minute=20), d + timedelta(days=1)))
    dlg.show()
    shot(dlg, "05_exclude_dialog.png")
    dlg.close()

    vac_day = a.demo.now.date().replace(day=15)
    dlg = ui_dialogs.DayMarkDialog(a.db, pid, "Алексей", vac_day, vac_day + timedelta(days=13), w)
    dlg.show()
    shot(dlg, "06_mark_days.png")
    dlg.close()

    for tab, name, person in ((0, "07_settings_router.png", None),
                              (1, "08_settings_people.png", "Алексей"),
                              (1, "09_settings_shift.png", "Сергей"),
                              (2, "10_settings_rules.png", None)):
        dlg = ui_settings.SettingsDialog(a.db, a.config, w, start_tab=tab)
        if person:
            names = [p["name"] for p in dlg.people.people]
            dlg.people.list.setCurrentRow(names.index(person))
        dlg.resize(860, 600)
        dlg.show()
        shot(dlg, name)
        dlg.close()

    dlg = ui_settings.RouterDevicesDialog(a.client.get_hosts(), {MAC_ALEX, MAC_MARINA}, w)
    dlg.resize(700, 360)
    dlg.show()
    shot(dlg, "11_router_devices.png")
    dlg.close()

    # сменщики: хронология с учётными сутками 08:00→08:00
    for name, fname in (("Сергей", "12_shift_24h.png"), ("Марина", "13_shift_2x2.png")):
        select_person(name)
        w.resize(1080, 780)
        shot(w, fname)
    select_person("Алексей")

    import reports
    first, last = reports.month_bounds(a.demo.now.year, a.demo.now.month)
    for kind, fname in (("timesheet", "14_report_timesheet.png"),
                        ("detail", "15_report_detail.png")):
        dlg = ui_reports.ReportDialog(a.db, w.settings, None, w, first, last)
        dlg.kind.setCurrentIndex(dlg.kind.findData(kind))
        dlg.resize(1180, 800)
        dlg.show()
        shot(dlg, fname)
        if kind == "timesheet":
            ui_reports.html_to_pdf(dlg.html(for_pdf=True),
                                   os.path.join(out_dir, "report_timesheet.pdf"))
            print("saved report_timesheet.pdf")
        dlg.close()

    # значки трея: не на работе, 30 %, 75 %, план выполнен
    variants = [(None, False), (0.3, True), (0.75, True), (1.0, True)]
    pm = QPixmap(4 * 80 + 20, 100)
    pm.fill(QColor("#ffffff"))
    p = QPainter(pm)
    for i, (prog, online) in enumerate(variants):
        p.drawPixmap(20 + i * 80, 18, make_icon(prog, online).pixmap(64, 64))
    p.end()
    pm.save(os.path.join(out_dir, "16_tray_icons.png"))
    print("saved 16_tray_icons.png")
    a.quit()
