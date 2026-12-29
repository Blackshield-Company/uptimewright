from __future__ import annotations

import base64
import errno
import http.client
import math
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote, urlsplit, urlunsplit

from uptimewright import __version__

_MAX_WORKERS = 8
_READ_LIMIT = 65536
_USERINFO = re.compile(r"(https?://)[^/\s?#]*@", re.IGNORECASE)
_REFUSED = {errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH, 10061}
_TIMEOUTS = {getattr(errno, "ETIMEDOUT", 110), 10060}


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but keep configured headers away from other hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            parts = urlsplit(newurl)
            scheme = parts.scheme.lower()
        except ValueError:
            parts = None
            scheme = ""
        if scheme not in ("http", "https") or parts is None:
            raise urllib.error.HTTPError(req.full_url, code, "unsupported redirect scheme", headers, fp)
        same_site = _same_site(req.full_url, newurl)
        basic = None
        if parts.username is not None or parts.password is not None:
            basic = _basic_auth(parts)
            netloc = parts.netloc.rpartition("@")[2]
            newurl = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            if not same_site:
                # Any configured header may hold a key, so only the User-Agent goes along.
                for name in list(new.headers):
                    if name.lower() != "user-agent":
                        del new.headers[name]
            elif basic and not any(name.lower() == "authorization" for name in new.headers):
                new.headers["Authorization"] = basic
        return new


def _same_site(old: str, new: str) -> bool:
    """Same scheme, host and port, or the usual step from http to https on one host."""
    ports = {"http": 80, "https": 443}
    try:
        before, after = urlsplit(old), urlsplit(new)
        if before.hostname != after.hostname:
            return False
        old_port = before.port if before.port is not None else ports.get(before.scheme)
        new_port = after.port if after.port is not None else ports.get(after.scheme)
        old_end = (before.scheme, old_port)
        new_end = (after.scheme, new_port)
    except ValueError:
        return False
    return old_end == new_end or (old_end, new_end) == (("http", 80), ("https", 443))


def public_target(check: dict) -> str:
    """The address shown to visitors. Queries are left out, because they may hold keys."""
    if check.get("hide_target"):
        return ""
    if check["type"] == "http":
        return public_url(check["url"])
    host = str(check["host"])
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{check['port']}"


def public_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def run_checks(checks: list[dict]) -> list[dict]:
    if not checks:
        return []
    if len(checks) == 1:
        return [_safe(checks[0])]
    results: list[dict | None] = [None] * len(checks)
    workers = min(_MAX_WORKERS, len(checks))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_safe, check): index for index, check in enumerate(checks)}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    return [item for item in results if item is not None]


def run_check(check: dict, now: float | None = None) -> dict:
    """Run one check. The timeout covers all of it: DNS, connecting and reading.

    Socket timeouts restart with every byte and do not cover DNS, so the check
    runs in a daemon thread that is given up on at the deadline.
    """
    ts = time.time() if now is None else now
    try:
        timeout = float(check["timeout"])
    except (KeyError, TypeError, ValueError, OverflowError):
        timeout = float("nan")
    if not math.isfinite(timeout) or timeout <= 0:
        return _result(check, ts, False, None, None, "invalid timeout")
    start = time.perf_counter()
    results: list[dict] = []

    def work() -> None:
        try:
            results.append(_run(check, ts))
        except Exception as exc:
            results.append(_result(check, ts, False, None, None, short_error(exc)))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if results:
        return results[0]
    return _result(check, ts, False, _elapsed(start), None, "timeout")


def _run(check: dict, ts: float) -> dict:
    if check["type"] == "http":
        return run_http(check, ts)
    if check["type"] == "tcp":
        return run_tcp(check, ts)
    return _result(check, ts, False, None, None, "unsupported check type")


