import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uptimewright.config import ConfigError, load_config, normalize


def http_item(**extra):
    item = {"id": "web", "name": "Web", "type": "http", "url": "https://example.com/health"}
    item.update(extra)
    return item


def tcp_item(**extra):
    item = {"id": "db", "name": "DB", "type": "tcp", "host": "example.com", "port": 5432}
    item.update(extra)
    return item


class ConfigEdgeTests(unittest.TestCase):
    def test_top_level_defaults_and_int_boundaries(self):
        data = normalize({"checks": []})
        self.assertEqual(
            {key: data[key] for key in ("title", "description", "db", "output", "retention_days", "history_days", "stale_seconds")},
            {
                "title": "Status",
                "description": "",
                "db": "uptimewright.db",
                "output": "site",
                "retention_days": 90,
                "history_days": 90,
                "stale_seconds": 3600,
            },
        )

        edge = normalize({"retention_days": 3650, "history_days": 366, "stale_seconds": 864000, "checks": []})
        self.assertEqual((edge["retention_days"], edge["history_days"], edge["stale_seconds"]), (3650, 366, 864000))

        equal = normalize({"retention_days": 30, "history_days": 30, "checks": []})
        self.assertEqual(equal["retention_days"], 30)

        for field, lo, hi in (
            ("retention_days", 1, 3650),
            ("history_days", 1, 366),
            ("stale_seconds", 1, 864000),
        ):
            extra = {"history_days": 1} if field == "retention_days" and lo < 90 else {}
            for bad in (lo - 1, hi + 1, True, False, 1.0, "90", None):
                with self.subTest(field=field, value=bad), self.assertRaises(ConfigError):
                    normalize({field: bad, "checks": [], **extra})
            ok = normalize({field: lo, "checks": [], **extra})
            self.assertEqual(ok[field], lo)

    def test_checks_collection_and_root_validation(self):
        for raw in ([], "status", 1, None, True):
            with self.subTest(raw=raw), self.assertRaises(ConfigError) as caught:
                normalize(raw)
            self.assertIn("JSON object", str(caught.exception))

        with self.assertRaises(ConfigError) as caught:
            normalize({})
        self.assertIn("checks is required", str(caught.exception))

        for bad_checks in (None, {}, "web", 1):
            with self.subTest(bad_checks=bad_checks), self.assertRaises(ConfigError):
                normalize({"checks": bad_checks})

        with self.assertRaises(ConfigError) as caught:
            normalize({"zeta": 1, "alpha": 2, "checks": []})
        self.assertIn("unknown config field: alpha", str(caught.exception))

        many = [{"id": f"c{i}", "name": "C", "type": "tcp", "host": "example.com", "port": 80} for i in range(501)]
        self.assertEqual(len(normalize({"checks": many[:500]})["checks"]), 500)
        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": many})
        self.assertIn("max 500", str(caught.exception))

    def test_top_level_text_limits_and_whitespace(self):
        self.assertEqual(normalize({"title": "T" * 120, "checks": []})["title"], "T" * 120)
        self.assertEqual(len(normalize({"description": "d" * 500, "checks": []})["description"]), 500)
        self.assertEqual(normalize({"description": "   ", "checks": []})["description"], "   ")

        for field, limit in (("title", 120), ("description", 500), ("db", 4096), ("output", 4096)):
            with self.subTest(field=field, kind="too_long"), self.assertRaises(ConfigError):
                normalize({field: "x" * (limit + 1), "checks": []})
            if field != "description":
                with self.subTest(field=field, kind="blank"), self.assertRaises(ConfigError):
                    normalize({field: "   ", "checks": []})
            with self.subTest(field=field, kind="type"), self.assertRaises(ConfigError):
                normalize({field: 123, "checks": []})

    def test_check_id_common_fields_and_error_labels(self):
        self.assertEqual(normalize({"checks": [tcp_item(id="1a-B_9") ]})["checks"][0]["id"], "1a-B_9")
        max_id = "A" + "z_0" * 21
        self.assertEqual(len(max_id), 64)
        self.assertEqual(normalize({"checks": [tcp_item(id=max_id)]})["checks"][0]["id"], max_id)

        for bad_id in ("", "   ", "-lead", "_lead", "has space", "bad$id", "é", "a" * 65, None, 7):
            with self.subTest(bad_id=bad_id), self.assertRaises(ConfigError):
                normalize({"checks": [tcp_item(id=bad_id)]})

        common = tcp_item(group="G" * 60, description="D" * 300, name="N" * 120, hide_target=True)
        normalized = normalize({"checks": [common]})["checks"][0]
        self.assertEqual((normalized["group"], normalized["description"], normalized["name"], normalized["hide_target"]), ("G" * 60, "D" * 300, "N" * 120, True))

        for extra in ({"group": "g" * 61}, {"description": "d" * 301}, {"name": "n" * 121}, {"hide_target": 1}, {"hide_target": 0}, {"hide_target": "false"}, {"hide_target": None}):
            with self.subTest(extra=extra), self.assertRaises(ConfigError):
                normalize({"checks": [tcp_item(**extra)]})

        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [tcp_item(id="db1", port=0)]})
        self.assertTrue(str(caught.exception).startswith("check db1 "), str(caught.exception))

        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [tcp_item(id="db1", unknown_z=1, unknown_a=2)]})
        self.assertIn("check db1: unknown field unknown_a", str(caught.exception))

        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [http_item(port=80)]})
        self.assertIn("unknown field port", str(caught.exception))
        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [tcp_item(url="https://example.com")]})
        self.assertIn("unknown field url", str(caught.exception))

        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [http_item(), "not-a-dict"]})
        self.assertIn("checks[1] must be an object", str(caught.exception))

        for bad_type in (None, 5, ["http"]):
            with self.subTest(bad_type=bad_type), self.assertRaises(ConfigError) as caught:
                normalize({"checks": [{"id": "x", "name": "X", "type": bad_type}]})
            self.assertIn("type is required", str(caught.exception))

        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [{"id": "x", "name": "X", "type": "icmp"}]})
        self.assertIn("'icmp'", str(caught.exception))

    def test_http_method_body_and_expect_interactions(self):
        for method, expected in (("get", "GET"), ("head", "HEAD"), ("post", "POST"), ("POST", "POST")):
            with self.subTest(method=method):
                got = normalize({"checks": [http_item(method=method)]})["checks"][0]
                self.assertEqual(got["method"], expected)

        for bad_method in ("put", "DELETE", "options", "", None, 123, True):
            with self.subTest(bad_method=bad_method), self.assertRaises(ConfigError):
                normalize({"checks": [http_item(method=bad_method)]})

        for head_method in ("HEAD", "head"):
            with self.subTest(head_method=head_method), self.assertRaises(ConfigError) as caught:
                normalize({"checks": [http_item(method=head_method, expect_body="ok")]})
            self.assertIn("expect_body cannot be used with HEAD", str(caught.exception))

        head_ok = normalize({"checks": [http_item(method="head", expect_body=None)]})["checks"][0]
        self.assertIsNone(head_ok["expect_body"])
        self.assertEqual(head_ok["method"], "HEAD")
        self.assertIsNone(normalize({"checks": [http_item()]})["checks"][0]["expect_body"])

        with self.assertRaises(ConfigError):
            normalize({"checks": [http_item(expect_body="")]})
        self.assertEqual(normalize({"checks": [http_item(expect_body="x" * 4096)]})["checks"][0]["expect_body"], "x" * 4096)
        with self.assertRaises(ConfigError):
            normalize({"checks": [http_item(expect_body="x" * 4097)]})

        posted = normalize({"checks": [http_item(method="post", body="")]})["checks"][0]
        self.assertEqual(posted["body"], "")
        self.assertEqual(posted["method"], "POST")
        self.assertEqual(normalize({"checks": [http_item(method="POST", body="b" * 8000)]})["checks"][0]["body"], "b" * 8000)

        for method in ("GET", "HEAD"):
            for body in ("payload", ""):
                with self.subTest(method=method, body=body), self.assertRaises(ConfigError) as caught:
                    normalize({"checks": [http_item(method=method, body=body)]})
                self.assertIn("body is only allowed for POST", str(caught.exception))

        self.assertIsNone(normalize({"checks": [http_item(method="GET", body=None)]})["checks"][0]["body"])
        with self.assertRaises(ConfigError):
            normalize({"checks": [http_item(method="POST", body="b" * 8001)]})

    def test_expect_status_boundaries_and_types(self):
        self.assertEqual(normalize({"checks": [http_item(expect_status=list(range(200, 220)))]})["checks"][0]["expect_status"], list(range(200, 220)))
        self.assertEqual(normalize({"checks": [http_item(expect_status=[503, 200, 503])]})["checks"][0]["expect_status"], [503, 200, 503])

        for bad in ([], [200] * 21, "200", 200.0, None, [True], [False], [200.0], [99], [600], [200, "204"]):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                normalize({"checks": [http_item(expect_status=bad)]})

    def test_headers_names_values_and_limits(self):
        self.assertEqual(normalize({"checks": [http_item(headers=None)]})["checks"][0]["headers"], {})
        self.assertEqual(normalize({"checks": [http_item()]})["checks"][0]["headers"], {})

        twenty = {f"X-H-{i}": str(i) for i in range(20)}
        self.assertEqual(normalize({"checks": [http_item(headers=twenty)]})["checks"][0]["headers"], twenty)
        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [http_item(headers={**twenty, "X-H-20": "20"})]})
        self.assertIn("too many headers", str(caught.exception))

        valid_name = "!#$%&'*+.^_`|~-Az09-"
        self.assertIn(valid_name, normalize({"checks": [http_item(headers={valid_name: "v"})]})["checks"][0]["headers"])
        name_64 = "X" * 64
        self.assertIn(name_64, normalize({"checks": [http_item(headers={name_64: "v"})]})["checks"][0]["headers"])

        for bad_name in ("", "Bad Header", "X:Bad", "X\tY", "é", "X" * 65):
            with self.subTest(bad_name=bad_name), self.assertRaises(ConfigError) as caught:
                normalize({"checks": [http_item(headers={bad_name: "v"})]})
            self.assertIn("invalid header name", str(caught.exception))

        for bad_value in (None, 123, True, "", "x" * 513, "a\nb", "a\x00b"):
            with self.subTest(bad_value=bad_value), self.assertRaises(ConfigError):
                normalize({"checks": [http_item(headers={"X-Test": bad_value})]})
        self.assertEqual(normalize({"checks": [http_item(headers={"X-Test": "v" * 512})]})["checks"][0]["headers"]["X-Test"], "v" * 512)

        for bad_headers in ([], "X: 1", 5):
            with self.subTest(bad_headers=bad_headers), self.assertRaises(ConfigError):
                normalize({"checks": [http_item(headers=bad_headers)]})

    def test_insecure_and_url_validation(self):
        self.assertTrue(normalize({"checks": [http_item(insecure=True)]})["checks"][0]["insecure"])
        self.assertFalse(normalize({"checks": [http_item(insecure=False)]})["checks"][0]["insecure"])
        for bad in (0, 1, None, "true"):
            with self.subTest(insecure=bad), self.assertRaises(ConfigError):
                normalize({"checks": [http_item(insecure=bad)]})

        for good_url in ("http://example.com", "https://example.com:8443/a?b=c#frag", "HTTPS://EXAMPLE.COM/x"):
            self.assertEqual(normalize({"checks": [http_item(url=good_url)]})["checks"][0]["url"], good_url)

        max_url = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
        self.assertEqual(len(max_url), 2048)
        self.assertEqual(normalize({"checks": [http_item(url=max_url)]})["checks"][0]["url"], max_url)

        for bad_url in (
            "ftp://example.com/",
            "//example.com/path",
            "http:///nohost",
            "http://",
            "http://example.com:0/",
            "http://example.com:65536/",
            "http://example.com:abc/",
            "https://example.com/a b",
            "https://example.com/\u00a0x",
            "https://example.com/a\\b",
            "x" + max_url,
        ):
            with self.subTest(bad_url=bad_url[:40]), self.assertRaises(ConfigError):
                normalize({"checks": [http_item(url=bad_url)]})

        good_link = "https://example.com/docs?next=1#top"
        self.assertEqual(normalize({"checks": [http_item(link=good_link)]})["checks"][0]["link"], good_link)
        with self.assertRaises(ConfigError):
            normalize({"checks": [http_item(link="mailto:a@example.com")]})

    def test_tcp_host_and_port_edges(self):
        self.assertEqual(normalize({"checks": [tcp_item(host="[2001:db8::2]") ]})["checks"][0]["host"], "2001:db8::2")
        host_253 = "h" * 253
        self.assertEqual(normalize({"checks": [tcp_item(host=host_253)]})["checks"][0]["host"], host_253)
        self.assertEqual(normalize({"checks": [tcp_item(port=1)]})["checks"][0]["port"], 1)
        self.assertEqual(normalize({"checks": [tcp_item(port=65535)]})["checks"][0]["port"], 65535)

        for bad_host in (" example.com", "example.com ", "a b.example", "a\tb", "h" * 254, 123, None):
            with self.subTest(bad_host=bad_host), self.assertRaises(ConfigError):
                normalize({"checks": [tcp_item(host=bad_host)]})

        for unmatched in ("[::1", "::1]", "a[b", "a]b"):
            with self.subTest(unmatched=unmatched), self.assertRaises(ConfigError) as caught:
                normalize({"checks": [tcp_item(host=unmatched)]})
            self.assertIn("unmatched brackets", str(caught.exception))

        for bad_port in (0, 65536, -1, True, False, "80", 80.0, None):
            with self.subTest(bad_port=bad_port), self.assertRaises(ConfigError):
                normalize({"checks": [tcp_item(port=bad_port)]})

        missing_host = {"id": "db", "name": "DB", "type": "tcp", "port": 80}
        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [missing_host]})
        self.assertIn("host is required", str(caught.exception))

        missing_port = {"id": "db", "name": "DB", "type": "tcp", "host": "example.com"}
        with self.assertRaises(ConfigError) as caught:
            normalize({"checks": [missing_port]})
        self.assertIn("port is required", str(caught.exception))

    def test_load_config_paths_and_error_chaining(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "cfg" / "sub"
            nested.mkdir(parents=True)
            abs_db = str(root / "abs.db")
            path = nested / "uptimewright.json"
            path.write_text(
                json.dumps({"db": abs_db, "output": "../out", "checks": []}),
                encoding="utf-8",
            )
            loaded = load_config(path)
            self.assertEqual(loaded["db"], abs_db)
            self.assertEqual(loaded["output"], str((nested / ".." / "out").resolve()))
            self.assertEqual(loaded["config_path"], str(path.resolve()))

            path.write_text('{"checks": "nope"}', encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(path)
            self.assertIsNone(caught.exception.__cause__)

            path.write_text('{"checks": [}', encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(path)
            self.assertIn(f"invalid JSON in {path}:", str(caught.exception))
            self.assertIsInstance(caught.exception.__cause__, json.JSONDecodeError)

            missing = nested / "absent.json"
            with self.assertRaises(FileNotFoundError) as caught:
                load_config(missing)
            self.assertEqual(str(caught.exception), f"config not found: {missing}")
            self.assertIsInstance(caught.exception.__cause__, FileNotFoundError)


if __name__ == "__main__":
    unittest.main()
