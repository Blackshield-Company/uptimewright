import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.store import WINDOWS, Store  # noqa: E402

NOW = 1_800_000_000
CHECK = {"id": "web", "name": "Website", "type": "http", "url": "https://example.com/health"}


def sample(ts, ok, message="ok", check_id="web"):
    return {
        "check_id": check_id,
        "ts": ts,
        "ok": ok,
        "latency_ms": 12.5,
        "status_code": 200 if ok else 500,
        "message": message,
    }


class StoreTests(unittest.TestCase):
    def test_windows_are_24h_7d_30d(self):
        labels = [label for label, _seconds in WINDOWS]
        self.assertEqual(labels, ["24h", "7d", "30d"])
        self.assertEqual(WINDOWS[0][1], 86400)
        self.assertEqual(WINDOWS[1][1], 7 * 86400)
        self.assertEqual(WINDOWS[2][1], 30 * 86400)

    def test_uptime_history_rename_and_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uptimewright.db"
            with Store(path) as store:
                store.record(CHECK, sample(NOW - 3600, True))
                store.record(CHECK, sample(NOW - 3 * 86400, False, "down"))
                store.record(CHECK, sample(NOW - 10 * 86400, True))
                store.record(CHECK, sample(NOW - 40 * 86400, False, "old"))
                day = store.uptime("web", 86400, NOW)
                week = store.uptime("web", 7 * 86400, NOW)
                month = store.uptime("web", 30 * 86400, NOW)
                outside = store.uptime("web", 100 * 86400, NOW)
                self.assertEqual(day, {"ok": 1, "total": 1, "uptime": 100.0})
                self.assertEqual(week["ok"], 1)
                self.assertEqual(week["total"], 2)
                self.assertEqual(week["uptime"], 50.0)
                self.assertEqual(month["total"], 3)
                self.assertAlmostEqual(month["uptime"], (2 / 3) * 100.0)
                self.assertEqual(outside["total"], 4)
                self.assertTrue(store.latest("web")["ok"])
                renamed = dict(CHECK, name="Renamed")
                store.record(renamed, sample(NOW, True))
                row = store.conn.execute("SELECT name, target FROM checks WHERE id = 'web'").fetchone()
                self.assertEqual(row["name"], "Renamed")
                self.assertEqual(row["target"], "https://example.com/health")
                removed = store.prune(NOW - 30 * 86400)
                self.assertGreaterEqual(removed, 1)
                self.assertEqual(store.uptime("web", 100 * 86400, NOW)["total"], 4)

            with Store(path) as store:
                self.assertEqual(store.uptime("web", 100 * 86400, NOW)["total"], 4)
                self.assertIsNone(store.latest("missing"))
                self.assertIsNone(store.uptime("missing", 86400, NOW)["uptime"])

    def test_history_uses_utc_days(self):
        ts = datetime(2027, 1, 15, 2, 30, tzinfo=timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / "uptimewright.db") as store:
                store.record(CHECK, sample(ts, True))
                history = store.history("web", 3, ts)
                self.assertEqual([item["date"] for item in history], ["2027-01-13", "2027-01-14", "2027-01-15"])
                self.assertEqual(history[-1]["total"], 1)
                self.assertEqual(history[-1]["uptime"], 100.0)
                self.assertEqual(history[-2]["total"], 0)
                self.assertIsNone(history[-2]["uptime"])

    def test_incidents_group_failures_and_keep_real_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / "uptimewright.db") as store:
                store.record(CHECK, sample(NOW - 10 * 86400, True, "up"))
                store.record(CHECK, sample(NOW - 8 * 86400, False, "first"))
                store.record(CHECK, sample(NOW - 6 * 86400, False, "still"))
                store.record(CHECK, sample(NOW - 5 * 86400, True, "back"))
                store.record(CHECK, sample(NOW - 1000, False, "open"))
                found = store.incidents([CHECK], NOW - 7 * 86400, NOW)
                self.assertEqual(len(found), 2)
                self.assertIsNone(found[0]["ended"])
                self.assertEqual(found[0]["message"], "open")
                self.assertEqual(found[0]["failures"], 1)
                self.assertEqual(found[1]["started"], NOW - 8 * 86400)
                self.assertEqual(found[1]["ended"], NOW - 5 * 86400)
                self.assertEqual(found[1]["failures"], 2)
                self.assertEqual(found[1]["message"], "still")


if __name__ == "__main__":
    unittest.main()
