"""Где лежат данные (база, конфиг, журнал).

Порядок выбора:
  1. переменная окружения WTT_DATA_DIR (тесты, несколько профилей, другой диск);
  2. собранный .exe:
       - «портативный режим», если рядом с exe уже есть config.json/work_time.db
         (или файл portable.txt): данные рядом с программой, удобно на флешке;
       - иначе %LOCALAPPDATA%\\WorkTimeTracker, стандартное место Windows:
         программу можно положить хоть в Program Files, переустановить или
         пересобрать, данные не пострадают;
  3. запуск из исходников: папка с исходниками.
"""
import os
import sys

APP_FOLDER = "WorkTimeTracker"
_cached = None


def program_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _choose():
    override = os.environ.get("WTT_DATA_DIR")
    if override:
        return os.path.abspath(override)
    prog = program_dir()
    if not getattr(sys, "frozen", False):
        return prog
    if any(os.path.exists(os.path.join(prog, f))
           for f in ("config.json", "work_time.db", "portable.txt")):
        return prog
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_FOLDER)


def app_dir():
    global _cached
    if _cached is None or os.environ.get("WTT_DATA_DIR"):
        _cached = _choose()
        os.makedirs(_cached, exist_ok=True)
    return _cached


def data_path(filename):
    return os.path.join(app_dir(), filename)
