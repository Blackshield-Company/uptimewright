from __future__ import annotations

import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_server(directory: str | Path, host: str, port: int, quiet: bool = False) -> ThreadingHTTPServer:
    root = str(Path(directory).resolve())

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=root, **kwargs)

        def log_message(self, fmt: str, *args) -> None:
            if not quiet:
                sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

    return ThreadingHTTPServer((host, port), Handler)


def serve(directory: str | Path, host: str = "127.0.0.1", port: int = 8080) -> int:
    root = Path(directory)
    if not root.is_dir():
        print(f"error: output directory not found: {root}", file=sys.stderr)
        return 1
    if not (root / "index.html").is_file():
        print("warning: index.html not found; run uptimewright build first", file=sys.stderr)
    try:
        server = make_server(root, host, port, quiet=False)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    bound_host, bound_port = server.server_address[:2]
    print(f"Serving {root.resolve()} at http://{bound_host}:{bound_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
    finally:
        server.server_close()
    return 0
