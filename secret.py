"""Шифрование пароля роутера средствами Windows (DPAPI), без сторонних пакетов.

CryptProtectData привязывает шифротекст к учётной записи Windows текущего
пользователя: скопированный на другую машину (или прочитанный другим
пользователем) config.json пароль не раскроет. Это не защита от вредоноса,
запущенного под тем же пользователем, но от случайной утечки файла
(бэкап, облако, скриншот, git) защищает.

На не-Windows (например, headless-режим на Linux-сервере) DPAPI нет, и пароль
хранится с префиксом "plain:" в открытом виде, о чём пишем в лог.
"""
import base64
import sys

PREFIX_DPAPI = "dpapi:"
PREFIX_PLAIN = "plain:"
_ENTROPY = b"WorkTimeTracker/router"   # доп. «соль», чтобы чужие DPAPI-блобы не подходили


def dpapi_available():
    return sys.platform == "win32"


if dpapi_available():
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _CRYPTPROTECT_UI_FORBIDDEN = 0x01

    def _to_blob(data):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _from_blob(blob):
        try:
            return ctypes.string_at(blob.pbData, blob.cbData)
        finally:
            _kernel32.LocalFree(blob.pbData)

    def _protect(data):
        src, _keep1 = _to_blob(data)
        ent, _keep2 = _to_blob(_ENTROPY)
        out = _Blob()
        if not _crypt32.CryptProtectData(ctypes.byref(src), None, ctypes.byref(ent),
                                         None, None, _CRYPTPROTECT_UI_FORBIDDEN,
                                         ctypes.byref(out)):
            raise OSError("CryptProtectData failed")
        return _from_blob(out)

    def _unprotect(data):
        src, _keep1 = _to_blob(data)
        ent, _keep2 = _to_blob(_ENTROPY)
        out = _Blob()
        if not _crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent),
                                           None, None, _CRYPTPROTECT_UI_FORBIDDEN,
                                           ctypes.byref(out)):
            raise OSError("CryptUnprotectData failed (другой пользователь/машина?)")
        return _from_blob(out)


def encrypt(password):
    """Пароль -> строка для config.json."""
    if not password:
        return ""
    if dpapi_available():
        blob = _protect(password.encode("utf-8"))
        return PREFIX_DPAPI + base64.b64encode(blob).decode("ascii")
    return PREFIX_PLAIN + password


def decrypt(stored):
    """Строка из config.json -> пароль. Пустая строка, если расшифровать нельзя."""
    if not stored:
        return ""
    if stored.startswith(PREFIX_DPAPI):
        if not dpapi_available():
            return ""
        try:
            return _unprotect(base64.b64decode(stored[len(PREFIX_DPAPI):])).decode("utf-8")
        except (OSError, ValueError):
            return ""
    if stored.startswith(PREFIX_PLAIN):
        return stored[len(PREFIX_PLAIN):]
    return stored
