"""Производственный календарь РФ через isdayoff.ru.

API: https://isdayoff.ru/api/getdata?year=YYYY&cc=ru&pre=1
Возвращает строку из символов по дням года подряд (с 1 января):
    0  рабочий день
    1  выходной/праздник
    2  сокращённый предпраздничный день (на 1 час короче, ст. 95 ТК РФ)
    4  рабочий день (особый случай API; считаем обычным рабочим)

В БД кэшируется тип дня; норма часов считается при построении отчёта из
настройки «норма рабочего дня», так поддерживаются и 40-, и 36-часовая неделя.
Год загружается один раз; без интернета работает запасной вариант:
пн–пт рабочие, сб–вс выходные (праздники при этом не учтены, это видно в UI).
"""
import urllib.request
import urllib.error
from datetime import date, timedelta

API_URL = "https://isdayoff.ru/api/getdata?year={year}&cc=ru&pre=1"

WORKDAY, DAYOFF, SHORT, WORKDAY_SPECIAL = 0, 1, 2, 4


class CalendarError(Exception):
    pass


def norm_for_type(day_type, daily_norm=8.0):
    if day_type == DAYOFF:
        return 0.0
    if day_type == SHORT:
        return max(0.0, daily_norm - 1.0)
    return daily_norm


def fetch_year_string(year, timeout=10):
    url = API_URL.format(year=year)
    req = urllib.request.Request(url, headers={"User-Agent": "WorkTimeTracker/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode().strip()
    except (urllib.error.URLError, OSError) as e:
        raise CalendarError(f"Не удалось загрузить календарь {year}: {getattr(e, 'reason', e)}")
    days_in_year = (date(year + 1, 1, 1) - date(year, 1, 1)).days
    if len(body) != days_in_year or any(ch not in "0124" for ch in body):
        # isdayoff отвечает кодом/текстом ошибки, если года ещё нет
        raise CalendarError(f"Календарь на {year} пока недоступен (ответ: {body[:40]!r})")
    return body


def store_year(db, year, body):
    d = date(year, 1, 1)
    for code in body:
        t = int(code)
        db.upsert_calendar_day(d.isoformat(), t, norm_for_type(t))
        d += timedelta(days=1)
    db.commit()
    return len(body)


def ensure_year(db, year, force=False):
    """Загружает год в БД, если его там ещё нет (или force=True).

    Возвращает количество записанных дней (0, если год уже был в кэше).
    """
    if not force and db.calendar_has_year(year):
        return 0
    return store_year(db, year, fetch_year_string(year))


def fallback_day_type(d):
    return DAYOFF if d.weekday() >= 5 else WORKDAY
