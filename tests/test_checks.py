import socket
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright.checks import _same_site, public_target, public_url, run_check, run_checks  # noqa: E402


def http_check(url, **extra):
    check = {
        "id": "web",
        "name": "Web",
        "type": "http",
        "url": url,
        "timeout": 2,
        "method": "GET",
        "expect_status": [200],
        "expect_body": None,
        "headers": {},
        "insecure": False,
        "body": None,
    }
    check.update(extra)
    return check


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.server = helpers.start_server()
        self.url = helpers.base_url(self.server)

    def tearDown(self):
        helpers.stop_server(self.server)

    def test_http_success_failure_body_and_head(self):
        ok = run_check(http_check(self.url + "/ok", expect_body="healthy"))
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["status_code"], 200)
        self.assertEqual(ok["message"], "HTTP 200")
        self.assertGreaterEqual(ok["latency_ms"], 0)

        missing = run_check(http_check(self.url + "/text", expect_body="healthy"))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["message"], "body mismatch")

        down = run_check(http_check(self.url + "/missing"))
        self.assertFalse(down["ok"])
        self.assertEqual(down["status_code"], 503)
        self.assertIn("503", down["message"])

        accepted = run_check(http_check(self.url + "/missing", expect_status=[503]))
        self.assertTrue(accepted["ok"])

        head = run_check(http_check(self.url + "/ok", method="HEAD"))
        self.assertTrue(head["ok"])
        self.assertTrue(any(item["method"] == "HEAD" for item in helpers.Handler.seen))

    def test_post_header_and_user_agent_stay_on_the_request(self):
        check = http_check(
            self.url + "/ok",
            method="POST",
            body="ping",
            headers={"Authorization": "Bearer example-token"},
        )
        result = run_check(check)
        self.assertTrue(result["ok"])
        seen = helpers.Handler.seen[-1]
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["body"], b"ping")
        self.assertEqual(seen["auth"], "Bearer example-token")
        self.assertTrue(seen["ua"].startswith("Uptimewright/"))

    def test_timeout_and_connection_refused(self):
        slow = run_check(http_check(self.url + "/slow", timeout=0.3))
        self.assertFalse(slow["ok"])
        self.assertEqual(slow["message"], "timeout")

        refused = run_check(
            {
                "id": "db",
                "name": "DB",
                "type": "tcp",
                "host": "127.0.0.1",
                "port": 1,
                "timeout": 1,
            }
        )
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["message"], "connection refused")

    def test_tcp_success_and_secret_redaction(self):
        port = self.server.server_address[1]
        up = run_check(
            {
                "id": "db",
                "name": "DB",
                "type": "tcp",
                "host": "127.0.0.1",
                "port": port,
                "timeout": 1,
            }
        )
        self.assertTrue(up["ok"])
        self.assertEqual(up["message"], "tcp connected")

        secret_url = f"http://user:example-secret@127.0.0.1:1/health"
        failed = run_check(http_check(secret_url, timeout=1))
        self.assertFalse(failed["ok"])
        self.assertNotIn("example-secret", failed["message"])
        self.assertEqual(failed["message"], "connection refused")
        self.assertEqual(public_url(secret_url), "http://127.0.0.1:1/health")

    def test_url_userinfo_is_basic_auth_and_not_a_hostname(self):
        url = self.url.replace("http://", "http://user:example-secret@", 1) + "/ok"
        result = run_check(http_check(url))
        self.assertTrue(result["ok"], result)
        self.assertNotIn("example-secret", result["message"])
        import base64

        expected = "Basic " + base64.b64encode(b"user:example-secret").decode("ascii")
        self.assertEqual(helpers.Handler.seen[-1]["auth"], expected)

    def test_timeout_covers_a_response_that_trickles_in(self):
        start = time.monotonic()
        result = run_check(http_check(self.url + "/drip", timeout=0.6))
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "timeout")

    def test_timeout_covers_dns(self):
        check = {"id": "d", "name": "D", "type": "tcp", "host": "example.com", "port": 1, "timeout": 0.3}
        start = time.monotonic()
        with mock.patch("socket.getaddrinfo", side_effect=lambda *a, **k: time.sleep(2)):
            result = run_check(check)
        self.assertLess(time.monotonic() - start, 1.2)
        self.assertEqual(result["message"], "timeout")

    def test_redirect_to_another_host_drops_configured_headers(self):
        port = self.server.server_address[1]
        headers = {"Authorization": "Bearer example-token", "X-Api-Key": "example-key"}
        for host, kept in (("127.0.0.1", True), ("localhost", False)):
            with self.subTest(host=host):
                result = run_check(http_check(f"{self.url}/to/{host}:{port}/ok", headers=headers))
                self.assertTrue(result["ok"], result)
                first, last = helpers.Handler.seen[-2:]
                self.assertEqual(first["auth"], "Bearer example-token")
                self.assertEqual(last["path"], "/ok")
                self.assertEqual(last["auth"], "Bearer example-token" if kept else None)
                self.assertEqual(last["key"], "example-key" if kept else None)
                self.assertTrue(last["ua"].startswith("Uptimewright/"))
        login = self.url.replace("http://", "http://user:example-secret@", 1)
        run_check(http_check(f"{login}/to/localhost:{port}/ok"))
        self.assertIsNone(helpers.Handler.seen[-1]["auth"])

    def test_same_site(self):
        self.assertTrue(_same_site("http://a.example/", "https://a.example/x"))
        self.assertTrue(_same_site("https://a.example/", "https://a.example:443/"))
        self.assertFalse(_same_site("https://a.example/", "http://a.example/"))
        self.assertFalse(_same_site("https://a.example/", "https://b.example/"))
        self.assertFalse(_same_site("https://a.example/", "https://a.example:8443/"))

    def test_query_is_sent_but_not_public(self):
        url = self.url + "/ok?api_key=example-secret"
        self.assertTrue(run_check(http_check(url))["ok"])
        self.assertEqual(helpers.Handler.seen[-1]["path"], "/ok?api_key=example-secret")
        self.assertEqual(public_target(http_check(url)), self.url + "/ok")
        self.assertEqual(public_target(http_check(url, hide_target=True)), "")
        login = url.replace("http://", "http://user:example-secret@", 1)
        self.assertTrue(run_check(http_check(login))["ok"])
        self.assertEqual(helpers.Handler.seen[-1]["path"], "/ok?api_key=example-secret")
        broken = run_check(http_check(self.url + "/ok?api_key=example-secret\x7f"))
        self.assertFalse(broken["ok"])
        self.assertNotIn("example-secret", broken["message"])

    def test_parallel_checks_keep_order(self):
        checks = [
            http_check(self.url + "/ok", id="one", name="One"),
            http_check(self.url + "/missing", id="two", name="Two"),
        ]
        results = run_checks(checks)
        self.assertEqual([item["check_id"] for item in results], ["one", "two"])
        self.assertTrue(results[0]["ok"])
        self.assertFalse(results[1]["ok"])

    def test_closed_port_is_local(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        result = run_check(
            {
                "id": "closed",
                "name": "Closed",
                "type": "tcp",
                "host": "127.0.0.1",
                "port": port,
                "timeout": 1,
            }
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "connection refused")


if __name__ == "__main__":
    unittest.main()