def run_http(check: dict, ts: float) -> dict:
    url, headers = _request_target(check)
    payload = None
    if check.get("body") is not None:
        payload = check["body"].encode("utf-8")
        if not any(key.lower() == "content-type" for key in headers):
            headers["Content-Type"] = "text/plain; charset=utf-8"
    request = urllib.request.Request(
        url,
        data=payload,
        headers=headers,
        method=check.get("method", "GET"),
    )
    handlers: list = [_Redirects()]
    if check.get("insecure"):
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    opener = urllib.request.build_opener(*handlers)
    start = time.perf_counter()
    body = b""
    code = None
    try:
        with opener.open(request, timeout=float(check["timeout"])) as response:
            code = response.status
            body = response.read(_READ_LIMIT)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            body = exc.read(_READ_LIMIT)
        except Exception:
            body = b""
        finally:
            exc.close()
    except Exception as exc:
        return _result(check, ts, False, _elapsed(start), None, short_error(exc))
    latency = _elapsed(start)
    expected = check.get("expect_status") or [200]
    if code not in expected:
        wanted = ", ".join(str(item) for item in expected)
        return _result(check, ts, False, latency, code, f"HTTP {code}, expected {wanted}")
    needle = check.get("expect_body")
    if needle:
        text = body.decode("utf-8", "replace")
        if needle not in text:
            return _result(check, ts, False, latency, code, "body mismatch")
    return _result(check, ts, True, latency, code, f"HTTP {code}")


def run_tcp(check: dict, ts: float) -> dict:
    start = time.perf_counter()
    try:
        with socket.create_connection((check["host"], int(check["port"])), timeout=float(check["timeout"])):
            pass
    except Exception as exc:
        return _result(check, ts, False, _elapsed(start), None, short_error(exc))
    return _result(check, ts, True, _elapsed(start), None, "tcp connected")


def _request_target(check: dict) -> tuple[str, dict[str, str]]:
    parts = urlsplit(check["url"])
    headers = {"User-Agent": f"Uptimewright/{__version__}"}
    headers.update(check.get("headers") or {})
    basic = _basic_auth(parts)
    if basic and not any(key.lower() == "authorization" for key in headers):
        headers["Authorization"] = basic
    netloc = parts.netloc.rpartition("@")[2]
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, "")), headers


def _basic_auth(parts) -> str | None:
    if parts.username is None and parts.password is None:
        return None
    user = unquote(parts.username or "")
    password = unquote(parts.password or "")
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def short_error(exc: BaseException) -> str:
    reason: BaseException = exc
    if isinstance(exc, urllib.error.URLError) and exc.reason is not None:
        if isinstance(exc.reason, BaseException):
            reason = exc.reason
        else:
            return clean_text(str(exc.reason))
    if isinstance(reason, (http.client.InvalidURL, UnicodeError)):
        return "invalid address"  # the original text can quote the address, keys included
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(reason, ssl.SSLError):
        return "tls error"
    if isinstance(reason, socket.gaierror):
        return "dns error"
    if isinstance(reason, OSError) and reason.errno in _REFUSED:
        return "connection refused"
    if isinstance(reason, OSError) and reason.errno in _TIMEOUTS:
        return "timeout"
    text = str(reason)
    lowered = text.lower()
    if "timed out" in lowered or "timeout" in lowered:
        return "timeout"
    if "connection refused" in lowered or "actively refused" in lowered:
        return "connection refused"
    if "getaddrinfo" in lowered or "name or service not known" in lowered or "nodename nor servname" in lowered:
        return "dns error"
    if "certificate" in lowered or "ssl" in lowered or "tls" in lowered:
        return "tls error"
    return clean_text(text or type(reason).__name__)


def clean_text(text: str, limit: int = 200) -> str:
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    cleaned = _USERINFO.sub(r"\1", cleaned)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip()
    return cleaned or "error"


def _safe(check: dict) -> dict:
    try:
        return run_check(check)
    except Exception as exc:
        return _result(check, time.time(), False, None, None, short_error(exc))


def _result(check: dict, ts: float, ok: bool, latency: float | None, status_code: int | None, message: str) -> dict:
    return {
        "check_id": check.get("id", ""),
        "ts": ts,
        "ok": bool(ok),
        "latency_ms": latency,
        "status_code": status_code,
        "message": clean_text(message),
    }


def _elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)
