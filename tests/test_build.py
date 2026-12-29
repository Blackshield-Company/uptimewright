import base64
import hashlib
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.build import (  # noqa: E402
    atomic_write,
    bar_color,
    bar_title,
    bars,
    build_site,
    component_status,
    display_time,
    format_latency,
    format_percent,
    overall_status,
    to_iso,
    to_millis,
)
from uptimewright.checks import run_check  # noqa: E402
from uptimewright.config import load_config  # noqa: E402
from uptimewright.store import Store  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class BuildTests(unittest.TestCase):
    def test_page_and_feed_escape_and_hide_secrets(self):
        server = helpers.start_server()
        try:
            url = helpers.base_url(server)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                secret_url = url.replace("http://", "http://user:example-secret@", 1) + "/ok?api_key=example-secret"
                config_path = helpers.write_config(
                    root,
                    {
                        "title": "Example <Status>",
                        "description": "A & B",
                        "db": "data.db",
                        "output": "site",
                        "history_days": 30,
                        "retention_days": 30,
                        "stale_seconds": 3600,
                        "checks": [
                            {
                                "id": "web",
                                "name": "<script>",
                                "type": "http",
                                "url": secret_url,
                                "expect_body": "healthy",
                                "headers": {"Authorization": "Bearer example-token"},
                            },
                            {
                                "id": "db",
                                "name": "Database",
                                "group": "Data",
                                "type": "tcp",
                                "host": "127.0.0.1",
                                "port": 1,
                                "hide_target": True,
                            },
                        ],
                    },
                )
                config = load_config(config_path)
                web = run_check(config["checks"][0])
                down = run_check(config["checks"][1])
                self.assertTrue(web["ok"])
                self.assertFalse(down["ok"])
                self.assertEqual(helpers.Handler.seen[-1]["auth"], "Bearer example-token")
                with Store(config["db"]) as store:
                    store.record(config["checks"][0], web)
                    store.record(config["checks"][1], down)
                    target = store.conn.execute("SELECT target FROM checks WHERE id = 'web'").fetchone()["target"]
                self.assertNotIn("example-secret", target)
                out = build_site(config, now=web["ts"] + 1)
                html = (out / "index.html").read_text(encoding="utf-8")
                feed = json.loads((out / "status.json").read_text(encoding="utf-8"))
                self.assertIn("<svg", html)
                self.assertIn("<style>", html)
                self.assertEqual(html.lower().count("<script"), 1)
                self.assertNotIn("127.0.0.1:1", html)
                self.assertEqual(feed["components"][1]["target"], "")
                self.assertIn("&lt;script&gt;", html)
                self.assertIn("Example &lt;Status&gt;", html)
                self.assertIn("A &amp; B", html)
                self.assertNotIn("example-secret", html)
                self.assertNotIn("example-token", html)
                self.assertNotIn("fonts.googleapis", html)
                self.assertNotIn('rel="stylesheet"', html)
                self.assertIn("status.json", html)
                self.assertIn("24h", html)
                self.assertIn("7d", html)
                self.assertIn("30d", html)
                self.assertEqual(html.lower().count("<svg"), 2)
                self.assertGreaterEqual(html.count("<rect"), 60)
                self.assertEqual(feed["status"], "down")
                self.assertEqual(feed["components"][0]["status"], "operational")
                self.assertEqual(feed["components"][0]["uptime"]["24h"], 100.0)
                self.assertEqual(feed["components"][0]["uptime"]["7d"], 100.0)
                self.assertEqual(feed["components"][0]["uptime"]["30d"], 100.0)
                self.assertEqual(feed["components"][1]["uptime"]["24h"], 0.0)
                self.assertEqual(len(feed["components"][0]["history"]), 30)
                self.assertEqual(feed["components"][1]["status"], "down")
                self.assertEqual(feed["components"][1]["message"], "connection refused")
                self.assertNotIn("example-secret", json.dumps(feed))
                self.assertNotIn("example-token", json.dumps(feed))
                self.assertTrue(feed["incidents"])
                self.assertTrue(feed["incidents"][0]["open"])
        finally:
            helpers.stop_server(server)

    def test_empty_config_and_stale_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = helpers.write_config(root, {"title": "Empty", "checks": [], "history_days": 7, "retention_days": 7})
            out = build_site(load_config(path), now=1_800_000_000)
            html = (out / "index.html").read_text(encoding="utf-8")
            feed = json.loads((out / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(feed["status"], "unknown")
            self.assertIn("No components configured.", html)
            self.assertIn("No incidents in the last 7 days.", html)

            stale_path = helpers.write_config(
                root,
                {
                    "title": "Stale",
                    "db": "stale.db",
                    "output": "stale-site",
                    "stale_seconds": 60,
                    "history_days": 7,
                    "checks": [{"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"}],
                },
            )
            stale = load_config(stale_path)
            with Store(stale["db"]) as store:
                store.record(
                    stale["checks"][0],
                    {
                        "check_id": "web",
                        "ts": 1_800_000_000 - 3600,
                        "ok": True,
                        "latency_ms": 1,
                        "status_code": 200,
                        "message": "HTTP 200",
                    },
                )
            built = build_site(stale, now=1_800_000_000)
            data = json.loads((built / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "stale")
            self.assertEqual(data["components"][0]["status"], "stale")

    def test_page_can_tell_that_it_is_out_of_date(self):
        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            path = helpers.write_config(
                Path(tmp),
                {
                    "title": "Old",
                    "stale_seconds": 600,
                    "checks": [{"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"}],
                },
            )
            config = load_config(path)
            sample = {"ts": now - 60, "ok": True, "latency_ms": 1, "status_code": 200, "message": "HTTP 200"}
            with Store(config["db"]) as store:
                store.record(config["checks"][0], sample)
            out = build_site(config, now=now)
            html = (out / "index.html").read_text(encoding="utf-8")
            feed = json.loads((out / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(feed["status"], "operational")
        self.assertEqual(feed["stale_after"], to_iso(now + 600))
        self.assertEqual(feed["components"][0]["stale_after"], to_iso(now + 540))
        self.assertIn(f'role="status" data-stale-at="{(now + 600) * 1000}"', html)
        self.assertIn(f'class="badge operational" data-stale-at="{(now + 540) * 1000}"', html)
        self.assertIn("<noscript>", html)
        # The page's own policy must allow exactly this script.
        script = html.split("<script>")[1].split("</script>")[0]
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        self.assertIn(f"script-src 'sha256-{digest}'", html)

    def test_special_chars_fixture_escaping_and_long_incidents(self):
        fixture_text = (FIXTURES / "special-chars-config.json").read_text(encoding="utf-8")
        payload = json.loads(fixture_text)
        now = 1_800_000_000.0
        long_message = "<script>evil()</script> & \"quoted\" 日本語 " * 220

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = helpers.write_config(root, payload)
            config = load_config(config_path)
            with Store(config["db"]) as store:
                store.record(config["checks"][0], {"ts": now - 3 * 86400, "ok": False, "message": "old down"})
                store.record(config["checks"][0], {"ts": now - 2 * 86400, "ok": True, "message": "recovered"})
                store.record(config["checks"][0], {"ts": now - 900, "ok": False, "message": "first <b>bad</b>"})
                store.record(config["checks"][0], {"ts": now - 800, "ok": False, "message": long_message})
                store.record(config["checks"][1], {"ts": now - 30, "ok": True, "latency_ms": 2.345, "status_code": None, "message": "tcp connected"})

            out = build_site(config, now=now)
            self.assertEqual(out, root / "special-site")
            html = (out / "index.html").read_text(encoding="utf-8")
            raw_json = (out / "status.json").read_text(encoding="utf-8")
            feed = json.loads(raw_json)
            self.assertNotIn("NaN", raw_json)
            self.assertNotIn("Infinity", raw_json)

            self.assertEqual(html.lower().count("<script"), 1)
            self.assertNotIn("<img", html.lower())
            self.assertNotIn("<script>evil()", html)
            self.assertNotIn("</p><script>", html)
            self.assertNotIn("<b>bold</b>", html)
            self.assertNotIn(' onmouseover="alert(1)"', html)
            self.assertIn("&lt;script&gt;", html)
            self.assertIn("&lt;b&gt;bold&lt;/b&gt;", html)
            self.assertIn("&amp;amp;", html)
            self.assertIn('href="https://example.com/link?a=1&amp;b=2&quot;"', html)
            self.assertIn(escape(long_message), html)
            self.assertNotIn("query-secret-abc", html)
            self.assertNotIn("query-secret-abc", raw_json)
            self.assertNotIn("127.0.0.1:1", html)
            self.assertIn("データベース", html)
            self.assertIn('fill="#d3ddd7"', html)

            script = html.split("<script>")[1].split("</script>")[0]
            digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
            self.assertIn(f"script-src 'sha256-{digest}'", html)

            self.assertEqual(feed["components"][1]["target"], "")
            self.assertEqual(feed["components"][1]["status"], "operational")
            self.assertEqual(feed["components"][1]["latency_ms"], 2.345)
            self.assertEqual(len(feed["components"][0]["history"]), 14)
            self.assertTrue(feed["components"][0]["history"][0]["total"] == 0)
            self.assertIsNone(feed["components"][0]["history"][0]["uptime"])
            self.assertEqual(len(feed["incidents"]), 2)
            self.assertTrue(feed["incidents"][0]["open"])
            self.assertIsNone(feed["incidents"][0]["ended"])
            self.assertEqual(feed["incidents"][0]["failures"], 2)
            self.assertEqual(feed["incidents"][0]["message"], long_message)
            self.assertFalse(feed["incidents"][1]["open"])
            self.assertEqual(feed["incidents"][1]["failures"], 1)
            self.assertEqual(feed["incidents"][1]["message"], "old down")
            self.assertTrue(feed["updated"].endswith("Z"))

    def test_timestamp_formatting_and_range_errors(self):
        self.assertEqual(to_iso(0), "1970-01-01T00:00:00Z")
        self.assertEqual(to_iso(-1), "1969-12-31T23:59:59Z")
        self.assertEqual(to_iso(-62135596800), "0001-01-01T00:00:00Z")
        self.assertEqual(to_iso(253402300799), "9999-12-31T23:59:59Z")
        leap = datetime(2024, 2, 29, 12, 34, 56, tzinfo=timezone.utc).timestamp()
        self.assertEqual(to_iso(leap), "2024-02-29T12:34:56Z")
        self.assertEqual(display_time(to_iso(leap)), "2024-02-29 12:34 UTC")
        self.assertEqual(to_millis("1970-01-01T00:00:00Z"), 0)
        self.assertEqual(to_millis("1969-12-31T23:59:59Z"), -1000)
        self.assertEqual(to_millis(to_iso(leap)), int(leap) * 1000)

        for bad in (253402300800, -62135596801, float("inf"), float("-inf"), float("nan"), "bad-ts", None):
            with self.subTest(ts=bad), self.assertRaises(ValueError):
                to_iso(bad)
        with self.assertRaises(ValueError):
            to_millis("not-a-date")
        self.assertEqual(display_time(None), "")

        self.assertEqual(format_percent(None), "—")
        self.assertEqual(format_percent(100.0), "100%")
        self.assertEqual(format_percent(98.7654), "98.765%")
        self.assertEqual(format_percent(-0.0), "0%")
        self.assertEqual(format_latency(3.456), "3.5 ms")
        self.assertEqual(format_latency(42.4), "42 ms")
        self.assertEqual(bar_color({"total": 0, "uptime": None}), "#d3ddd7")
        self.assertEqual(bar_color({"total": 10, "uptime": 99.0}), "#1b9e62")
        self.assertEqual(bar_color({"total": 10, "uptime": 95.0}), "#d0891f")
        self.assertEqual(bar_color({"total": 10, "uptime": 94.99}), "#d64545")
        self.assertEqual(bar_title({"date": "2027-01-01", "total": 0, "ok": 0, "uptime": None}), "2027-01-01: no data")
        self.assertEqual(bars([]), "")
        self.assertEqual(component_status(None, 100, 60), "unknown")
        self.assertEqual(component_status({"ok": True, "ts": 50}, 100, 60), "operational")
        self.assertEqual(component_status({"ok": True, "ts": 10}, 100, 60), "stale")
        self.assertEqual(component_status({"ok": False, "ts": 10}, 100, 60), "down")
        self.assertEqual(overall_status(["down", "stale"]), "down")
        self.assertEqual(overall_status(["stale", "operational"]), "stale")
        self.assertEqual(overall_status(["operational", "unknown"]), "unknown")
        self.assertEqual(overall_status([]), "unknown")

    def test_failed_build_preserves_previous_files(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = load_config(
                helpers.write_config(
                    root,
                    {
                        "title": "Keep Last Good",
                        "checks": [{"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"}],
                    },
                )
            )
            out = build_site(config, now=now)
            before_html = (out / "index.html").read_bytes()
            before_json = (out / "status.json").read_bytes()

            with Store(config["db"]) as store:
                store.record(config["checks"][0], {"ts": 1e15, "ok": True, "message": "wild clock"})
            with self.assertRaises(ValueError):
                build_site(config, now=now)

            with self.assertRaises((ValueError, OverflowError)):
                build_site(config, now=1e15)

            self.assertEqual((out / "index.html").read_bytes(), before_html)
            self.assertEqual((out / "status.json").read_bytes(), before_json)
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["index.html", "status.json"])

    def test_atomic_write_concurrent_writers_and_failure_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "shared.txt"
            payloads = [f"payload-{index}\n" + (chr(65 + index) * 20000) for index in range(8)]
            errors = []

            def writer(text):
                try:
                    for _ in range(4):
                        atomic_write(target, text)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=writer, args=(text,)) for text in payloads]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertIn(target.read_text(encoding="utf-8"), payloads)
            self.assertEqual([p.name for p in root.iterdir()], ["shared.txt"])

            atomic_write(target, "previous content")
            with self.assertRaises(UnicodeEncodeError):
                atomic_write(target, "bad surrogate \ud800")
            self.assertEqual(target.read_text(encoding="utf-8"), "previous content")
            self.assertEqual([p.name for p in root.iterdir()], ["shared.txt"])

            busy_dir = root / "busy"
            busy_dir.mkdir()
            (busy_dir / "keep.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(OSError):
                atomic_write(busy_dir, "cannot replace directory")
            self.assertTrue((busy_dir / "keep.txt").is_file())
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["busy", "shared.txt"])

    def test_atomic_write_permissions_readable_by_web_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "index.html"
            atomic_write(target, "first")
            self.assertEqual(target.read_text(encoding="utf-8"), "first")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
                target.chmod(0o640)
                atomic_write(target, "second")
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            else:
                atomic_write(target, "second")
            self.assertEqual(target.read_text(encoding="utf-8"), "second")

    def test_db_path_cannot_overwrite_site_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "site"
            for name in ("index.html", "status.json"):
                config = {"db": str(out_dir / name), "output": str(out_dir), "checks": [], "history_days": 7, "stale_seconds": 60}
                with self.subTest(name=name), self.assertRaises(ValueError):
                    build_site(config, now=1_800_000_000)
                self.assertFalse((out_dir / name).exists())


if __name__ == "__main__":
    unittest.main()
