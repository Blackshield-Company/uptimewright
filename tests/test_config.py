import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.config import ConfigError, load_config, normalize  # noqa: E402


class ConfigTests(unittest.TestCase):
    def test_example_matches_package_template(self):
        packaged = (helpers.ROOT / "uptimewright" / "example_config.json").read_text(encoding="utf-8")
        example = (helpers.ROOT / "examples" / "uptimewright.json").read_text(encoding="utf-8")
        self.assertEqual(packaged, example)
        loaded = load_config(helpers.ROOT / "examples" / "uptimewright.json")
        self.assertEqual(loaded["title"], "Example Status")
        self.assertEqual({item["type"] for item in loaded["checks"]}, {"http", "tcp"})
        self.assertEqual(loaded["checks"][2]["host"], "192.0.2.10")
        self.assertTrue(loaded["checks"][0]["url"].startswith("https://example.com"))
        self.assertEqual(Path(loaded["db"]).parent, (helpers.ROOT / "examples").resolve())

    def test_defaults_and_status_list(self):
        data = normalize(
            {
                "checks": [
                    {
                        "id": "web",
                        "name": "Web",
                        "type": "http",
                        "url": "https://example.com/health",
                        "expect_status": 204,
                    }
                ]
            }
        )
        self.assertEqual(data["title"], "Status")
        self.assertEqual(data["output"], "site")
        self.assertEqual(data["retention_days"], 90)
        self.assertEqual(data["checks"][0]["expect_status"], [204])
        self.assertEqual(data["checks"][0]["method"], "GET")

    def test_relative_paths_follow_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "cfg"
            nested.mkdir()
            path = nested / "uptimewright.json"
            path.write_text(
                '{"db":"data.db","output":"site","checks":[{"id":"db","name":"DB","type":"tcp","host":"192.0.2.10","port":5432}]}',
                encoding="utf-8",
            )
            loaded = load_config(path)
            self.assertEqual(loaded["db"], str((nested / "data.db").resolve()))
            self.assertEqual(loaded["output"], str((nested / "site").resolve()))

    def test_rejects_ping_duplicate_and_bad_fields(self):
        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [{"id": "p", "name": "P", "type": "ping", "host": "example.com"}]})
        self.assertIn("ping", str(caught.exception))
        with self.assertRaises(ConfigError):
            normalize(
                {
                    "checks": [
                        {"id": "a", "name": "A", "type": "tcp", "host": "example.com", "port": 1},
                        {"id": "a", "name": "B", "type": "tcp", "host": "example.com", "port": 2},
                    ]
                }
            )
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "http"}]})
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "tcp", "port": 1}]})
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "tcp", "host": "example.com", "port": 0}]})
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "http", "url": "file:///tmp/x"}]})
        with self.assertRaises(ConfigError):
            normalize(
                {
                    "checks": [
                        {
                            "id": "a",
                            "name": "A",
                            "type": "http",
                            "url": "https://example.com/",
                            "link": "javascript:alert(1)",
                        }
                    ]
                }
            )
        with self.assertRaises(ConfigError):
            normalize(
                {
                    "checks": [
                        {
                            "id": "a",
                            "name": "A",
                            "type": "http",
                            "url": "https://example.com/",
                            "headers": {"X-Test": "bad\r\ninject"},
                        }
                    ]
                }
            )
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "http", "url": "https://example.com/", "expect_status": True}]})
        with self.assertRaises(ConfigError):
            normalize({"retention_days": 7, "history_days": 30, "checks": []})
        with self.assertRaises(ConfigError):
            normalize({"unknown": 1, "checks": []})

    def test_invalid_json_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)
            with self.assertRaises(FileNotFoundError):
                load_config(Path(tmp) / "missing.json")


if __name__ == "__main__":
    unittest.main()
