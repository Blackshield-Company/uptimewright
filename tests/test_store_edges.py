import math
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uptimewright.store import Store, StoreError  # noqa: E402

WEB = {"id": "web", "name": "Website", "type": "http", "url": "https://user:secretpw@example.com/health?api_key=querysecret"}


def result(ts, ok, message="m", latency=4.5, code=None):
    return {
        "ts": ts,
        "ok": ok,
        "latency_ms": latency,
        "status_code": code if code is not None else (200 if ok else 503),
        "message": message,
    }


class StoreEdgeTests(unittest.TestCase):
    def test_empty_path_context_close_and_nested_parents(self):
        with self.assertRaises(StoreError) as caught:
            Store("")
        self.assertIn("database path is empty", str(caught.exception))

        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "a" / "b" / "nested.db"
            store = Store(nested)
            self.assertIs(store.__enter__(), store)
            store.record(WEB, result(100.0, True))
            store.__exit__(None, None, None)
            self.assertTrue(nested.is_file())
            with self.assertRaises(sqlite3.ProgrammingError):
                store.latest("web")

            with Store(nested) as reopened:
                schema = reopened.conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()["value"]
                self.assertEqual(schema, "1")

    def test_record_defaults_and_stored_public_targets(self):
        with Store(":memory:") as store:
            store.record(WEB, {"ts": 10.0, "ok": False})
            got = store.latest("web")
            self.assertEqual(got["check_id"], "web")
            self.assertEqual(got["ts"], 10.0)
            self.assertIs(got["ok"], False)
            self.assertIsNone(got["latency_ms"])
            self.assertIsNone(got["status_code"])
            self.assertEqual(got["message"], "")

            store.record(WEB, {"ts": 11.0, "ok": True, "message": None})
            got2 = store.latest("web")
            self.assertIs(got2["ok"], True)
            self.assertEqual(got2["message"], "")

            target = store.conn.execute("SELECT target FROM checks WHERE id = 'web'").fetchone()["target"]
            self.assertEqual(target, "https://example.com/health")

            store.record(dict(WEB, hide_target=True), result(12.0, True))
            hidden = store.conn.execute("SELECT target FROM checks WHERE id = 'web'").fetchone()["target"]
            self.assertEqual(hidden, "")

            tcp_v6 = {"id": "v6", "name": "V6", "type": "tcp", "host": "::1", "port": 5432}
            store.record(tcp_v6, result(13.0, True))
            v6_target = store.conn.execute("SELECT target FROM checks WHERE id = 'v6'").fetchone()["target"]
            self.assertEqual(v6_target, "[::1]:5432")

    def test_prune_strict_boundary_count_and_metadata(self):
        with Store(":memory:") as store:
            for ts in (100.0, 200.0, 300.0):
                store.record(WEB, result(ts, True, f"ts-{ts}"))
            self.assertEqual(store.prune(200.0), 1)
            remaining = store.uptime("web", 1000.0, 400.0)
            self.assertEqual(remaining["total"], 2)
            self.assertEqual(store.prune(200.0), 0)
            self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0], 1)

            self.assertEqual(store.prune(1000.0), 2)
            self.assertIsNone(store.latest("web"))
            self.assertEqual(store.uptime("web", 1000.0, 400.0), {"ok": 0, "total": 0, "uptime": None})
            self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0], 1)

    def test_latest_tie_breaks_by_insertion_and_isolates_checks(self):
        other = {"id": "other", "name": "Other", "type": "tcp", "host": "example.com", "port": 80}
        with Store(":memory:") as store:
            self.assertIsNone(store.latest("web"))
            store.record(WEB, result(100.0, False, "first at 100"))
            store.record(WEB, result(100.0, True, "second at 100"))
            store.record(WEB, result(50.0, False, "older inserted last"))
            store.record(other, result(500.0, False, "other check"))

            got = store.latest("web")
            self.assertEqual(got["message"], "second at 100")
            self.assertEqual(got["ts"], 100.0)
            self.assertIs(got["ok"], True)
            self.assertEqual(store.latest("other")["message"], "other check")

    def test_uptime_inclusive_bounds_future_exclusion_and_empty(self):
        with Store(":memory:") as store:
            store.record(WEB, result(899.999, False, "just before"))
            store.record(WEB, result(900.0, True, "window start"))
            store.record(WEB, result(950.0, False, "middle"))
            store.record(WEB, result(1000.0, True, "window end"))
            store.record(WEB, result(1000.001, False, "future"))

            got = store.uptime("web", 100.0, 1000.0)
            self.assertEqual((got["ok"], got["total"]), (2, 3))
            self.assertTrue(math.isclose(got["uptime"], 200.0 / 3))

            instant = store.uptime("web", 0, 1000.0)
            self.assertEqual(instant, {"ok": 1, "total": 1, "uptime": 100.0})

            self.assertEqual(store.uptime("web", 50, 800.0), {"ok": 0, "total": 0, "uptime": None})

            store2 = result(1200.0, False)
            store.record(WEB, store2)
            down_only = store.uptime("web", 100, 1300.0)
            self.assertEqual(down_only, {"ok": 0, "total": 1, "uptime": 0.0})
            self.assertIsInstance(down_only["uptime"], float)

    def test_history_partial_day_now_cutoff_and_unrounded_values(self):
        midnight = datetime(2024, 3, 10, 0, 0, tzinfo=timezone.utc).timestamp()
        now = midnight + 12 * 3600
        with Store(":memory:") as store:
            day_start = midnight - 86400
            store.record(WEB, result(day_start - 1, False, "before start_ts"))
            store.record(WEB, result(day_start, True, "start_ts exact"))
            store.record(WEB, result(day_start + 23 * 3600, True, "start day late"))
            store.record(WEB, result(midnight + 6 * 3600, False, "today early"))
            store.record(WEB, result(midnight + 7 * 3600, False, "today mid"))
            store.record(WEB, result(midnight + 11 * 3600, True, "today late before now"))
            store.record(WEB, result(now + 1, True, "today after now"))

            days = store.history("web", 2, now)
            self.assertEqual([d["date"] for d in days], ["2024-03-09", "2024-03-10"])
            self.assertEqual(days[0], {"date": "2024-03-09", "ok": 2, "total": 2, "uptime": 100.0})
            self.assertEqual((days[1]["ok"], days[1]["total"]), (1, 3))
            self.assertTrue(math.isclose(days[1]["uptime"], 100.0 / 3))
            self.assertNotEqual(days[1]["uptime"], 33.333)

            only_today = store.history("web", 1, now)
            self.assertEqual(len(only_today), 1)
            self.assertEqual(only_today[0]["date"], "2024-03-10")

    def test_incidents_multi_check_open_first_limit_and_message_carry(self):
        check_a = {"id": "a", "name": "A", "type": "tcp", "host": "a", "port": 1}
        check_b = {"id": "b", "name": "B", "type": "tcp", "host": "b", "port": 1}
        check_c = {"id": "c", "name": "C", "type": "tcp", "host": "c", "port": 1}
        check_d = {"id": "d", "name": "D", "type": "tcp", "host": "d", "port": 1}

        with Store(":memory:") as store:
            store.record(check_a, result(800.0, False, ""))
            store.record(check_a, result(900.0, False, "pre-a"))
            store.record(check_a, result(1100.0, False, ""))
            store.record(check_a, result(1200.0, False, "new-a"))

            store.record(check_b, result(1300.0, False, "b-down"))
            store.record(check_b, result(1400.0, True, "b-up"))
            store.record(check_b, result(1500.0, False, "b-again"))

            store.record(check_c, result(1050.0, False, "c-first"))
            store.record(check_c, result(1060.0, True, "c-up"))

            store.record(check_d, result(850.0, False, ""))
            store.record(check_d, result(1150.0, False, ""))

            since, now = 1000.0, 2000.0
            found = store.incidents([check_a, check_b, check_c], since, now, limit=20)
            self.assertEqual(
                [(item["check_id"], item["started"], item["ended"]) for item in found],
                [("b", 1500.0, None), ("a", 800.0, None), ("b", 1300.0, 1400.0), ("c", 1050.0, 1060.0)],
            )
            self.assertEqual(found[1]["failures"], 4)
            self.assertEqual(found[1]["message"], "new-a")
            self.assertEqual(found[1]["name"], "A")
            self.assertEqual(found[2]["failures"], 1)
            self.assertEqual(found[2]["message"], "b-down")

            limited = store.incidents([check_a, check_b, check_c], since, now, limit=2)
            self.assertEqual([(item["check_id"], item["started"]) for item in limited], [("b", 1500.0), ("a", 800.0)])
            self.assertEqual(store.incidents([check_a], since, now, limit=0), [])
            self.assertEqual(store.incidents([], since, now), [])

            only_d = store.incidents([check_d], since, now)
            self.assertEqual(len(only_d), 1)
            self.assertEqual(only_d[0]["failures"], 2)
            self.assertEqual(only_d[0]["message"], "")
            self.assertEqual(only_d[0]["started"], 850.0)

    def test_incidents_window_overlap_and_exact_boundaries(self):
        with Store(":memory:") as store:
            store.record(WEB, result(800.0, False, "early resolved"))
            store.record(WEB, result(900.0, True, "up before since"))
            store.record(WEB, result(950.0, False, "ends at since"))
            store.record(WEB, result(1000.0, True, "recovery at since"))
            store.record(WEB, result(2000.0, False, "failure at now"))
            store.record(WEB, result(2001.0, False, "future failure"))

            found = store.incidents([WEB], since=1000.0, now=2000.0)
            self.assertEqual(
                [(item["started"], item["ended"]) for item in found],
                [(2000.0, None), (950.0, 1000.0)],
            )
            self.assertEqual(found[1]["failures"], 1)
            self.assertEqual(found[1]["message"], "ends at since")


if __name__ == "__main__":
    unittest.main()
