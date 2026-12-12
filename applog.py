"""Журнал работы: work_time.log рядом с программой (ротация 3 × 1 МБ)."""
import logging
import sys
from logging.handlers import RotatingFileHandler

from paths import data_path

LOG_FILENAME = "work_time.log"


def setup(console=False, level=logging.INFO):
    root = logging.getLogger()
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                            "%Y-%m-%d %H:%M:%S")
    try:
        fh = RotatingFileHandler(data_path(LOG_FILENAME), maxBytes=1_000_000,
                                 backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass  # папка только для чтения, работаем без файла журнала
    if console and sys.stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    return data_path(LOG_FILENAME)
