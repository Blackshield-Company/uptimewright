# Uptimewright

Self-hosted uptime checks and a static status page. Uptimewright runs HTTP and TCP checks, stores the results in SQLite, and builds a standalone HTML page plus a JSON feed. Scheduling is external. The page loads nothing from other sites.

Author: synthalorian

## Features

- HTTP and TCP checks, using only the Python 3 standard library
- No ICMP ping
- SQLite history with rolling 24 hour, 7 day, and 30 day uptime
- Static HTML status page with hand-written CSS and inline SVG uptime bars
- JSON feed at `status.json`
- Local preview server
- Example systemd timer, cron entry, and Windows batch runner

## Install

Python 3.9 or newer is required. Running and testing do not need third-party packages.

From the project directory, without installing:

```bash
python3 -m uptimewright version
```

Optional install of the `uptimewright` command. This needs setuptools, which is not required for tests or for `python3 -m uptimewright`:

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install .
```

On Windows, use `py -3` instead of `python3`, and activate with `.venv\Scripts\activate`. After install, the command is `uptimewright` (or `uptimewright.exe`).

## Usage

Write a config, record checks, build the page, and preview it:

```bash
python3 -m uptimewright init -c uptimewright.json
python3 -m uptimewright check -c uptimewright.json
python3 -m uptimewright build -c uptimewright.json
python3 -m uptimewright serve -c uptimewright.json
```

`check` stores one sample per check and exits 0 when the run itself succeeds, even if a service is down. That keeps cron and systemd from treating an outage as a scheduler failure. Pass `--strict` to exit 1 when any check is down.

`build` writes `index.html` and `status.json` into the output directory from the config. The default is `site/` next to the config file. Relative `db` and `output` paths are resolved from the config file's directory. Absolute paths are kept as written.

`serve` previews that directory at `http://127.0.0.1:8080/`. It is a local preview server. Put `site/` behind a static file server for a public page.

`init` writes an example config and will not overwrite an existing file unless `--force` is set.

## Configuration

See `examples/uptimewright.json`. The example uses `example.com`, `api.example.com`, and `192.0.2.10` (the documentation range). Replace those with the endpoints you operate before scheduling checks.

```json
{
  "title": "Example Status",
  "description": "Public status for the Example service.",
  "db": "uptimewright.db",
  "output": "site",
  "retention_days": 90,
  "history_days": 90,
  "stale_seconds": 3600,
  "checks": [
    {
      "id": "website",
      "name": "Website",
      "type": "http",
      "url": "https://example.com/",
      "timeout": 10,
      "expect_status": 200
    },
    {
      "id": "database",
      "name": "Database",
      "type": "tcp",
      "host": "192.0.2.10",
      "port": 5432,
      "timeout": 5
    }
  ]
}
```

Check types are `http` and `tcp` only. `ping` is rejected. ICMP needs raw sockets and is a poor substitute for an application check.

HTTP checks accept `method` (`GET`, `HEAD`, `POST`), `expect_status` (an integer or a list; default 200), `expect_body` (a substring matched against the first 64 KiB), `headers`, `body` (POST only), `timeout` (0.1 to 120 seconds, for the whole check), and `insecure` (skip TLS verification). TCP checks need `host` and `port`. Optional fields on either type are `description`, `group`, `link`, and `hide_target`.

Redirects are followed. When one leads to another host, your configured headers and login are not sent there.

Uptime is the percentage of successful samples inside a rolling window: 24 hours, 7 days, and 30 days, each measured in exact multiples of 86400 seconds. A window with no samples is null, not 0%. Daily bars cover `history_days` (default 90) using UTC dates. Days with no samples are empty bars and are not treated as downtime. `retention_days` must be at least `history_days`. Samples older than that are deleted on each check run.

A successful sample older than `stale_seconds` (default 3600) is shown as stale. The last failed sample stays down until a newer success arrives.

The page is a plain file, so it cannot change when the scheduler stops. A short inline script compares its times with the visitor's clock, and shows "Checks have stopped reporting" when the page is older than `stale_seconds`. Without JavaScript, a note gives the time after which the page is out of date. An open page reloads every 5 minutes. If your web server sends its own `Content-Security-Policy` header, allow this inline script. Programs that read the feed should compare `stale_after` with the current time.

