import argparse
import http.client
import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.cli import dispatch, format_latency, main  # noqa: E402
from uptimewright.config import ConfigError  # noqa: E402
from uptimewright.serve import make_server, serve  # noqa: E402
from uptimewright.store import Store  # noqa: E402

NOW = 1_800_000_000.0


class CliServeEdgeTests(unittest.TestCase):
    def test_cli_format_latency_formatting(self):
        self.assertEqual(format_latency(None), "-")
        self.assertEqual(format_latency(0), "0.0ms")
        self.assertEqual(format_latency(3.456), "3.5ms")
        self.assertEqual(format_latency(9.94), "9.9ms")
        self.assertEqual(format_latency(10), "10ms")
        self.assertEqual(format_latency(42.4), "42ms")

    def test_cmd_check_prune_cutoff_output_and_strict_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = helpers.write_config(
                root,
                {
                    "retention_days": 1,
                    "history_days": 1,
                    "checks": [
                        {"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"},
                        {"id": "db", "name": "DB", "type": "tcp", "host": "127.0.0.1", "port": 1},
                    ],
                },
            )
            db_path = root / "uptimewright.db"
            checks = [
                {"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"},
                {"id": "db", "name": "DB", "type": "tcp", "host": "127.0.0.1", "port": 1},
            ]
            with Store(db_path) as store:
                store.record(checks[1], {"ts": NOW - 86400 - 10, "ok": True, "message": "too old"})
                store.record(checks[1], {"ts": NOW - 86400, "ok": True, "message": "exact cutoff"})

            canned = [
                {"check_id": "web", "ts": NOW, "ok": True, "latency_ms": 3.456, "status_code": 200, "message": "HTTP 200"},
                {"check_id": "db", "ts": NOW, "ok": False, "latency_ms": None, "status_code": None, "message": "timeout"},
            ]
            with mock.patch("uptimewright.cli.time.time", return_value=NOW):
                with mock.patch("uptimewright.cli.run_checks", return_value=canned):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        code = main(["check", "-c", str(cfg_path)])
                    self.assertEqual(code, 0)
                    self.assertEqual(
                        out.getvalue().splitlines(),
                        ["[ok] Web HTTP 200 3.5ms", "[down] DB timeout -", "2 checks, 1 down"],
                    )

                with Store(db_path) as store:
                    self.assertEqual(store.uptime("db", 100 * 86400, NOW), {"ok": 1, "total": 2, "uptime": 50.0})
                    self.assertEqual(store.uptime("web", 100 * 86400, NOW), {"ok": 1, "total": 1, "uptime": 100.0})

                with mock.patch("uptimewright.cli.run_checks", return_value=canned):
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["check", "-c", str(cfg_path), "--strict"]), 1)

                all_ok = [
                    canned[0],
                    {"check_id": "db", "ts": NOW, "ok": True, "latency_ms": 12.0, "status_code": 200, "message": "ok"},
                ]
                with mock.patch("uptimewright.cli.run_checks", return_value=all_ok):
                    ok_out = io.StringIO()
                    with redirect_stdout(ok_out):
                        self.assertEqual(main(["check", "-c", str(cfg_path), "--strict"]), 0)
                self.assertIn("2 checks, 0 down", ok_out.getvalue())

    def test_version_flag_missing_command_and_dispatch_unknown(self):
        for flag in ("--version", "-V"):
            out = io.StringIO()
            with self.subTest(flag=flag):
                try:
                    with redirect_stdout(out):
                        main([flag])
                    self.fail("expected SystemExit")
                except SystemExit as exc:
                    self.assertEqual(exc.code, 0)
                self.assertEqual(out.getvalue(), "uptimewright 1.1.0\n")

        err = io.StringIO()
        try:
            with redirect_stderr(err):
                main([])
            self.fail("expected SystemExit")
        except SystemExit as exc:
            self.assertEqual(exc.code, 2)
        self.assertIn("usage:", err.getvalue())

        err2 = io.StringIO()
        with redirect_stderr(err2):
            code = dispatch(argparse.Namespace(cmd="bogus"))
        self.assertEqual(code, 2)
        self.assertIn("error: unknown command", err2.getvalue())

    def test_main_error_code_mapping_including_overflow_and_store_error(self):
        for exc, expected in (
            (OverflowError("int too large to convert"), 1),
            (ValueError("bad value"), 1),
            (FileNotFoundError("gone missing"), 2),
            (ConfigError("bad cfg"), 2),
        ):
            with self.subTest(exc=type(exc).__name__):
                err = io.StringIO()
                with mock.patch("uptimewright.cli.dispatch", side_effect=exc), redirect_stderr(err), redirect_stdout(
                    io.StringIO()
                ):
                    code = main(["version"])
                self.assertEqual(code, expected)
                self.assertIn("error:", err.getvalue())
                self.assertNotIn("Traceback", err.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            schema_db = root / "future.db"
            conn = sqlite3.connect(schema_db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO meta (key, value) VALUES ('schema', '9')")
            conn.commit()
            conn.close()

            cfg = helpers.write_config(
                root,
                {
                    "db": str(schema_db),
                    "output": "site",
                    "checks": [{"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"}],
                },
            )
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                code = main(["build", "-c", str(cfg)])
            self.assertEqual(code, 1)
            self.assertIn("unsupported database schema 9", err.getvalue())
            self.assertFalse((root / "site" / "index.html").exists())

            collide_cfg = helpers.write_config(
                root,
                {
                    "db": "site/index.html",
                    "output": "site",
                    "checks": [{"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"}],
                },
            )
            err2 = io.StringIO()
            with redirect_stderr(err2), redirect_stdout(io.StringIO()):
                code2 = main(["build", "-c", str(collide_cfg)])
            self.assertEqual(code2, 1)
            self.assertIn("database path must not overwrite status output files", err2.getvalue())
            self.assertFalse((root / "site" / "index.html").exists())

    def test_cmd_init_race_file_exists_and_blocked_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "race.json"
            err = io.StringIO()
            with mock.patch.object(Path, "exists", return_value=False), mock.patch.object(
                Path, "open", side_effect=FileExistsError()
            ), redirect_stderr(err):
                code = main(["init", "-c", str(path)])
            self.assertEqual(code, 2)
            self.assertIn("already exists", err.getvalue())
            self.assertFalse(path.exists())

            blocker = root / "plain-file"
            blocker.write_text("keep me", encoding="utf-8")
            err2 = io.StringIO()
            with redirect_stderr(err2), redirect_stdout(io.StringIO()):
                code2 = main(["init", "-c", str(blocker / "child" / "cfg.json")])
            self.assertEqual(code2, 1)
            self.assertIn("error:", err2.getvalue())
            self.assertEqual(blocker.read_text(encoding="utf-8"), "keep me")

            existing = root / "existing.json"
            existing.write_text('{"custom": true}', encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["init", "-c", str(existing)]), 2)
            self.assertEqual(existing.read_text(encoding="utf-8"), '{"custom": true}')

    def test_cmd_serve_directory_override_config_output_and_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "custom-site"
            site.mkdir()

            with mock.patch("uptimewright.cli.serve", return_value=0) as mocked:
                code = main(["serve", "--dir", str(site), "-c", str(root / "no-config.json"), "-H", "0.0.0.0", "-p", "0"])
            self.assertEqual(code, 0)
            mocked.assert_called_once_with(str(site), "0.0.0.0", 0)

            cfg = helpers.write_config(
                root,
                {
                    "output": "public-site",
                    "checks": [{"id": "w", "name": "W", "type": "http", "url": "https://example.com/"}],
                },
            )
            with mock.patch("uptimewright.cli.serve", return_value=0) as mocked2:
                code2 = main(["serve", "-c", str(cfg), "-p", "65535"])
            self.assertEqual(code2, 0)
            mocked2.assert_called_once_with(str((root / "public-site").resolve()), "127.0.0.1", 65535)

    def test_serve_no_warning_when_index_present_and_error_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<title>x</title>", encoding="utf-8")

            fake = mock.Mock()
            fake.server_address = ("127.0.0.1", 12345)
            fake.serve_forever.side_effect = KeyboardInterrupt
            err = io.StringIO()
            out = io.StringIO()
            with mock.patch("uptimewright.serve.make_server", return_value=fake), redirect_stderr(err), redirect_stdout(out):
                self.assertEqual(serve(root, "127.0.0.1", 0), 0)
            self.assertEqual(err.getvalue(), "stopped\n")
            self.assertIn(str(root.resolve()), out.getvalue())
            self.assertIn("http://127.0.0.1:12345/", out.getvalue())
            fake.server_close.assert_called_once()

            fake2 = mock.Mock()
            fake2.server_address = ("127.0.0.1", 12346)
            fake2.serve_forever.side_effect = OSError("accept failed")
            with mock.patch("uptimewright.serve.make_server", return_value=fake2), redirect_stdout(io.StringIO()):
                with self.assertRaises(OSError):
                    serve(root, "127.0.0.1", 0)
            fake2.server_close.assert_called_once()

            err_cli = io.StringIO()
            fake3 = mock.Mock()
            fake3.server_address = ("127.0.0.1", 12347)
            fake3.serve_forever.side_effect = OSError("accept failed")
            with mock.patch("uptimewright.serve.make_server", return_value=fake3), redirect_stderr(err_cli), redirect_stdout(
                io.StringIO()
            ):
                code = main(["serve", "--dir", str(root), "-p", "0"])
            self.assertEqual(code, 1)
            self.assertIn("error: accept failed", err_cli.getvalue())
            fake3.server_close.assert_called_once()

            with mock.patch("uptimewright.serve.make_server", side_effect=ValueError("bad bind host")):
                err_val = io.StringIO()
                with redirect_stderr(err_val):
                    self.assertEqual(serve(root, "not a host", 8080), 1)
            self.assertIn("error: bad bind host", err_val.getvalue())

    def test_make_server_quiet_logging_and_traversal_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "site"
            site.mkdir()
            (site / "index.html").write_text("<title>home</title>", encoding="utf-8")
            (root / "secret.txt").write_text("TOP-SECRET-CONTENT", encoding="utf-8")

            quiet_server = make_server(site, "127.0.0.1", 0, quiet=True)
            qthread = threading.Thread(target=quiet_server.serve_forever, daemon=True)
            qthread.start()
            try:
                qport = quiet_server.server_address[1]
                err = io.StringIO()
                with redirect_stderr(err):
                    with urllib.request.urlopen(f"http://127.0.0.1:{qport}/", timeout=3) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn(b"home", resp.read())
                self.assertEqual(err.getvalue(), "")

                for traversal in ("/../../secret.txt", "/%2e%2e/%2e%2e/secret.txt"):
                    with self.subTest(traversal=traversal):
                        conn = http.client.HTTPConnection("127.0.0.1", qport, timeout=3)
                        try:
                            conn.request("GET", traversal)
                            resp = conn.getresponse()
                            body = resp.read()
                        finally:
                            conn.close()
                        self.assertEqual(resp.status, 404)
                        self.assertNotIn(b"TOP-SECRET-CONTENT", body)
            finally:
                quiet_server.shutdown()
                quiet_server.server_close()
                qthread.join(timeout=5)

            loud_server = make_server(site, "127.0.0.1", 0, quiet=False)
            lthread = threading.Thread(target=loud_server.serve_forever, daemon=True)
            lthread.start()
            try:
                lport = loud_server.server_address[1]
                err = io.StringIO()
                with redirect_stderr(err):
                    with urllib.request.urlopen(f"http://127.0.0.1:{lport}/index.html", timeout=3) as resp:
                        self.assertEqual(resp.status, 200)
                        resp.read()
                logged = err.getvalue()
                self.assertIn("GET /index.html", logged)
                self.assertIn("200", logged)
            finally:
                loud_server.shutdown()
                loud_server.server_close()
                lthread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
