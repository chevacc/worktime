"""Хронология: по строке на учётный день, на шкале суток интервалы присутствия.

Синие полосы: телефон в сети; зелёная: идёт сейчас; оранжевые: ручные интервалы;
серая штриховка: исключения; бледные плашки на всю строку: отметки дня
(отпуск, больничный, командировка…) и ручные часы без времени.
Справа итог дня и отклонение от плана. Двойной щелчок открывает карточку дня,
правый щелчок открывает меню отметок. Будущие дни без данных рисуются низкими строками.
"""
import bisect
import html
import math
from datetime import datetime

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QToolTip, QWidget

import clock
import reports
from database import parse_ts
from schedule import MARKS
from ui_style import (AUTO, EXCLUDED, LIVE, MANUAL, MARK_COLORS, NEGATIVE, POSITIVE,
                      TEXT_MUTED, TODAY_BG, WEEKEND_BG)

LABEL_W = 92
TOTAL_W = 112
HEADER_H = 26
ROW_H = 25
FUTURE_H = 14   # будущие дни без отметок: низкая строка, месяц занимает меньше места
BAR_H = 13
HINT = "двойной щелчок: подробности дня, правый щелчок: отметки"


def _rel(dt, row):
    """Часы от начала учётного дня."""
    return (dt - row["day_start"]).total_seconds() / 3600.0


