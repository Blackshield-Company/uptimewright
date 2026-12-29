from __future__ import annotations

import json
import math
import re
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

class ConfigError(ValueError):
    """Invalid Uptimewright configuration."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_HEADER = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$")
_TEXT_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_TOP_KEYS = {
    "title",
    "description",
    "db",
    "output",
    "retention_days",
    "history_days",
    "stale_seconds",
    "checks",
}
_COMMON_KEYS = {"id", "name", "type", "timeout", "description", "group", "link", "hide_target"}
_HTTP_KEYS = _COMMON_KEYS | {
    "url",
    "method",
    "expect_status",
    "expect_body",
    "headers",
    "insecure",
    "body",
}
_TCP_KEYS = _COMMON_KEYS | {"host", "port"}
_METHODS = {"GET", "HEAD", "POST"}


def example_config_text() -> str:
    return resources.files("uptimewright").joinpath("example_config.json").read_text(encoding="utf-8")


def load_config(path: str | Path) -> dict:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"config not found: {path}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"config is not valid UTF-8: {path}") from exc
    try:
        raw = json.loads(text, parse_constant=_reject_constant)
    except ConfigError:
        raise
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc.msg}") from exc
    except RecursionError as exc:
        raise ConfigError(f"JSON nesting too deep in {path}") from exc
    except ValueError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    data = normalize(raw)
    base = path.resolve().parent
    data["db"] = str(resolve_path(base, data["db"]))
    data["output"] = str(resolve_path(base, data["output"]))
    data["config_path"] = str(path.resolve())
    return data


def _reject_constant(value: str) -> None:
    raise ConfigError(f"invalid JSON constant: {value}")


def resolve_path(base: Path, value: str) -> Path:
    candidate = Path(value)
    if candidate.is_absolute():
        return candidate
    return (base / candidate).resolve()


def normalize(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("config must be a JSON object")
    unknown = sorted(set(raw) - _TOP_KEYS)
    if unknown:
        raise ConfigError(f"unknown config field: {unknown[0]}")
    if "checks" not in raw:
        raise ConfigError("checks is required")
    if not isinstance(raw["checks"], list):
        raise ConfigError("checks must be a list")
    if len(raw["checks"]) > 500:
        raise ConfigError("too many checks (max 500)")
    title = _text(raw.get("title", "Status"), "title", 120)
    description = _text(raw.get("description", ""), "description", 500, allow_empty=True)
    db = _text(raw.get("db", "uptimewright.db"), "db", 4096)
    output = _text(raw.get("output", "site"), "output", 4096)
    retention_days = _integer(raw.get("retention_days", 90), "retention_days", 1, 3650)
    history_days = _integer(raw.get("history_days", 90), "history_days", 1, 366)
    stale_seconds = _integer(raw.get("stale_seconds", 3600), "stale_seconds", 1, 864000)
    if retention_days < history_days:
        raise ConfigError("retention_days must be greater than or equal to history_days")
    checks = []
    seen = set()
    for index, item in enumerate(raw["checks"]):
        check = _normalize_check(item, index)
        if check["id"] in seen:
            raise ConfigError(f"duplicate check id: {check['id']}")
        seen.add(check["id"])
        checks.append(check)
    return {
        "title": title,
        "description": description,
        "db": db,
        "output": output,
        "retention_days": retention_days,
        "history_days": history_days,
        "stale_seconds": stale_seconds,
        "checks": checks,
    }


def _normalize_check(item: object, index: int) -> dict:
    label = f"checks[{index}]"
    if not isinstance(item, dict):
        raise ConfigError(f"{label} must be an object")
    if "id" in item and isinstance(item["id"], str):
        label = f"check {item['id']}"
    check_type = item.get("type")
    if not isinstance(check_type, str):
        raise ConfigError(f"{label}: type is required")
    if check_type == "ping":
        raise ConfigError(f"{label}: type ping is not supported; use http or tcp")
    if check_type not in ("http", "tcp"):
        raise ConfigError(f"{label}: type {check_type!r} is not supported; use http or tcp")
    allowed = _HTTP_KEYS if check_type == "http" else _TCP_KEYS
    unknown = sorted(set(item) - allowed)
    if unknown:
        raise ConfigError(f"{label}: unknown field {unknown[0]}")
    check_id = _text(item.get("id"), f"{label} id", 64)
    if not _ID.match(check_id):
        raise ConfigError(f"{label}: id must match {_ID.pattern}")
    name = _text(item.get("name"), f"{label} name", 120)
    timeout = _number(item.get("timeout", 10), f"{label} timeout", 0.1, 120)
    description = _text(item.get("description", ""), f"{label} description", 300, allow_empty=True)
    group = _text(item.get("group", ""), f"{label} group", 60, allow_empty=True)
    hide_target = item.get("hide_target", False)
    if not isinstance(hide_target, bool):
        raise ConfigError(f"{label}: hide_target must be a boolean")
    check = {
        "id": check_id,
        "name": name,
        "type": check_type,
        "timeout": timeout,
        "description": description,
        "group": group,
        "hide_target": hide_target,
    }
    if "link" in item:
        check["link"] = _http_url(item["link"], f"{label} link")
    if check_type == "http":
        check.update(_http_fields(item, label))
    else:
        check.update(_tcp_fields(item, label))
    return check


def _http_fields(item: dict, label: str) -> dict:
    if "url" not in item:
        raise ConfigError(f"{label}: url is required")
    url = _http_url(item["url"], f"{label} url")
    method = str(item.get("method", "GET")).upper()
    if method not in _METHODS:
        raise ConfigError(f"{label}: method must be GET, HEAD, or POST")
    expect_status = _expect_status(item.get("expect_status", 200), label)
    expect_body = None
    if "expect_body" in item and item["expect_body"] is not None:
        expect_body = _text(item["expect_body"], f"{label} expect_body", 4096)
    if method == "HEAD" and expect_body:
        raise ConfigError(f"{label}: expect_body cannot be used with HEAD")
    headers = _headers(item.get("headers", {}), label)
    insecure = item.get("insecure", False)
    if not isinstance(insecure, bool):
        raise ConfigError(f"{label}: insecure must be a boolean")
    body = None
    if "body" in item and item["body"] is not None:
        if method != "POST":
            raise ConfigError(f"{label}: body is only allowed for POST")
        body = _text(item["body"], f"{label} body", 8000, allow_empty=True)
    return {
        "url": url,
        "method": method,
        "expect_status": expect_status,
        "expect_body": expect_body,
        "headers": headers,
        "insecure": insecure,
        "body": body,
    }


def _tcp_fields(item: dict, label: str) -> dict:
    if "host" not in item:
        raise ConfigError(f"{label}: host is required")
    if "port" not in item:
        raise ConfigError(f"{label}: port is required")
    host = _text(item["host"], f"{label} host", 253)
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    elif "[" in host or "]" in host:
        raise ConfigError(f"{label}: host has unmatched brackets")
    if not host:
        raise ConfigError(f"{label}: host must not be empty")
    if any(ch.isspace() for ch in host):
        raise ConfigError(f"{label}: host must not contain whitespace")
    port = _integer(item["port"], f"{label} port", 1, 65535)
    return {"host": host, "port": port}


def _expect_status(value: object, label: str) -> list[int]:
    if isinstance(value, bool):
        raise ConfigError(f"{label}: expect_status must be an integer or a list of integers")
    if isinstance(value, int):
        values = [value]
    elif isinstance(value, list):
        if not value:
            raise ConfigError(f"{label}: expect_status must not be empty")
        if len(value) > 20:
            raise ConfigError(f"{label}: too many expect_status values")
        values = list(value)
    else:
        raise ConfigError(f"{label}: expect_status must be an integer or a list of integers")
    codes = []
    for code in values:
        if isinstance(code, bool) or not isinstance(code, int) or not (100 <= code <= 599):
            raise ConfigError(f"{label}: expect_status values must be integers from 100 to 599")
        codes.append(code)
    return codes


def _headers(value: object, label: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{label}: headers must be an object")
    if len(value) > 20:
        raise ConfigError(f"{label}: too many headers")
    headers = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not _HEADER.match(key):
            raise ConfigError(f"{label}: invalid header name")
        text = _text(raw, f"{label} header {key}", 512)
        headers[key] = text
    return headers


def _http_url(value: object, field: str) -> str:
    url = _text(value, field, 2048)
    if any(ch.isspace() for ch in url):
        raise ConfigError(f"{field} must not contain whitespace")
    if "\\" in url:
        raise ConfigError(f"{field} must not contain backslashes")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ConfigError(f"{field} is not a valid URL") from exc
    if parts.scheme not in ("http", "https"):
        raise ConfigError(f"{field} scheme must be http or https")
    if not parts.hostname:
        raise ConfigError(f"{field} must include a host")
    if port is not None and not (1 <= port <= 65535):
        raise ConfigError(f"{field} has an invalid port")
    return url


def _text(value: object, field: str, max_len: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{field} must be a string")
    if _TEXT_FORBIDDEN.search(value):
        raise ConfigError(f"{field} contains control or invalid characters")
    if not allow_empty and not value.strip():
        raise ConfigError(f"{field} must not be empty")
    if len(value) > max_len:
        raise ConfigError(f"{field} is too long")
    return value


def _integer(value: object, field: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field} must be an integer")
    if value < lo or value > hi:
        raise ConfigError(f"{field} must be between {lo} and {hi}")
    return value


def _number(value: object, field: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{field} must be a number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ConfigError(f"{field} must be finite") from exc
    if not math.isfinite(number):
        raise ConfigError(f"{field} must be finite")
    if number < lo or number > hi:
        raise ConfigError(f"{field} must be between {lo} and {hi}")
    return number
