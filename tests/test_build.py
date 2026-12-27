import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.build import build_site, to_iso  # noqa: E402
from uptimewright.checks import run_check  # noqa: E402
from uptimewright.config import load_config  # noqa: E402
from uptimewright.store import Store  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
