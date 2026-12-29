from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import stat
import tempfile
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from uptimewright import __version__
from uptimewright.checks import public_target
from uptimewright.store import WINDOWS, Store

INCIDENT_WINDOW = 7 * 86400
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_STATUSES = ("operational", "down", "stale", "unknown")
_BANNER = {
    "operational": "All systems operational",
    "down": "Some systems are down",
    "stale": "Some check data is stale",
    "unknown": "No check data yet",
}
_BADGE = {
    "operational": "Operational",
    "down": "Down",
    "stale": "Stale",
    "unknown": "Unknown",
}
# The page is a plain file, so it stays as it is when the scheduler stops. This
# script compares the times in it with the visitor's clock and says so.
SCRIPT = """
(function () {
  function old(node) { return Date.now() > Number(node.getAttribute("data-stale-at")); }
  function mark() {
    var banner = document.querySelector(".banner");
    var seen = false;
    document.querySelectorAll(".badge.operational[data-stale-at]").forEach(function (badge) {
      if (!old(badge)) { return; }
      badge.className = "badge stale";
      badge.textContent = "Stale";
      seen = true;
    });
    var text = "";
    if (old(banner)) {
      text = "Checks have stopped reporting";
    } else if (seen && banner.classList.contains("operational")) {
      text = "Some check data is stale";
    }
    if (!text) { return; }
    banner.className = "banner stale";
    banner.querySelector(".dot").className = "dot stale";
    banner.querySelector(".state").textContent = text;
    document.title = document.querySelector("h1").textContent + " \u2014 " + text;
    document.querySelector("link[rel=icon]").href = document.body.getAttribute("data-stale-icon");
  }
  mark();
  setInterval(mark, 15000);
})();
"""
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode("utf-8")).digest()).decode("ascii")
_CSP = (
    f"default-src 'none'; script-src 'sha256-{_SCRIPT_HASH}'; style-src 'unsafe-inline'; "
    "img-src data:; base-uri 'none'; form-action 'none'"
)
_RELOAD_SECONDS = 300
CSS = """
:root {
  color-scheme: light;
  --bg: #e8eeea;
  --ink: #14201b;
  --muted: #5d6f66;
  --card: #f8fbf9;
  --line: #d5e0da;
  --ok: #0c6b43;
  --ok-soft: #e4f6ed;
  --ok-line: #b7e0cb;
  --down: #9f2430;
  --down-soft: #fdecee;
  --down-line: #f0c2c6;
  --stale: #8a5b10;
  --stale-soft: #fbf4e6;
  --stale-line: #ead7b2;
  --unknown: #5d6f66;
  --unknown-soft: #eef3f0;
  --unknown-line: #d5e0da;
  --shadow: 0 1px 2px rgba(20, 32, 27, 0.05);
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --bg: #121715;
    --ink: #e7eeea;
    --muted: #a3b1a9;
    --card: #1b2320;
    --line: #2c3833;
    --ok: #8ddec0;
    --ok-soft: #163528;
    --ok-line: #245c42;
    --down: #f3b4b8;
    --down-soft: #3a1c1e;
    --down-line: #6a3036;
    --stale: #e6c98a;
    --stale-soft: #332915;
    --stale-line: #6a5424;
    --unknown: #a3b1a9;
    --unknown-soft: #24302b;
    --unknown-line: #2c3833;
    --shadow: none;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font: 16px/1.45 "Segoe UI", "Helvetica Neue", Helvetica, Arial, sans-serif;
}
.wrap { max-width: 860px; margin: 0 auto; padding: 36px 20px 72px; }
.brand {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
h1 { margin: 0;   font-size: 34px; line-height: 1.15; font-weight: 600; letter-spacing: -0.02em; }
.desc { margin: 8px 0 0; color: var(--muted); }
.banner {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
  margin: 22px 0 26px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
}
.banner.operational { background: var(--ok-soft); border-color: var(--ok-line); }
.banner.down { background: var(--down-soft); border-color: var(--down-line); }
.banner.stale { background: var(--stale-soft); border-color: var(--stale-line); }
.banner.unknown { background: var(--unknown-soft); border-color: var(--unknown-line); }
.banner strong { font-size: 16px; font-weight: 600; }
.dot {
  width: 10px;
  height: 10px;
  margin-right: 8px;
  border-radius: 50%;
  display: inline-block;
  background: var(--unknown);
  vertical-align: 0;
}
.dot.operational { background: var(--ok); }
.dot.down { background: var(--down); }
.dot.stale { background: var(--stale); }
.updated { color: var(--muted); font-size: 13px; }
.group {
  margin: 22px 0 8px;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.card {
  margin: 0 0 12px;
  padding: 16px 16px 12px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: var(--shadow);
}
.row { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
h2, h3 { margin: 0; font-size: 18px; font-weight: 600; overflow-wrap: anywhere; }
h3 { font-size: 16px; }
.sub, .note, .empty { color: var(--muted); overflow-wrap: anywhere; }
.sub { margin: 4px 0 0; font-size: 14px; }
.badge {
  flex: none;
  padding: 4px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  white-space: nowrap;
}
.badge.operational { color: var(--ok); background: var(--ok-soft); }
.badge.down { color: var(--down); background: var(--down-soft); }
.badge.stale { color: var(--stale); background: var(--stale-soft); }
.badge.unknown { color: var(--unknown); background: var(--unknown-soft); }
.stats { display: flex; gap: 22px; flex-wrap: wrap; margin: 14px 0 8px; }
.stat b {
  display: block;
  font-size: 20px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.stat span {
  color: var(--muted);
  font-size: 11px;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}
.bars { display: block; width: 100%; height: 36px; print-color-adjust: exact; }
.axis, .legend {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin: 4px 0 0;
  padding: 0;
  color: var(--muted);
  font-size: 12px;
  list-style: none;
}
.legend { margin: 8px 0 18px; }
.swatch {
  width: 10px;
  height: 10px;
  margin-right: 6px;
  border-radius: 2px;
  display: inline-block;
  vertical-align: -1px;
}
.section { margin: 28px 0 8px; font-size: 13px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }
.incident { padding: 12px 0; border-top: 1px solid var(--line); }
.incident p { margin: 6px 0 0; }
footer {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 28px;
  color: var(--muted);
  font-size: 13px;
}
a { color: var(--ok); }
a:focus-visible { outline: 2px solid var(--ok); outline-offset: 2px; }
@media (max-width: 640px) {
  h1 { font-size: 28px; }
  .wrap { padding-top: 24px; }
}
@media print {
  body { background: #fff; }
  .card, .banner, .incident { break-inside: avoid; }
}
"""


