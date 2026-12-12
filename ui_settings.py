"""Настройки: роутер, люди и графики работы (с устройствами), правила учёта, система.

Все изменения копятся в памяти и пишутся в базу/конфиг только по «Сохранить».
"""
from datetime import date, timedelta

from PyQt6.QtCore import QDate, Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog,
    QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QSpinBox,
    QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import autostart
from database import is_valid_mac, normalize_mac
from paths import app_dir
from router import KeeneticClient, RouterError
from reports import WEEKDAYS
from schedule import PRESETS, Schedule, parse_pattern
from ui_dialogs import muted, ok_cancel


def fmt_uptime(sec):
    if not sec:
        return ""
    if sec >= 2 * 86400:
        return f"{sec // 86400} дн"
    return f"{sec // 3600} ч {sec % 3600 // 60:02d} мин"


# ======================================================================
class RouterDevicesDialog(QDialog):
    """Список устройств, которые видит роутер, чтобы выбрать своё."""

    def __init__(self, hosts, known_macs, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Устройства в сети роутера")
        self.setMinimumSize(660, 420)
        v = QVBoxLayout(self)
        v.addWidget(muted("Включите Wi-Fi на телефоне и выберите его в списке. Сверху устройства "
                          "в сети, первыми те, что подключились последними."))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", "Имя в роутере", "Имя устройства", "MAC", "В сети"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.hosts = sorted(hosts, key=lambda h: (not h["online"], h["uptime"] or 10 ** 9))
        self.table.setRowCount(len(self.hosts))
        for i, h in enumerate(self.hosts):
            cells = ["●" if h["online"] else "○", h["name"], h["hostname"], h["mac"],
                     fmt_uptime(h["uptime"]) if h["online"] else "офлайн"]
            for j, t in enumerate(cells):
                it = QTableWidgetItem(t)
                if j == 0:
                    it.setForeground(QColor("#16a34a" if h["online"] else "#9ca3af"))
                if h["mac"] in known_macs:
                    it.setForeground(QColor("#9ca3af"))
                    it.setToolTip("уже добавлено")
                self.table.setItem(i, j, it)
        self.table.doubleClicked.connect(self.accept)
        v.addWidget(self.table)
        bb = ok_cancel("Добавить")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        if self.hosts:
            self.table.selectRow(0)

    def selected_host(self):
        rows = self.table.selectionModel().selectedRows()
        return self.hosts[rows[0].row()] if rows else None


# ======================================================================
class PeopleTab(QWidget):
    """Люди: имя, график работы, устройства. Правки держатся в памяти до сохранения."""

    def __init__(self, db, fetch_hosts, parent=None):
        super().__init__(parent)
        self.db = db
        self.fetch_hosts = fetch_hosts
        self.cal = db.get_calendar_range("0000", "9999")
        self.people = []
        for p in db.get_persons():
            self.people.append({
                "id": p["id"], "name": p["name"], "schedule": Schedule.from_json(p["schedule"]),
                "devices": [dict(d) for d in db.get_devices(person_id=p["id"])]})
        self.deleted_people, self.deleted_devices = [], []
        self._loading = False

        root = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.setFixedWidth(170)
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list)
        add_p = QPushButton("＋ Человек")
        add_p.clicked.connect(self._add_person)
        del_p = QPushButton("Удалить")
        del_p.clicked.connect(self._del_person)
        row = QHBoxLayout()
        row.addWidget(add_p)
        row.addWidget(del_p)
        left.addLayout(row)
        root.addLayout(left)

        right = QVBoxLayout()
        self.editor = QWidget()
        ev = QVBoxLayout(self.editor)
        ev.setContentsMargins(0, 0, 0, 0)

        top = QFormLayout()
        self.name = QLineEdit()
        self.name.textEdited.connect(self._name_changed)
        top.addRow("Имя:", self.name)
        ev.addLayout(top)

        g = QGroupBox("График работы")
        gl = QGridLayout(g)
        gl.setColumnStretch(3, 1)
        self.preset = QComboBox()
        for name, _ in PRESETS:
            self.preset.addItem(name)
        self.preset.currentIndexChanged.connect(self._preset_changed)
        self.kind = QComboBox()
        self.kind.addItem("пятидневка по производственному календарю", "calendar")
        self.kind.addItem("сменный по циклу", "cycle")
        self.hours = QDoubleSpinBox()
        self.hours.setRange(1, 12)
        self.hours.setSingleStep(0.1)
        self.hours.setDecimals(1)
        self.hours.setSuffix(" ч")
        self.pattern = QLineEdit()
        self.pattern.setPlaceholderText("12 12 0 0")
        self.anchor = QDateEdit()
        self.anchor.setCalendarPopup(True)
        self.anchor.setDisplayFormat("dd.MM.yyyy")
        self.day_start = QSpinBox()
        self.day_start.setRange(0, 23)
        self.day_start.setSuffix(":00")
        self.follow_holidays = QCheckBox("праздники считать выходными")
        self.lunch = QSpinBox()
        self.lunch.setRange(0, 120)
        self.lunch.setSingleStep(15)
        self.lunch.setSuffix(" мин")
        self.lunch.setSpecialValueText("не вычитать")
        self.lunch_min = QDoubleSpinBox()
        self.lunch_min.setRange(0, 24)
        self.lunch_min.setSingleStep(0.5)
        self.lunch_min.setDecimals(1)
        self.lunch_min.setSuffix(" ч")
        for w in (self.hours, self.anchor, self.day_start, self.lunch, self.lunch_min):
            w.setFixedWidth(120)

        r = 0
        for label, w, hint in [
            ("Шаблон:", self.preset, ""),
            ("Тип:", self.kind, ""),
            ("Норма дня:", self.hours, "8,0 для 40-часовой недели, 7,2 для 36-часовой"),
            ("Цикл, часы по дням:", self.pattern, "2/2 по 12 ч: 12 12 0 0; сутки через трое: 24 0 0 0"),
            ("Первый день цикла:", self.anchor, "дата, с которой цикл начинается"),
            ("Сутки начинаются в:", self.day_start, "08:00: смена 08→08 не разрезается полуночью"),
            ("", self.follow_holidays, "для сменщиков обычно выключено"),
            ("Вычитать обед:", self.lunch, "если обед не входит в рабочее время (ст. 108 ТК)"),
            ("…если на месте не меньше:", self.lunch_min, ""),
        ]:
            gl.addWidget(QLabel(label), r, 0)
            gl.addWidget(w, r, 1, 1, 2 if w is self.kind or w is self.preset else 1)
            if hint:
                gl.addWidget(muted(hint), r, 3)
            r += 1
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.TextFormat.RichText)
        gl.addWidget(QLabel("Ближайшие 14 дней:"), r, 0)
        gl.addWidget(self.preview, r, 1, 1, 3)
        ev.addWidget(g)

        for sig in (self.kind.currentIndexChanged, self.hours.valueChanged,
                    self.pattern.textEdited, self.anchor.dateChanged, self.day_start.valueChanged,
                    self.follow_holidays.toggled):
            sig.connect(self._fields_changed)
        # обед не меняет сам график, шаблон при его правке не сбрасываем
        for sig in (self.lunch.valueChanged, self.lunch_min.valueChanged):
            sig.connect(lambda *_: self._fields_changed(keep_preset=True))

        d = QGroupBox("Устройства человека")
        dl = QVBoxLayout(d)
        self.dev_table = QTableWidget(0, 3)
        self.dev_table.setHorizontalHeaderLabels(["Учитывать", "Имя в роутере", "MAC"])
        self.dev_table.verticalHeader().setVisible(False)
        self.dev_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dev_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dev_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        self.dev_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.dev_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents)
        self.dev_table.setMaximumHeight(110)
        self.dev_table.itemChanged.connect(self._dev_changed)
        dl.addWidget(self.dev_table)
        drow = QHBoxLayout()
        pick = QPushButton("Добавить из списка роутера…")
        pick.setObjectName("primary")
        pick.clicked.connect(self._pick_from_router)
        man = QPushButton("По MAC…")
        man.clicked.connect(self._add_mac)
        rm = QPushButton("Удалить")
        rm.clicked.connect(self._del_device)
        for b in (pick, man):
            drow.addWidget(b)
        drow.addStretch()
        drow.addWidget(rm)
        dl.addLayout(drow)
        dl.addWidget(muted("Случайный MAC в Android/iOS для рабочей сети лучше выключить "
                           "(«MAC устройства» / «Фиксированный»)."))
        ev.addWidget(d)
        right.addWidget(self.editor)
        root.addLayout(right, 1)

        self._fill_list()

    # ------------------------------------------------------------ list
    def _fill_list(self, select=0):
        self.list.blockSignals(True)
        self.list.clear()
        for p in self.people:
            self.list.addItem(p["name"])
        self.list.blockSignals(False)
        self.editor.setEnabled(bool(self.people))
        if self.people:
            self.list.setCurrentRow(min(select, len(self.people) - 1))
            self._select(self.list.currentRow())

    def current(self):
        i = self.list.currentRow()
        return self.people[i] if 0 <= i < len(self.people) else None

    def _select(self, i):
        p = self.current()
        if not p:
            return
        self._loading = True
        s = p["schedule"]
        self.name.setText(p["name"])
        names = [n for n, _ in PRESETS]
        self.preset.setCurrentIndex(names.index(s.preset) if s.preset in names else len(names) - 1)
        self.kind.setCurrentIndex(0 if s.type == "calendar" else 1)
        self.hours.setValue(s.hours)
        self.pattern.setText(" ".join(f"{h:g}" for h in s.pattern))
        a = date.fromisoformat(s.anchor) if s.anchor else date.today()
        self.anchor.setDate(QDate(a.year, a.month, a.day))
        self.day_start.setValue(s.day_start)
        self.follow_holidays.setChecked(s.follow_holidays)
        self.lunch.setValue(s.lunch_minutes)
        self.lunch_min.setValue(s.lunch_min_presence)
        self._loading = False
        self._sync_fields()
        self._fill_devices()

    def _add_person(self):
        name, ok = QInputDialog.getText(self, "Новый человек", "Имя:")
        name = name.strip()
        if not ok or not name:
            return
        if any(p["name"] == name for p in self.people):
            QMessageBox.warning(self, "Уже есть", f"«{name}» уже в списке.")
            return
        self.people.append({"id": None, "name": name, "schedule": Schedule(), "devices": []})
        self._fill_list(len(self.people) - 1)

    def _del_person(self):
        p = self.current()
        if not p:
            return
        if QMessageBox.question(
                self, "Удалить человека",
                f"Удалить «{p['name']}» вместе с устройствами, всей историей присутствия, "
                "ручными записями и отметками?\n\nЧтобы просто перестать учитывать, снимите "
                "галочки «Учитывать» у его устройств.") != QMessageBox.StandardButton.Yes:
            return
        if p["id"]:
            self.deleted_people.append(p["id"])
        self.people.remove(p)
        self._fill_list()

    def _name_changed(self, text):
        p = self.current()
        if p and text.strip():
            p["name"] = text.strip()
            self.list.currentItem().setText(p["name"])

    # ------------------------------------------------------------ schedule
    def _preset_changed(self, idx):
        if self._loading:
            return
        name, params = PRESETS[idx]
        p = self.current()
        if not p or not params:
            if p:
                p["schedule"].preset = name
            return
        s = p["schedule"]
        for k, v in params.items():
            setattr(s, k, list(v) if isinstance(v, list) else v)
        if s.type == "cycle" and not s.anchor:
            s.anchor = date.today().isoformat()
        s.preset = name
        self._select(self.list.currentRow())

    def _fields_changed(self, *_, keep_preset=False):
        if self._loading:
            return
        p = self.current()
        if not p:
            return
        s = p["schedule"]
        s.type = self.kind.currentData()
        s.hours = round(self.hours.value(), 1)
        try:
            s.pattern = parse_pattern(self.pattern.text())
            self.pattern.setStyleSheet("")
        except ValueError:
            self.pattern.setStyleSheet("border:1px solid #dc2626;")
        s.anchor = self.anchor.date().toPyDate().isoformat()
        s.day_start = self.day_start.value()
        s.follow_holidays = self.follow_holidays.isChecked()
        s.lunch_minutes = self.lunch.value()
        s.lunch_min_presence = self.lunch_min.value()
        if not keep_preset:   # ручная правка графика означает «свой график»
            self._loading = True
            self.preset.setCurrentIndex(len(PRESETS) - 1)
            s.preset = PRESETS[-1][0]
            self._loading = False
        self._sync_fields()

    def _sync_fields(self):
        p = self.current()
        cyc = self.kind.currentData() == "cycle"
        self.hours.setEnabled(not cyc)
        for w in (self.pattern, self.anchor, self.follow_holidays):
            w.setEnabled(cyc)
        if not p:
            return
        start = date.today()
        syms = p["schedule"].preview(start, 14, {k: v["day_type"] for k, v in self.cal.items()})
        head, body = "", ""
        for i, sym in enumerate(syms):
            d = start + timedelta(days=i)
            off = sym == "·"
            head += (f"<td align='center' style='color:#6b7280;font-size:8pt'>"
                     f"{d:%d}<br>{WEEKDAYS[d.weekday()]}</td>")
            body += (f"<td align='center' style='background:{'#f3f4f6' if off else '#dbeafe'};"
                     f"color:{'#9ca3af' if off else '#1e3a8a'}'><b>{'в' if off else sym}</b></td>")
        self.preview.setText(f"<table cellspacing='2' cellpadding='3'><tr>{head}</tr>"
                             f"<tr>{body}</tr></table>")

    # ------------------------------------------------------------ devices
    def _fill_devices(self):
        p = self.current()
        t = self.dev_table
        t.blockSignals(True)
        t.setRowCount(len(p["devices"]) if p else 0)
        for i, d in enumerate(p["devices"] if p else []):
            cb = QTableWidgetItem()
            cb.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled |
                        Qt.ItemFlag.ItemIsSelectable)
            cb.setCheckState(Qt.CheckState.Checked if d["is_tracked"] else Qt.CheckState.Unchecked)
            t.setItem(i, 0, cb)
            t.setItem(i, 1, QTableWidgetItem(d.get("label") or ""))
            t.setItem(i, 2, QTableWidgetItem(d["mac"]))
        t.blockSignals(False)

    def _dev_changed(self, item):
        p = self.current()
        if p and item.column() == 0:
            p["devices"][item.row()]["is_tracked"] = int(item.checkState() == Qt.CheckState.Checked)

    def _all_macs(self):
        return {d["mac"]: p["name"] for p in self.people for d in p["devices"]}

    def _add_device(self, mac, label=""):
        mac = normalize_mac(mac)
        owner = self._all_macs().get(mac)
        if owner:
            QMessageBox.information(self, "Уже есть", f"{mac} уже привязан к «{owner}».")
            return
        self.current()["devices"].append({"id": None, "mac": mac, "is_tracked": 1, "label": label})
        self._fill_devices()

    def _add_mac(self):
        mac, ok = QInputDialog.getText(self, "Добавить устройство", "MAC-адрес:")
        if not ok:
            return
        if not is_valid_mac(mac):
            QMessageBox.warning(self, "Ошибка", "Это не похоже на MAC-адрес.")
            return
        self._add_device(mac)

    def _del_device(self):
        p = self.current()
        rows = sorted({i.row() for i in self.dev_table.selectedItems()}, reverse=True)
        if not p or not rows:
            return
        if QMessageBox.question(
                self, "Удалить устройство",
                "Удалить устройство ВМЕСТЕ с историей его присутствия?\n\n"
                "Чтобы просто перестать учитывать, снимите галочку.") \
                != QMessageBox.StandardButton.Yes:
            return
        for r in rows:
            d = p["devices"].pop(r)
            if d["id"]:
                self.deleted_devices.append(d["id"])
        self._fill_devices()

    def _pick_from_router(self):
        if not self.current():
            return
        try:
            hosts = self.fetch_hosts()
        except RouterError as e:
            QMessageBox.warning(self, "Нет подключения",
                                f"{e}\n\nПроверьте адрес, логин и пароль на вкладке «Роутер».")
            return
        dlg = RouterDevicesDialog(hosts, set(self._all_macs()), self)
        if dlg.exec() and dlg.selected_host():
            h = dlg.selected_host()
            self._add_device(h["mac"], h["name"] if h["name"] != h["mac"] else "")

    # ------------------------------------------------------------ save
    def validate(self):
        names = [p["name"] for p in self.people]
        if len(set(names)) != len(names):
            return "Имена людей должны быть разными."
        for p in self.people:
            if p["schedule"].type == "cycle" and not any(p["schedule"].pattern):
                return f"У «{p['name']}» в цикле нет ни одного рабочего дня."
        return None

    def apply(self):
        for d in self.deleted_devices:
            self.db.delete_device(d)
        for pid in self.deleted_people:
            self.db.delete_person(pid)
        for p in self.people:
            js = p["schedule"].to_json()
            if p["id"]:
                self.db.update_person(p["id"], name=p["name"], schedule_json=js)
            else:
                p["id"] = self.db.add_person(p["name"], js)
            for d in p["devices"]:
                if d["id"]:
                    self.db.update_device(d["id"], is_tracked=d["is_tracked"])
                else:
                    d["id"] = self.db.add_device(d["mac"], p["id"], d["is_tracked"],
                                                 d.get("label", ""))


