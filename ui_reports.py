"""Окно отчётов: вид, период, люди → предпросмотр и сохранение в PDF / HTML / CSV."""
import os
import tempfile
from datetime import date, timedelta

from PyQt6.QtCore import QMarginsF, QSizeF, Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QPageLayout, QPageSize, QPdfWriter, QTextDocument
from PyQt6.QtWidgets import (
    QComboBox, QDateEdit, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

import clock
import report_export
import reports
from ui_dialogs import muted, qdate

PERIODS = ["Текущий месяц", "Прошлый месяц", "Текущий квартал", "Текущий год",
           "Прошлый год", "Произвольный"]


def period_bounds(name, today):
    if name == "Текущий месяц":
        return reports.month_bounds(today.year, today.month)
    if name == "Прошлый месяц":
        prev = today.replace(day=1) - timedelta(days=1)
        return reports.month_bounds(prev.year, prev.month)
    if name == "Текущий квартал":
        m0 = (today.month - 1) // 3 * 3 + 1
        return date(today.year, m0, 1), reports.month_bounds(today.year, m0 + 2)[1]
    if name == "Текущий год":
        return date(today.year, 1, 1), date(today.year, 12, 31)
    if name == "Прошлый год":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    return None


def html_to_pdf(html_text, path, landscape=True):
    doc = QTextDocument()
    doc.setDefaultStyleSheet(report_export.CSS)
    doc.setHtml(html_text)
    writer = QPdfWriter(path)
    writer.setResolution(110)
    writer.setPageLayout(QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4),
        QPageLayout.Orientation.Landscape if landscape else QPageLayout.Orientation.Portrait,
        QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter))
    writer.setTitle("Отчёт об учёте рабочего времени")
    # без явного размера страницы QTextDocument добавляет свои поля по 2 см
    rect = writer.pageLayout().paintRectPixels(writer.resolution())
    doc.setPageSize(QSizeF(rect.width(), rect.height()))
    doc.setDocumentMargin(0)
    doc.print(writer)


HELP = {
    "timesheet": "Табель: коды по мотивам Т-13 (Я, РВ, ОТ, Б, К, НН) и часы по дням. Для "
                 "сменных графиков дополнительно считается переработка по суммированному "
                 "учёту относительно нормы производственного календаря. Отчёт не является "
                 "официальной формой Т-13.",
    "detail": "Подробно по дням: приход и уход, часы по Wi-Fi и ручные записи, обед, итог, "
              "план и отклонение за каждый день, ночные часы и примечания. Сегодняшний "
              "незаконченный день отмечен как «идёт». В CSV дополнительно есть исключённое "
              "время и интервалы присутствия.",
    "months": "Сводка по месяцам: отработано, план и баланс за каждый месяц периода, "
              "накопительный баланс, ночные часы, работа в выходные, дни отпуска и "
              "больничного. Удобна для квартала или года.",
}


class ReportDialog(QDialog):
    def __init__(self, db, settings, person_id=None, parent=None, d0=None, d1=None):
        super().__init__(parent)
        self.db, self.settings = db, settings
        self.setWindowTitle("Отчёты")
        self.resize(1120, 760)
        root = QHBoxLayout(self)

        panel = QWidget()
        panel.setFixedWidth(300)            # остальное место отдаём предпросмотру
        left = QVBoxLayout(panel)
        left.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.kind = QComboBox()
        for k, label in report_export.REPORT_TYPES.items():
            self.kind.addItem(label, k)
        form.addRow("Отчёт:", self.kind)
        self.period = QComboBox()
        self.period.addItems(PERIODS)
        form.addRow("Период:", self.period)
        self.d0, self.d1 = QDateEdit(), QDateEdit()
        for de in (self.d0, self.d1):
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd.MM.yyyy")
        form.addRow("с:", self.d0)
        form.addRow("по:", self.d1)
        left.addLayout(form)
        left.addWidget(QLabel("Люди:"))
        self.people = QListWidget()
        self.people.setMaximumHeight(140)
        for p in db.get_persons():
            it = QListWidgetItem(p["name"])
            it.setData(Qt.ItemDataRole.UserRole, p["id"])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if (person_id is None or p["id"] == person_id)
                             else Qt.CheckState.Unchecked)
            self.people.addItem(it)
        left.addWidget(self.people)
        left.addSpacing(8)
        for text, slot in (("Сохранить PDF…", self._save_pdf), ("Сохранить HTML…", self._save_html),
                           ("Сохранить CSV (Excel)…", self._save_csv),
                           ("Открыть в браузере", self._open_browser)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            if text.startswith("Сохранить PDF"):
                b.setObjectName("primary")
            left.addWidget(b)
        left.addSpacing(8)
        self.help = muted("")
        left.addWidget(self.help)
        left.addStretch()
        root.addWidget(panel)

        self.preview = QTextBrowser()
        self.preview.document().setDefaultStyleSheet(report_export.CSS)
        root.addWidget(self.preview, 1)

        if d0 and d1:
            match = next((n for n in PERIODS if period_bounds(n, clock.today()) == (d0, d1)),
                         "Произвольный")
            self.period.setCurrentText(match)
            self._set_dates(d0, d1)
        else:
            self._period_changed()
        self.kind.currentIndexChanged.connect(self.refresh)
        self.period.currentIndexChanged.connect(self._period_changed)
        self.d0.dateChanged.connect(self._dates_edited)
        self.d1.dateChanged.connect(self._dates_edited)
        self.people.itemChanged.connect(self.refresh)
        self.refresh()

    # ------------------------------------------------------------ state
    def _set_dates(self, a, b):
        for de, d in ((self.d0, a), (self.d1, b)):
            de.blockSignals(True)
            de.setDate(qdate(d))
            de.blockSignals(False)

    def _period_changed(self):
        b = period_bounds(self.period.currentText(), clock.today())
        if b:
            self._set_dates(*b)
            self.refresh()

    def _dates_edited(self):
        self.period.blockSignals(True)
        self.period.setCurrentText("Произвольный")
        self.period.blockSignals(False)
        self.refresh()

    def _params(self):
        ids = [self.people.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(self.people.count())
               if self.people.item(i).checkState() == Qt.CheckState.Checked]
        a, b = self.d0.date().toPyDate(), self.d1.date().toPyDate()
        return self.kind.currentData(), ids, min(a, b), max(a, b)

    def html(self, for_pdf=False):
        kind, ids, a, b = self._params()
        return report_export.build_html(self.db, kind, ids, a, b, self.settings, clock.now(),
                                        for_pdf)

    def refresh(self):
        self.help.setText(HELP[self.kind.currentData()])
        self.preview.setHtml(self.html())

    def _default_name(self, ext):
        kind, _, a, b = self._params()
        return f"{kind}_{a:%Y-%m-%d}_{b:%Y-%m-%d}.{ext}"

    # ------------------------------------------------------------ save
    def _ask(self, ext, filt):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт", self._default_name(ext), filt)
        return path

    def _save_pdf(self):
        path = self._ask("pdf", "PDF (*.pdf)")
        if path:
            html_to_pdf(self.html(for_pdf=True), path,
                        landscape=self.kind.currentData() != "months")
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _save_html(self):
        path = self._ask("html", "HTML (*.html)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.html())

    def _save_csv(self):
        _, ids, a, b = self._params()
        path = self._ask("csv", "CSV (*.csv)")
        if path:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(report_export.build_csv(self.db, ids, a, b, self.settings))

    def _open_browser(self):
        path = os.path.join(tempfile.gettempdir(), self._default_name("html"))
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.html())
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