def build_site(config: dict, now: float | None = None) -> Path:
    moment = time_now() if now is None else now
    out = Path(config["output"])
    resolved_out = out.resolve()
    db_path = Path(config["db"]).resolve()
    output_files = {os.path.normcase(str(resolved_out / name)) for name in ("index.html", "status.json")}
    if os.path.normcase(str(db_path)) in output_files:
        raise ValueError("database path must not overwrite status output files")
    out.mkdir(parents=True, exist_ok=True)
    with Store(config["db"]) as store:
        data = snapshot(store, config, moment)
    html_text = render_html(data)
    json_text = render_json(data)
    atomic_write(out / "index.html", html_text)
    atomic_write(out / "status.json", json_text)
    return out


def snapshot(store: Store, config: dict, now: float) -> dict:
    components = []
    for check in config["checks"]:
        latest = store.latest(check["id"])
        uptime = {}
        for label, seconds in WINDOWS:
            uptime[label] = round_percent(store.uptime(check["id"], seconds, now)["uptime"])
        history = []
        for day in store.history(check["id"], config["history_days"], now):
            history.append(
                {
                    "date": day["date"],
                    "uptime": round_percent(day["uptime"]),
                    "ok": day["ok"],
                    "total": day["total"],
                }
            )
        components.append(
            {
                "id": check["id"],
                "name": check["name"],
                "description": check.get("description") or "",
                "group": check.get("group") or "",
                "type": check["type"],
                "target": public_target(check),
                "link": check.get("link"),
                "status": component_status(latest, now, config["stale_seconds"]),
                "latency_ms": None if latest is None else latest["latency_ms"],
                "status_code": None if latest is None else latest["status_code"],
                "message": "" if latest is None else latest["message"],
                "checked_at": None if latest is None else to_iso(latest["ts"]),
                "stale_after": None if latest is None else to_iso(latest["ts"] + config["stale_seconds"]),
                "uptime": uptime,
                "history": history,
            }
        )
    incidents = []
    for item in store.incidents(config["checks"], now - INCIDENT_WINDOW, now, limit=20):
        incidents.append(
            {
                "check_id": item["check_id"],
                "name": item["name"],
                "started": to_iso(item["started"]),
                "ended": None if item["ended"] is None else to_iso(item["ended"]),
                "open": item["ended"] is None,
                "failures": item["failures"],
                "message": item["message"],
            }
        )
    return {
        "version": __version__,
        "title": config.get("title") or "Status",
        "description": config.get("description") or "",
        "updated": to_iso(now),
        "stale_after": to_iso(now + config["stale_seconds"]),
        "status": overall_status([item["status"] for item in components]),
        "components": components,
        "incidents": incidents,
    }


