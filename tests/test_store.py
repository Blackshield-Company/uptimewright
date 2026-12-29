import random
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.store import WINDOWS, Store, StoreError  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"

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

    def test_history_day_buckets_do_not_round_across_midnight(self):
        jan1_end = datetime(2024, 1, 1, 23, 59, 59, 999800, tzinfo=timezone.utc).timestamp()
        jan2_start = datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / "rounding.db") as store:
                store.record(CHECK, sample(jan1_end, False, "end of Jan 1"))
                store.record(CHECK, sample(jan2_start, True, "start of Jan 2"))
                store.record(CHECK, sample(-0.0002, True, "end of 1969"))

                jan1 = store.history("web", 1, jan1_end)
                self.assertEqual(jan1, [{"date": "2024-01-01", "ok": 0, "total": 1, "uptime": 0.0}])
                jan2 = store.history("web", 1, jan2_start + 3600)
                self.assertEqual(jan2, [{"date": "2024-01-02", "ok": 1, "total": 1, "uptime": 100.0}])
                two_days = store.history("web", 2, jan2_start + 3600)
                self.assertEqual([item["date"] for item in two_days], ["2024-01-01", "2024-01-02"])
                self.assertEqual(two_days[0]["total"], 1)
                self.assertEqual(two_days[0]["uptime"], 0.0)
                self.assertEqual(two_days[1]["total"], 1)

                last_1969 = store.history("web", 1, -0.0002)
                self.assertEqual(last_1969, [{"date": "1969-12-31", "ok": 1, "total": 1, "uptime": 100.0}])
                first_1970 = store.history("web", 1, 3600.0)
                self.assertEqual(first_1970, [{"date": "1970-01-01", "ok": 0, "total": 0, "uptime": None}])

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

    def test_corrupt_database_fixture_rejected_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "broken.db"
            shutil.copyfile(FIXTURES / "corrupt-db.bin", target)
            original = target.read_bytes()
            self.assertGreater(len(original), 1024)
            with self.assertRaises(sqlite3.DatabaseError):
                Store(target)
            self.assertEqual(target.read_bytes(), original)
            target.unlink()
            self.assertFalse(target.exists())

    def test_unsupported_schema_rejected_without_creating_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "future.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO meta (key, value) VALUES ('schema', '7')")
            conn.execute("CREATE TABLE v7_only (id INTEGER PRIMARY KEY)")
            conn.commit()
            conn.close()

            with self.assertRaises(StoreError) as caught:
                Store(path)
            self.assertIn("unsupported database schema 7", str(caught.exception))

            check_conn = sqlite3.connect(path)
            tables = sorted(
                row[0]
                for row in check_conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            )
            version = check_conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()[0]
            check_conn.close()
            self.assertEqual(tables, ["meta", "v7_only"])
            self.assertEqual(version, "7")

    def test_partial_schema_metadata_initialized_and_memory_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "meta-only.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.commit()
            conn.close()
            with Store(path) as store:
                store.record(CHECK, sample(NOW, True))
                self.assertTrue(store.latest("web")["ok"])
            zero_byte = Path(tmp) / "zero.db"
            zero_byte.touch()
            with Store(zero_byte) as store:
                self.assertIsNone(store.latest("web"))

        with Store(":memory:") as store:
            store.record(CHECK, sample(NOW, True))
            self.assertEqual(store.uptime("web", 86400, NOW)["total"], 1)

    def test_record_rolls_back_on_binding_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "atomic.db"
            with Store(path) as store:
                store.record(CHECK, sample(NOW - 10, True, "first"))
                bad = sample(NOW, False, "second")
                bad["message"] = object()
                with self.assertRaises((sqlite3.ProgrammingError, sqlite3.InterfaceError)):
                    store.record(dict(CHECK, name="Changed Name"), bad)
                row = store.conn.execute("SELECT name FROM checks WHERE id = 'web'").fetchone()
                self.assertEqual(row["name"], "Website")
                self.assertEqual(store.uptime("web", 86400, NOW)["total"], 1)
                self.assertTrue(store.latest("web")["ok"])

                store.record(CHECK, sample(NOW + 1, False, "valid later"))
                self.assertFalse(store.latest("web")["ok"])
            with Store(path) as reopened:
                self.assertEqual(reopened.uptime("web", 86400, NOW + 10)["total"], 2)
                self.assertFalse(reopened.latest("web")["ok"])

    def test_incidents_keep_failures_tied_with_anchor_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / "ties.db") as store:
                store.record(CHECK, sample(1000.0, True, "recovered"))
                store.record(CHECK, sample(1000.0, False, "failed again at same ts"))
                store.record(CHECK, sample(2000.0, False, "still down"))
                found = store.incidents([CHECK], since=1500.0, now=3000.0, limit=100)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["started"], 1000.0)
                self.assertEqual(found[0]["failures"], 2)
                self.assertIsNone(found[0]["ended"])
                self.assertEqual(found[0]["message"], "still down")

                boundary_end = store.incidents([CHECK], since=1500.0, now=3000.0, limit=100)
                self.assertEqual(len(boundary_end), 1)
                store.record(CHECK, sample(3000.0, True, "resolved at now"))
                resolved_at_since = store.incidents([CHECK], since=1000.0, now=3000.0, limit=100)
                self.assertEqual(len(resolved_at_since), 1)
                self.assertEqual(resolved_at_since[0]["ended"], 3000.0)
                self.assertEqual(store.incidents([CHECK], since=3001.0, now=4000.0, limit=100), [])

    def test_long_running_incident_and_randomized_reference_equivalence(self):
        rng = random.Random(20261228)
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / "long.db") as store:
                for index in range(3000):
                    ts = NOW - 30 * 86400 + index * 800
                    msg = "" if index % 7 == 0 else ("err-%d" % (index % 5))
                    store.record(CHECK, sample(ts, False, msg))
                in_window = NOW - 3600
                store.record(CHECK, sample(in_window, False, "recent failure"))
                store.record(CHECK, sample(NOW - 60, True, "back up"))
                since = NOW - 7 * 86400
                found = store.incidents([CHECK], since, NOW, limit=10)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["started"], NOW - 30 * 86400)
                self.assertEqual(found[0]["ended"], NOW - 60)
                self.assertEqual(found[0]["message"], "recent failure")
                self.assertGreater(found[0]["failures"], 2900)

                statements = []
                store.conn.set_trace_callback(statements.append)
                store.incidents([CHECK], since, NOW)
                store.conn.set_trace_callback(None)
                payload_selects = [
                    sql for sql in statements if "SELECT ts, ok, message FROM results" in sql
                ]
                self.assertTrue(payload_selects)
                for sql in payload_selects:
                    self.assertIn("ts >=", sql)

                for _ in range(30):
                    store.conn.execute("DELETE FROM results")
                    store.conn.commit()
                    for _ in range(120):
                        ts = NOW + rng.choice((-150, -120, -100, -100, -50, 0, 0, 30, 50, 100)) + rng.choice((0, 0, 0.5))
                        store.record(
                            CHECK,
                            sample(ts, rng.random() < 0.45, rng.choice(("", "m1", "m2", "m3"))),
                        )
                    w_since = NOW - 100
                    w_now = NOW
                    actual = store.incidents([CHECK], w_since, w_now, limit=10000)
                    all_rows = store.conn.execute(
                        "SELECT ts, ok, message FROM results WHERE check_id = ? AND ts <= ? ORDER BY ts ASC, id ASC",
                        ("web", w_now),
                    ).fetchall()
                    expected = _reference_incidents(all_rows, "web", CHECK["name"], w_since, w_now)
                    expected.sort(key=lambda item: (item["ended"] is not None, -item["started"]))
                    self.assertEqual(actual, expected)

    def test_concurrent_store_initialization_does_not_race_on_meta_insert(self):
        real_connect = sqlite3.connect
        barrier = threading.Barrier(4)
        errors = []
        recorded = []
        lock = threading.Lock()

        class SyncedConnection(sqlite3.Connection):
            def executescript(self, script):
                barrier.wait(timeout=10)
                return super().executescript(script)

        def connect_synced(database, *args, **kwargs):
            kwargs["factory"] = SyncedConnection
            return real_connect(database, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "shared.db"

            def worker():
                store = None
                try:
                    store = Store(db_path)
                    store.record(CHECK, sample(NOW, True))
                    with lock:
                        recorded.append(1)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    if store is not None:
                        store.close()

            threads = [threading.Thread(target=worker) for _ in range(4)]
            with mock.patch("uptimewright.store.sqlite3.connect", side_effect=connect_synced):
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=20)

            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(errors, [])
            self.assertEqual(len(recorded), 4)
            with Store(db_path) as reopened:
                self.assertEqual(reopened.uptime("web", 86400, NOW)["total"], 4)
                version = reopened.conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()[0]
                self.assertEqual(version, "1")

    def test_history_pre_epoch_and_future_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / "pre.db") as store:
                store.record(CHECK, sample(-1, True, "last second of 1969"))
                store.record(CHECK, sample(-90000, False, "previous day"))
                history = store.history("web", 3, -1)
                self.assertEqual(
                    [item["date"] for item in history],
                    ["1969-12-29", "1969-12-30", "1969-12-31"],
                )
                self.assertEqual(history[1]["total"], 1)
                self.assertEqual(history[1]["uptime"], 0.0)
                self.assertEqual(history[2]["total"], 1)
                self.assertEqual(history[2]["uptime"], 100.0)


def _reference_incidents(rows, check_id, name, since, now):
    incidents = []
    current = None
    for row in rows:
        if not row["ok"]:
            if current is None:
                current = {
                    "check_id": check_id,
                    "name": name,
                    "started": row["ts"],
                    "ended": None,
                    "failures": 1,
                    "message": row["message"] or "",
                }
            else:
                current["failures"] += 1
                current["message"] = row["message"] or current["message"]
        elif current is not None:
            current["ended"] = row["ts"]
            incidents.append(current)
            current = None
    if current is not None:
        incidents.append(current)
    kept = [
        item
        for item in incidents
        if item["started"] <= now and (now if item["ended"] is None else item["ended"]) >= since
    ]
    return kept


if __name__ == "__main__":
    unittest.main()
