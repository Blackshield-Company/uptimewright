import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.cli import main  # noqa: E402
from uptimewright.config import ConfigError, load_config, normalize  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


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

    def test_non_finite_timeout_and_json_constants_rejected(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=bad):
                with self.assertRaises(ConfigError):
                    normalize({"checks": [{"id": "a", "name": "A", "type": "http", "url": "https://example.com/", "timeout": bad}]})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nan.json"
            for literal in ("NaN", "Infinity", "-Infinity"):
                path.write_text(
                    '{"checks": [{"id": "a", "name": "A", "type": "http", "url": "https://example.com/", "timeout": '
                    + literal
                    + "}]}",
                    encoding="utf-8",
                )
                with self.subTest(literal=literal), self.assertRaises(ConfigError):
                    load_config(path)
            for literal in ("NaN", "Infinity"):
                path.write_text('{"description": ' + literal + ', "checks": []}', encoding="utf-8")
                with self.subTest(top=literal), self.assertRaises(ConfigError):
                    load_config(path)

    def test_surrogates_del_and_backslash_urls_rejected(self):
        with self.assertRaises(ConfigError):
            normalize({"title": "bad\ud800title", "checks": []})
        with self.assertRaises(ConfigError):
            normalize({"title": "bad\udffftitle", "checks": []})
        with self.assertRaises(ConfigError):
            normalize({"title": "del\x7fhere", "checks": []})
        with self.assertRaises(ConfigError):
            normalize(
                {
                    "checks": [
                        {
                            "id": "a",
                            "name": "A",
                            "type": "http",
                            "url": "https://example.com/",
                            "headers": {"X-Test": "bad\x7fvalue"},
                        }
                    ]
                }
            )
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "http", "url": "https://example.com\\@evil.com/"}]})
        with self.assertRaises(ConfigError):
            normalize(
                {
                    "checks": [
                        {
                            "id": "a",
                            "name": "A",
                            "type": "http",
                            "url": "https://example.com/",
                            "link": "https://example.com\\@evil.com/",
                        }
                    ]
                }
            )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "surrogate.json"
            path.write_text('{"title": "\\ud800", "checks": []}', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)

        ok = normalize({"title": "Status 🚀 & café", "checks": []})
        self.assertEqual(ok["title"], "Status 🚀 & café")
        ok["title"].encode("utf-8")

    def test_non_utf8_fixture_and_bom_config(self):
        fixture = FIXTURES / "invalid-utf8-config.json"
        with self.assertRaises(ConfigError) as caught:
            load_config(fixture)
        self.assertIn("UTF-8", str(caught.exception))

        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["build", "-c", str(fixture)])
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            bom_path = Path(tmp) / "bom.json"
            bom_path.write_bytes(b'\xef\xbb\xbf{"title": "BOM", "checks": []}')
            self.assertEqual(load_config(bom_path)["title"], "BOM")

    def test_oversized_numbers_and_deep_nesting_raise_config_error(self):
        huge_int = 10**400
        with self.assertRaises(ConfigError):
            normalize({"checks": [{"id": "a", "name": "A", "type": "http", "url": "https://example.com/", "timeout": huge_int}]})

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "limits.json"
            path.write_text('{"title": ' + "9" * 5000 + ', "checks": []}', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)

            path.write_text('{"checks": ' + "[" * 50000 + "]" * 50000 + "}", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)

            err = io.StringIO()
            with redirect_stderr(err):
                code = main(["build", "-c", str(path)])
            self.assertEqual(code, 2)
            self.assertIn("error:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

            path.write_text(
                '{"checks": [{"id": "a", "name": "A", "type": "http", "url": "https://example.com/", "timeout": '
                + str(huge_int)
                + "}]}",
                encoding="utf-8",
            )
            err = io.StringIO()
            with redirect_stderr(err):
                code = main(["check", "-c", str(path)])
            self.assertEqual(code, 2)
            self.assertIn("error:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_tcp_ipv6_bracketed_host_normalized(self):
        data = normalize({"checks": [{"id": "v6", "name": "V6", "type": "tcp", "host": "[2001:db8::1]", "port": 443}]})
        self.assertEqual(data["checks"][0]["host"], "2001:db8::1")
        plain = normalize({"checks": [{"id": "v6", "name": "V6", "type": "tcp", "host": "2001:db8::1", "port": 443}]})
        self.assertEqual(plain["checks"][0]["host"], "2001:db8::1")
        for bad in ("[]", "[  ]", "[::1]extra"):
            with self.subTest(host=bad), self.assertRaises(ConfigError):
                normalize({"checks": [{"id": "v6", "name": "V6", "type": "tcp", "host": bad, "port": 443}]})

    def test_boundary_numbers_accepted(self):
        for timeout in (0.1, 120):
            for port in (1, 65535):
                for status in (100, 599):
                    data = normalize(
                        {
                            "checks": [
                                {
                                    "id": "a",
                                    "name": "A",
                                    "type": "http",
                                    "url": "https://example.com/",
                                    "timeout": timeout,
                                    "expect_status": status,
                                },
                                {"id": "b", "name": "B", "type": "tcp", "host": "example.com", "port": port},
                            ]
                        }
                    )
                    self.assertEqual(data["checks"][0]["timeout"], timeout)
                    self.assertEqual(data["checks"][0]["expect_status"], [status])
                    self.assertEqual(data["checks"][1]["port"], port)


if __name__ == "__main__":
    unittest.main()
