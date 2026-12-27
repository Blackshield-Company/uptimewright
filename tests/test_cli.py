import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.cli import main  # noqa: E402
from uptimewright.serve import make_server  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
