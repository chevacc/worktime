"""Главное окно: живой статус, карточки периода, хронология и таблица по дням."""
from datetime import date, datetime

from PyQt6.QtCore import QDate, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

import clock
import reports
from database import TS_FMT, TYPE_CHECKIN
from reports import WEEKDAYS, ReportSettings, fmt_hm
from schedule import CAL_OVERRIDE_TYPES, MARK_ORDER, MARKS
from ui_dialogs import DayDetailsDialog, DayMarkDialog, ManualEntryDialog
from ui_style import (AUTO, EXCLUDED, LIVE, MANUAL, MARK_COLORS, NEGATIVE, POSITIVE,
                      TEXT_MUTED, TODAY_BG, WEEKEND_BG, colored)
from ui_timeline import TimelineWidget, day_tooltip

COLS = ["Дата", "День", "Код", "Тип дня", "Приход", "Уход", "Wi-Fi", "Вручную", "Итого",
        "План", "Δ"]
C_TOTAL, C_DIFF = 8, 10


class Card(QFrame):
    def __init__(self, title):
        super().__init__()
        self.setObjectName("card")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 7, 10, 7)
        v.setSpacing(2)
        self.title = QLabel(title)
        self.title.setObjectName("cardTitle")
        self.value = QLabel("–")
        self.value.setObjectName("cardValue")
        self.hint = QLabel("")
        self.hint.setObjectName("cardHint")
        for w in (self.title, self.value, self.hint):
            v.addWidget(w)

    def set(self, value, hint="", color=None):
        self.value.setText(value)
        self.value.setStyleSheet(f"color:{color};" if color else "")
        self.hint.setText(hint)


