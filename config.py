"""Настройки приложения, хранятся в config.json рядом с программой.

Пароль роутера в файле зашифрован DPAPI (см. secret.py) и привязан к учётной
записи Windows. Старый формат (поле router_password открытым текстом)
автоматически переводится в зашифрованный при первом сохранении.
"""
import os
import json
import logging

import secret
from paths import data_path

CONFIG_FILENAME = "config.json"
log = logging.getLogger(__name__)

DEFAULTS = {
    "router_host": "192.168.1.1",
    "router_login": "admin",
    "router_password_enc": "",
    "poll_interval_sec": 60,
    "merge_gap_minutes": 15,
    # Учёт (норма и обед задаются в графике каждого человека; эти ключи
    # только значения по умолчанию для миграции со старых версий)
    "daily_norm_hours": 8.0,
    "lunch_minutes": 0,
    "lunch_min_presence_hours": 4.0,
    "long_day_warn_hours": 14.0,      # подсветка «подозрительно длинных» дней
    "tray_person_id": None,           # чей статус показывать в трее (None: первого)
    # Система
    "autostart": False,
    "minimize_to_tray_on_close": True,
    "notify_events": True,            # всплывашки «пришёл/ушёл»
    "notify_norm_done": True,         # всплывашка «норма дня выполнена»
}


def config_path():
    return data_path(CONFIG_FILENAME)


class Config:
    def __init__(self, path=None):
        self.path = path or config_path()
        self._data = dict(DEFAULTS)
        self.exists = os.path.exists(self.path)
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                # подмешиваем сохранённое поверх дефолтов (новые ключи не теряются)
                self._data.update(saved)
            except (json.JSONDecodeError, OSError) as e:
                log.warning("Файл config.json повреждён (%s), используются настройки по умолчанию", e)
        self._data.pop("calendar_year", None)  # устаревший ключ
        # миграция: открытый пароль из старых версий -> зашифрованный
        plain = self._data.pop("router_password", None)
        if plain and not self._data.get("router_password_enc"):
            self._data["router_password_enc"] = secret.encrypt(plain)
            try:
                self.save()
                log.info("Пароль роутера перешифрован в DPAPI")
            except OSError:
                pass
        return self

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)   # атомарно: не получим полузаписанный конфиг
        self.exists = True

    def get(self, key, default=None):
        if default is None:
            default = DEFAULTS.get(key)
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value

    def update(self, **kwargs):
        self._data.update(kwargs)

    # пароль только через эти методы
    @property
    def router_password(self):
        return secret.decrypt(self._data.get("router_password_enc", ""))

    @router_password.setter
    def router_password(self, value):
        self._data["router_password_enc"] = secret.encrypt(value or "")

    @property
    def router_password_lost(self):
        """Пароль сохранён, но расшифровать его нельзя: config.json перенесли с другого
        ПК или из-под другой учётной записи (DPAPI привязан к ним). Нужно ввести заново."""
        return bool(self._data.get("router_password_enc")) and not self.router_password

    PASSWORD_LOST_TEXT = ("Пароль роутера был сохранён на другом компьютере или другим "
                          "пользователем Windows и здесь не расшифровывается. Введите его "
                          "заново: «Настройки → Роутер».")

    def default_schedule_json(self):
        """График для людей, перенесённых из старой версии (до появления графиков)."""
        from schedule import Schedule
        hours = float(self.get("daily_norm_hours"))
        return Schedule(hours=hours, lunch_minutes=int(self.get("lunch_minutes")),
                        lunch_min_presence=float(self.get("lunch_min_presence_hours")),
                        preset="5/2, 40 ч" if hours == 8.0 else "Свой график…").to_json()

    def as_dict(self):
        return dict(self._data)