def render_json(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def render_html(data: dict) -> str:
    status = data["status"] if data["status"] in _STATUSES else "unknown"
    title = escape(data["title"])
    banner = escape(_BANNER[status])
    description = escape(data.get("description") or "")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta name="description" content="{description}">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">\n'
        f'<meta http-equiv="refresh" content="{_RELOAD_SECONDS}">\n'
        f"<title>{title} — {banner}</title>\n"
        f'<link rel="icon" href="{favicon(status)}">\n'
        '<link rel="alternate" type="application/json" href="status.json" title="Status JSON">\n'
        f"<style>\n{CSS}\n</style>\n"
        "</head>\n"
        f'<body data-stale-icon="{favicon("stale")}">\n'
        f"{body(data, status)}\n"
        f"<script>{SCRIPT}</script>\n"
        "</body>\n"
        "</html>\n"
    )


def body(data: dict, status: str) -> str:
    parts = [
        '<div class="wrap">',
        "<header>",
        '<p class="brand">Status</p>',
        f"<h1>{escape(data['title'])}</h1>",
    ]
    if data.get("description"):
        parts.append(f'<p class="desc">{escape(data["description"])}</p>')
    parts.append("</header>")
    parts.append(
        f'<div class="banner {status}" role="status" data-stale-at="{to_millis(data["stale_after"])}">'
        f'<strong><span class="dot {status}" aria-hidden="true"></span><span class="state">{escape(_BANNER[status])}</span></strong>'
        f'<span class="updated">Updated {escape(display_time(data["updated"]))}</span>'
        "</div>"
    )
    parts.append(
        "<noscript>"
        f'<p class="note">If it is later than {escape(display_time(data["stale_after"]))}, '
        "the checks have stopped and this page is out of date.</p>"
        "</noscript>"
    )
    parts.append("<main>")
    if not data["components"]:
        parts.append('<p class="empty">No components configured.</p>')
    else:
        last_group = None
        for comp in data["components"]:
            group = comp.get("group") or ""
            if group != last_group:
                if group:
                    parts.append(f'<p class="group">{escape(group)}</p>')
                last_group = group
            parts.append(card(comp))
        parts.append(legend())
    parts.append('<h2 class="section">Recent incidents</h2>')
    parts.append('<p class="note">Last 7 days.</p>')
    if not data["incidents"]:
        parts.append('<p class="empty">No incidents in the last 7 days.</p>')
    else:
        parts.extend(incident(item) for item in data["incidents"])
    parts.append("</main>")
    parts.append(
        "<footer>"
        f"<span>Generated by Uptimewright {escape(data['version'])}</span>"
        '<a href="status.json">JSON feed</a>'
        "</footer>"
    )
    parts.append("</div>")
    return "\n".join(parts)


def card(comp: dict) -> str:
    name = escape(comp["name"])
    if comp.get("link"):
        name_html = f'<a href="{escape(comp["link"])}">{name}</a>'
    else:
        name_html = name
    status = comp["status"] if comp["status"] in _STATUSES else "unknown"
    stale_at = f' data-stale-at="{to_millis(comp["stale_after"])}"' if comp.get("stale_after") else ""
    bits = []
    if comp.get("description"):
        bits.append(escape(comp["description"]))
    if comp.get("target"):
        bits.append(escape(comp["target"]))
    if comp.get("message"):
        bits.append(escape(comp["message"]))
    if comp.get("latency_ms") is not None:
        bits.append(escape(format_latency(comp["latency_ms"])))
    if comp.get("checked_at"):
        bits.append(escape(display_time(comp["checked_at"])))
    stats = "".join(
        (
            f'<div class="stat"><b>{escape(format_percent(comp["uptime"][label]))}</b><span>{label}</span></div>'
            for label, _seconds in WINDOWS
        )
    )
    return (
        '<section class="card">'
        '<div class="row">'
        f"<h2>{name_html}</h2>"
        f'<span class="badge {status}"{stale_at}>{escape(_BADGE[status])}</span>'
        "</div>"
        f'<p class="sub">{" · ".join(bits)}</p>'
        f'<div class="stats">{stats}</div>'
        f"{bars(comp['history'])}"
        "</section>"
    )


