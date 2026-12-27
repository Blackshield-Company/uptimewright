from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from uptimewright.checks import public_target

WINDOWS = (
    ("24h", 86400),
    ("7d", 7 * 86400),
    ("30d", 30 * 86400),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    target TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL,
    ts REAL NOT NULL,
    ok INTEGER NOT NULL,
    latency_ms REAL,
    status_code INTEGER,
    message TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_results_check_ts ON results (check_id, ts);
"""


class StoreError(Exception):
    """Database cannot be used."""


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if not self.path:
            raise StoreError("database path is empty")
        parent = Path(self.path).parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
        if row is None:
            self.conn.execute("INSERT INTO meta (key, value) VALUES ('schema', '1')")
            self.conn.commit()
        elif row["value"] != "1":
            self.conn.close()
            raise StoreError(f"unsupported database schema {row['value']}")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def record(self, check: dict, result: dict) -> None:
        check_id = check["id"]
        ts = float(result["ts"])
        self.conn.execute(
            """
            INSERT INTO checks (id, name, type, target, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                type = excluded.type,
                target = excluded.target,
                updated_at = excluded.updated_at
            """,
            (check_id, check["name"], check["type"], public_target(check), ts),
        )
        self.conn.execute(
            """
            INSERT INTO results (check_id, ts, ok, latency_ms, status_code, message)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                check_id,
                ts,
                1 if result["ok"] else 0,
                result.get("latency_ms"),
                result.get("status_code"),
                result.get("message") or "",
            ),
        )
        self.conn.commit()

    def prune(self, before_ts: float) -> int:
        cursor = self.conn.execute("DELETE FROM results WHERE ts < ?", (before_ts,))
        self.conn.commit()
        return cursor.rowcount

    def latest(self, check_id: str) -> dict | None:
        row = self.conn.execute(
            """
            SELECT check_id, ts, ok, latency_ms, status_code, message
            FROM results
            WHERE check_id = ?
            ORDER BY ts DESC, id DESC
            LIMIT 1
            """,
            (check_id,),
        ).fetchone()
        return _result_dict(row)

    def uptime(self, check_id: str, seconds: int, now: float) -> dict:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total, COALESCE(SUM(ok), 0) AS ok
            FROM results
            WHERE check_id = ? AND ts >= ? AND ts <= ?
            """,
            (check_id, now - seconds, now),
        ).fetchone()
        total = int(row["total"])
        ok = int(row["ok"])
        if total == 0:
            return {"ok": 0, "total": 0, "uptime": None}
        return {"ok": ok, "total": total, "uptime": (ok / total) * 100.0}

    def history(self, check_id: str, days: int, now: float) -> list[dict]:
        end_day = datetime.fromtimestamp(now, timezone.utc).date()
        start_day = end_day - timedelta(days=days - 1)
        start_ts = datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc).timestamp()
        rows = self.conn.execute(
            """
            SELECT strftime('%Y-%m-%d', ts, 'unixepoch') AS day,
                   COUNT(*) AS total,
                   COALESCE(SUM(ok), 0) AS ok
            FROM results
            WHERE check_id = ? AND ts >= ? AND ts <= ?
            GROUP BY day
            """,
            (check_id, start_ts, now),
        ).fetchall()
        by_day = {row["day"]: row for row in rows}
        days_out = []
        for offset in range(days):
            day = (start_day + timedelta(days=offset)).isoformat()
            row = by_day.get(day)
            if row is None or int(row["total"]) == 0:
                days_out.append({"date": day, "ok": 0, "total": 0, "uptime": None})
                continue
            ok = int(row["ok"])
            total = int(row["total"])
            days_out.append({"date": day, "ok": ok, "total": total, "uptime": (ok / total) * 100.0})
        return days_out

    def incidents(self, checks: list[dict], since: float, now: float, limit: int = 20) -> list[dict]:
        found = []
        for check in checks:
            found.extend(self._incidents_for(check, since, now))
        found.sort(key=lambda item: (item["ended"] is not None, -item["started"]))
        return found[:limit]

    def _incidents_for(self, check: dict, since: float, now: float) -> list[dict]:
        check_id = check["id"]
        anchor = self.conn.execute(
            """
            SELECT ts FROM results
            WHERE check_id = ? AND ts < ? AND ok = 1
            ORDER BY ts DESC, id DESC
            LIMIT 1
            """,
            (check_id, since),
        ).fetchone()
        if anchor is None:
            rows = self.conn.execute(
                """
                SELECT ts, ok, message FROM results
                WHERE check_id = ? AND ts <= ?
                ORDER BY ts ASC, id ASC
                """,
                (check_id, now),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT ts, ok, message FROM results
                WHERE check_id = ? AND ts > ? AND ts <= ?
                ORDER BY ts ASC, id ASC
                """,
                (check_id, anchor["ts"], now),
            ).fetchall()
        return [item for item in _group_failures(rows, check_id, check["name"]) if _overlaps(item, since, now)]


def _group_failures(rows: list, check_id: str, name: str) -> list[dict]:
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
    return incidents


def _overlaps(incident: dict, since: float, now: float) -> bool:
    end = now if incident["ended"] is None else incident["ended"]
    return incident["started"] <= now and end >= since


def _result_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {
        "check_id": row["check_id"],
        "ts": row["ts"],
        "ok": bool(row["ok"]),
        "latency_ms": row["latency_ms"],
        "status_code": row["status_code"],
        "message": row["message"],
    }