class TimelineWidget(QWidget):
    dayActivated = pyqtSignal(str)
    dayMenuRequested = pyqtSignal(str, object)   # дата, глобальная позиция

    def __init__(self, parent=None, compact=False):
        super().__init__(parent)
        self.rows = []
        self.compact = compact      # для карточки дня: без подписей и итогов
        self.h0, self.h1 = 7, 20
        self.offset = 0             # час начала учётных суток
        self.tops = []              # верх каждой строки; строки разной высоты
        self.setMouseTracking(True)
        self.setMinimumHeight(HEADER_H + ROW_H)

    # ---------------------------------------------------------------- data
    def set_rows(self, rows):
        self.rows = rows
        self.offset = rows[0]["day_start"].hour if rows else 0
        lo, hi = (8, 19) if self.offset == 0 else (0, 24)
        for r in rows:
            spans = list(r["intervals"]) + [(s, e) for s, e, _ in r["manual_ranges"]]
            if self.compact:    # карточка дня: виден и исключённый (заштрихованный) кусок
                spans += list(r.get("raw_intervals", []))
            for s, e in spans:
                lo = min(lo, math.floor(_rel(s, r)))
                hi = max(hi, math.ceil(_rel(e, r)))
        self.h0, self.h1 = max(-2, lo), min(34, hi)   # ночной выезд может уходить за сутки
        self.tops, y = [], HEADER_H
        for r in rows:
            self.tops.append(y)
            y += self._row_h(r)
        self.setMinimumHeight(self._content_h())
        self.update()

    def _row_h(self, r):
        low = (r["is_future"] and not self.compact and not r["mark"]
               and not r["manual_items"] and not r["intervals"])
        return FUTURE_H if low else ROW_H

    def _content_h(self):
        if not self.rows:
            return HEADER_H + ROW_H
        return self.tops[-1] + self._row_h(self.rows[-1]) + 4

    def sizeHint(self):
        return QSize(700, self._content_h())

    # ---------------------------------------------------------------- geometry
    def _bar_rect(self):
        left = 26 if self.compact else LABEL_W
        right = 28 if self.compact else TOTAL_W + 8
        return QRectF(left, 0, self.width() - left - right, self.height())

    def _x(self, hour):
        b = self._bar_rect()
        return b.left() + (hour - self.h0) / max(1, self.h1 - self.h0) * b.width()

    def _row_at(self, y):
        i = bisect.bisect_right(self.tops, y) - 1
        if 0 <= i < len(self.rows) and y < self.tops[i] + self._row_h(self.rows[i]):
            return i
        return None

    # ---------------------------------------------------------------- paint
    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        now = clock.now()
        w = self.width()
        bar = self._bar_rect()
        small = QFont(self.font())
        small.setPointSizeF(8)

        # шапка: часы (с учётом начала учётных суток)
        p.setFont(small)
        p.setPen(QColor(TEXT_MUTED))
        step = 1 if (self.h1 - self.h0) <= 14 else 2
        for k in range(self.h0, self.h1 + 1):
            hour = (k + self.offset) % 24
            if hour % step == 0:
                x = self._x(k)
                p.drawText(QRectF(x - 20, 4, 40, 16), Qt.AlignmentFlag.AlignCenter, f"{hour}:00")
        if not self.compact:
            p.drawText(QRectF(w - TOTAL_W, 4, TOTAL_W - 8, 16),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "итог · Δ")

        for r, y in zip(self.rows, self.tops):
            if self._row_h(r) == FUTURE_H:
                self._paint_future_row(p, r, y, w, small)
            else:
                self._paint_row(p, r, y, bar, w, now, small)
        p.end()

    def _paint_future_row(self, p, r, y, w, small):
        """Будущий день без данных: без сетки, дата мелким шрифтом."""
        if r["plan"] == 0:
            p.fillRect(QRectF(0, y, w, FUTURE_H), QColor(WEEKEND_BG))
        day = datetime.strptime(r["date"], "%Y-%m-%d")
        p.setFont(small)
        p.setPen(QColor("#9ca3af"))
        p.drawText(QRectF(8, y, LABEL_W - 8, FUTURE_H), Qt.AlignmentFlag.AlignVCenter,
                   f"{reports.WEEKDAYS[r['weekday']]} {day:%d.%m}")

    def _paint_row(self, p, r, y, bar, w, now, small):
        day = datetime.strptime(r["date"], "%Y-%m-%d")
        row_rect = QRectF(0, y, w, ROW_H)
        if r["is_today"]:
            p.fillRect(row_rect, QColor(TODAY_BG))
        elif r["plan"] == 0:
            p.fillRect(row_rect, QColor(WEEKEND_BG))

        for k in range(self.h0, self.h1 + 1):
            x = self._x(k)
            p.setPen(QPen(QColor("#d1d5db" if (k + self.offset) % 3 == 0 else "#e5e7eb"), 1))
            p.drawLine(QPointF(x, y + 3), QPointF(x, y + ROW_H - 3))
        cy = y + (ROW_H - BAR_H) / 2

        if not self.compact:
            f = QFont(self.font())
            f.setBold(r["is_today"])
            p.setFont(f)
            p.setPen(QColor("#9ca3af" if r["is_future"] else
                            (TEXT_MUTED if r["plan"] == 0 else "#111827")))
            p.drawText(QRectF(8, y, LABEL_W - 8, ROW_H), Qt.AlignmentFlag.AlignVCenter,
                       f"{reports.WEEKDAYS[r['weekday']]} {day:%d.%m}")

        def seg(s, e, color, brush=None, radius=4.0):
            x1, x2 = self._x(_rel(s, r)), self._x(_rel(e, r))
            rect = QRectF(x1, cy, max(2.0, x2 - x1), BAR_H)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(brush or QColor(color))
            p.drawRoundedRect(rect, radius, radius)

        # плашка на всю строку: отметка дня и/или ручные часы без времени
        badges = []
        if r["mark"]:
            kind = r["mark"]["kind"]
            txt = MARKS[kind][0]
            if r["credited"]:
                txt += f", зачтено {reports.fmt_hm(r['credited'])}"
            if r["mark"]["comment"]:
                txt += f": {r['mark']['comment']}"
            badges.append((txt, MARK_COLORS.get(kind, MANUAL)))
        hours_only = [m for m in r["manual_items"] if not m.get("start_ts")]
        if hours_only:
            badges.append((", ".join(f"{m['type']} {reports.fmt_hm(m['hours'])}"
                                     for m in hours_only), MANUAL))
        if badges:
            rect = QRectF(bar.left(), cy, bar.width(), BAR_H)
            color = QColor(badges[0][1])
            fill = QColor(color)
            fill.setAlpha(40)
            p.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
            p.setBrush(fill)
            p.drawRoundedRect(rect, 4, 4)
            p.setPen(color.darker(160))
            p.setFont(small)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, " · ".join(t for t, _ in badges))

        p.save()
        p.setClipRect(QRectF(bar.left(), y, bar.width(), ROW_H))
        for k, (s, e) in enumerate(r["intervals"]):
            live = r["in_progress"] and k == len(r["intervals"]) - 1 and r["is_today"]
            seg(s, e, LIVE if live else AUTO)
        for s, e, m in r["manual_ranges"]:
            seg(s, e, LIVE if (m.get("end_ts") is None and r["is_today"]) else MANUAL)
        for m in r["exclusions"]:
            if m.get("start_ts") and m.get("end_ts"):
                seg(parse_ts(m["start_ts"]), parse_ts(m["end_ts"]), EXCLUDED,
                    QBrush(QColor(EXCLUDED), Qt.BrushStyle.BDiagPattern), 2)
        p.restore()

        if r["is_today"]:
            x = self._x(_rel(now, r))
            if bar.left() <= x <= bar.right():
                p.setPen(QPen(QColor("#ef4444"), 1.5))
                p.drawLine(QPointF(x, y + 2), QPointF(x, y + ROW_H - 2))

        if self.compact:
            return
        if r["total"] > 0 or (r["plan"] > 0 and not r["is_future"]) or r["mark"]:
            tr = QRectF(w - TOTAL_W, y, TOTAL_W - 8, ROW_H)
            p.setFont(QFont(self.font()))
            p.setPen(QColor("#111827"))
            if r["total"]:
                total = reports.fmt_hm(r["total"])
            else:
                total = r["code"] if r["code"] in ("ОТ", "Б", "ДО", "В") else "–"
            if r["is_today"] and r["in_progress"]:
                dtxt, dcol = "идёт", LIVE
            elif r["is_future"] or (r["plan"] == 0 and r["total"] == 0):
                dtxt, dcol = "", TEXT_MUTED
            else:
                dtxt = reports.fmt_hm(r["diff"], plus=True)
                dcol = POSITIVE if r["diff"] >= 0 else NEGATIVE
            p.drawText(tr.adjusted(0, 0, -56, 0),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, total)
            p.setPen(QColor(dcol))
            p.drawText(tr, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, dtxt)
        if r["long_day"] or r["checkin_warn"]:
            p.setPen(QColor("#d97706"))
            p.drawText(QRectF(bar.right() + 2, y, 16, ROW_H), Qt.AlignmentFlag.AlignCenter, "⚠")

    # ---------------------------------------------------------------- events
    def mouseMoveEvent(self, ev):
        i = self._row_at(ev.position().y())
        if i is None:
            QToolTip.hideText()
            return
        tip = day_tooltip(self.rows[i])
        if not self.compact:
            tip += f"<br><span style='color:{TEXT_MUTED}'>{HINT}</span>"
        QToolTip.showText(ev.globalPosition().toPoint(), tip, self)

    def mouseDoubleClickEvent(self, ev):
        i = self._row_at(ev.position().y())
        if i is not None:
            self.dayActivated.emit(self.rows[i]["date"])

    def contextMenuEvent(self, ev):
        i = self._row_at(ev.pos().y())
        if i is not None and not self.compact:
            self.dayMenuRequested.emit(self.rows[i]["date"], ev.globalPos())


