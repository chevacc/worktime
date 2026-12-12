"""Автозапуск приложения при входе в Windows через HKCU\\...\\Run.

Записываем команду запуска с ключом --minimized (сразу в трей, без окна);
для запуска из исходников через pythonw.exe (без консольного окна).
Только реестр текущего пользователя: права администратора не нужны.
Работает только на Windows; на других ОС функции ничего не делают.
"""
import os
import sys

APP_RUN_KEY = "WorkTimeTracker"
RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _winreg():
    try:
        import winreg  # только под Windows
        return winreg
    except ImportError:
        return None


def _launch_command():
    """Команда автозапуска.

    В собранном .exe это путь к самому exe, в обычном запуске pythonw + main.py
    (pythonw, чтобы не было консольного окна).
    """
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" --minimized'
    main_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    pyw = sys.executable
    if pyw.lower().endswith("python.exe"):
        cand = pyw[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(cand):
            pyw = cand
    return f'"{pyw}" "{main_py}" --minimized'


def is_enabled():
    winreg = _winreg()
    if not winreg:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_PATH) as key:
            winreg.QueryValueEx(key, APP_RUN_KEY)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def enable():
    winreg = _winreg()
    if not winreg:
        return False
    cmd = _launch_command()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_PATH) as key:
        winreg.SetValueEx(key, APP_RUN_KEY, 0, winreg.REG_SZ, cmd)
    return True


def disable():
    winreg = _winreg()
    if not winreg:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_PATH, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_RUN_KEY)
    except FileNotFoundError:
        pass
    return True


def set_enabled(enabled):
    return enable() if enabled else disable()