class MainWindow(QMainWindow):
    settingsChanged = pyqtSignal()
    periodChanged = pyqtSignal(int, int)      # годы, которые нужны календарю
    dataChanged = pyqtSignal()                # ручные правки, обновить трей

    def __init__(self, db, config):
        super().__init__()
        self.db = db
        self.config = config
        self.rows = []
        self.router_state = ("", None)
        self.setWindowTitle("Учёт рабочего времени по Wi-Fi")
        self.resize(1080, 780)
        self._build()
        self.reload_persons()
        self.set_month(clock.today().year, clock.today().month)

    @property
    def settings(self):
        return ReportSettings.from_config(self.config)

    # ================================================================ UI
    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 8)
        root.setSpacing(12)

        status = QFrame()
        status.setObjectName("statusCard")
        sl = QGridLayout(status)
        sl.setContentsMargins(16, 12, 16, 12)
        self.dot = QLabel("●")
        self.dot.setStyleSheet(f"font-size:20pt; color:{TEXT_MUTED};")
        self.big_status = QLabel("Ожидание первого опроса…")
        self.big_status.setObjectName("bigStatus")
        self.sub_status = QLabel("")
        self.sub_status.setObjectName("muted")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setRange(0, 1000)
        self.leave = QLabel("")
        self.leave.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.leave.setStyleSheet("font-size:11pt;")
        sl.addWidget(self.dot, 0, 0, 2, 1)
        sl.addWidget(self.big_status, 0, 1)
        sl.addWidget(self.leave, 0, 2, 2, 1)
        sl.addWidget(self.sub_status, 1, 1)
        sl.addWidget(self.progress, 2, 0, 1, 3)
        sl.setColumnStretch(1, 1)
        root.addWidget(status)

        nav = QHBoxLayout()
        self.person_box = QComboBox()
        self.person_box.setMinimumWidth(170)
        self.person_box.currentIndexChanged.connect(self.refresh)
        nav.addWidget(self.person_box)
        nav.addSpacing(16)
        prev_b = QPushButton("◀")
        prev_b.setObjectName("nav")
        prev_b.clicked.connect(lambda: self.shift_month(-1))
        self.period_label = QLabel()
        self.period_label.setObjectName("periodLabel")
        self.period_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        next_b = QPushButton("▶")
        next_b.setObjectName("nav")
        next_b.clicked.connect(lambda: self.shift_month(1))
        today_b = QPushButton("Сегодня")
        today_b.clicked.connect(lambda: self.set_month(clock.today().year, clock.today().month))
        for w in (prev_b, self.period_label, next_b, today_b):
            nav.addWidget(w)
        nav.addStretch()
        nav.addWidget(QLabel("с"))
        self.from_date = QDateEdit()
        self.to_date = QDateEdit()
        for de in (self.from_date, self.to_date):
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd.MM.yyyy")
            de.dateChanged.connect(self._dates_edited)
        nav.addWidget(self.from_date)
        nav.addWidget(QLabel("по"))
        nav.addWidget(self.to_date)
        root.addLayout(nav)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.c_total = Card("Отработано")
        self.c_norm = Card("План по сегодня")
        self.c_balance = Card("Баланс")
        self.c_left = Card("Осталось до плана периода")
        for c in (self.c_total, self.c_norm, self.c_balance, self.c_left):
            cards.addWidget(c)
        root.addLayout(cards)

        self.tabs = QTabWidget()
        self.timeline = TimelineWidget()
        self.timeline.dayActivated.connect(self.open_day)
        self.timeline.dayMenuRequested.connect(lambda d, pos: self._day_menu([d], pos))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        tl_wrap = QWidget()
        tl_v = QVBoxLayout(tl_wrap)
        tl_v.setContentsMargins(4, 4, 4, 4)
        tl_v.addWidget(self.timeline)
        tl_v.addStretch()
        scroll.setWidget(tl_wrap)
        self.tabs.addTab(scroll, "Хронология")
        # легенда вне прокрутки: видна при любом размере окна
        self.legend = legend = QLabel("&nbsp;&nbsp;&nbsp;".join([
            colored("■", AUTO) + " Wi-Fi", colored("■", LIVE) + " сейчас",
            colored("■", MANUAL) + " вручную", colored("■", EXCLUDED) + " исключено",
            colored("■", MARK_COLORS["vacation"]) + " отпуск",
            colored("■", MARK_COLORS["sick"]) + " больничный",
            colored("⚠", "#d97706") + " проверить день"]))
        legend.setObjectName("muted")
        legend.setContentsMargins(4, 0, 0, 0)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setShowGrid(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.cellDoubleClicked.connect(lambda r, _c: self.open_day(self.rows[r]["date"]))
        self.tabs.addTab(self.table, "Таблица")
        root.addWidget(self.tabs, 1)
        root.addWidget(legend)
        self.tabs.currentChanged.connect(lambda i: legend.setVisible(i == 0))

        actions = QHBoxLayout()
        self.checkin_btn = QPushButton("▶ Отметить приход")
        self.checkin_btn.setObjectName("checkin")
        self.checkin_btn.setToolTip("Если телефон забыт дома или разрядился, "
                                    "отметьте приход и уход вручную")
        self.checkin_btn.clicked.connect(lambda: self.toggle_checkin())
        add_btn = QPushButton("＋ Время")
        add_btn.clicked.connect(lambda: self._manual(False))
        excl_btn = QPushButton("− Исключить")
        excl_btn.clicked.connect(lambda: self._manual(True))
        mark_btn = QPushButton("Отметить дни…")
        mark_btn.setToolTip("Отпуск, больничный, командировка, рабочая суббота, правка календаря")
        mark_btn.clicked.connect(lambda: self.mark_days(self._selected_dates()))
        reports_btn = QPushButton("Отчёты…")
        reports_btn.setObjectName("primary")
        reports_btn.clicked.connect(self.open_reports)
        settings_btn = QPushButton("Настройки")
        settings_btn.clicked.connect(lambda: self.open_settings())
        for b in (self.checkin_btn, add_btn, excl_btn, mark_btn):
            actions.addWidget(b)
        actions.addStretch()
        actions.addWidget(reports_btn)
        actions.addWidget(settings_btn)
        root.addLayout(actions)

        self.router_label = QLabel()
        self.router_label.setContentsMargins(13, 0, 0, 0)   # + 3 px самой строки = 16, как у окна
        self.statusBar().addWidget(self.router_label, 1)

    # ================================================================ persons
    def reload_persons(self):
        cur = self.person_box.currentData()
        self.person_box.blockSignals(True)
        self.person_box.clear()
        for p in self.db.get_persons():
            devs = self.db.get_devices(person_id=p["id"])
            tracked = any(d["is_tracked"] for d in devs)
            self.person_box.addItem(p["name"] + ("" if tracked else " (не учитывается)"), p["id"])
        idx = self.person_box.findData(cur if cur is not None else self.config.get("tray_person_id"))
        self.person_box.setCurrentIndex(max(0, idx))
        self.person_box.setVisible(self.person_box.count() > 1)
        self.person_box.blockSignals(False)

    def person_id(self):
        return self.person_box.currentData()

    def person_name(self):
        return self.person_box.currentText().replace(" (не учитывается)", "")

    # ================================================================ period
    def set_month(self, year, month):
        self._set_range(*reports.month_bounds(year, month))

    def shift_month(self, delta):
        d = self.from_date.date().toPyDate()
        m = d.month - 1 + delta
        self.set_month(d.year + m // 12, m % 12 + 1)

    def _set_range(self, first, last):
        for de, d in ((self.from_date, first), (self.to_date, last)):
            de.blockSignals(True)
            de.setDate(QDate(d.year, d.month, d.day))
            de.blockSignals(False)
        self.refresh()
        self.periodChanged.emit(first.year, last.year)

    def _dates_edited(self):
        self.refresh()
        self.periodChanged.emit(self.from_date.date().year(), self.to_date.date().year())

    def _period(self):
        a, b = self.from_date.date().toPyDate(), self.to_date.date().toPyDate()
        return min(a, b), max(a, b)

    def _period_title(self, d0, d1):
        if (d0, d1) == reports.month_bounds(d0.year, d0.month):
            return f"{reports.MONTHS[d0.month - 1]} {d0.year}"
        return f"{d0:%d.%m} – {d1:%d.%m.%Y}"

    # ================================================================ refresh
    def refresh(self):
        if not hasattr(self, "table"):
            return
        d0, d1 = self._period()
        pid = self.person_id()
        self.period_label.setText(self._period_title(d0, d1))
        if pid is None:
            self.rows = []
        else:
            self.rows = reports.daily_breakdown(self.db, pid, d0.isoformat(), d1.isoformat(),
                                                self.settings)
        self.timeline.set_rows(self.rows)
        self._fill_table()
        self._fill_cards()
        self.refresh_status()

    def _fill_cards(self):
        if not self.rows:
            for c in (self.c_total, self.c_norm, self.c_balance, self.c_left):
                c.set("–")
            return
        s = reports.period_summary(self.rows)
        all_past = not any(r["is_future"] or r["is_today"] for r in self.rows)
        all_future = all(r["is_future"] for r in self.rows)
        self.c_total.set(fmt_hm(s["total"]),
                         f"дней с работой: {s['worked_days']} из {s['work_days']} по плану")
        self.c_norm.title.setText("План за период" if all_past or all_future else "План по сегодня")
        hint = f"план периода {fmt_hm(s['plan'])}"
        absent = [f"{t} {n} дн" for t, n in (("отпуск", s["vacation_days"]),
                                              ("больн.", s["sick_days"])) if n]
        if absent:
            hint += " · " + ", ".join(absent)
        if s["calendar_missing"]:
            hint += " · без календаря!"
        self.c_norm.set(fmt_hm(s["plan_to_date"]), hint)
        bal = s["balance"]
        bal_hint = "переработка" if bal >= 0 else "недоработка"
        sch = reports.load_schedule(self.db, self.person_id())
        if sch.type == "cycle":
            bal_hint += f" · по произв. календарю {fmt_hm(s['prod_balance'], plus=True)}"
        if s["night"]:
            bal_hint += f" · ночных {fmt_hm(s['night'])}"
        self.c_balance.set(fmt_hm(bal, plus=True), bal_hint, POSITIVE if bal >= 0 else NEGATIVE)
        if s["remaining"] > 0 and not all_past:
            left_days = sum(1 for r in self.rows if r["is_future"] and r["plan"])
            hint = (f"≈ {fmt_hm(s['remaining'] / left_days)} в день, осталось смен/дней: "
                    f"{left_days}"
                    if left_days else "")
            self.c_left.set(fmt_hm(s["remaining"]), hint)
        else:
            self.c_left.set("0:00", "план периода выполнен" if s["total"] >= s["plan"] else "")

    def _fill_table(self):
        self.table.setRowCount(len(self.rows))
        bold = QFont(self.font())
        bold.setBold(True)
        for i, r in enumerate(self.rows):
            d = datetime.strptime(r["date"], "%Y-%m-%d")
            last_out = ""
            if r["last_out"]:
                last_out = "сейчас" if (r["in_progress"] and r["is_today"]) else \
                    reports.fmt_clock(r["last_out"], r["day_start"])
            if r["is_future"] or (not r["plan"] and not r["total"]):
                diff = ""
            elif r["in_progress"] and r["is_today"]:
                diff = "идёт"
            else:
                diff = fmt_hm(r["diff"], plus=True)
            vals = [
                f"{d:%d.%m.%Y}", WEEKDAYS[r["weekday"]], r["code"], r["day_label"],
                reports.fmt_clock(r["first_in"], r["day_start"]), last_out,
                fmt_hm(r["auto"]) if r["auto_raw"] else "",
                fmt_hm(r["manual"] + r["credited"]) if (r["manual"] or r["credited"]) else "",
                fmt_hm(r["total"]) if r["total"] else "",
                fmt_hm(r["plan"]) if r["plan"] else "",
                diff,
            ]
            tip = day_tooltip(r)
            for j, v in enumerate(vals):
                warn = j == C_TOTAL and (r["long_day"] or r["checkin_warn"])
                it = QTableWidgetItem(v + (" ⚠" if warn else ""))
                it.setToolTip(tip)
                if j >= 4:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if j == 2:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if r["is_today"]:
                    it.setBackground(QColor(TODAY_BG))
                    it.setFont(bold)
                elif r["plan"] == 0:
                    it.setBackground(QColor(WEEKEND_BG))
                if r["is_future"]:
                    it.setForeground(QColor("#9ca3af"))
                self.table.setItem(i, j, it)
            if r["mark"]:
                self.table.item(i, 3).setForeground(QColor(MARK_COLORS[r["mark"]["kind"]]))
            if vals[C_DIFF]:
                self.table.item(i, C_DIFF).setForeground(QColor(
                    LIVE if diff == "идёт" else POSITIVE if r["diff"] >= 0 else NEGATIVE))

    # ================================================================ status
    def set_router_state(self, text, ok):
        self.router_state = (text, ok)
        self.router_label.setText(text)

    def refresh_status(self):
        pid = self.person_id()
        if pid is None:
            self.big_status.setText("Нет ни одного человека")
            self.sub_status.setText("Откройте «Настройки → Люди и графики» и добавьте себя и телефон.")
            self.leave.setText("")
            self.progress.setValue(0)
            self.checkin_btn.setEnabled(False)
            return None
        self.checkin_btn.setEnabled(True)
        st = reports.today_status(self.db, pid, self.settings)
        self.checkin_btn.setText("■ Отметить уход" if st["checkin"] else "▶ Отметить приход")
        ok = self.router_state[1]
        if st["in_office"]:
            color = LIVE
            head = f"На работе · пришёл в {st['first_in']:%H:%M}" if st["first_in"] else "На работе"
            if st["checkin"]:
                head += " (отмечено вручную)"
        elif ok is False:
            color = "#d97706"
            head = "Роутер недоступен"
        else:
            color = TEXT_MUTED
            last = st["row"]["last_out"]
            head = f"Не на работе · ушёл в {last:%H:%M}" if last else "Не на работе"
        self.dot.setStyleSheet(f"font-size:20pt; color:{color};")
        norm = st["norm"]
        label = st["row"]["day_label"]
        self.big_status.setText(
            f"{head} · сегодня {fmt_hm(st['worked'])}" + (f" из {fmt_hm(norm)}" if norm else ""))
        self.progress.setValue(int(1000 * min(1.0, st["worked"] / norm)) if norm else 0)
        mb = st["month_balance"]
        sub = [label] if not norm or st["row"]["mark"] else []
        if ok is False:
            sub.append(self.router_state[0])
        self.sub_status.setText(" · ".join(sub))
        if st["in_office"] and norm:
            if st["remaining"] <= 0:
                self.leave.setText(colored("План дня выполнен ✓", POSITIVE, True))
            else:
                lb, bb = st["leave_at_balance"], st["balance_before"]
                if mb >= 0:
                    bal_txt = "с учётом переработки за месяц можно уйти сейчас"
                elif bb > 0 and lb:
                    bal_txt = f"с учётом {fmt_hm(bb, plus=True)} за прошлые дни можно уйти в {lb:%H:%M}"
                else:
                    bal_txt = f"недоработка за прошлые дни {fmt_hm(-bb)}" if bb < -0.01 else ""
                self.leave.setText(f"План дня будет выполнен в <b>{st['leave_at']:%H:%M}</b><br>"
                                   + colored(bal_txt, TEXT_MUTED))
        else:
            self.leave.setText("")
        return st

    # ================================================================ actions
    def toggle_checkin(self, pid=None):
        pid = pid if pid is not None else self.person_id()
        if pid is None:
            return
        now = clock.now()
        sch = reports.load_schedule(self.db, pid)
        day = reports.accounting_date(now, sch.day_start)
        open_ = self.db.get_open_checkin(pid, day.isoformat())
        if open_:
            self.db.update_manual_entry(open_["id"], end_ts=now.strftime(TS_FMT))
            self.statusBar().showMessage(f"Уход отмечен в {now:%H:%M}", 5000)
        else:
            self.db.add_manual_entry(pid, day.isoformat(), now.strftime(TS_FMT), None, None,
                                     TYPE_CHECKIN, "отмечено кнопкой")
            self.statusBar().showMessage(f"Приход отмечен в {now:%H:%M}. Не забудьте отметить "
                                         "уход, иначе день не засчитается.", 8000)
        self.refresh()
        self.dataChanged.emit()

    def _selected_dates(self):
        if self.tabs.currentIndex() == 1:
            rows = sorted({i.row() for i in self.table.selectedItems()})
            if rows:
                return [self.rows[r]["date"] for r in rows]
        return [clock.today().isoformat()]

    def _table_menu(self, pos):
        self._day_menu(self._selected_dates(), self.table.viewport().mapToGlobal(pos))

    def _day_menu(self, dates, global_pos):
        pid = self.person_id()
        if pid is None or not dates:
            return
        menu = QMenu(self)
        label = dates[0] if len(dates) == 1 else f"{len(dates)} дн."
        if len(dates) == 1:
            menu.addAction("Подробности дня…", lambda: self.open_day(dates[0]))
            menu.addAction("＋ Добавить время…", lambda: self._manual(False, dates[0]))
            menu.addAction("− Исключить интервал…", lambda: self._manual(True, dates[0]))
            menu.addSeparator()
        sub = menu.addMenu(f"Отметить для «{self.person_name()}» ({label})")
        for k in MARK_ORDER:
            if k == "work":
                sub.addAction("рабочий день (свой план)…", lambda: self.mark_days(dates))
            else:
                sub.addAction(f"{MARKS[k][0]}  ({MARKS[k][1]})",
                              lambda k=k: self._apply_mark(dates, k))
        menu.addAction("Снять личную отметку", lambda: self._apply_mark(dates, None))
        cal = menu.addMenu(f"Производственный календарь для всех ({label})")
        for t, name in CAL_OVERRIDE_TYPES.items():
            cal.addAction(f"сделать: {name}", lambda t=t: self._apply_calendar(dates, t))
        cal.addAction("вернуть как в isdayoff.ru", lambda: self._apply_calendar(dates, None))
        menu.exec(global_pos)

    def _apply_mark(self, dates, kind):
        pid = self.person_id()
        for d in dates:
            if kind:
                self.db.set_day_mark(pid, d, kind)
            else:
                self.db.clear_day_mark(pid, d)
        self.refresh()
        self.dataChanged.emit()

    def _apply_calendar(self, dates, day_type):
        if day_type is not None:
            ok = QMessageBox.question(
                self, "Правка календаря",
                f"Изменить производственный календарь для ВСЕХ ({len(dates)} дн.)?\n"
                "Правка не затирается при обновлении календаря с isdayoff.ru.")
            if ok != QMessageBox.StandardButton.Yes:
                return
        for d in dates:
            if day_type is None:
                self.db.clear_calendar_override(d)
            else:
                self.db.set_calendar_override(d, day_type, "правка вручную")
        self.refresh()
        self.dataChanged.emit()

    def mark_days(self, dates):
        pid = self.person_id()
        if pid is None:
            return
        a, b = date.fromisoformat(min(dates)), date.fromisoformat(max(dates))
        if DayMarkDialog(self.db, pid, self.person_name(), a, b, self).exec():
            self.refresh()
            self.dataChanged.emit()

    def open_day(self, date_str):
        pid = self.person_id()
        if pid is None:
            return
        dlg = DayDetailsDialog(self.db, pid, self.person_name(), date_str, self.settings, self)
        dlg.exec()
        if dlg.changed:
            self.refresh()
            self.dataChanged.emit()

    def _manual(self, exclude, date_str=None):
        pid = self.person_id()
        if pid is None:
            QMessageBox.warning(self, "Нет человека", "Сначала добавьте себя в настройках.")
            return
        sch = reports.load_schedule(self.db, pid)
        day = date_str or reports.accounting_date(clock.now(), sch.day_start).isoformat()
        dlg = ManualEntryDialog(self.db, pid, self, day, exclude, day_start=sch.day_start)
        if dlg.exec():
            self.refresh()
            self.dataChanged.emit()

    def open_reports(self):
        from ui_reports import ReportDialog
        d0, d1 = self._period()
        ReportDialog(self.db, self.settings, self.person_id(), self, d0, d1).exec()

    def open_settings(self, tab=0):
        from ui_settings import SettingsDialog
        dlg = SettingsDialog(self.db, self.config, self, start_tab=tab)
        if dlg.exec():
            self.reload_persons()
            self.refresh()
            self.settingsChanged.emit()
