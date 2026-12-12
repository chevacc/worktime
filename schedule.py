"""График работы человека и отметки дней: сколько часов ПЛАНИРУЕТСЯ в конкретный день.

Типы графиков:
  calendar   пятидневка по производственному календарю РФ: норма дня `hours`
             (8 для 40-часовой недели, 7,2 для 36-часовой), в предпраздничные дни
             на час меньше (ст. 95 ТК РФ), выходные и праздники 0;
  cycle      сменный график по циклу: `pattern` задаёт часы по дням цикла
             (2/2 по 12 ч = [12, 12, 0, 0], сутки через трое = [24, 0, 0, 0]),
             `anchor` это дата первого дня цикла. Праздники сменщиков по умолчанию
             не освобождают (работают по графику), можно включить follow_holidays.

day_start: час начала «учётных суток». Для пятидневки 0 (полночь). Для суточной
смены 08:00→08:00 это 8, для ночной 20:00→08:00, например, 12: тогда смена целиком
попадает в один учётный день, а не режется полуночью пополам.

Приоритет при определении плана на день:
  1) личная отметка человека (отпуск, больничный, рабочий день с N часами…);
  2) график (calendar с учётом правок производственного календаря).
"""
import json
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

import prod_calendar

# --------------------------------------------------------------- отметки дней
# kind -> (название, код в стиле табеля Т-13, план: "zero" | "schedule" | "custom",
#          засчитывать план как отработанный)
MARKS = {
    "vacation": ("отпуск", "ОТ", "zero", False),
    "sick": ("больничный", "Б", "zero", False),
    "unpaid": ("без сохранения", "ДО", "zero", False),
    "trip": ("командировка", "К", "schedule", True),
    "remote": ("удалённо", "Я", "schedule", True),
    "off": ("выходной", "В", "zero", False),
    "work": ("рабочий день", "Я", "custom", False),
}
MARK_ORDER = ["vacation", "sick", "trip", "remote", "unpaid", "off", "work"]
ABSENCE_KINDS = {"vacation", "sick", "unpaid"}   # уважительное отсутствие: не «неявка»

# правки производственного календаря (для всех): day_type isdayoff
CAL_OVERRIDE_TYPES = {
    prod_calendar.WORKDAY: "рабочий",
    prod_calendar.DAYOFF: "выходной/праздник",
    prod_calendar.SHORT: "сокращённый (−1 ч)",
}


@dataclass
class Schedule:
    type: str = "calendar"            # calendar | cycle
    hours: float = 8.0                # норма дня для calendar
    pattern: list = field(default_factory=lambda: [12.0, 12.0, 0.0, 0.0])
    anchor: str = ""                  # YYYY-MM-DD, первый день цикла
    day_start: int = 0                # час начала учётных суток (0..23)
    follow_holidays: bool = False     # cycle: праздники считать выходными
    lunch_minutes: int = 0            # вычет обеда (0: не вычитать)
    lunch_min_presence: float = 4.0   # …если за день в сети не меньше, ч
    preset: str = "5/2, 40 ч"

    # ---------------------------------------------------------------- json
    def to_json(self):
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, s, defaults=None):
        data = dict(defaults or {})
        try:
            data.update(json.loads(s or "{}"))
        except ValueError:
            pass
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        sch = cls(**known)
        sch.pattern = [float(x) for x in (sch.pattern or [0])]
        sch.day_start = int(sch.day_start) % 24
        return sch

    # ---------------------------------------------------------------- plan
    def base_plan(self, d, cal_type):
        """План по графику (без личных отметок). cal_type: тип дня календаря."""
        if self.type == "cycle":
            if self.follow_holidays and cal_type == prod_calendar.DAYOFF and d.weekday() < 5:
                return 0.0
            anchor = date.fromisoformat(self.anchor) if self.anchor else date(2026, 1, 1)
            return float(self.pattern[(d - anchor).days % len(self.pattern)])
        return prod_calendar.norm_for_type(cal_type, self.hours)

    def describe(self):
        name = "" if self.preset.startswith("Свой") else f"{self.preset}: "
        lunch = f", обед {self.lunch_minutes} мин" if self.lunch_minutes else ""
        if self.type == "cycle":
            pat = "/".join(f"{h:g}" for h in self.pattern)
            anchor = date.fromisoformat(self.anchor).strftime("%d.%m.%Y") if self.anchor else "?"
            start = f", учётные сутки с {self.day_start:02d}:00" if self.day_start else ""
            return f"{name}цикл {pat} ч с {anchor}{start}{lunch}"
        return f"{name}пятидневка по производственному календарю, {self.hours:g} ч/день{lunch}"

    def preview(self, start, days, cal_types):
        """Строка вида 'Р Р В В Р Р' для визуальной проверки графика."""
        out = []
        for i in range(days):
            d = start + timedelta(days=i)
            t = cal_types.get(d.isoformat(), prod_calendar.fallback_day_type(d))
            p = self.base_plan(d, t)
            out.append(f"{p:g}" if p else "·")
        return out


# пресеты: (название, параметры)
PRESETS = [
    ("5/2, 40 ч", dict(type="calendar", hours=8.0, day_start=0)),
    ("5/2, 36 ч", dict(type="calendar", hours=7.2, day_start=0)),
    ("2/2 по 12 ч, дневные (08–20)", dict(type="cycle", pattern=[12, 12, 0, 0], day_start=0)),
    ("2/2 по 12 ч, ночные (20–08)", dict(type="cycle", pattern=[12, 12, 0, 0], day_start=12)),
    ("Сутки через трое (24/72)", dict(type="cycle", pattern=[24, 0, 0, 0], day_start=8)),
    ("Сутки через двое (24/48)", dict(type="cycle", pattern=[24, 0, 0], day_start=8)),
    ("Свой график…", dict()),
]


def mark_plan(kind, plan_hours, base):
    """План с учётом личной отметки."""
    _, _, rule, _ = MARKS[kind]
    if rule == "zero":
        return 0.0
    if rule == "custom":
        return float(plan_hours) if plan_hours is not None else base
    return base


def parse_pattern(text):
    """'12 12 0 0' / '12,12,0,0' -> [12.0, 12.0, 0.0, 0.0]; ValueError при ошибке."""
    parts = text.replace(",", " ").replace(";", " ").split()
    vals = [float(p.replace("ч", "")) for p in parts]
    if not vals or len(vals) > 60 or any(v < 0 or v > 24 for v in vals):
        raise ValueError("цикл: от 1 до 60 чисел, каждое 0…24")
    return vals
