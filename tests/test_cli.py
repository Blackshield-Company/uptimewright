import http.client
import io
import json
import os
import shutil
import socket
import subprocess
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

from uptimewright.cli import main  # noqa: E402
from uptimewright.config import load_config  # noqa: E402
from uptimewright.serve import make_server, serve  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class CliTests(unittest.TestCase):
    def test_version_init_and_module_entrypoint(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["version"])
        self.assertEqual(code, 0)
        self.assertIn("1.1.0", out.getvalue())
        proc = subprocess.run(
            [sys.executable, "-m", "uptimewright", "version"],
            cwd=helpers.ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("1.1.0", proc.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uptimewright.json"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", "-c", str(path)]), 0)
            err = io.StringIO()
            with redirect_stderr(err):
                again = main(["init", "-c", str(path)])
            self.assertEqual(again, 2)
            self.assertIn("already exists", err.getvalue())
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", "-c", str(path), "--force"]), 0)
            self.assertIn('"title": "Example Status"', path.read_text(encoding="utf-8"))

    def test_check_build_strict_and_missing_config(self):
        server = helpers.start_server()
        try:
            url = helpers.base_url(server)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = helpers.write_config(
                    root,
                    {
                        "title": "Example Status",
                        "db": "data.db",
                        "output": "site",
                        "checks": [
                            {"id": "web", "name": "Website", "type": "http", "url": url + "/ok"},
                            {"id": "bad", "name": "Broken", "type": "tcp", "host": "127.0.0.1", "port": 1},
                        ],
                    },
                )
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["check", "-c", str(config)])
                self.assertEqual(code, 0)
                text = out.getvalue()
                self.assertLess(text.index("[ok] Website"), text.index("[down] Broken"))
                self.assertIn("2 checks, 1 down", text)
                err = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(err):
                    strict = main(["check", "-c", str(config), "--strict"])
                self.assertEqual(strict, 1)
                built = io.StringIO()
                with redirect_stdout(built):
                    self.assertEqual(main(["build", "-c", str(config)]), 0)
                page = json.loads((root / "site" / "status.json").read_text(encoding="utf-8"))
                self.assertEqual(page["title"], "Example Status")
                self.assertEqual(page["status"], "down")
                self.assertIn("24h", page["components"][0]["uptime"])
                html = (root / "site" / "index.html").read_text(encoding="utf-8")
                self.assertIn("Website", html)
                self.assertIn("<svg", html)
                missing = io.StringIO()
                with redirect_stderr(missing):
                    self.assertEqual(main(["check", "-c", str(root / "missing.json")]), 2)
                bad = root / "bad.json"
                bad.write_text("{", encoding="utf-8")
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["check", "-c", str(bad)]), 2)
        finally:
            helpers.stop_server(server)

    def test_preview_server_reads_built_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "site"
            site.mkdir()
            (site / "index.html").write_text("<!DOCTYPE html><title>Example Status</title>", encoding="utf-8")
            (site / "status.json").write_text('{"title":"Example Status"}\n', encoding="utf-8")
            server = make_server(site, "127.0.0.1", 0, quiet=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/status.json", timeout=2) as response:
                    self.assertEqual(response.status, 200)
                    payload = json.loads(response.read().decode("utf-8"))
                self.assertEqual(payload["title"], "Example Status")
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as response:
                    body = response.read().decode("utf-8")
                self.assertIn("Example Status", body)
            finally:
                server.shutdown()
                server.server_close()

    def test_init_nested_directories_and_broken_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "a" / "b" / "uptimewright.json"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", "-c", str(nested)]), 0)
            self.assertEqual(load_config(nested)["title"], "Example Status")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["init", "-c", str(nested)]), 2)

            link_path = root / "link.json"
            target_path = root / "target.json"
            try:
                os.symlink(target_path, link_path)
            except (OSError, NotImplementedError):
                return
            with redirect_stderr(io.StringIO()):
                code = main(["init", "-c", str(link_path)])
            self.assertEqual(code, 2)
            self.assertFalse(target_path.exists())

    def test_cli_corrupt_db_and_error_paths_leave_site_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = helpers.write_config(
                root,
                {
                    "title": "Resilient",
                    "db": "data.db",
                    "output": "site",
                    "checks": [{"id": "web", "name": "Web", "type": "http", "url": "https://example.com/"}],
                },
            )
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["build", "-c", str(config_path)]), 0)
            site = root / "site"
            good_html = (site / "index.html").read_bytes()
            good_json = (site / "status.json").read_bytes()

            db_file = root / "data.db"
            shutil.copyfile(FIXTURES / "corrupt-db.bin", db_file)
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = main(["build", "-c", str(config_path)])
            self.assertEqual(code, 1)
            self.assertIn("error:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())
            self.assertEqual((site / "index.html").read_bytes(), good_html)
            self.assertEqual((site / "status.json").read_bytes(), good_json)

            for args, expected_code in (
                (["build", "-c", str(root)], 1),
                (["build", "-c", str(root / "missing.json")], 2),
                (["serve", "--port", "-1"], 2),
                (["serve", "--port", "70000"], 2),
                (["serve", "--dir", str(root / "no-such-dir")], 1),
            ):
                with self.subTest(args=args):
                    err = io.StringIO()
                    with redirect_stdout(io.StringIO()), redirect_stderr(err):
                        got = main(args)
                    self.assertEqual(got, expected_code)
                    self.assertIn("error:", err.getvalue())
                    self.assertNotIn("Traceback", err.getvalue())

        err = io.StringIO()
        with redirect_stderr(err), mock.patch("uptimewright.cli.dispatch", side_effect=KeyboardInterrupt):
            self.assertEqual(main(["version"]), 130)
        self.assertIn("stopped", err.getvalue())

    def test_serve_warning_and_bind_failure_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_server = mock.Mock()
            fake_server.server_address = ("127.0.0.1", 43210)
            fake_server.serve_forever.side_effect = KeyboardInterrupt
            err = io.StringIO()
            out = io.StringIO()
            with mock.patch("uptimewright.serve.make_server", return_value=fake_server), redirect_stderr(err), redirect_stdout(out):
                code = serve(root, "127.0.0.1", 0)
            self.assertEqual(code, 0)
            self.assertIn("warning: index.html not found", err.getvalue())
            self.assertIn("stopped", err.getvalue())
            self.assertIn("http://127.0.0.1:43210/", out.getvalue())
            fake_server.server_close.assert_called_once()

            with mock.patch("uptimewright.serve.make_server", side_effect=OSError("address already in use")):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(serve(root, "127.0.0.1", 8080), 1)
            self.assertIn("address already in use", err.getvalue())

    def test_serve_ipv6_bind_and_out_of_range_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<title>v6</title>", encoding="utf-8")

            for bad_port in (-1, 70000):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(serve(root, "127.0.0.1", bad_port), 1)
                self.assertIn("error:", err.getvalue())

            fake_server = mock.Mock()
            fake_server.server_address = ("::1", 43211, 0, 0)
            fake_server.serve_forever.side_effect = KeyboardInterrupt
            out = io.StringIO()
            with mock.patch("uptimewright.serve.make_server", return_value=fake_server), redirect_stderr(io.StringIO()), redirect_stdout(out):
                self.assertEqual(serve(root, "::1", 0), 0)
            self.assertIn("http://[::1]:43211/", out.getvalue())

            if socket.has_ipv6:
                try:
                    server = make_server(root, "::1", 0, quiet=True)
                except OSError:
                    server = None
                if server is not None:
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        conn = http.client.HTTPConnection("::1", server.server_address[1], timeout=2)
                        try:
                            conn.request("GET", "/")
                            resp = conn.getresponse()
                            self.assertEqual(resp.status, 200)
                            self.assertIn(b"v6", resp.read())
                        finally:
                            conn.close()
                    finally:
                        server.shutdown()
                        server.server_close()


if __name__ == "__main__":
    unittest.main()