# ======================================================================
class SettingsDialog(QDialog):
    """Настройки: роутер, люди и графики, учёт, система."""

    def __init__(self, db, config, parent=None, start_tab=0):
        super().__init__(parent)
        self.db = db
        self.config = config
        self.setWindowTitle("Настройки")
        self.setMinimumSize(820, 560)
        v = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_router(), "Роутер")
        self.people = PeopleTab(db, self._fetch_hosts)
        self.tabs.addTab(self.people, "Люди и графики")
        self.tabs.addTab(self._tab_rules(), "Учёт")
        self.tabs.addTab(self._tab_system(), "Система")
        self.tabs.setCurrentIndex(start_tab)
        v.addWidget(self.tabs)
        bb = ok_cancel()
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    # ------------------------------------------------------------ tabs
    def _tab_router(self):
        w = QWidget()
        v = QVBoxLayout(w)
        form = QFormLayout()
        self.host = QLineEdit(self.config.get("router_host"))
        self.host.setPlaceholderText("192.168.1.1")
        self.login = QLineEdit(self.config.get("router_login"))
        self.password = QLineEdit(self.config.router_password)
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        if self.config.router_password_lost:
            self.password.setPlaceholderText("перенесён с другого ПК, введите заново")
        form.addRow("Адрес роутера:", self.host)
        form.addRow("Логин:", self.login)
        form.addRow("Пароль:", self.password)
        test_btn = QPushButton("Проверить подключение")
        test_btn.clicked.connect(self._test_connection)
        form.addRow("", test_btn)
        v.addLayout(form)
        v.addWidget(muted(
            "Проверено на роутерах Keenetic с KeeneticOS 4.3, роутеры Netcraze должны работать "
            "так же. Доступ по локальной сети через веб-API. Пароль по сети не передаётся "
            "(challenge-response), а в config.json хранится зашифрованным средствами "
            "Windows (DPAPI), расшифровать его может только ваша учётная запись на этом ПК.\n\n"
            "Совет: не используйте admin. Заведите на роутере отдельного пользователя "
            "(«Пользователи и доступ») и отметьте ему только «Доступ к веб-конфигуратору» и "
            "«Доступ только на чтение настроек». Этого достаточно для учёта, а изменить "
            "настройки роутера с таким паролем нельзя."))
        v.addStretch()
        return w

    def _tab_rules(self):
        w = QWidget()
        g = QGridLayout(w)
        g.setVerticalSpacing(10)
        g.setHorizontalSpacing(12)
        g.setColumnStretch(2, 1)

        def spin(cls, lo, hi, step, suffix, value, decimals=None):
            sp = cls()
            sp.setRange(lo, hi)
            sp.setSingleStep(step)
            sp.setSuffix(suffix)
            if decimals is not None:
                sp.setDecimals(decimals)
            sp.setValue(value)
            sp.setFixedWidth(130)
            return sp

        cfg = self.config.get
        self.interval = spin(QSpinBox, 15, 600, 15, " сек", int(cfg("poll_interval_sec")))
        self.merge_gap = spin(QSpinBox, 0, 120, 5, " мин", int(cfg("merge_gap_minutes")))
        self.long_day = spin(QDoubleSpinBox, 8, 26, 1, " ч", float(cfg("long_day_warn_hours")), 0)
        rows = [
            ("Интервал опроса:", self.interval, "Один запрос к роутеру ≈ 13 КБ и 0,1 с на 25 устройств."),
            ("Склеивать разрывы до:", self.merge_gap,
             "Короткие пропадания телефона из сети (спящий Wi-Fi, лифт) не разрывают рабочий интервал."),
            ("Подсвечивать дни длиннее:", self.long_day,
             "Такой день помечается ⚠: возможно, телефон остался в офисе."),
        ]
        for i, (label, widget, hint) in enumerate(rows):
            g.addWidget(QLabel(label), i, 0)
            g.addWidget(widget, i, 1, Qt.AlignmentFlag.AlignTop)
            g.addWidget(muted(hint), i, 2)
        g.addWidget(muted("Норма дня, обед и режим работы задаются для каждого человека "
                          "на вкладке «Люди и графики»."), len(rows), 0, 1, 3)
        g.setRowStretch(len(rows) + 1, 1)
        return w

    def _tab_system(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self._autostart_was = autostart.is_enabled()
        self.autostart_cb = QCheckBox("Запускать при входе в Windows (свёрнутым в трей)")
        self.autostart_cb.setChecked(self._autostart_was)
        self.tray_close_cb = QCheckBox("Закрытие окна сворачивает в трей")
        self.tray_close_cb.setChecked(bool(self.config.get("minimize_to_tray_on_close")))
        self.notify_cb = QCheckBox("Уведомлять о приходе/уходе")
        self.notify_cb.setChecked(bool(self.config.get("notify_events")))
        self.notify_norm_cb = QCheckBox("Уведомлять, когда норма дня выполнена")
        self.notify_norm_cb.setChecked(bool(self.config.get("notify_norm_done")))
        for cb in (self.autostart_cb, self.tray_close_cb, self.notify_cb, self.notify_norm_cb):
            v.addWidget(cb)
        tray_row = QHBoxLayout()
        tray_row.addWidget(QLabel("В трее показывать статус:"))
        self.tray_person = QComboBox()
        for p in self.db.get_persons():
            self.tray_person.addItem(p["name"], p["id"])
        idx = self.tray_person.findData(self.config.get("tray_person_id"))
        self.tray_person.setCurrentIndex(max(0, idx))
        tray_row.addWidget(self.tray_person)
        tray_row.addStretch()
        v.addLayout(tray_row)
        v.addSpacing(12)
        v.addWidget(muted(f"Папка с данными: {app_dir()}\n"
                          "work_time.db: база (SQLite), config.json: настройки, "
                          "work_time.log: журнал."))
        open_btn = QPushButton("Открыть папку с данными")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(app_dir())))
        row = QHBoxLayout()
        row.addWidget(open_btn)
        row.addStretch()
        v.addLayout(row)
        v.addStretch()
        return w

    # ------------------------------------------------------------ router
    def _client(self):
        return KeeneticClient(self.host.text(), self.login.text(), self.password.text())

    def _fetch_hosts(self):
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return self._client().get_hosts()
        finally:
            QGuiApplication.restoreOverrideCursor()

    def _test_connection(self):
        try:
            hosts = self._fetch_hosts()
        except RouterError as e:
            QMessageBox.warning(self, "Нет подключения", str(e))
            return
        online = sum(1 for h in hosts if h["online"])
        QMessageBox.information(self, "Подключение есть",
                                f"Роутер отвечает. Устройств: {len(hosts)}, в сети: {online}.")

    # ------------------------------------------------------------ save
    def _save(self):
        err = self.people.validate()
        if err:
            self.tabs.setCurrentWidget(self.people)
            QMessageBox.warning(self, "Проверьте данные", err)
            return
        self.config.update(
            router_host=self.host.text().strip(),
            router_login=self.login.text().strip(),
            poll_interval_sec=self.interval.value(),
            merge_gap_minutes=self.merge_gap.value(),
            long_day_warn_hours=self.long_day.value(),
            autostart=self.autostart_cb.isChecked(),
            minimize_to_tray_on_close=self.tray_close_cb.isChecked(),
            notify_events=self.notify_cb.isChecked(),
            notify_norm_done=self.notify_norm_cb.isChecked(),
            tray_person_id=self.tray_person.currentData(),
        )
        self.config.router_password = self.password.text()
        self.config.save()
        self.people.apply()
        try:
            # реестр трогаем только при реальном изменении галочки, иначе копия
            # из исходников перехватила бы автозапуск у установленного .exe
            if self.autostart_cb.isChecked() != self._autostart_was:
                autostart.set_enabled(self.autostart_cb.isChecked())
        except OSError as e:
            QMessageBox.warning(self, "Автозапуск", f"Не удалось изменить автозапуск: {e}")
        self.accept()