def day_tooltip(r):
    """Подсказка дня (rich text). Пользовательский текст экранируется."""
    esc = html.escape
    day = datetime.strptime(r["date"], "%Y-%m-%d")
    head = f"<b>{reports.WEEKDAYS[r['weekday']]} {day:%d.%m.%Y}</b> · {esc(r['day_label'])}"
    if not r["calendar_known"]:
        head += " (без календаря)"
    if r["cal_comment"]:
        head += f" ({esc(r['cal_comment'])})"
    lines = [head]
    ds = r["day_start"]
    for s, e in r["intervals"]:
        lines.append(f"Wi-Fi {reports.fmt_clock(s, ds)}–{reports.fmt_clock(e, ds)} "
                     f"({reports.fmt_hm((e - s).total_seconds() / 3600)})")
    for s, en, m in r["manual_ranges"]:
        lines.append(f"{esc(m['type'])} {reports.fmt_clock(s, ds)}–"
                     f"{'…' if not m['end_ts'] else reports.fmt_clock(en, ds)} {esc(m['comment'])}")
    for m in r["exclusions"]:
        lines.append(f"исключено {m['start_ts'][11:16]}–{(m['end_ts'] or '')[11:16]} "
                     f"{esc(m['comment'])}")
    for m in r["manual_items"]:
        if not m.get("start_ts"):
            lines.append(f"{esc(m['type'])}: {reports.fmt_hm(m['hours'])} {esc(m['comment'])}")
    if r["lunch"]:
        lines.append(f"обед −{reports.fmt_hm(r['lunch'])}")
    if r["credited"]:
        lines.append(f"зачтено по отметке +{reports.fmt_hm(r['credited'])}")
    if r["night"]:
        lines.append(f"ночных {reports.fmt_hm(r['night'])}")
    lines.append(f"итого {reports.fmt_hm(r['total'])} из {reports.fmt_hm(r['plan'])}"
                 + (f" · код {r['code']}" if r["code"] else ""))
    if r["long_day"]:
        lines.append("⚠ слишком длинный день, возможно, телефон остался в офисе")
    if r["checkin_warn"]:
        lines.append("⚠ отмечен приход, но не отмечен уход")
    return "<br>".join(lines)
