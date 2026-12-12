"""Отчёты: табель (коды по мотивам Т-13), детальный по дням, сводка по месяцам.

Генерирует HTML (открывается в браузере, печатается, конвертируется в PDF) и CSV.
Без Qt, работает и в консольном режиме (`main.py --report ... --out файл.html`).

HTML намеренно простой (таблицы, базовые стили), чтобы одинаково выглядеть в
браузере и в QTextDocument (из него делается PDF).
"""
import csv
import html
import io
from datetime import date, datetime

import reports
from reports import WEEKDAYS, fmt_hm
from schedule import Schedule

REPORT_TYPES = {
    "timesheet": "Табель (коды по дням)",
    "detail": "Подробно по дням",
    "months": "Сводка по месяцам",
}
CODES_LEGEND = [
    ("Я", "явка"), ("РВ", "работа в выходной/праздник"), ("К", "командировка"),
    ("ОТ", "отпуск"), ("Б", "больничный"), ("ДО", "без сохранения"),
    ("В", "выходной"), ("НН", "неявка без отметки"),
]
CODE_BG = {"РВ": "#fef3c7", "ОТ": "#ccfbf1", "Б": "#fce7f3", "К": "#ffedd5",
           "НН": "#fee2e2", "ДО": "#f3f4f6", "В": "#f4f4f6"}

TABLE_OPEN = "<table border='1' cellspacing='0' cellpadding='3'>"
CSS = """
body { font-family: 'Segoe UI', Arial, sans-serif; font-size: 10pt; color: #111827; }
h1 { font-size: 15pt; margin: 0 0 4px 0; }
h2 { font-size: 12pt; margin: 18px 0 4px 0; }
.muted { color: #6b7280; font-size: 9pt; }
table { border-collapse: collapse; margin: 6px 0; }
td, th { border: 1px solid #d1d5db; padding: 3px 5px; white-space: nowrap; }
th { background: #f3f4f6; font-weight: 600; }
td.n { text-align: right; }
td.c { text-align: center; }
td.w { white-space: normal; }   /* примечания переносятся, чтобы таблица влезала */
.pos { color: #15803d; } .neg { color: #b91c1c; }
"""


def _e(s):
    return html.escape(str(s))


def _num(h, plus=False, blank_zero=True):
    if blank_zero and abs(h) < 1 / 120:
        return ""
    return fmt_hm(h, plus)


def _signed(h):
    cls = "pos" if h >= 0 else "neg"
    return f'<span class="{cls}">{fmt_hm(h, True)}</span>'


def _period_title(d0, d1):
    first, last = reports.month_bounds(d0.year, d0.month)
    if (d0, d1) == (first, last):
        return f"{reports.MONTHS[d0.month - 1]} {d0.year}"
    if d0.month == 1 and d0.day == 1 and d1 == date(d0.year, 12, 31):
        return f"{d0.year} год"
    return f"{d0:%d.%m.%Y} – {d1:%d.%m.%Y}"


def collect(db, person_ids, d0, d1, settings=None):
    """Данные для отчёта: [{person, schedule, rows, summary}]."""
    out = []
    for pid in person_ids:
        p = db.get_person(pid)
        if not p:
            continue
        sch = Schedule.from_json(p["schedule"])
        rows = reports.daily_breakdown(db, pid, d0.isoformat(), d1.isoformat(), settings,
                                       schedule=sch)
        out.append({"person": p, "schedule": sch, "rows": rows,
                    "summary": reports.period_summary(rows)})
    return out


# ------------------------------------------------------------------ HTML
def _summary_table(s, sch):
    cells = [
        ("Отработано", fmt_hm(s["total"])),
        ("План периода", fmt_hm(s["plan"])),
        ("Баланс на сегодня", _signed(s["balance"])),
        ("Ночные 22–06", fmt_hm(s["night"])),
        ("В выходные", fmt_hm(s["weekend_work"])),
        ("Сверх плана", fmt_hm(s["overtime"])),
        ("Явки, дн.", s["worked_days"]),
        ("ОТ / Б / К, дн.", f"{s['vacation_days']} / {s['sick_days']} / {s['trip_days']}"),
        ("НН, дн.", s["absent_days"]),
    ]
    if sch.type == "cycle":
        cells += [("Норма произв. календаря", fmt_hm(s["prod_norm"])),
                  ("Суммированный учёт", _signed(s["prod_balance"]))]
    out = []
    for i in range(0, len(cells), 6):            # по 6 показателей в строке, чтобы влезало в A4
        chunk = cells[i:i + 6]
        head = "".join(f"<th nowrap>{_e(k)}</th>" for k, _ in chunk)
        vals = "".join(f"<td class='c' nowrap><b>{v}</b></td>" for _, v in chunk)
        out.append(f"<table><tr>{head}</tr><tr>{vals}</tr></table>")
    return "".join(out)


