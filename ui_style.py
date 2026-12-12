"""Оформление: палитра, стили, иконки (рисуются кодом, без файлов ресурсов)."""
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap

# Палитра
ACCENT = "#2563eb"
AUTO = "#3b82f6"         # присутствие по Wi-Fi
LIVE = "#16a34a"         # идущая сейчас сессия
MANUAL = "#f59e0b"       # ручные записи
EXCLUDED = "#9ca3af"     # исключённые интервалы
POSITIVE = "#15803d"
NEGATIVE = "#b91c1c"
WEEKEND_BG = "#f4f4f6"
TODAY_BG = "#eef4ff"
TEXT_MUTED = "#6b7280"
BORDER = "#e5e7eb"
MARK_COLORS = {
    "vacation": "#0d9488", "sick": "#db2777", "unpaid": "#6b7280", "trip": "#d97706",
    "remote": "#7c3aed", "off": "#6b7280", "work": "#2563eb",
}

STYLESHEET = f"""
QMainWindow, QDialog {{ background: #ffffff; }}
QLabel#muted {{ color: {TEXT_MUTED}; }}
QFrame#card {{
    background: #ffffff; border: 1px solid {BORDER}; border-radius: 10px;
}}
QFrame#statusCard {{
    background: #f8fafc; border: 1px solid {BORDER}; border-radius: 12px;
}}
QLabel#cardTitle {{ color: {TEXT_MUTED}; font-size: 9pt; }}
QLabel#cardValue {{ font-size: 17pt; font-weight: 600; }}
QLabel#cardHint {{ color: {TEXT_MUTED}; font-size: 8.5pt; }}
QLabel#bigStatus {{ font-size: 13pt; font-weight: 600; }}
QLabel#periodLabel {{ font-size: 12pt; font-weight: 600; min-width: 150px; }}
QPushButton {{
    padding: 5px 12px; border: 1px solid #d1d5db; border-radius: 6px; background: #ffffff;
}}
QPushButton:hover {{ background: #f3f4f6; }}
QPushButton:pressed {{ background: #e5e7eb; }}
QPushButton#primary {{ background: {ACCENT}; color: white; border-color: {ACCENT}; }}
QPushButton#primary:hover {{ background: #1d4ed8; }}
QPushButton#nav {{ padding: 4px 10px; font-weight: 600; }}
QPushButton:checked {{ background: #dbeafe; border-color: {ACCENT}; }}
QProgressBar {{
    border: none; border-radius: 4px; background: #e5e7eb; height: 8px; text-align: center;
}}
QProgressBar::chunk {{ border-radius: 4px; background: {LIVE}; }}
QTableWidget {{ gridline-color: #f0f0f0; border: 1px solid {BORDER}; border-radius: 8px; }}
QHeaderView::section {{
    background: #f9fafb; border: none; border-bottom: 1px solid {BORDER};
    padding: 6px 4px; font-weight: 600; color: #374151;
}}
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{ padding: 6px 16px; border: none; color: {TEXT_MUTED}; }}
QTabBar::tab:selected {{ color: #111827; border-bottom: 2px solid {ACCENT}; font-weight: 600; }}
QStatusBar {{ color: {TEXT_MUTED}; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 8px; margin-top: 14px; padding-top: 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; font-weight: 600; }}
QPushButton#checkin {{ border-color: {LIVE}; color: {LIVE}; font-weight: 600; }}
"""


def apply_theme(app):
    """Светлая тема Fusion: одинаковый вид при любой теме Windows (и на скриншотах)."""
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in [
        (QPalette.ColorRole.Window, "#ffffff"),
        (QPalette.ColorRole.WindowText, "#111827"),
        (QPalette.ColorRole.Base, "#ffffff"),
        (QPalette.ColorRole.AlternateBase, "#fafafa"),
        (QPalette.ColorRole.Text, "#111827"),
        (QPalette.ColorRole.Button, "#ffffff"),
        (QPalette.ColorRole.ButtonText, "#111827"),
        (QPalette.ColorRole.Highlight, "#dbeafe"),
        (QPalette.ColorRole.HighlightedText, "#111827"),
        (QPalette.ColorRole.ToolTipBase, "#111827"),
        (QPalette.ColorRole.ToolTipText, "#ffffff"),
        (QPalette.ColorRole.PlaceholderText, "#9ca3af"),
    ]:
        pal.setColor(role, QColor(color))
    # неактивные элементы должны выглядеть неактивными
    for role, color in [
        (QPalette.ColorRole.WindowText, "#9ca3af"), (QPalette.ColorRole.Text, "#9ca3af"),
        (QPalette.ColorRole.ButtonText, "#9ca3af"), (QPalette.ColorRole.Base, "#f3f4f6"),
        (QPalette.ColorRole.Button, "#f9fafb"),
    ]:
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(color))
    app.setPalette(pal)
    f = QFont("Segoe UI", 9)
    app.setFont(f)
    app.setStyleSheet(STYLESHEET)


def make_icon(progress=None, online=False, size=64):
    """Иконка трея: циферблат + кольцо прогресса дня (доля отработанной нормы)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    m = size * 0.06
    rect = QRectF(m, m, size - 2 * m, size - 2 * m)
    # подложка
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(LIVE if online else "#64748b"))
    p.drawEllipse(rect)
    # кольцо прогресса
    if progress is not None:
        ring = QPen(QColor("#ffffff"), size * 0.1)
        ring.setCapStyle(Qt.PenCapStyle.RoundCap)
        inner = rect.adjusted(size * 0.1, size * 0.1, -size * 0.1, -size * 0.1)
        p.setPen(QPen(QColor(255, 255, 255, 70), size * 0.1))
        p.drawEllipse(inner)
        p.setPen(ring)
        span = int(-360 * 16 * max(0.0, min(1.0, progress)))
        p.drawArc(inner, 90 * 16, span)
    # стрелки часов
    c = rect.center()
    hand = QPen(QColor("#ffffff"), size * 0.07)
    hand.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(hand)
    p.drawLine(c, c + QPointF(0, -size * 0.22))
    p.drawLine(c, c + QPointF(size * 0.16, 0))
    p.end()
    return QIcon(pm)


def colored(text, color, bold=False):
    w = "font-weight:600;" if bold else ""
    return f'<span style="color:{color};{w}">{text}</span>'