Header values, URL userinfo and URL queries are sent on the check when you configure them. They are not written to the database, the HTML page, or the JSON feed. The public target is the URL without userinfo and query, or `host:port` for TCP. The path is shown, so set `"hide_target": true` when it holds a key, as in many webhook addresses, or when a host name is nobody's business. A `link` is always shown as you wrote it.

## JSON feed

`status.json` is written next to `index.html`:

```json
{
  "version": "1.1.0",
  "title": "Example Status",
  "description": "",
  "updated": "2026-10-12T00:00:00Z",
  "stale_after": "2026-10-12T01:00:00Z",
  "status": "operational",
  "components": [],
  "incidents": []
}
```

`status` is `operational`, `down`, `stale`, or `unknown`. Each component has `id`, `name`, `description`, `group`, `type`, `target`, `link`, `status`, `latency_ms`, `status_code`, `message`, `checked_at`, `stale_after`, `uptime` (`24h`, `7d`, `30d`), and `history` (oldest day first). Incidents cover the last 7 days, open incidents first. Times are UTC.

## Scheduling

### Linux

Install the command where the examples expect it. A virtual environment keeps it apart from the system's Python:

```bash
sudo python3 -m venv /opt/uptimewright
sudo /opt/uptimewright/bin/pip install .
sudo ln -s /opt/uptimewright/bin/uptimewright /usr/local/bin/uptimewright
```

Create a system user and directories, then edit a copy of the example config so `db` and `output` are absolute:

```bash
sudo useradd --system --home-dir /var/lib/uptimewright --shell /usr/sbin/nologin uptimewright
sudo mkdir -p /etc/uptimewright /var/lib/uptimewright
sudo cp examples/uptimewright.json /etc/uptimewright/uptimewright.json
sudo chown -R uptimewright:uptimewright /var/lib/uptimewright
sudo chown root:uptimewright /etc/uptimewright/uptimewright.json
sudo chmod 640 /etc/uptimewright/uptimewright.json
```

The last two commands keep other users from reading keys in the config. Use paths like `/var/lib/uptimewright/uptimewright.db` and `/var/lib/uptimewright/site` in that config. Install the units:

```bash
sudo cp examples/uptimewright-run.service examples/uptimewright-run.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now uptimewright-run.timer
```

The service is a oneshot that runs `check` and then `build`. The timer starts it one minute after boot and every minute after that.

If you use cron instead of systemd, open the `uptimewright` user's cron jobs and add the line from `examples/uptimewright.cron`:

```bash
sudo crontab -u uptimewright -e
```

Do not run `crontab examples/uptimewright.cron`. That replaces every cron job the user already has.

Serve the built directory with any static file server. An nginx site can use `root /var/lib/uptimewright/site;`. Uptimewright does not need to stay running to publish the page.

### Windows

HTTP and TCP checks do not need an elevated task, because Uptimewright does not send ICMP ping. Copy the project and `examples\uptimewright.json` to a folder such as `C:\uptimewright`. Paths in the JSON file may use forward slashes.

`examples\uptimewright-run.bat` runs check and then build beside the config file. Point Task Scheduler at that batch file, or at two actions:

```text
Program: py
Arguments: -3 -m uptimewright check -c C:\uptimewright\uptimewright.json
Start in: C:\uptimewright
```

Repeat the action with `build` in place of `check`. Preview with:

```text
py -3 -m uptimewright serve -c C:\uptimewright\uptimewright.json
```

IIS or another static file handler can publish the `site` folder. There is no systemd on Windows; use Task Scheduler instead of the timer unit.

## Building

```bash
make dist
```

This writes `dist/uptimewright-1.1.0.zip`. The status page output directory is `site/`, so a page build does not collide with the archive. A wheel build with setuptools is optional and is not required to run tests.

## Testing

```bash
python3 -m unittest discover -s tests -v
make test
```

Tests start a local HTTP server on 127.0.0.1. They do not need network access, an installed package, or third-party libraries. On Windows, run `py -3 -m unittest discover -s tests -v`.

## License

MIT. See [LICENSE](LICENSE). Copyright 2026 synthalorian.

## Support

carter@blackshield.studio
