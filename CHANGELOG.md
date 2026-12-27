# Changelog

## 1.1.0 - 2026-12-27

- `pip install .` works. A support link in `pyproject.toml` made it fail.
- The query part of a checked address is no longer shown on the page or in the feed. The new `hide_target` option hides the whole address.
- Configured headers are no longer sent along when a check is redirected to another host.
- `timeout` now limits the whole check, including DNS and slow responses.
- The page shows that checks have stopped reporting when it has not been rebuilt for `stale_seconds`. The feed has a new `stale_after` time.
- The cron instructions no longer replace existing cron jobs, and the cron example works with cron's short `PATH`.
- The Linux instructions install the command where the systemd and cron examples expect it.

## 1.0.0 - 2026-10-12

- Initial release of Uptimewright.
- HTTP and TCP checks with SQLite history.
- Rolling 24 hour, 7 day, and 30 day uptime.
- Static HTML status page with inline SVG uptime bars and a JSON feed.
- Local preview server.
- Example systemd timer, cron entry, and Windows batch runner.