def _timesheet_grid(rows):
    """Сетка как в Т-13: строка кодов и строка часов, по 16 дней в блоке."""
    out = []
    for i in range(0, len(rows), 16):
        chunk = rows[i:i + 16]
        head = "".join(f"<th width='40' nowrap>{datetime.strptime(r['date'], '%Y-%m-%d'):%d}<br>"
                       f"<span class='muted'>{WEEKDAYS[r['weekday']]}</span></th>" for r in chunk)
        codes, hours = "", ""
        for r in chunk:
            bg = CODE_BG.get(r["code"], "")
            style = f" style='background:{bg}'" if bg else ""
            codes += f"<td class='c' nowrap{style}><b>{_e(r['code'])}</b></td>"
            hours += f"<td class='c' nowrap{style}>{_num(r['total'])}</td>"
        out.append(f"<table><tr>{head}</tr><tr>{codes}</tr><tr>{hours}</tr></table>")
    return "".join(out)


def _live(r):
    """Сегодняшний день, который ещё идёт: ухода и итогового отклонения пока нет."""
    return r["is_today"] and r["in_progress"]


def _detail_table(rows):
    head = ("<tr><th>Дата</th><th>Дн.</th><th>Код</th><th>День</th><th>Приход</th><th>Уход</th>"
            "<th>Wi-Fi</th><th>Вручную</th><th>Обед</th><th>Итого</th><th>План</th><th>Δ</th>"
            "<th>Ночн.</th><th>Примечания</th></tr>")
    body = []
    for r in rows:
        d = datetime.strptime(r["date"], "%Y-%m-%d")
        notes = [m["comment"] or m["type"] for m in r["manual_items"] + r["exclusions"]
                 if (m["comment"] or m["type"])]
        if r["mark"] and r["mark"]["comment"]:
            notes.insert(0, r["mark"]["comment"])
        if r["long_day"]:
            notes.append("⚠ длинный день")
        live = _live(r)
        if r["is_future"] or (not r["plan"] and not r["total"]):
            diff = ""
        else:
            diff = "идёт" if live else _signed(r["diff"])
        out_t = "сейчас" if live else reports.fmt_clock(r["last_out"], r["day_start"])
        bg = " style='background:#f9fafb'" if r["plan"] == 0 else ""
        body.append(
            f"<tr{bg}><td>{d:%d.%m.%Y}</td><td>{WEEKDAYS[r['weekday']]}</td>"
            f"<td class='c'><b>{_e(r['code'])}</b></td><td>{_e(r['day_label'])}</td>"
            f"<td class='c'>{reports.fmt_clock(r['first_in'], r['day_start'])}</td>"
            f"<td class='c'>{out_t}</td>"
            f"<td class='n'>{_num(r['auto'])}</td>"
            f"<td class='n'>{_num(r['manual'] + r['credited'])}</td>"
            f"<td class='n'>{_num(r['lunch'])}</td><td class='n'><b>{_num(r['total'])}</b></td>"
            f"<td class='n'>{_num(r['plan'])}</td><td class='n'>{diff}</td>"
            f"<td class='n'>{_num(r['night'])}</td><td class='w'>{_e('; '.join(notes))}</td></tr>")
    return f"<table>{head}{''.join(body)}</table>"


def _months_table(db, pid, d0, d1, settings):
    months = reports.monthly_summary(db, pid, d0.isoformat(), d1.isoformat(), settings)
    head = ("<tr><th>Месяц</th><th>Отработано</th><th>План</th><th>Баланс</th>"
            "<th>Накопительно</th><th>Ночные</th><th>В выходные</th><th>Отпуск, дн.</th>"
            "<th>Больничн., дн.</th></tr>")
    body = []
    for m in months:
        s = m["summary"]
        if m["future"]:
            body.append(f"<tr><td>{reports.MONTHS[m['month'] - 1]} {m['year']}</td>"
                        f"<td colspan='8' class='muted'>ещё не наступил</td></tr>")
            continue
        body.append(
            f"<tr><td>{reports.MONTHS[m['month'] - 1]} {m['year']}</td>"
            f"<td class='n'>{fmt_hm(s['total'])}</td><td class='n'>{fmt_hm(s['plan_to_date'])}</td>"
            f"<td class='n'>{_signed(s['balance'])}</td><td class='n'>{_signed(m['cumulative'])}</td>"
            f"<td class='n'>{_num(s['night'])}</td><td class='n'>{_num(s['weekend_work'])}</td>"
            f"<td class='n'>{s['vacation_days'] or ''}</td><td class='n'>{s['sick_days'] or ''}</td>"
            f"</tr>")
    return f"<table>{head}{''.join(body)}</table>"


