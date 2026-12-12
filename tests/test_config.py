"""Конфиг: шифрование пароля и миграция со старого открытого формата."""
import json
import os
import tempfile
import unittest

import secret
from config import Config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(self.path)

    def tearDown(self):
        if os.path.exists(self.path):
            os.remove(self.path)

    def test_roundtrip(self):
        enc = secret.encrypt("пароль-123")
        self.assertNotIn("пароль", enc)
        self.assertEqual(secret.decrypt(enc), "пароль-123")

    def test_migrates_plain_password(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"router_password": "old-plain", "poll_interval_sec": 30}, f)
        cfg = Config(self.path)
        self.assertEqual(cfg.router_password, "old-plain")
        self.assertEqual(cfg.get("poll_interval_sec"), 30)
        with open(self.path, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("old-plain", raw)
        self.assertIn("router_password_enc", raw)

    def test_password_from_other_machine_is_detected(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"router_password_enc": "dpapi:QUJDRA=="}, f)   # не наш DPAPI-блоб
        cfg = Config(self.path)
        self.assertEqual(cfg.router_password, "")
        self.assertTrue(cfg.router_password_lost)
        cfg.router_password = "новый"
        self.assertFalse(cfg.router_password_lost)
        self.assertFalse(Config(self.path + ".none").router_password_lost)   # пароля нет вовсе

    def test_defaults_have_no_secrets(self):
        cfg = Config(self.path)
        self.assertEqual(cfg.router_password, "")
        self.assertFalse(cfg.exists)


if __name__ == "__main__":
    unittest.main()
