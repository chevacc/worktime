"""Клиент к роутеру Keenetic (KeeneticOS) через его HTTP/RCI API.

Авторизация challenge-response (пароль по сети не передаётся):
    GET /auth          -> 401 + заголовки X-NDM-Realm, X-NDM-Challenge
    md5   = md5(login + ":" + realm + ":" + password)
    token = sha256(challenge + md5)
    POST /auth {login, password: token}  -> cookie сессии

Список устройств: GET /rci/show/ip/hotspot (то же, что `show ip hotspot` в CLI).
Ответ ~10–15 КБ на 25 устройств, ~0.1 с. Из полей используем:
    mac, ip, active, link   онлайн ли устройство;
    uptime                  сколько секунд оно непрерывно подключено СЕЙЧАС.
Абсолютные метки времени роутера не используются вовсе, только относительные
секунды, поэтому неверно настроенные часы/часовой пояс роутера учёту не мешают.

Только стандартная библиотека (urllib + hashlib), без сторонних пакетов.
"""
import json
import hashlib
import http.cookiejar
import urllib.request
import urllib.error


class RouterError(Exception):
    pass


class AuthError(RouterError):
    """Неверный логин/пароль: повторять бессмысленно до смены настроек."""


class KeeneticClient:
    HOSTS_PATH = "/rci/show/ip/hotspot"

    def __init__(self, host, login, password, timeout=5):
        # host может прийти как "192.168.1.1" или "http://192.168.1.1"
        host = (host or "").strip().rstrip("/")
        if not host.startswith(("http://", "https://")):
            host = "http://" + host
        self.host = host
        self.login = login
        self.password = password
        self.timeout = timeout
        self._new_session()

    def _new_session(self):
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._cj)
        )

    # --------------------------------------------------------------- auth
    @staticmethod
    def make_token(login, password, realm, challenge):
        md5 = hashlib.md5(f"{login}:{realm}:{password}".encode()).hexdigest()
        return hashlib.sha256((challenge + md5).encode()).hexdigest()

    def authenticate(self):
        """Выполняет вход. Возвращает True при успехе, иначе бросает RouterError."""
        self._new_session()  # свежие cookie на каждую авторизацию
        try:
            self._opener.open(self.host + "/auth", timeout=self.timeout)
            return True  # 200 без челленджа: уже авторизованы (редко, но бывает)
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise RouterError(f"Неожиданный ответ /auth: HTTP {e.code}")
            realm = e.headers.get("X-NDM-Realm")
            challenge = e.headers.get("X-NDM-Challenge")
            if not realm or not challenge:
                raise RouterError("Роутер не прислал realm/challenge. Проверьте, что это Keenetic")
        except (urllib.error.URLError, OSError) as e:
            raise RouterError(f"Роутер недоступен: {getattr(e, 'reason', e)}")

        token = self.make_token(self.login, self.password, realm, challenge)
        data = json.dumps({"login": self.login, "password": token}).encode()
        req = urllib.request.Request(
            self.host + "/auth", data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            self._opener.open(req, timeout=self.timeout)
            return True
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AuthError("Неверный логин или пароль роутера")
            raise RouterError(f"Ошибка авторизации: HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            raise RouterError(f"Роутер недоступен: {getattr(e, 'reason', e)}")

    # --------------------------------------------------------------- requests
    def _open_json(self, path):
        r = self._opener.open(self.host + path, timeout=self.timeout)
        try:
            return json.loads(r.read())
        except ValueError:
            raise RouterError(f"Роутер вернул не-JSON на {path}")

    def _get(self, path):
        """GET с ленивой авторизацией: на 401 логинимся один раз и повторяем.

        Сетевые ошибки НЕ повторяются: если роутер недоступен, опрос должен
        быстро сдаться (один таймаут), а не висеть.
        """
        try:
            return self._open_json(path)
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403):
                raise RouterError(f"Ошибка запроса {path}: HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            raise RouterError(f"Роутер недоступен: {getattr(e, 'reason', e)}")

        self.authenticate()
        try:
            return self._open_json(path)
        except urllib.error.HTTPError as e:
            raise RouterError(f"Ошибка запроса {path} после входа: HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            raise RouterError(f"Роутер недоступен: {getattr(e, 'reason', e)}")

    def get_hosts(self):
        """Список устройств: [{mac, name, ip, active, link, online, uptime, rssi}]."""
        data = self._get(self.HOSTS_PATH)
        hosts = data.get("host", []) if isinstance(data, dict) else data
        return [h for h in (parse_host(x) for x in hosts or []) if h]


def parse_host(h):
    mac = (h.get("mac") or "").lower()
    if not mac:
        return None
    active = bool(h.get("active"))
    link = str(h.get("link") or "")
    ip = str(h.get("ip") or "")
    try:
        uptime = int(h.get("uptime") or 0)
    except (TypeError, ValueError):
        uptime = 0
    return {
        "mac": mac,
        # name: имя, данное в веб-интерфейсе роутера; hostname: что сообщил сам телефон
        "name": h.get("name") or h.get("hostname") or mac,
        "hostname": h.get("hostname") or "",
        "ip": ip,
        "active": active,
        "link": link,
        "online": active and link == "up" and ip not in ("", "0.0.0.0"),
        # uptime: сколько секунд устройство непрерывно подключено прямо сейчас;
        # позволяет достроить реальное начало текущей сессии (см. tracker).
        "uptime": uptime,
        "rssi": h.get("rssi"),
    }
