"""Точка входа.

    py main.py                 GUI + фоновый опрос, сворачивается в трей
    py main.py --minimized     то же, но сразу в трей (так запускает автозапуск)
    py main.py --headless      без GUI: только сбор данных (сервер/NAS, нужен лишь Python)
    py main.py --report 2026-12   отчёт за месяц в консоль (--out файл.html|.csv)
    py main.py --demo          демо на выдуманных данных (ничего не пишет в рабочую базу)
"""
import argparse
import sys


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Учёт рабочего времени по Wi-Fi (Keenetic)")
    p.add_argument("--minimized", action="store_true", help="запуск свёрнутым в трей")
    p.add_argument("--headless", action="store_true", help="только сбор данных, без GUI")
    p.add_argument("--report", nargs="?", const="", metavar="ПЕРИОД",
                   help="отчёт: YYYY-MM, YYYY или YYYY-MM-DD:YYYY-MM-DD (по умолчанию текущий месяц)")
    p.add_argument("--type", default="detail", choices=["timesheet", "detail", "months"],
                   help="вид отчёта для --out (табель / по дням / по месяцам)")
    p.add_argument("--out", metavar="ФАЙЛ", help="сохранить отчёт в .html или .csv")
    p.add_argument("--demo", action="store_true", help="демо-режим на выдуманных данных")
    p.add_argument("--screenshots", metavar="DIR", help="(с --demo) сохранить скриншоты и выйти")
    return p.parse_args(argv)


def main():
    args = parse_args()
    if args.headless or args.report is not None:
        import headless   # без импорта PyQt6, работает на голом Python
        sys.exit(headless.main(args))
    import app_gui
    sys.exit(app_gui.run(args))


if __name__ == "__main__":
    main()
