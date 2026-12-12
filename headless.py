"""Режим без GUI: сбор данных и отчёт в консоль. PyQt6 не нужен.

    py main.py --headless          опрашивать роутер, пока не прервут (Ctrl+C)
    py main.py --report                    отчёт за текущий месяц в консоль
    py main.py --report 2026-11            за ноябрь 2026
    py main.py --report 2026 --type months --out год.html     сводка по месяцам в HTML
    py main.py --report 2026-12 --type timesheet --out табель.html
    py main.py --report 2026-01-01:2026-03-31 --out квартал.csv

Подходит для всегда включённой машины (домашний сервер, NAS с Python, Raspberry Pi):
тогда учёт не прерывается, когда рабочий ПК выключен. На Linux пароль роутера
хранится в config.json без шифрования (DPAPI есть только в Windows), поэтому задайте его
через переменную окружения WTT_ROUTER_PASSWORD, чтобы не держать в файле.
"""
import logging
import os
import signal
import time

import applog
import clock
import prod_calendar
import reports
from config import Config
from database import Database
from router import KeeneticClient
from tracker import PresenceTracker

log = logging.getLogger("headless")


def _load():
    cfg = Config()
    db = Database(default_schedule_json=cfg.default_schedule_json())
    return cfg, db


def collect(cfg, db):
    password = os.environ.get("WTT_ROUTER_PASSWORD") or cfg.router_password
    if not password and cfg.router_password_lost:
        log.error("%s Или задайте переменную WTT_ROUTER_PASSWORD.", cfg.PASSWORD_LOST_TEXT)
        return 2
    client = KeeneticClient(cfg.get("router_host"), cfg.get("router_login"), password)
    tracker = PresenceTracker(db, client, cfg.get("merge_gap_minutes"))
    interval = int(cfg.get("poll_interval_sec"))
    stop = {"flag": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))

    devices = db.get_devices(tracked_only=True)
    if not devices:
        log.error("Нет отслеживаемых устройств. Добавьте телефон через GUI или в БД.")
        return 2
    log.info("Сбор данных: роутер %s, устройств %d, опрос раз в %d с",
             cfg.get("router_host"), len(devices), interval)
    last_error = None
    while not stop["flag"]:
        year = clock.today().year
        try:
            prod_calendar.ensure_year(db, year)
        except prod_calendar.CalendarError:
            pass
        try:
            res = tracker.poll()
        except Exception:                       # база занята или повреждена, не падаем
            log.exception("Ошибка при записи опроса")
            time.sleep(interval)
            continue
        if res.ok:
            if last_error:
                log.info("Связь с роутером восстановлена")
            last_error = None
            for ch in res.changes:
                log.info(ch)
        elif res.error != last_error:
            log.warning("Опрос не удался: %s", res.error)
            last_error = res.error
        for _ in range(interval * 10):          # спим так, чтобы Ctrl+C срабатывал сразу
            if stop["flag"]:
                break
            time.sleep(0.1)
    log.info("Остановлено")
    return 0


def parse_period(arg, today):
    """'' → текущий месяц; '2026-11' → месяц; '2026' → год; '2026-01-01:2026-03-31'."""
    from datetime import date
    if not arg:
        return reports.month_bounds(today.year, today.month)
    if ":" in arg:
        a, b = arg.split(":", 1)
        return date.fromisoformat(a), date.fromisoformat(b)
    parts = arg.split("-")
    if len(parts) == 1:
        y = int(parts[0])
        return date(y, 1, 1), date(y, 12, 31)
    return reports.month_bounds(int(parts[0]), int(parts[1]))


def print_report(cfg, db, period_arg, kind="detail", out=None):
    today = clock.today()
    d0, d1 = parse_period(period_arg, today)
    for y in range(d0.year, d1.year + 1):
        try:
            prod_calendar.ensure_year(db, y)
        except prod_calendar.CalendarError as e:
            print(f"! {e}. Норма считается по будням")
    st = reports.ReportSettings.from_config(cfg)
    ids = [p["id"] for p in db.get_persons()]
    if out:
        import report_export
        if out.lower().endswith(".csv"):
            text = report_export.build_csv(db, ids, d0, d1, st)
        else:
            text = report_export.build_html(db, kind, ids, d0, d1, st)
        with open(out, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        print(f"Сохранено: {out}")
        return 0
    for p in db.get_persons():
        rows = reports.daily_breakdown(db, p["id"], d0.isoformat(), d1.isoformat(), st)
        s = reports.period_summary(rows)
        print(f"\n{p['name']}, {d0:%d.%m.%Y}–{d1:%d.%m.%Y}")
        print(f"{'дата':<12}{'':<4}{'код':<4}{'приход':>8}{'уход':>9}{'итого':>8}{'план':>8}{'Δ':>8}")
        for r in rows:
            if not r["total"] and (not r["plan"] or r["is_future"]) and not r["mark"]:
                continue
            diff = reports.fmt_hm(r["diff"], plus=True) if not r["is_future"] else ""
            print(f"{r['date']:<12}{reports.WEEKDAYS[r['weekday']]:<4}{r['code']:<4}"
                  f"{reports.fmt_clock(r['first_in'], r['day_start']):>8}"
                  f"{reports.fmt_clock(r['last_out'], r['day_start']):>9}"
                  f"{reports.fmt_hm(r['total']):>8}{reports.fmt_hm(r['plan']):>8}{diff:>8}")
        print(f"Итого {reports.fmt_hm(s['total'])}, план по сегодня "
              f"{reports.fmt_hm(s['plan_to_date'])} (период {reports.fmt_hm(s['plan'])}), "
              f"баланс {reports.fmt_hm(s['balance'], plus=True)}"
              + (f", ночных {reports.fmt_hm(s['night'])}" if s["night"] else "")
              + (f", в выходные {reports.fmt_hm(s['weekend_work'])}" if s["weekend_work"] else ""))
    return 0


def main(args):
    if args.headless:
        applog.setup(console=True)
        cfg, db = _load()
        return collect(cfg, db)
    cfg, db = _load()
    return print_report(cfg, db, args.report, args.type, args.out)
