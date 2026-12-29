import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uptimewright import __version__  # noqa: E402
from uptimewright.build import (  # noqa: E402
    atomic_write,
    bars,
    build_site,
    card,
    component_status,
    display_time,
    favicon,
    format_latency,
    format_percent,
    incident,
    overall_status,
    render_html,
    round_percent,
    snapshot,
    to_iso,
    to_millis,
)
from uptimewright.store import Store  # noqa: E402

NOW = 1_800_000_000.0
WEB = {"id": "web", "name": "Web", "type": "http", "url": "https://example.com/health", "timeout": 5}


def comp(**extra):
    base = {
        "id": "web",
        "name": "Web",
        "description": "",
        "group": "",
        "type": "http",
        "target": "https://example.com/health",
        "link": None,
        "status": "operational",
        "latency_ms": 5.0,
        "status_code": 200,
        "message": "HTTP 200",
        "checked_at": "2027-01-15T00:00:00Z",
        "stale_after": "2027-01-15T01:00:00Z",
        "uptime": {"24h": 100.0, "7d": 100.0, "30d": 100.0},
        "history": [{"date": "2027-01-15", "uptime": 100.0, "ok": 1, "total": 1}],
    }
    base.update(extra)
    return base


class BuildEdgeTests(unittest.TestCase):
    def test_snapshot_rounding_defaults_and_incident_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "s.db")
            checks = [
                dict(WEB),
                {"id": "o1", "name": "O1", "type": "tcp", "host": "h1", "port": 1},
                {"id": "o2", "name": "O2", "type": "tcp", "host": "h2", "port": 1},
                {"id": "o3", "name": "O3", "type": "tcp", "host": "h3", "port": 1},
            ]
            with Store(db) as store:
                for i in range(25):
                    store.record(WEB, {"ts": NOW - 5000 - i * 100, "ok": False, "message": f"fail {i}"})
                    store.record(WEB, {"ts": NOW - 4950 - i * 100, "ok": True, "message": "ok"})
                store.record(checks[1], {"ts": NOW - 900, "ok": False, "message": "o1 down"})
                store.record(checks[2], {"ts": NOW - 500, "ok": False, "message": "o2 down"})
                store.record(checks[3], {"ts": NOW - 800, "ok": False, "message": "o3 down"})

                raw_config = {
                    "db": db,
                    "output": str(Path(tmp) / "out"),
                    "history_days": 2,
                    "stale_seconds": 60,
                    "checks": [dict(c, hide_target=True) for c in checks[:1]] + checks[1:],
                }
                data = snapshot(store, raw_config, NOW)

        self.assertEqual(data["version"], __version__)
        self.assertEqual(data["title"], "Status")
        self.assertEqual(data["description"], "")
        self.assertEqual(data["updated"], to_iso(NOW))
        self.assertEqual(data["stale_after"], to_iso(NOW + 60))
        self.assertEqual(data["status"], "down")

        first = data["components"][0]
        self.assertEqual(first["target"], "")
        self.assertIsNone(first["link"])
        self.assertEqual(first["group"], "")
        self.assertEqual(first["description"], "")
        self.assertEqual(first["uptime"]["24h"], 50.0)
        self.assertEqual(first["status"], "stale")
        self.assertEqual(first["message"], "ok")
        self.assertIsNotNone(first["checked_at"])

        downed = data["components"][1]
        self.assertEqual(downed["status"], "down")
        self.assertEqual(downed["message"], "o1 down")
        self.assertIsNone(downed["latency_ms"])
        self.assertIsNone(downed["status_code"])

        self.assertEqual(len(data["incidents"]), 20)
        self.assertEqual([item["check_id"] for item in data["incidents"][:3]], ["o2", "o3", "o1"])
        self.assertTrue(all(item["open"] and item["ended"] is None for item in data["incidents"][:3]))
        self.assertEqual(data["incidents"][0]["started"], to_iso(NOW - 500))
        resolved = data["incidents"][3:]
        self.assertTrue(all(not item["open"] and item["ended"] is not None for item in resolved))
        self.assertEqual(resolved[0]["started"], to_iso(NOW - 5000))
        self.assertEqual(resolved[-1]["started"], to_iso(NOW - 5000 - 16 * 100))

    def test_snapshot_uptime_rounding_and_unrun_component(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "title": "Custom",
                "db": str(Path(tmp) / "r.db"),
                "output": str(Path(tmp) / "out"),
                "history_days": 1,
                "stale_seconds": 3600,
                "checks": [WEB],
            }
            with Store(cfg["db"]) as store:
                store.record(WEB, {"ts": NOW - 100, "ok": True, "message": "a"})
                store.record(WEB, {"ts": NOW - 90, "ok": True, "message": "b"})
                store.record(WEB, {"ts": NOW - 80, "ok": False, "message": "c"})
                data = snapshot(store, cfg, NOW)
            self.assertEqual(data["components"][0]["uptime"]["24h"], 66.667)
            self.assertEqual(data["components"][0]["history"][-1]["uptime"], 66.667)
            self.assertEqual((data["components"][0]["history"][-1]["ok"], data["components"][0]["history"][-1]["total"]), (2, 3))

            with Store(cfg["db"]) as store:
                store.conn.execute("DELETE FROM results")
                store.conn.commit()
                empty = snapshot(store, cfg, NOW)
            c0 = empty["components"][0]
            self.assertEqual(c0["status"], "unknown")
            self.assertIsNone(c0["checked_at"])
            self.assertIsNone(c0["stale_after"])
            self.assertIsNone(c0["latency_ms"])
            self.assertEqual(c0["message"], "")
            self.assertIsNone(c0["uptime"]["24h"])

    def test_build_site_now_default_and_normalized_db_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "site"
            out_dir.mkdir()
            (out_dir / "index.html").write_text("original", encoding="utf-8")
            bad_cfg = {
                "db": str(out_dir / "nested" / ".." / "index.html"),
                "output": str(out_dir),
                "checks": [],
                "history_days": 7,
                "stale_seconds": 60,
            }
            with self.assertRaises(ValueError):
                build_site(bad_cfg, now=NOW)
            self.assertEqual((out_dir / "index.html").read_text(encoding="utf-8"), "original")
            self.assertFalse((out_dir / "status.json").exists())

            cfg = dict(bad_cfg, db=str(root / "ok.db"))
            with mock.patch("uptimewright.build.time_now", return_value=NOW):
                returned = build_site(cfg)
            self.assertEqual(returned, out_dir)
            feed = json.loads((out_dir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(feed["updated"], to_iso(NOW))
            self.assertEqual(sorted(p.name for p in out_dir.iterdir()), ["index.html", "status.json"])

    def test_render_html_fallback_banner_groups_and_legend(self):
        data = {
            "version": __version__,
            "title": "T & T",
            "description": "D",
            "updated": "2027-01-15T00:00:00Z",
            "stale_after": "2027-01-15T01:00:00Z",
            "status": "weird-status",
            "components": [],
            "incidents": [],
        }
        html = render_html(data)
        self.assertIn("<title>T &amp; T — No check data yet</title>", html)
        self.assertIn('<div class="banner unknown" role="status"', html)
        self.assertIn('http-equiv="refresh" content="300"', html)
        self.assertIn('type="application/json" href="status.json"', html)
        self.assertIn("No components configured.", html)
        self.assertNotIn('<ul class="legend">', html)

        with_groups = dict(
            data,
            status="operational",
            components=[
                comp(id="u", name="Ungrouped", group=""),
                comp(id="c1", name="C1", group="Core <1>"),
                comp(id="c2", name="C2", group="Core <1>"),
                comp(id="d1", name="D1", group="Data"),
            ],
        )
        html2 = render_html(with_groups)
        self.assertIn('<div class="banner operational" role="status"', html2)
        self.assertEqual(html2.count('<p class="group">Core &lt;1&gt;</p>'), 1)
        self.assertEqual(html2.count('<p class="group">Data</p>'), 1)
        self.assertLess(html2.index("Ungrouped"), html2.index("Core &lt;1&gt;"))
        self.assertLess(html2.index("Core &lt;1&gt;"), html2.index("D1"))
        self.assertLess(html2.index("D1"), html2.index("<ul class=\"legend\">"))

    def test_card_links_fallback_status_and_sub_line(self):
        no_link = card(comp(name="Plain <Name>", link=None, stale_after=None, status="weird"))
        self.assertIn("<h2>Plain &lt;Name&gt;</h2>", no_link)
        self.assertNotIn("<a href=", no_link)
        self.assertIn('<span class="badge unknown">Unknown</span>', no_link)

        linked = card(
            comp(
                name="Docs",
                link='https://example.com/a?x=1&y="2"',
                description="Desc",
                target="example.com:443",
                message="HTTP 200",
                latency_ms=3.26,
                checked_at="2024-01-02T03:04:05Z",
                stale_after="2027-01-15T01:00:00Z",
                uptime={"24h": 100.0, "7d": 99.5, "30d": None},
            )
        )
        self.assertIn('<h2><a href="https://example.com/a?x=1&amp;y=&quot;2&quot;">Docs</a></h2>', linked)
        self.assertIn('data-stale-at="', linked)
        self.assertIn(
            "<p class=\"sub\">Desc · example.com:443 · HTTP 200 · 3.3 ms · 2024-01-02 03:04 UTC</p>",
            linked,
        )
        self.assertIn("<b>100%</b><span>24h</span>", linked)
        self.assertIn("<b>99.5%</b><span>7d</span>", linked)
        self.assertIn("<b>—</b><span>30d</span>", linked)

        empty_bits = card(
            comp(description="", target="", message="", latency_ms=None, checked_at=None)
        )
        self.assertIn('<p class="sub"></p>', empty_bits)

    def test_incident_rendering_and_bars_svg(self):
        open_one = incident(
            {"name": "N <1>", "open": True, "started": "2027-01-15T00:00:00Z", "ended": None, "failures": 1, "message": "<b>bad</b>"}
        )
        self.assertIn('<span class="badge down">Open</span>', open_one)
        self.assertIn("<h3>N &lt;1&gt;</h3>", open_one)
        self.assertIn("<p>&lt;b&gt;bad&lt;/b&gt;</p>", open_one)
        self.assertIn("2027-01-15 00:00 UTC to ongoing · 1 failed check</p>", open_one)
        self.assertNotIn("1 failed checks", open_one)

        resolved_many = incident(
            {
                "name": "DB",
                "open": False,
                "started": "2027-01-15T01:05:00Z",
                "ended": "2027-01-15T02:30:00Z",
                "failures": 3,
                "message": "",
            }
        )
        self.assertIn('<span class="badge operational">Resolved</span>', resolved_many)
        self.assertIn("2027-01-15 01:05 UTC to 2027-01-15 02:30 UTC · 3 failed checks", resolved_many)
        self.assertIn("<p></p>", resolved_many)

        svg = bars(
            [
                {"date": "2027-01-14", "uptime": None, "ok": 0, "total": 0},
                {"date": "2027-01-15", "uptime": 97.5, "ok": 39, "total": 40},
            ]
        )
        self.assertIn('viewBox="0 0 8 32"', svg)
        self.assertIn('aria-label="Daily uptime from 2027-01-14 to 2027-01-15"', svg)
        self.assertIn('x="0" y="0" width="3"', svg)
        self.assertIn('x="4" y="0" width="3"', svg)
        self.assertIn('fill="#d3ddd7"', svg)
        self.assertIn('fill="#d0891f"', svg)
        self.assertIn("2027-01-15: 97.5% (39/40)", svg)
        self.assertIn('<div class="axis"><span>2027-01-14</span><span>UTC days</span><span>2027-01-15</span></div>', svg)
        self.assertIn('viewBox="0 0 4 32"', bars([{"date": "2027-01-15", "uptime": 100.0, "ok": 1, "total": 1}]))

    def test_favicon_colors_and_fallback(self):
        self.assertIn("%231b9e62", favicon("operational"))
        self.assertIn("%23d64545", favicon("down"))
        self.assertIn("%23d0891f", favicon("stale"))
        self.assertIn("%235c6b63", favicon("unknown"))
        self.assertEqual(favicon("bogus"), favicon("unknown"))
        for status in ("operational", "down", "stale", "unknown", "bogus"):
            icon = favicon(status)
            self.assertTrue(icon.startswith("data:image/svg+xml,"))
            self.assertNotIn("<", icon)
            self.assertNotIn('"', icon)

    def test_numeric_and_timestamp_format_helpers(self):
        self.assertIsNone(round_percent(None))
        self.assertEqual(round_percent(66.6666666), 66.667)
        self.assertEqual(round_percent(50), 50.0)
        self.assertIsInstance(round_percent(50), float)

        self.assertEqual(format_percent(99.5), "99.5%")
        self.assertEqual(format_percent(0.125), "0.125%")
        self.assertEqual(format_percent(0.0001), "0%")
        self.assertEqual(format_percent(100), "100%")

        self.assertEqual(format_latency(0), "0.0 ms")
        self.assertEqual(format_latency(9.94), "9.9 ms")
        self.assertEqual(format_latency(10), "10 ms")
        self.assertEqual(format_latency(10.4), "10 ms")

        self.assertEqual(component_status({"ok": True, "ts": 40}, 100, 60), "operational")
        self.assertEqual(component_status({"ok": True, "ts": 39.999}, 100, 60), "stale")
        self.assertEqual(component_status({"ok": True, "ts": 110}, 100, 60), "operational")

        self.assertEqual(overall_status(["unknown", "stale"]), "stale")
        self.assertEqual(overall_status(["unknown", "operational", "down"]), "down")
        self.assertEqual(overall_status(["unknown"]), "unknown")
        self.assertEqual(overall_status(["operational"]), "operational")

        self.assertEqual(to_iso(0.999999), "1970-01-01T00:00:00Z")
        self.assertEqual(to_iso(-0.000001), "1969-12-31T23:59:59Z")
        self.assertEqual(to_iso("3600"), "1970-01-01T01:00:00Z")
        self.assertEqual(to_millis(to_iso(1_700_000_000)), 1_700_000_000_000)
        for bad in (None, 123, "2024-13-01T00:00:00Z", "2024-01-01T00:00:00", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                to_millis(bad)

        self.assertEqual(display_time("2024-01-01T12:34:56Z"), "2024-01-01 12:34 UTC")
        self.assertEqual(display_time("2024-01-01T12:34:56"), "2024-01-01 12:34 UTC")
        self.assertEqual(display_time("2024-01-01"), "2024-01-01 00:00 UTC")
        self.assertEqual(display_time(""), "")

    def test_atomic_write_creates_parents_and_cleans_up_fsync_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "x" / "y" / "z.html"
            atomic_write(target, "first")
            self.assertEqual(target.read_text(encoding="utf-8"), "first")

            with mock.patch("uptimewright.build.os.fsync", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    atomic_write(target, "second")
            self.assertEqual(target.read_text(encoding="utf-8"), "first")
            self.assertEqual([p.name for p in target.parent.iterdir()], ["z.html"])


if __name__ == "__main__":
    unittest.main()
