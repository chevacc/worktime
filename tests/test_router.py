"""Клиент Keenetic против поддельного сервера с настоящим challenge-response."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from router import AuthError, KeeneticClient, RouterError

LOGIN, PASSWORD, REALM, CHALLENGE = "admin", "secret", "Keenetic Test", "ABCDEF123456"
HOSTS = {"host": [
    {"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.10", "active": True, "link": "up",
     "uptime": 3600, "name": "Phone"},
    {"mac": "11:22:33:44:55:66", "ip": "0.0.0.0", "active": False, "link": "down"},
]}


class FakeKeenetic(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _authed(self):
        return "sid=ok" in (self.headers.get("Cookie") or "")

    def do_GET(self):
        if self.path == "/auth":
            if self._authed():
                self.send_response(200)
                self.end_headers()
                return
            self.send_response(401)
            self.send_header("X-NDM-Realm", REALM)
            self.send_header("X-NDM-Challenge", CHALLENGE)
            self.send_header("Set-Cookie", "pre=1; Path=/")
            self.end_headers()
            return
        if self.path == KeeneticClient.HOSTS_PATH:
            if not self._authed():
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps(HOSTS).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        expected = KeeneticClient.make_token(LOGIN, PASSWORD, REALM, CHALLENGE)
        if data == {"login": LOGIN, "password": expected}:
            self.send_response(200)
            self.send_header("Set-Cookie", "sid=ok; Path=/")
        else:
            self.send_response(401)
        self.end_headers()


class RouterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), FakeKeenetic)
        cls.url = f"127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_lazy_auth_and_parse(self):
        hosts = KeeneticClient(self.url, LOGIN, PASSWORD).get_hosts()
        self.assertEqual(len(hosts), 2)
        phone = hosts[0]
        self.assertEqual(phone["mac"], "aa:bb:cc:dd:ee:ff")
        self.assertTrue(phone["online"])
        self.assertEqual(phone["uptime"], 3600)
        self.assertFalse(hosts[1]["online"])

    def test_wrong_password(self):
        with self.assertRaises(AuthError):
            KeeneticClient(self.url, LOGIN, "wrong").get_hosts()

    def test_unreachable_fails_fast(self):
        import time
        t = time.time()
        with self.assertRaises(RouterError):
            KeeneticClient("127.0.0.1:9", LOGIN, PASSWORD, timeout=1).get_hosts()
        self.assertLess(time.time() - t, 2.5)   # один таймаут, без повторов


if __name__ == "__main__":
    unittest.main()
