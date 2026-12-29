import base64
import errno
import http.client
import socket
import ssl
import sys
import threading
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor as RealThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uptimewright.checks import (  # noqa: E402
    _READ_LIMIT,
    _same_site,
    clean_text,
    public_target,
    public_url,
    run_check,
    run_checks,
    short_error,
)


def limit_payload() -> bytes:
    payload = bytearray(b"a" * 70000)
    early = b"NEEDLE_EARLY"
    late = b"NEEDLE_LATE"
    payload[60000 : 60000 + len(early)] = early
    payload[67000 : 67000 + len(late)] = late
    payload[65534:65537] = b"XYZ"
    return bytes(payload)


class EdgeHandler(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        self._handle(b"")

    def do_HEAD(self):
        self._handle(b"", write_body=False)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self._handle(body)

    def _handle(self, body: bytes, write_body: bool = True) -> None:
        type(self).seen.append(
            {
                "method": self.command,
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "content_type": self.headers.get("Content-Type"),
                "body": body,
            }
        )
        path = self.path.split("?", 1)[0]
        if path == "/status-503-body":
            code, payload = 503, b"maintenance window active"
        elif path == "/limit":
            code, payload = 200, limit_payload()
        else:
            code, payload = 200, b"ok"
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if write_body:
            try:
                self.wfile.write(payload)
            except OSError:
                pass

    def log_message(self, fmt, *args):
        return


def http_check(url, **extra):
    check = {
        "id": "web",
        "name": "Web",
        "type": "http",
        "url": url,
        "timeout": 3,
        "method": "GET",
        "expect_status": [200],
        "expect_body": None,
        "headers": {},
        "insecure": False,
        "body": None,
    }
    check.update(extra)
    return check


class ChecksEdgeTests(unittest.TestCase):
    def setUp(self):
        EdgeHandler.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), EdgeHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_run_checks_empty_pool_size_order_and_error_isolation(self):
        self.assertEqual(run_checks([]), [])

        captured = []

        def make_pool(max_workers=None, *args, **kwargs):
            captured.append(max_workers)
            return RealThreadPoolExecutor(max_workers=max_workers, *args, **kwargs)

        for count, expected_workers in ((1, None), (3, 3), (20, 8)):
            captured.clear()
            checks = [
                {"id": f"c{i}", "name": f"C{i}", "type": "tcp", "host": "127.0.0.1", "port": 1, "timeout": 1}
                for i in range(count)
            ]
            with mock.patch("uptimewright.checks.ThreadPoolExecutor", side_effect=make_pool):
                results = run_checks(checks)
            self.assertEqual([item["check_id"] for item in results], [f"c{i}" for i in range(count)])
            self.assertEqual(len(results), count)
            if count == 1:
                self.assertEqual(captured, [])
            else:
                self.assertEqual(captured, [expected_workers])
            self.assertTrue(all(not item["ok"] for item in results))

    def test_safe_fallback_when_run_check_raises(self):
        checks = [{"id": "a", "type": "http", "timeout": 1}, {"id": "b", "type": "http", "timeout": 1}]

        def fake_run(check):
            if check["id"] == "a":
                raise RuntimeError("boom\n  happened")
            return {"check_id": "b", "ts": 1.0, "ok": True, "latency_ms": 1.0, "status_code": 200, "message": "HTTP 200"}

        with mock.patch("uptimewright.checks.run_check", side_effect=fake_run):
            results = run_checks(checks)
        self.assertEqual([item["check_id"] for item in results], ["a", "b"])
        self.assertFalse(results[0]["ok"])
        self.assertEqual(results[0]["message"], "boom happened")
        self.assertIsNone(results[0]["latency_ms"])
        self.assertIsNone(results[0]["status_code"])
        self.assertIsInstance(results[0]["ts"], float)
        self.assertTrue(results[1]["ok"])

    def test_run_check_now_unsupported_type_and_worker_exception(self):
        tcp = {"id": "t", "name": "T", "type": "tcp", "host": "127.0.0.1", "port": 9, "timeout": 1}
        with mock.patch("socket.create_connection") as connect:
            connect.return_value.__enter__.return_value = None
            result = run_check(tcp, now=1_700_000_000.25)
        self.assertTrue(result["ok"])
        self.assertEqual(result["ts"], 1_700_000_000.25)
        self.assertEqual(result["message"], "tcp connected")
        self.assertIsNone(result["status_code"])

        invalid = run_check(dict(tcp, timeout=0), now=123.5)
        self.assertEqual(invalid["ts"], 123.5)
        self.assertEqual(invalid["message"], "invalid timeout")

        for check_type in ("icmp", "dns", "HTTP", ""):
            with self.subTest(check_type=check_type):
                got = run_check({"id": "u", "type": check_type, "timeout": 1}, now=50.0)
                self.assertFalse(got["ok"])
                self.assertEqual(got["message"], "unsupported check type")
                self.assertIsNone(got["latency_ms"])
                self.assertIsNone(got["status_code"])
                self.assertEqual(got["ts"], 50.0)

        broken = run_check({"id": "x", "type": "tcp", "timeout": 1}, now=60.0)
        self.assertFalse(broken["ok"])
        self.assertNotIn("Traceback", broken["message"])
        self.assertEqual(broken["ts"], 60.0)

    def test_http_error_body_matching_and_expected_list_message(self):
        expected_503 = run_check(http_check(self.url + "/status-503-body", expect_status=[503, 200]))
        self.assertTrue(expected_503["ok"])
        self.assertEqual(expected_503["status_code"], 503)
        self.assertEqual(expected_503["message"], "HTTP 503")

        body_match = run_check(
            http_check(self.url + "/status-503-body", expect_status=[503], expect_body="maintenance")
        )
        self.assertTrue(body_match["ok"])
        self.assertEqual(body_match["status_code"], 503)
        self.assertEqual(body_match["message"], "HTTP 503")

        body_miss = run_check(
            http_check(self.url + "/status-503-body", expect_status=[503], expect_body="all good")
        )
        self.assertFalse(body_miss["ok"])
        self.assertEqual(body_miss["status_code"], 503)
        self.assertEqual(body_miss["message"], "body mismatch")

        wrong_code = run_check(http_check(self.url + "/status-503-body", expect_status=[200, 204]))
        self.assertFalse(wrong_code["ok"])
        self.assertEqual(wrong_code["status_code"], 503)
        self.assertEqual(wrong_code["message"], "HTTP 503, expected 200, 204")

        empty_expected_fallback = run_check(http_check(self.url + "/ok", expect_status=[]))
        self.assertTrue(empty_expected_fallback["ok"])

    def test_http_read_limit_64kib_boundary(self):
        self.assertEqual(_READ_LIMIT, 65536)
        early = run_check(http_check(self.url + "/limit", expect_body="NEEDLE_EARLY"))
        self.assertTrue(early["ok"], early)

        late = run_check(http_check(self.url + "/limit", expect_body="NEEDLE_LATE"))
        self.assertFalse(late["ok"])
        self.assertEqual(late["message"], "body mismatch")
        self.assertEqual(late["status_code"], 200)

        inside_pair = run_check(http_check(self.url + "/limit", expect_body="XY"))
        self.assertTrue(inside_pair["ok"], inside_pair)

        straddling = run_check(http_check(self.url + "/limit", expect_body="XYZ"))
        self.assertFalse(straddling["ok"])
        self.assertEqual(straddling["message"], "body mismatch")

    def test_fragment_userinfo_encoding_and_explicit_authorization(self):
        r1 = run_check(http_check(self.url + "/ok#section-1"))
        self.assertTrue(r1["ok"])
        self.assertEqual(EdgeHandler.seen[-1]["path"], "/ok")

        auth_url = self.url.replace("http://", "http://urluser:urlpass@", 1) + "/ok?keep=1"
        r2 = run_check(http_check(auth_url, headers={"authorization": "Bearer explicit-token"}))
        self.assertTrue(r2["ok"])
        self.assertEqual(EdgeHandler.seen[-1]["auth"], "Bearer explicit-token")
        self.assertEqual(EdgeHandler.seen[-1]["path"], "/ok?keep=1")

        encoded = self.url.replace("http://", "http://u%40ser:p%3Ass@", 1) + "/ok"
        r3 = run_check(http_check(encoded))
        self.assertTrue(r3["ok"])
        expected_basic = "Basic " + base64.b64encode(b"u@ser:p:ss").decode("ascii")
        self.assertEqual(EdgeHandler.seen[-1]["auth"], expected_basic)

        r4 = run_check(http_check(self.url + "/ok", method="POST", body="héllo ✓"))
        self.assertTrue(r4["ok"])
        self.assertEqual(EdgeHandler.seen[-1]["body"], "héllo ✓".encode("utf-8"))
        self.assertEqual(EdgeHandler.seen[-1]["content_type"], "text/plain; charset=utf-8")

    def test_short_error_exception_taxonomy(self):
        cases = [
            (http.client.InvalidURL("bad url http://u:secret@h"), "invalid address"),
            (UnicodeEncodeError("latin-1", "日本", 0, 1, "ordinal not in range"), "invalid address"),
            (TimeoutError("anything"), "timeout"),
            (socket.timeout("anything"), "timeout"),
            (ssl.SSLError("handshake failed"), "tls error"),
            (socket.gaierror(8, "fail"), "dns error"),
            (OSError(errno.ECONNREFUSED, "refused"), "connection refused"),
            (OSError(errno.EHOSTUNREACH, "host unreachable"), "connection refused"),
            (OSError(errno.ENETUNREACH, "net unreachable"), "connection refused"),
            (OSError(10061, "winsock refused"), "connection refused"),
            (OSError(10060, "winsock timeout"), "timeout"),
            (Exception("Read TIMED OUT"), "timeout"),
            (Exception("connection ACTIVELY REFUSED by peer"), "connection refused"),
            (Exception("getaddrinfo failed for host"), "dns error"),
            (Exception("Name or service not known"), "dns error"),
            (Exception("nodename nor servname provided"), "dns error"),
            (Exception("CERTIFICATE verify failed"), "tls error"),
            (Exception("custom failure detail"), "custom failure detail"),
            (urllib.error.URLError(reason=socket.gaierror(8, "fail")), "dns error"),
            (urllib.error.URLError(reason="https://user:pw@example.com/x"), "https://example.com/x"),
        ]
        if hasattr(errno, "ETIMEDOUT"):
            cases.append((OSError(errno.ETIMEDOUT, "etimedout"), "timeout"))
        for exc, expected in cases:
            with self.subTest(exc=repr(exc)[:60]):
                got = short_error(exc)
                self.assertEqual(got, expected)
                self.assertNotIn("secret", got)

    def test_clean_text_empty_limit_and_whitespace_edges(self):
        self.assertEqual(clean_text("   \n\t  "), "error")
        self.assertEqual(clean_text("", limit=5), "error")
        self.assertEqual(clean_text("abc", limit=3), "abc")
        self.assertEqual(clean_text("abcd", limit=3), "abc")
        self.assertEqual(clean_text("ab cd", limit=3), "ab")
        self.assertEqual(clean_text("a\x00\nb\t c"), "a b c")
        self.assertEqual(clean_text("x" * 500, limit=600), "x" * 500)

    def test_same_site_and_public_target_more_cases(self):
        self.assertTrue(_same_site("http://a.example/", "http://a.example:80/x"))
        self.assertTrue(_same_site("http://EXAMPLE.com/a", "http://example.com/b"))
        self.assertTrue(_same_site("http://a.example:80/", "https://a.example/"))
        self.assertTrue(_same_site("https://a.example:443/", "https://a.example/"))
        self.assertFalse(_same_site("http://a.example:8080/", "http://a.example/"))
        self.assertFalse(_same_site("https://a.example/", "https://a.example:80/"))

        self.assertEqual(public_url("https://example.com:443/health?token=abc#sec"), "https://example.com:443/health")
        self.assertEqual(public_url("https://example.com"), "https://example.com")
        self.assertEqual(public_url("https://user:pw@example.com"), "https://example.com")
        self.assertEqual(public_target({"type": "tcp", "host": "::1", "port": 5432, "hide_target": True}), "")


if __name__ == "__main__":
    unittest.main()
