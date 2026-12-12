"""Диалоги учёта: ручная запись/исключение, карточка дня, отметки дней и правки календаря."""
from datetime import date, datetime, timedelta

from PyQt6.QtCore import QDate, QTime, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDateEdit, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
    QTimeEdit, QVBoxLayout, QWidget,
)

import reports
from database import TS_FMT, TYPE_CHECKIN, TYPE_EXCLUDE, parse_ts
from schedule import CAL_OVERRIDE_TYPES, MARK_ORDER, MARKS
from ui_style import AUTO, EXCLUDED, MANUAL, MARK_COLORS, TEXT_MUTED
from ui_timeline import TimelineWidget

MANUAL_TYPES = ["правка", "работа на выезде", "удалённо", "командировка", TYPE_CHECKIN]


def muted(text):
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    lbl.setWordWrap(True)
    return lbl


def ok_cancel(ok_text="Сохранить"):
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                          QDialogButtonBox.StandardButton.Cancel)
    bb.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
    bb.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
    return bb


def qdate(d):
    return QDate(d.year, d.month, d.day)


# ======================================================================
class ManualEntryDialog(QDialog):
    """Ручная запись: интервал (в т.ч. через полночь) или количество часов; исключение.

    entry: существующая запись для редактирования; day_start: начало учётных суток
    человека: время раньше него относится к следующей календарной дате.
    """

    def __init__(self, db, person_id, parent=None, preset_date=None, exclude=False,
                 preset_range=None, entry=None, day_start=0):
        super().__init__(parent)
        self.db, self.person_id, self.entry, self.day_start = db, person_id, entry, day_start
        title = "Изменить запись" if entry else (
            "Исключить интервал" if exclude else "Добавить время вручную")
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        self._build()
        if entry:
            self._load(entry)
        else:
            if exclude:
                self.type_box.setCurrentText(TYPE_EXCLUDE)
            if preset_date:
                self.date_edit.setDate(QDate.fromString(preset_date, "yyyy-MM-dd"))
            if preset_range:
                self._set_range(*preset_range)

    def _build(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.type_box = QComboBox()
        self.type_box.addItems(MANUAL_TYPES + [TYPE_EXCLUDE])
        self.type_box.setEditable(True)            # свой тип можно просто вписать
        form.addRow("Тип:", self.type_box)
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd.MM.yyyy, ddd")
        form.addRow("Учётный день:", self.date_edit)
        layout.addLayout(form)

        self.mode_range = QRadioButton("Интервал времени")
        self.mode_hours = QRadioButton("Только количество часов")
        grp = QButtonGroup(self)
        grp.addButton(self.mode_range)
        grp.addButton(self.mode_hours)
        self.mode_range.setChecked(True)
        layout.addWidget(self.mode_range)

        row = QHBoxLayout()
        self.start_time = QTimeEdit(QTime(9, 0))
        self.end_time = QTimeEdit(QTime(18, 0))
        for t in (self.start_time, self.end_time):
            t.setDisplayFormat("HH:mm")
        # QTimeEdit не умеет показывать 24:00, поэтому при «до конца суток» вместо него
        # показываем неактивное поле с концом учётных суток
        self.end_fixed = QLineEdit(f"{self.day_start % 24 or 24:02d}:00")
        self.end_fixed.setEnabled(False)
        self.end_fixed.setFixedWidth(self.end_time.sizeHint().width())
        self.till_end = QCheckBox("до конца суток")
        self.open_end = QCheckBox("ещё не ушёл")
        self.till_end.toggled.connect(self._sync)
        self.open_end.toggled.connect(self._sync)
        for w in (QLabel("с"), self.start_time, QLabel("по"), self.end_time, self.end_fixed,
                  self.till_end, self.open_end):
            row.addWidget(w)
        row.addStretch()
        self.range_widget = QWidget()
        self.range_widget.setLayout(row)
        layout.addWidget(self.range_widget)

        layout.addWidget(self.mode_hours)
        self.hours_spin = QDoubleSpinBox()
        self.hours_spin.setRange(0.25, 24.0)
        self.hours_spin.setSingleStep(0.5)
        self.hours_spin.setValue(8.0)
        self.hours_spin.setSuffix(" ч")
        hrow = QHBoxLayout()
        hrow.addWidget(self.hours_spin)
        hrow.addStretch()
        self.hours_widget = QWidget()
        self.hours_widget.setLayout(hrow)
        layout.addWidget(self.hours_widget)

        self.hint = muted("")
        layout.addWidget(self.hint)
        form2 = QFormLayout()
        self.comment = QLineEdit()
        self.comment.setPlaceholderText("например: телефон разрядился")
        form2.addRow("Комментарий:", self.comment)
        layout.addLayout(form2)

        self.mode_range.toggled.connect(self._sync)
        self.type_box.currentTextChanged.connect(self._sync)
        self._sync()
        bb = ok_cancel()
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        layout.addWidget(bb)

    def _type(self):
        return self.type_box.currentText().strip() or "правка"

    def _sync(self):
        excl = self._type() == TYPE_EXCLUDE
        checkin = self._type() == TYPE_CHECKIN
        if excl or checkin:
            self.mode_range.setChecked(True)
        self.mode_hours.setEnabled(not (excl or checkin))
        is_range = self.mode_range.isChecked()
        self.range_widget.setEnabled(is_range)
        self.hours_widget.setEnabled(not is_range)
        self.open_end.setVisible(checkin)
        if not checkin:
            self.open_end.setChecked(False)
        self.till_end.setEnabled(not self.open_end.isChecked())
        self.end_time.setEnabled(not (self.till_end.isChecked() or self.open_end.isChecked()))
        till_end = self.till_end.isChecked() and not self.open_end.isChecked()
        self.end_time.setVisible(not till_end)
        self.end_fixed.setVisible(till_end)
        if excl:
            text = ("Исключение вычитает интервал из учтённого времени (телефон остался в "
                    "офисе). Исходные данные не меняются, исключение можно удалить.")
        elif is_range:
            text = ("Интервал объединяется с данными Wi-Fi: если они пересекаются, время "
                    "не посчитается дважды. Если «по» раньше «с», интервал переходит через полночь.")
        else:
            text = "Часы без времени просто прибавляются к итогу дня."
        self.hint.setText(text)

    def _day(self):
        return self.date_edit.date().toPyDate()

    def _at(self, t):
        """Время суток -> datetime в рамках учётного дня."""
        dt = datetime.combine(self._day(), datetime.min.time()).replace(
            hour=t.hour(), minute=t.minute())
        if t.hour() < self.day_start:
            dt += timedelta(days=1)
        return dt

    def _set_range(self, s, e):
        self.start_time.setTime(QTime(s.hour, s.minute))
        window_end = datetime.combine(self._day(), datetime.min.time()) + \
            timedelta(days=1, hours=self.day_start)
        if e is None:
            self.open_end.setChecked(True)
        elif e >= window_end - timedelta(minutes=1):
            self.till_end.setChecked(True)
        else:
            self.end_time.setTime(QTime(e.hour, e.minute))

    def _load(self, m):
        self.type_box.setCurrentText(m["type"])
        self.date_edit.setDate(QDate.fromString(m["date"], "yyyy-MM-dd"))
        self.comment.setText(m["comment"] or "")
        if m["start_ts"]:
            self.mode_range.setChecked(True)
            self._set_range(parse_ts(m["start_ts"]),
                            parse_ts(m["end_ts"]) if m["end_ts"] else None)
        else:
            self.mode_hours.setChecked(True)
            self.hours_spin.setValue(float(m["hours"] or 0))
        self._sync()

    def _save(self):
        d = self._day().isoformat()
        fields = {"date": d, "type": self._type(), "comment": self.comment.text().strip()}
        if self.mode_range.isChecked():
            st = self._at(self.start_time.time())
            if self.open_end.isChecked():
                et = None
            elif self.till_end.isChecked():
                et = datetime.combine(self._day(), datetime.min.time()) + \
                    timedelta(days=1, hours=self.day_start)
            else:
                et = self._at(self.end_time.time())
                if et <= st:
                    et += timedelta(days=1)          # через полночь
            if et and et - st > timedelta(hours=24):
                QMessageBox.warning(self, "Ошибка", "Интервал длиннее суток.")
                return
            fields.update(start_ts=st.strftime(TS_FMT),
                          end_ts=et.strftime(TS_FMT) if et else None, hours=None)
        else:
            fields.update(start_ts=None, end_ts=None, hours=self.hours_spin.value())
        if self.entry:
            self.db.update_manual_entry(self.entry["id"], **fields)
        else:
            self.db.add_manual_entry(self.person_id, **fields)
        self.accept()


# ======================================================================
class DayMarkDialog(QDialog):
    """Отметка дней: личная (отпуск, больничный…) или правка календаря для всех."""

    def __init__(self, db, person_id, person_name, d_from, d_to=None, parent=None):
        super().__init__(parent)
        self.db, self.person_id = db, person_id
        self.setWindowTitle("Отметить дни")
        self.setMinimumWidth(480)
        v = QVBoxLayout(self)

        period = QHBoxLayout()
        self.d_from = QDateEdit(qdate(d_from))
        self.d_to = QDateEdit(qdate(d_to or d_from))
        for de in (self.d_from, self.d_to):
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd.MM.yyyy")
        for w in (QLabel("Период: с"), self.d_from, QLabel("по"), self.d_to):
            period.addWidget(w)
        period.addStretch()
        v.addLayout(period)

        self.for_person = QRadioButton(f"Только для человека: {person_name}")
        self.for_all = QRadioButton("Для всех (правка производственного календаря)")
        self.for_person.setChecked(True)
        v.addWidget(self.for_person)

        pf = QFormLayout()
        self.kind = QComboBox()
        for k in MARK_ORDER:
            self.kind.addItem(f"{MARKS[k][0]}  ({MARKS[k][1]})", k)
        self.plan = QDoubleSpinBox()
        self.plan.setRange(0, 24)
        self.plan.setSingleStep(0.5)
        self.plan.setValue(8)
        self.plan.setSuffix(" ч")
        self.kind.currentIndexChanged.connect(self._sync)
        pf.addRow("Отметка:", self.kind)
        pf.addRow("План на день:", self.plan)
        self.person_box = QWidget()
        self.person_box.setLayout(pf)
        v.addWidget(self.person_box)
        self.kind_hint = muted("")
        v.addWidget(self.kind_hint)

        v.addWidget(self.for_all)
        cf = QFormLayout()
        self.cal_type = QComboBox()
        for t, label in CAL_OVERRIDE_TYPES.items():
            self.cal_type.addItem(label, t)
        cf.addRow("День календаря:", self.cal_type)
        self.cal_box = QWidget()
        self.cal_box.setLayout(cf)
        v.addWidget(self.cal_box)
        self.cal_hint = muted("Правка календаря действует на всех с пятидневкой и не "
                              "затирается при обновлении календаря с isdayoff.ru.")
        v.addWidget(self.cal_hint)

        cform = QFormLayout()
        self.comment = QLineEdit()
        self.comment.setPlaceholderText("например: ежегодный отпуск / корпоративный выходной")
        cform.addRow("Комментарий:", self.comment)
        v.addLayout(cform)

        bb = ok_cancel("Отметить")
        self.clear_btn = bb.addButton("Снять отметки", QDialogButtonBox.ButtonRole.ResetRole)
        self.clear_btn.clicked.connect(self._clear)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.for_person.toggled.connect(self._sync)
        self._sync()

    def _dates(self):
        a, b = self.d_from.date().toPyDate(), self.d_to.date().toPyDate()
        if b < a:
            a, b = b, a
        if (b - a).days > 366:
            QMessageBox.warning(self, "Слишком длинный период", "Не больше года за раз.")
            return []
        return [a + timedelta(days=i) for i in range((b - a).days + 1)]

    def _sync(self):
        personal = self.for_person.isChecked()
        self.person_box.setEnabled(personal)
        self.cal_box.setEnabled(not personal)
        kind = self.kind.currentData()
        self.plan.setEnabled(personal and kind == "work")
        hints = {
            "vacation": "План = 0, норма периода уменьшается, отпуск не считается недоработкой.",
            "sick": "План = 0, норма периода уменьшается.",
            "unpaid": "План = 0 (отпуск без сохранения зарплаты).",
            "trip": "Если по Wi-Fi намерено меньше плана, недостающее засчитывается.",
            "remote": "Работа из дома: недостающее до плана засчитывается.",
            "off": "Выходной вне графика (отгул): план = 0, работа в этот день учитывается как «РВ».",
            "work": "Рабочий день с заданным планом (например, рабочая суббота).",
        }
        self.kind_hint.setText(hints.get(kind, "") if personal else "")

    def _save(self):
        dates = self._dates()
        if not dates:
            return
        comment = self.comment.text().strip()
        if self.for_person.isChecked():
            kind = self.kind.currentData()
            plan = self.plan.value() if kind == "work" else None
            for d in dates:
                self.db.set_day_mark(self.person_id, d.isoformat(), kind, plan, comment)
        else:
            t = self.cal_type.currentData()
            for d in dates:
                self.db.set_calendar_override(d.isoformat(), t, comment)
        self.accept()

    def _clear(self):
        dates = self._dates()
        for d in dates:
            if self.for_person.isChecked():
                self.db.clear_day_mark(self.person_id, d.isoformat())
            else:
                self.db.clear_calendar_override(d.isoformat())
        if dates:
            self.accept()


# ======================================================================
class DayDetailsDialog(QDialog):
    """Карточка дня: что намерил трекер, что поправлено руками, как получился итог."""

    def __init__(self, db, person_id, person_name, date_str, settings, parent=None):
        super().__init__(parent)
        self.db, self.person_id, self.person_name = db, person_id, person_name
        self.date_str, self.settings = date_str, settings
        self.changed = False
        d = datetime.strptime(date_str, "%Y-%m-%d")
        self.setWindowTitle(f"{person_name}, {d:%d.%m.%Y}")
        self.setMinimumWidth(740)

        v = QVBoxLayout(self)
        self.title = QLabel()
        self.title.setObjectName("bigStatus")
        v.addWidget(self.title)
        self.timeline = TimelineWidget(compact=True)
        v.addWidget(self.timeline)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Источник", "С", "По", "Длительность", "Комментарий"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hh = self.table.horizontalHeader()
        for i in range(4):
            hh.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        self.table.cellDoubleClicked.connect(lambda *_: self._edit())
        v.addWidget(self.table)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        v.addWidget(self.summary)

        btns = QHBoxLayout()
        add = QPushButton("＋ Время…")
        add.clicked.connect(lambda: self._add(False))
        excl = QPushButton("− Исключить…")
        excl.clicked.connect(lambda: self._add(True))
        self.edit_btn = QPushButton("Изменить…")
        self.edit_btn.clicked.connect(self._edit)
        self.del_btn = QPushButton("Удалить")
        self.del_btn.clicked.connect(self._delete)
        mark = QPushButton("Отметка дня…")
        mark.clicked.connect(self._mark)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        for b in (add, excl, self.edit_btn, self.del_btn, mark):
            btns.addWidget(b)
        btns.addStretch()
        btns.addWidget(close)
        v.addLayout(btns)
        self.reload()

    def reload(self):
        self.row = reports.daily_breakdown(self.db, self.person_id, self.date_str,
                                           self.date_str, self.settings)[0]
        r = self.row
        ds = r["day_start"]
        d = datetime.strptime(self.date_str, "%Y-%m-%d")
        title = f"{reports.WEEKDAYS[r['weekday']]}, {d:%d.%m.%Y} · {r['day_label']}"
        if ds.hour:
            title += f"  (сутки с {ds:%H:%M})"
        if not r["calendar_known"]:
            title += " (календарь не загружен)"
        self.title.setText(title)
        self.timeline.set_rows([r])

        items = []   # (источник, с, по, часы, комментарий, ручная запись, цвет)
        for s, e in r["raw_intervals"]:       # как намерил трекер; исключения ниже отдельно
            items.append(("Wi-Fi (авто)", s, e, (e - s).total_seconds() / 3600, "", None, AUTO))
        for s, e, m in r["manual_ranges"]:
            items.append((m["type"] + (" (идёт)" if not m["end_ts"] else ""), s,
                          e if m["end_ts"] else None, (e - s).total_seconds() / 3600,
                          m["comment"], m, MANUAL))
        for m in r["exclusions"]:
            s = parse_ts(m["start_ts"])
            e = parse_ts(m["end_ts"]) if m["end_ts"] else s
            items.append(("исключение", s, e, -(e - s).total_seconds() / 3600, m["comment"],
                          m, EXCLUDED))
        for m in r["manual_items"]:
            if not m["start_ts"]:
                items.append((m["type"], None, None, float(m["hours"]), m["comment"], m, MANUAL))
        if r["lunch"]:
            items.append(("обед (по графику)", None, None, -r["lunch"], "", None, TEXT_MUTED))
        if r["mark"]:
            k = r["mark"]["kind"]
            items.append((f"отметка: {MARKS[k][0]}", None, None, r["credited"],
                          r["mark"]["comment"] + (" (зачтено до плана)" if r["credited"] else ""),
                          None, MARK_COLORS[k]))

        self.items = items
        self.table.setRowCount(len(items))
        self.table.setFixedHeight(self.table.horizontalHeader().height() + 6 +
                                  self.table.verticalHeader().defaultSectionSize()
                                  * max(2, len(items)))
        for i, (src, s, e, h, comment, m, color) in enumerate(items):
            cells = [src, reports.fmt_clock(s, ds), reports.fmt_clock(e, ds) if e else "",
                     reports.fmt_hm(h, plus=h < 0) if h else "", comment]
            for j, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if j == 0:
                    it.setForeground(QColor(color))
                if j == 3:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(i, j, it)

        # итог: Wi-Fi − исключено + вручную − обед + зачтено = итого (сходится точно)
        parts = []
        if r["auto_raw"]:
            parts.append(f"Wi-Fi <b>{reports.fmt_hm(r['auto_raw'])}</b>")
        for sign, key, name in (("−", "excluded_auto", "исключено"), ("+", "manual", "вручную"),
                                ("−", "lunch", "обед"), ("+", "credited", "зачтено")):
            if round(r[key] * 60):
                text = f"{name} {reports.fmt_hm(r[key])}"
                parts.append(f"{sign} {text}" if parts else (text if sign == "+" else f"−{text}"))
        diff_col = "#15803d" if r["diff"] >= 0 else "#b91c1c"
        extra = []
        if r["night"]:
            extra.append(f"ночных {reports.fmt_hm(r['night'])}")
        if r["weekend_work"]:
            extra.append(f"в выходной {reports.fmt_hm(r['weekend_work'])}")
        self.summary.setText(
            " ".join(parts) + (" → " if parts else "")
            + f"итого <b>{reports.fmt_hm(r['total'])}</b>, план {reports.fmt_hm(r['plan'])}, "
            f"<span style='color:{diff_col}'><b>{reports.fmt_hm(r['diff'], plus=True)}</b></span>"
            + (f" · код <b>{r['code']}</b>" if r["code"] else "")
            + (" · " + ", ".join(extra) if extra else "")
            + ("<br><span style='color:#d97706'>⚠ Очень длинный день. Если телефон остался "
               "в офисе, исключите лишний интервал.</span>" if r["long_day"] else "")
            + ("<br><span style='color:#d97706'>⚠ Приход отмечен вручную, а уход не отмечен. "
               "Выберите отметку и нажмите «Изменить».</span>" if r["checkin_warn"] else ""))
        self._sync_buttons()

    def _selected(self):
        sel = self.table.selectedItems()
        return self.items[sel[0].row()] if sel else None

    def _sync_buttons(self):
        it = self._selected()
        editable = bool(it and it[5])
        self.edit_btn.setEnabled(editable)
        self.del_btn.setEnabled(editable)

    def _add(self, exclude):
        preset = None
        it = self._selected()
        if exclude and it and it[0] == "Wi-Fi (авто)":
            preset = (it[1], it[2])              # исключить выбранный интервал
        elif exclude and self.row["intervals"]:
            preset = self.row["intervals"][-1]
        dlg = ManualEntryDialog(self.db, self.person_id, self, self.date_str, exclude, preset,
                                day_start=self.row["day_start"].hour)
        if dlg.exec():
            self.changed = True
            self.reload()

    def _edit(self):
        it = self._selected()
        if not it or not it[5]:
            return
        dlg = ManualEntryDialog(self.db, self.person_id, self, entry=it[5],
                                day_start=self.row["day_start"].hour)
        if dlg.exec():
            self.changed = True
            self.reload()

    def _delete(self):
        it = self._selected()
        if not it or not it[5]:
            return
        if QMessageBox.question(self, "Удалить", "Удалить выбранную ручную запись?") \
                == QMessageBox.StandardButton.Yes:
            self.db.delete_manual_entry(it[5]["id"])
            self.changed = True
            self.reload()

    def _mark(self):
        d = date.fromisoformat(self.date_str)
        if DayMarkDialog(self.db, self.person_id, self.person_name, d, d, self).exec():
            self.changed = True
            self.reload()
