"""Подсчёт рабочего времени человека по дням и за период.

Для каждого учётного дня (сутки начинаются в schedule.day_start, по умолчанию 00:00):
  A  интервалы присутствия его устройств в Wi-Fi (объединённые);
  M  ручные интервалы (выезд, ручная отметка прихода/ухода…);
  X  исключения (телефон забыт в офисе);
  присутствие = |(A ∪ M) − X|   (время никогда не считается дважды);
  обед        = вычет из графика, если присутствие не меньше порога;
  часы        = ручные записи «только количество часов»;
  зачтено     = командировка/удалёнка: недостающее до плана засчитывается;
  итог        = присутствие − обед + часы + зачтено;
  план        = график с учётом личных отметок (отпуск → 0 и т.д.);
  Δ           = итог − план.
Дополнительно: ночные часы (22:00–06:00, ст. 96 ТК РФ), работа в выходной/праздник,
норма по производственному календарю (для суммированного учёта у сменщиков).

Сложность O(сессий + дней).
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import clock
import prod_calendar
from database import DATE_FMT, TS_FMT, TYPE_EXCLUDE, parse_ts
from schedule import ABSENCE_KINDS, MARKS, Schedule, mark_plan

DAY_TYPE_LABEL = {0: "рабочий", 1: "выходной", 2: "сокращённый", 4: "рабочий"}
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MONTHS = ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль",
          "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
              "августа", "сентября", "октября", "ноября", "декабря"]
NIGHT_FROM, NIGHT_TO = 22, 6


@dataclass
class ReportSettings:
    merge_gap_minutes: int = 15
    long_day_warn_hours: float = 14.0
    edge_tolerance_minutes: int = 60   # хвост сессии за границей суток → к основному дню

    @classmethod
    def from_config(cls, cfg):
        return cls(merge_gap_minutes=int(cfg.get("merge_gap_minutes")),
                   long_day_warn_hours=float(cfg.get("long_day_warn_hours")))


# ---------------------------------------------------------------- интервалы
def merge_intervals(intervals):
    """Объединение пересекающихся/смежных интервалов [(start, end), ...]."""
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def total_seconds(intervals):
    return sum((e - s).total_seconds() for s, e in intervals)


def overlap_seconds(intervals, cut):
    """Сколько секунд из intervals попадает в интервалы cut (оба без самопересечений)."""
    secs = 0.0
    for s, e in intervals:
        for cs, ce in cut:
            lo, hi = max(s, cs), min(e, ce)
            if hi > lo:
                secs += (hi - lo).total_seconds()
    return secs


def subtract_intervals(intervals, cut):
    """intervals минус cut."""
    result = []
    for s, e in intervals:
        pieces = [(s, e)]
        for cs, ce in cut:
            nxt = []
            for ps, pe in pieces:
                if ce <= ps or cs >= pe:
                    nxt.append((ps, pe))
                    continue
                if cs > ps:
                    nxt.append((ps, cs))
                if ce < pe:
                    nxt.append((ce, pe))
            pieces = nxt
        result.extend(pieces)
    return result


def clip(intervals, lo, hi):
    return [(max(s, lo), min(e, hi)) for s, e in intervals if min(e, hi) > max(s, lo)]


def manual_entry_hours(entry, now=None):
    """Длительность ручной записи (для подписей): часы или длина интервала."""
    if entry.get("hours") is not None:
        return float(entry["hours"])
    if entry.get("start_ts"):
        end = parse_ts(entry["end_ts"]) if entry.get("end_ts") else (now or clock.now())
        return max(0.0, (end - parse_ts(entry["start_ts"])).total_seconds() / 3600.0)
    return 0.0


def accounting_date(dt, day_start=0):
    """К какому учётному дню относится момент dt (сутки начинаются в day_start:00)."""
    return (dt - timedelta(hours=day_start)).date()


def load_schedule(db, person_id):
    p = db.get_person(person_id)
    return Schedule.from_json(p["schedule"] if p else "{}")


# ------------------------------------------------------------------ отчёт
def daily_breakdown(db, person_id, start_date, end_date, settings=None, now=None,
                    schedule=None):
    """Список словарей по учётным дням [start_date, end_date] для человека."""
    st = settings or ReportSettings()
    now = (now or clock.now()).replace(microsecond=0)
    sch = schedule or load_schedule(db, person_id)
    h = sch.day_start
    d0 = datetime.strptime(start_date, DATE_FMT).date()
    d1 = datetime.strptime(end_date, DATE_FMT).date()
    if d1 < d0:
        d0, d1 = d1, d0
    today = accounting_date(now, h)

    def day_window(d):
        ws = datetime.combine(d, time(h))
        return ws, ws + timedelta(days=1)

    win0, win1 = day_window(d0)[0], day_window(d1)[1]
    sessions = db.get_all_sessions(win0.strftime(TS_FMT), win1.strftime(TS_FMT),
                                   db.device_ids_of(person_id))
    # на день раньше/позже: исключение, записанное на соседний день, может
    # заходить в наши сутки (телефон забыт в офисе с вечера до утра)
    manuals = db.get_manual_entries((d0 - timedelta(days=1)).isoformat(),
                                    (d1 + timedelta(days=1)).isoformat(), person_id)
    marks = db.get_day_marks(person_id, d0.isoformat(), d1.isoformat())
    calendar = db.get_calendar_range(d0.isoformat(), d1.isoformat())
    live_gap = timedelta(minutes=st.merge_gap_minutes + 2)
    edge_tol = timedelta(minutes=st.edge_tolerance_minutes)

    def split_by_days(start, end):
        """Интервал -> [(учётный день, lo, hi)]. Короткий «хвост» за границей суток
        (пришёл на смену в 07:55, ушёл в 08:05) относим к дню, где лежит основная
        часть, иначе в соседних сутках появится ложная «работа в выходной 0:05».
        Одно правило для Wi-Fi-сессий и ручных интервалов: ничего не теряется и
        не считается дважды."""
        pieces = []
        day = accounting_date(start, h)
        while True:
            ws, we = day_window(day)
            if ws >= end:
                break
            lo, hi = max(start, ws), min(end, we)
            if hi > lo:
                pieces.append([day, lo, hi])
            day += timedelta(days=1)
        if len(pieces) > 1:
            main = max(range(len(pieces)), key=lambda i: pieces[i][2] - pieces[i][1])
            for i in (main - 1, main + 1):
                if 0 <= i < len(pieces) and pieces[i][2] - pieces[i][1] <= edge_tol:
                    pieces[i][0] = pieces[main][0]
        return [(d, lo, hi) for d, lo, hi in pieces if d0 <= d <= d1]

    # --- сессии по учётным дням
    by_day, live_days = {}, set()
    for s in sessions:
        s_start = parse_ts(s["start_ts"])
        s_end = parse_ts(s["end_ts"] or s["last_seen_ts"])
        if s["closed"] == 0 and now - s_end <= live_gap:
            live_days.add(accounting_date(s_end, h))
        for day, lo, hi in split_by_days(s_start, s_end):
            by_day.setdefault(day, []).append((lo, hi))

    # --- ручные записи
    # Интервалы делятся по учётным суткам так же, как сессии; «только часы» относятся к дню
    # записи; исключения действуют на любые сутки, которые задевают.
    ranges, excl, hours_only, checkin_warn = {}, [], {}, set()
    for m in manuals:
        d = m["date"]
        if m["start_ts"]:
            start = parse_ts(m["start_ts"])
            if m["end_ts"]:
                end = parse_ts(m["end_ts"])
            elif d == today.isoformat():
                end = max(start, now)            # идёт ручная отметка
                live_days.add(today)
            else:
                end = start                      # уход так и не отмечен
                checkin_warn.add(d)
            if m["type"] == TYPE_EXCLUDE:
                excl.append((start, end, m))
            elif end > start:
                for day, lo, hi in split_by_days(start, end):
                    ranges.setdefault(day.isoformat(), []).append((lo, hi, m))
        elif m["hours"] is not None:
            hours_only.setdefault(d, []).append(m)

    rows = []
    cur = d0
    while cur <= d1:
        ymd = cur.isoformat()
        ws, we = day_window(cur)
        cal = calendar.get(ymd)
        cal_type = cal["day_type"] if cal else prod_calendar.fallback_day_type(cur)
        base = sch.base_plan(cur, cal_type)
        mark = marks.get(ymd)
        kind = mark["kind"] if mark and mark["kind"] in MARKS else None
        plan = mark_plan(kind, mark["plan_hours"], base) if kind else base
        # норма по производственному календарю (для суммированного учёта)
        prod_norm = 0.0 if kind in ABSENCE_KINDS else prod_calendar.norm_for_type(
            cal_type, sch.hours if sch.type == "calendar" else 8.0)

        auto_iv = merge_intervals(by_day.get(cur, []))
        man_iv = [(s, e) for s, e, _ in ranges.get(ymd, []) if e > s]
        cut = merge_intervals([(s, e) for s, e, _ in excl])
        net_auto = subtract_intervals(auto_iv, cut)
        net_all = subtract_intervals(merge_intervals(auto_iv + man_iv), cut)

        auto_raw_h = total_seconds(auto_iv) / 3600
        auto_h = total_seconds(net_auto) / 3600
        presence_h = total_seconds(net_all) / 3600
        excluded_h = overlap_seconds(merge_intervals(auto_iv + man_iv), cut) / 3600
        lunch_h = 0.0
        if sch.lunch_minutes and presence_h >= sch.lunch_min_presence:
            lunch_h = min(presence_h, sch.lunch_minutes / 60)
        hours_h = sum(float(m["hours"]) for m in hours_only.get(ymd, []))
        worked = presence_h - lunch_h + hours_h
        credited = 0.0
        if kind and MARKS[kind][3] and plan > worked:
            credited = plan - worked
        total = worked + credited

        night_h = 0.0
        if net_all:
            nights = []
            c = min(ws, net_all[0][0]).date() - timedelta(days=1)
            while c <= max(we, net_all[-1][1]).date():
                n0 = datetime.combine(c, time(NIGHT_FROM))
                nights.append((n0, n0 + timedelta(hours=24 - NIGHT_FROM + NIGHT_TO)))
                c += timedelta(days=1)
            night_h = overlap_seconds(net_all, nights) / 3600

        is_future = cur > today
        weekend_work = worked if plan == 0 and worked > 0 and kind not in ABSENCE_KINDS else 0.0

        # код в стиле табеля Т-13
        if kind in ("vacation", "sick", "unpaid", "trip"):
            code = MARKS[kind][1]
        elif plan == 0:
            code = "РВ" if worked > 0 else "В"
        elif total > 0:
            code = "Я"
        elif cur < today:
            code = "НН"
        else:
            code = ""

        if kind:
            label = MARKS[kind][0]
            if kind == "work" and plan != base:
                label += f" ({plan:g} ч)"
        elif sch.type == "cycle":
            label = f"смена {base:g} ч" if base else "выходной по графику"
        else:
            label = DAY_TYPE_LABEL.get(cal_type, "?")
            if cal and cal["overridden"]:
                label += " *"

        rows.append({
            "date": ymd, "weekday": cur.weekday(), "day_start": ws,
            "is_today": cur == today, "is_future": is_future,
            "day_type": cal_type, "calendar_known": cal is not None,
            "cal_overridden": bool(cal and cal["overridden"]),
            "cal_comment": cal["comment"] if cal else "",
            "day_label": label, "mark": mark if kind else None, "code": code,
            "plan": plan, "norm": plan, "prod_norm": prod_norm,
            "auto_raw": auto_raw_h, "auto": auto_h, "excluded": excluded_h,
            "excluded_auto": auto_raw_h - auto_h, "lunch": lunch_h,
            "manual": presence_h - auto_h + hours_h, "credited": credited,
            "total": total, "diff": total - plan,
            "night": night_h, "weekend_work": weekend_work,
            "overtime": max(0.0, total - plan) if plan > 0 else 0.0,
            "first_in": net_all[0][0] if net_all else None,
            "last_out": net_all[-1][1] if net_all else None,
            "in_progress": cur in live_days,
            # «подозрительно длинный»: длиннее порога И заметно длиннее плана
            # (у суточной смены 24 ч по плану это норма, а не забытый телефон)
            "long_day": presence_h >= max(st.long_day_warn_hours, plan + 4),
            "checkin_warn": ymd in checkin_warn,
            "intervals": net_auto,
            "raw_intervals": auto_iv,     # как намерил трекер, до исключений
            "manual_ranges": ranges.get(ymd, []),
            "exclusions": [m for s, e, m in excl
                           if m["date"] == ymd or (e > ws and s < we)],
            "manual_items": list({id(m): m for _, _, m in ranges.get(ymd, [])}.values())
                            + hours_only.get(ymd, []),
        })
        cur += timedelta(days=1)
    return rows


def period_summary(rows):
    """Итоги по списку дней. Баланс считается по сегодняшний день включительно."""
    past = [r for r in rows if not r["is_future"]]
    total_to_date = sum(r["total"] for r in past)
    plan_to_date = sum(r["plan"] for r in past)
    prod_to_date = sum(r["prod_norm"] for r in past)
    count = lambda pred: sum(1 for r in rows if pred(r))
    marks = lambda k: count(lambda r: r["mark"] and r["mark"]["kind"] == k)
    total = sum(r["total"] for r in rows)
    plan = sum(r["plan"] for r in rows)
    return {
        "total": total,
        "auto": sum(r["auto"] for r in rows),
        "manual": sum(r["manual"] + r["credited"] for r in rows),
        "plan": plan, "norm": plan,
        "plan_to_date": plan_to_date, "norm_to_date": plan_to_date,
        "balance": total_to_date - plan_to_date,
        "prod_norm": sum(r["prod_norm"] for r in rows),
        "prod_norm_to_date": prod_to_date,
        "prod_balance": total_to_date - prod_to_date,
        "remaining": max(0.0, plan - total),
        "night": sum(r["night"] for r in rows),
        "weekend_work": sum(r["weekend_work"] for r in rows),
        "overtime": sum(r["overtime"] for r in rows),
        "worked_days": count(lambda r: r["total"] > 0),
        "work_days": count(lambda r: r["plan"] > 0),
        "absent_days": count(lambda r: r["code"] == "НН"),
        "vacation_days": marks("vacation"),
        "sick_days": marks("sick"),
        "trip_days": marks("trip"),
        "calendar_missing": any(not r["calendar_known"] for r in rows),
        "long_days": count(lambda r: r["long_day"]),
    }


def today_status(db, person_id, settings=None, now=None):
    """Живой статус на сегодня + прогноз «когда наберётся норма дня»."""
    now = (now or clock.now()).replace(microsecond=0)
    sch = load_schedule(db, person_id)
    today = accounting_date(now, sch.day_start)
    rows = daily_breakdown(db, person_id, today.replace(day=1).isoformat(), today.isoformat(),
                           settings, now, sch)
    row = rows[-1]
    balance_before = sum(r["total"] - r["plan"] for r in rows[:-1])

    def leave_time(need_h):
        if need_h <= 0:
            return None
        extra = 0.0
        presence = row["total"] - row["credited"]
        if sch.lunch_minutes and not row["lunch"] and \
                presence + need_h >= sch.lunch_min_presence:
            extra = sch.lunch_minutes / 60.0
        base = row["last_out"] if row["in_progress"] and row["last_out"] else now
        return base + timedelta(hours=need_h + extra)

    remaining = row["plan"] - row["total"]
    return {
        "row": row, "schedule": sch,
        "worked": row["total"], "norm": row["plan"], "remaining": max(0.0, remaining),
        "in_office": row["in_progress"], "first_in": row["first_in"],
        "leave_at": leave_time(remaining) if row["in_progress"] else None,
        "leave_at_balance": leave_time(remaining - balance_before) if row["in_progress"] else None,
        "balance_before": balance_before,
        "month_balance": balance_before + row["total"] - row["plan"],
        "checkin": db.get_open_checkin(person_id, today.isoformat()),
    }


def monthly_summary(db, person_id, start_date, end_date, settings=None):
    """Сводка по месяцам за период (для отчёта за квартал/год)."""
    d0 = datetime.strptime(start_date, DATE_FMT).date()
    d1 = datetime.strptime(end_date, DATE_FMT).date()
    out, cumulative = [], 0.0
    y, m = d0.year, d0.month
    while date(y, m, 1) <= d1:
        first, last = month_bounds(y, m)
        first, last = max(first, d0), min(last, d1)
        rows = daily_breakdown(db, person_id, first.isoformat(), last.isoformat(), settings)
        s = period_summary(rows)
        cumulative += s["balance"]
        out.append({"year": y, "month": m, "summary": s, "cumulative": cumulative,
                    "future": all(r["is_future"] for r in rows)})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# --------------------------------------------------------------- формат
def fmt_hm(hours, plus=False):
    """Часы -> 'Ч:ММ' (3.75 -> '3:45', -0.5 -> '-0:30', plus=True: '+0:30')."""
    total_min = int(round(abs(hours) * 60))
    sign = "-" if hours < 0 and total_min else ("+" if plus and total_min else "")
    return f"{sign}{total_min // 60}:{total_min % 60:02d}"


def month_bounds(year, month):
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def fmt_clock(dt, day_start):
    """Время прихода/ухода в рамках учётного дня; переход через полночь помечается '+1'."""
    if dt is None:
        return ""
    if dt.date() > day_start.date():
        if dt.hour == 0 and dt.minute == 0 and day_start.hour == 0:
            return "24:00"
        return f"{dt:%H:%M}⁺¹"
    return f"{dt:%H:%M}"
