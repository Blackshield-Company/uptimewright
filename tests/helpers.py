import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Handler(BaseHTTPRequestHandler):
    lock = threading.Lock()
    seen = []

    def do_GET(self):
        self._handle(write_body=True)

    def do_HEAD(self):
        self._handle(write_body=False)

    def do_POST(self):
        self._handle(write_body=True)

    def _handle(self, write_body: bool) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with self.lock:
            type(self).seen.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "key": self.headers.get("X-Api-Key"),
                    "ua": self.headers.get("User-Agent"),
                    "content_type": self.headers.get("Content-Type"),
                    "body": body,
                }
            )
        if self.path.startswith("/self-redirect"):
            self.send_response(302)
            self.send_header("Location", "/self-redirect")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/redirect-to"):
            target = parse_qs(urlsplit(self.path).query).get("to", ["/ok"])[0]
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/to/"):
            self.send_response(302)
            self.send_header("Location", "http://" + self.path[len("/to/") :])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/drip"):
            import time

            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(20):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
            return
        if self.path.startswith("/slow"):
            import time

            time.sleep(1.2)
        if self.path.startswith("/ok") or self.path.startswith("/slow"):
            code, payload = 200, b"healthy"
        elif self.path.startswith("/text"):
            code, payload = 200, b"nope"
        else:
            code, payload = 503, b"fail"
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if write_body:
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                return

    def log_message(self, fmt, *args):
        return


def start_server(handler=Handler):
    handler.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def stop_server(server) -> None:
    server.shutdown()
    server.server_close()


def base_url(server) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}"


def write_config(directory: Path, payload: dict) -> Path:
    path = directory / "uptimewright.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path
