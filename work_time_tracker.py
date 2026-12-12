import sys
import csv
import os
from datetime import datetime
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QPushButton, QMessageBox,
    QLabel, QDateEdit, QDialog, QLineEdit, QComboBox
)
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtCore import Qt, QDate

FILENAME = "work_time_log.csv"
def resource_path(relative_path):
    """Получаем путь к ресурсу, который будет работать в .exe и в исходных файлах."""
    try:
        # Для .exe файла
        base_path = sys._MEIPASS
    except Exception:
        # Для исходного кода
        base_path = os.path.dirname(__file__)
    
    return os.path.join(base_path, relative_path)
class WorkTimeTracker(QWidget):
    def __init__(self):
        super().__init__()
        self.init_ui()
        self.check_previous_sessions()

    def init_ui(self):
        self.setWindowTitle("Трекер рабочего времени")
        self.setGeometry(100, 100, 400, 500)
        
        layout = QVBoxLayout()
        self.setStyleSheet("background-color: #f0f0f0;")
        
        font = QFont("Arial", 12)

        self.image_label = QLabel(self)
        pixmap = QPixmap(resource_path("business_time.jpg"))
        self.image_label.setPixmap(pixmap.scaledToWidth(400, Qt.TransformationMode.SmoothTransformation))
        layout.addWidget(self.image_label)
        
        self.start_button = QPushButton("Старт работы")
        self.start_button.setFont(font)
        self.start_button.clicked.connect(lambda: self.log_time("старт работы"))
        layout.addWidget(self.start_button)

        self.end_button = QPushButton("Конец работы")
        self.end_button.setFont(font)
        self.end_button.clicked.connect(lambda: self.log_time("конец работы"))
        layout.addWidget(self.end_button)

        self.calculate_button = QPushButton("Посчитать часы")
        self.calculate_button.setFont(font)
        self.calculate_button.clicked.connect(self.calculate_hours)
        layout.addWidget(self.calculate_button)

        self.manual_entry_button = QPushButton("Добавить вручную")
        self.manual_entry_button.setFont(font)
        self.manual_entry_button.clicked.connect(self.add_manual_entry)
        layout.addWidget(self.manual_entry_button)

        self.exit_button = QPushButton("Выход")
        self.exit_button.setFont(font)
        self.exit_button.clicked.connect(self.close)
        layout.addWidget(self.exit_button)
        
        self.setLayout(layout)

    def check_previous_sessions(self):
        if not os.path.exists(FILENAME):
            with open(FILENAME, "w", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(["Тип события", "Дата и время"])

        with open(FILENAME, "r") as file:
            reader = csv.reader(file)
            events = list(reader)
            if len(events) == 1 or events[-1][0] == "конец работы":
                self.log_time("старт работы")

    def log_time(self, event_type):
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        with open(FILENAME, "a", newline="") as file:
            writer = csv.writer(file)
            writer.writerow([event_type, now])
        QMessageBox.information(self, "Уведомление", f"{event_type} зафиксировано: {now}")

    def calculate_hours(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Выбор диапазона дат")
        dialog_layout = QVBoxLayout()

        dialog_layout.addWidget(QLabel("Выберите начальную дату:"))
        
        start_date = QDateEdit()
        start_date.setDate(QDate.currentDate())
        start_date.setCalendarPopup(True)
        
        start_date.setStyleSheet("QCalendarWidget QToolTip { color: black; background-color: lightyellow; }")
        
        dialog_layout.addWidget(start_date)

        dialog_layout.addWidget(QLabel("Выберите конечную дату:"))
        
        end_date = QDateEdit()
        end_date.setDate(QDate.currentDate())
        end_date.setCalendarPopup(True)
        
        end_date.setStyleSheet("QCalendarWidget QToolTip { color: black; background-color: lightyellow; }")
        
        dialog_layout.addWidget(end_date)
        
        def process_dates():
            start = start_date.date().toString("yyyy-MM-dd")
            end = end_date.date().toString("yyyy-MM-dd")
            self.compute_hours(start, end)
            dialog.accept()

        calculate_button = QPushButton("Рассчитать")
        calculate_button.clicked.connect(process_dates)
        dialog_layout.addWidget(calculate_button)
        
        dialog.setLayout(dialog_layout)
        dialog.exec()

    def compute_hours(self, start_date, end_date):
        total_seconds = 0
        start_time = None
        
        if not os.path.exists(FILENAME):
            QMessageBox.warning(self, "Ошибка", "Файл с логами не найден.")
            return
        
        with open(FILENAME, "r") as file:
            reader = csv.reader(file)
            data = list(reader)[1:]  # Пропустить заголовок
            
        filtered_data = []
        for row in data:
            try:
                event_time = datetime.strptime(row[1].strip(), "%Y-%m-%d %H:%M")
                if start_date <= event_time.strftime("%Y-%m-%d") <= end_date:
                    filtered_data.append((row[0], event_time))
            except (ValueError, IndexError):
                continue
        
        filtered_data.sort(key=lambda x: x[1])

        for event, event_time in filtered_data:
            if event == "старт работы":
                if start_time is None:
                    start_time = event_time
            elif event == "конец работы":
                if start_time:
                    total_seconds += (event_time - start_time).total_seconds()
                    start_time = None
        
        # Если день начался, но не закончился, считаем время до полуночи
        if start_time:
            midnight = datetime.strptime(start_time.strftime("%Y-%m-%d") + " 23:59", "%Y-%m-%d %H:%M")
            total_seconds += (midnight - start_time).total_seconds()

        total_hours = total_seconds / 3600
        QMessageBox.information(self, "Результат", f"Отработано часов: {total_hours:.2f}")

    def add_manual_entry(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Добавить запись")
        dialog_layout = QVBoxLayout()
        
        dialog_layout.addWidget(QLabel("Тип события:"))
        event_type = QComboBox()
        event_type.addItems(["старт работы", "конец работы"])
        dialog_layout.addWidget(event_type)
        
        dialog_layout.addWidget(QLabel("Дата и время (ГГГГ-ММ-ДД ЧЧ:ММ):"))
        time_entry = QLineEdit()
        dialog_layout.addWidget(time_entry)
        
        def save_entry():
            event = event_type.currentText()
            dt_str = time_entry.text().strip()
            try:
                datetime.strptime(dt_str, "%Y-%m-%d %H:%M")
                with open(FILENAME, "a", newline="") as file:
                    writer = csv.writer(file)
                    writer.writerow([event, dt_str])
                QMessageBox.information(self, "Успех", "Запись добавлена!")
                dialog.accept()
            except ValueError:
                QMessageBox.warning(self, "Ошибка", "Неверный формат даты и времени.")
        
        save_button = QPushButton("Сохранить")
        save_button.clicked.connect(save_entry)
        dialog_layout.addWidget(save_button)
        
        dialog.setLayout(dialog_layout)
        dialog.exec()
    
    def closeEvent(self, event):
        reply = QMessageBox.question(self, 'Закрытие программы', 'Вы хотите завершить работу?',
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self.log_time("конец работы")
            event.accept()
        else:
            event.ignore()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = WorkTimeTracker()
    window.show()
    sys.exit(app.exec())