def bars(history: list[dict]) -> str:
    if not history:
        return ""
    width = len(history) * 4
    label = f"Daily uptime from {history[0]['date']} to {history[-1]['date']}"
    rects = []
    for index, day in enumerate(history):
        title = bar_title(day)
        rects.append(
            f'<rect x="{index * 4}" y="0" width="3" height="32" rx="1" fill="{bar_color(day)}">'
            f"<title>{escape(title)}</title></rect>"
        )
    return (
        f'<svg class="bars" viewBox="0 0 {width} 32" role="img" aria-label="{escape(label)}">'
        + "".join(rects)
        + "</svg>"
        + '<div class="axis">'
        + f"<span>{escape(history[0]['date'])}</span>"
        + "<span>UTC days</span>"
        + f"<span>{escape(history[-1]['date'])}</span>"
        + "</div>"
    )


def legend() -> str:
    return (
        '<ul class="legend">'
        '<li><i class="swatch" style="background:#1b9e62"></i>99% and up</li>'
        '<li><i class="swatch" style="background:#d0891f"></i>95% to 99%</li>'
        '<li><i class="swatch" style="background:#d64545"></i>below 95%</li>'
        '<li><i class="swatch" style="background:#d3ddd7"></i>no data</li>'
        "</ul>"
        '<p class="note">Percentages use rolling windows. Empty bars are days with no samples.</p>'
    )


def incident(item: dict) -> str:
    state = "down" if item["open"] else "operational"
    label = "Open" if item["open"] else "Resolved"
    if item["open"]:
        span = f"{display_time(item['started'])} to ongoing"
    else:
        span = f"{display_time(item['started'])} to {display_time(item['ended'])}"
    noun = "check" if item["failures"] == 1 else "checks"
    return (
        '<article class="incident">'
        '<div class="row">'
        f"<h3>{escape(item['name'])}</h3>"
        f'<span class="badge {state}">{label}</span>'
        "</div>"
        f"<p>{escape(item['message'])}</p>"
        f'<p class="sub">{escape(span)} · {item["failures"]} failed {noun}</p>'
        "</article>"
    )


def component_status(latest: dict | None, now: float, stale_seconds: int) -> str:
    if latest is None:
        return "unknown"
    if latest["ok"] and (now - latest["ts"]) > stale_seconds:
        return "stale"
    return "operational" if latest["ok"] else "down"


def overall_status(statuses: list[str]) -> str:
    if any(item == "down" for item in statuses):
        return "down"
    if any(item == "stale" for item in statuses):
        return "stale"
    if statuses and all(item == "operational" for item in statuses):
        return "operational"
    return "unknown"


def round_percent(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 3)


def format_percent(value: float | None) -> str:
    if value is None:
        return "—"
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text + "%"


def format_latency(value: float) -> str:
    if value < 10:
        return f"{value:.1f} ms"
    return f"{value:.0f} ms"


def bar_color(day: dict) -> str:
    uptime = day.get("uptime")
    if not day.get("total") or uptime is None:
        return "#d3ddd7"
    if uptime >= 99:
        return "#1b9e62"
    if uptime >= 95:
        return "#d0891f"
    return "#d64545"


def bar_title(day: dict) -> str:
    if not day.get("total"):
        return f"{day['date']}: no data"
    return f"{day['date']}: {format_percent(day['uptime'])} ({day['ok']}/{day['total']})"


def favicon(status: str) -> str:
    color = {
        "operational": "%231b9e62",
        "down": "%23d64545",
        "stale": "%23d0891f",
        "unknown": "%235c6b63",
    }.get(status, "%235c6b63")
    return (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E"
        f"%3Ccircle cx='8' cy='8' r='6' fill='{color}'/%3E%3C/svg%3E"
    )


def to_iso(ts: float) -> str:
    try:
        number = float(ts)
        if not math.isfinite(number):
            raise ValueError("non-finite timestamp")
        moment = _EPOCH + timedelta(seconds=number)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise ValueError(f"invalid timestamp: {ts!r}") from exc
    return (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
        f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}Z"
    )


def to_millis(iso_ts: str) -> int:
    try:
        moment = datetime.strptime(iso_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return (moment - _EPOCH) // timedelta(milliseconds=1)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid ISO timestamp: {iso_ts!r}") from exc


def display_time(iso_ts: str | None) -> str:
    if not iso_ts:
        return ""
    text = iso_ts[:-1] if iso_ts.endswith("Z") else iso_ts
    date, _, clock = text.partition("T")
    return f"{date} {clock[:5] or '00:00'} UTC"


def atomic_write(path: Path, text: str) -> None:
    data = text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        mode = 0o644
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        temporary.replace(path)
    finally:
        with suppress(OSError):
            temporary.unlink()


def time_now() -> float:
    return time.time()
