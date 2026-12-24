import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from numpadctl import config


class ConfigTest(unittest.TestCase):
    def test_old_format_is_migrated(self):
        old = {"device": {"vendor": "c0f4", "product": "05f5"}, "grab": True,
               "obs": {"host": "localhost", "port": 4455, "password": ""},
               "bindings": {"1": {"action": "open_browser", "params": {}}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(old))
            with mock.patch.object(config, "CONFIG_PATH", path):
                cfg = config.load()
        self.assertEqual(cfg["profiles"][0]["bindings"]["1"],
                         {"tap": {"action": "open_browser", "params": {}}})
        self.assertNotIn("bindings", cfg)
        self.assertIsNone(cfg["layer_key"])

    def test_profile_match_is_case_insensitive_list(self):
        p = {"match": "Firefox, kitty"}
        self.assertTrue(config.profile_matches(p, "firefox"))
        self.assertTrue(config.profile_matches(p, "kitty"))
        self.assertFalse(config.profile_matches(p, "obs"))
        self.assertFalse(config.profile_matches(p, ""))

    def load_text(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(text)
            with mock.patch.object(config, "CONFIG_PATH", path):
                try:
                    return config.load()
                finally:
                    self.assertEqual(path.read_text(), text, "the file is never touched")

    def test_a_typo_is_reported_with_its_line(self):
        with self.assertRaisesRegex(config.ConfigError, r"config\.json, line 3, column 3: "):
            self.load_text('{\n  "grab": true\n  "feedback": true\n}\n')

    def test_valid_json_of_the_wrong_shape_is_reported_too(self):
        for text in ("[]", "3", '{"profiles": [7]}'):
            with self.subTest(text), self.assertRaises(config.ConfigError):
                self.load_text(text)

    def test_idle_settings_do_nothing(self):
        cfg = config.idle()
        self.assertEqual((cfg["grab"], cfg["updates"], cfg["layer_key"]), (False, "off", None))
        self.assertEqual(config.resolve(cfg, "1", False, ""), {})


if __name__ == "__main__":
    unittest.main()
