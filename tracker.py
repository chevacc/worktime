"""Ведение сессий присутствия по данным роутера.

Цикл опроса разделён на две половины:
  fetch()        сетевой запрос к роутеру; БД не трогает, можно звать из
                  фонового потока (GUI не замирает, даже если роутер «лёг»);
  apply(hosts)   разбор результата и запись в БД; зовётся из потока, владеющего БД.
poll() = fetch() + apply() для headless-режима и тестов.

Правила (подробно в docs/ARCHITECTURE.md, «Логика сессий»):
  - онлайн: продлеваем last_seen_ts = now, либо открываем сессию с началом
    now - uptime (телефон мог прийти раньше, чем включился ПК);
  - офлайн: закрываем сессию (end_ts = last_seen_ts), только если отсутствие
    длится дольше merge_gap; короткий разрыв (лифт, спящий Wi-Fi) склеивается;
  - после «слепого» периода (ПК спал) решаем по uptime: если телефон всё это
    время был подключён, продлеваем, если переподключался, открываем новую;
  - недоступность роутера ≠ офлайн: цикл пропускается, ничего не меняется.
"""
from datetime import timedelta

import clock

import logging

from database import TS_FMT, normalize_mac, parse_ts
from router import AuthError, RouterError

log = logging.getLogger(__name__)


class PollResult:
    def __init__(self):
        self.ok = False           # удалось ли опросить роутер
        self.error = None         # текст ошибки, если не ok
        self.auth_error = False   # неверный пароль, стоит показать пользователю
        self.hosts = []           # все устройства роутера (для диалога выбора)
        self.online_devices = []  # dict устройств БД, которые сейчас онлайн
        self.changes = []         # человекочитаемые события этого цикла
        self.at = None            # момент опроса (datetime)


class PresenceTracker:
    def __init__(self, db, client, merge_gap_minutes=15, now_fn=clock.now):
        self.db = db
        self.client = client
        self.merge_gap = timedelta(minutes=merge_gap_minutes)
        self.now_fn = now_fn

    def set_merge_gap(self, minutes):
        self.merge_gap = timedelta(minutes=minutes)

    # ------------------------------------------------------------ network
    def fetch(self):
        """Сетевая половина. Возвращает PollResult (ok/error/hosts), не бросает."""
        res = PollResult()
        client = self.client  # локальная ссылка: клиента могут подменить в настройках
        try:
            res.hosts = client.get_hosts()
            res.ok = True
        except RouterError as e:
            res.error = str(e)
            res.auth_error = isinstance(e, AuthError)
        except Exception as e:  # на всякий случай не роняем фоновый опрос
            res.error = f"Ошибка опроса: {e!r}"
        return res

    # ------------------------------------------------------------ database
    def apply(self, res):
        """Применяет результат fetch() к БД. Возвращает тот же res с changes."""
        if not res.ok:
            return res
        now_dt = self.now_fn().replace(microsecond=0)
        res.at = now_dt
        now = now_dt.strftime(TS_FMT)
        host_by_mac = {normalize_mac(h["mac"]): h for h in res.hosts}

        for dev in self.db.get_devices(tracked_only=True):
            host = host_by_mac.get(normalize_mac(dev["mac"]))
            open_sess = self.db.get_open_session(dev["id"])
            name = dev["person_name"]
            if host and not dev.get("label") and host.get("name") and host["name"] != host["mac"]:
                # устройства, добавленные по MAC или до v4, получают имя из роутера
                self.db.update_device(dev["id"], label=host["name"])

            if host and host["online"]:
                res.online_devices.append(dev)
                uptime = max(0, int(host.get("uptime") or 0))
                # Реальное начало текущего подключения по uptime роутера.
                assoc_start_dt = now_dt - timedelta(seconds=uptime) if uptime else now_dt

                if not open_sess:
                    self.db.open_session(dev["id"], assoc_start_dt.strftime(TS_FMT), now)
                    res.changes.append(f"{name}: пришёл ({assoc_start_dt:%H:%M})")
                    continue

                last_seen_dt = parse_ts(open_sess["last_seen_ts"])
                if now_dt < last_seen_dt:
                    # часы ПК ушли назад (NTP, ручная правка): не портим сессию,
                    # last_seen двигается только вперёд
                    log.warning("Часы ПК ушли назад: %s < %s", now, open_sess["last_seen_ts"])
                elif now_dt - last_seen_dt <= self.merge_gap:
                    # Видели недавно: короткий разрыв склеиваем.
                    self.db.touch_session(open_sess["id"], now)
                elif uptime and assoc_start_dt <= last_seen_dt + self.merge_gap:
                    # «Слепой» период (ПК спал/был выключен), но по uptime телефон
                    # оставался подключённым всё это время, продлеваем.
                    self.db.touch_session(open_sess["id"], now)
                else:
                    # За время, что мы не наблюдали, телефон переподключался:
                    # закрываем старую сессию и открываем новую по uptime.
                    self.db.close_session(open_sess["id"], open_sess["last_seen_ts"])
                    self.db.open_session(dev["id"], assoc_start_dt.strftime(TS_FMT), now)
                    res.changes.append(
                        f"{name}: ушёл в {open_sess['last_seen_ts'][11:16]}, "
                        f"снова пришёл в {assoc_start_dt:%H:%M}")
            elif open_sess:
                gap = now_dt - parse_ts(open_sess["last_seen_ts"])
                if gap > self.merge_gap:
                    self.db.close_session(open_sess["id"], open_sess["last_seen_ts"])
                    res.changes.append(f"{name}: ушёл ({open_sess['last_seen_ts'][11:16]})")
                # иначе разрыв в пределах merge_gap, сессию держим открытой
        return res

    def poll(self):
        return self.apply(self.fetch())