def build_html(db, kind, person_ids, d0, d1, settings=None, generated=None, for_pdf=False):
    data = collect(db, person_ids, d0, d1, settings)
    title = f"{REPORT_TYPES[kind]}: {_period_title(d0, d1)}"
    generated = generated or datetime.now()
    parts = [f"<html><head><meta charset='utf-8'><title>{_e(title)}</title>"
             f"<style>{CSS}</style></head><body>",
             f"<h1>{_e(title)}</h1>",
             f"<div class='muted'>Сформировано {generated:%d.%m.%Y %H:%M} · учёт по присутствию "
             f"телефона в Wi-Fi + ручные записи. Не является официальным табелем Т-13.</div>"]
    per_page = 2 if kind == "timesheet" else 1
    for i, item in enumerate(data):
        p, sch, rows, s = item["person"], item["schedule"], item["rows"], item["summary"]
        brk = " style='page-break-before: always'" if for_pdf and i and i % per_page == 0 else ""
        parts.append(f"<h2{brk}>{_e(p['name'])}</h2><div class='muted'>График: {_e(sch.describe())}"
                     + (" · без производственного календаря!" if s["calendar_missing"] else "")
                     + "</div>")
        if kind == "timesheet":
            parts.append(_timesheet_grid(rows))
            parts.append(_summary_table(s, sch))
        elif kind == "detail":
            parts.append(_detail_table(rows))
            parts.append(_summary_table(s, sch))
        else:
            parts.append(_months_table(db, p["id"], d0, d1, settings))
    if kind == "timesheet":
        parts.append("<p class='muted'>Коды: " + "; ".join(f"<b>{c}</b> ({t})"
                                                         for c, t in CODES_LEGEND) + "</p>")
    parts.append("</body></html>")
    # атрибуты рамок нужны QTextDocument (PDF); браузеру они не мешают
    return "".join(parts).replace("<table>", TABLE_OPEN)


# ------------------------------------------------------------------ CSV
def _cell(text):
    """Защита от «формульной инъекции»: Excel исполняет ячейки, начинающиеся с = + - @."""
    text = str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def build_csv(db, person_ids, d0, d1, settings=None):
    """Подробный CSV (по дням, по всем выбранным людям). Разделитель «;», BOM нужен для Excel."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Человек", "Дата", "День", "Код", "Тип дня", "Приход", "Уход", "Wi-Fi, ч",
                "Вручную, ч", "Исключено, ч", "Обед, ч", "Итого, ч", "План, ч", "Отклонение, ч",
                "Ночные, ч", "В выходной, ч", "Интервалы", "Примечания"])
    num = lambda x: f"{x:.2f}".replace(".", ",")
    for item in collect(db, person_ids, d0, d1, settings):
        for r in item["rows"]:
            notes = [f"{m['type']} {m['comment']}".strip() for m in r["manual_items"] + r["exclusions"]]
            if r["mark"]:
                notes.insert(0, f"{r['day_label']} {r['mark']['comment']}".strip())
            w.writerow([
                _cell(item["person"]["name"]), r["date"], WEEKDAYS[r["weekday"]], r["code"],
                _cell(r["day_label"]),
                reports.fmt_clock(r["first_in"], r["day_start"]),
                "сейчас" if _live(r) else reports.fmt_clock(r["last_out"], r["day_start"]),
                num(r["auto"]), num(r["manual"] + r["credited"]), num(r["excluded"]),
                num(r["lunch"]), num(r["total"]), num(r["plan"]),
                "" if _live(r) else num(r["diff"]),
                num(r["night"]), num(r["weekend_work"]),
                ", ".join(f"{s:%H:%M}-{e:%H:%M}" for s, e in r["intervals"]),
                _cell("; ".join(notes))])
    return "﻿" + buf.getvalue()
