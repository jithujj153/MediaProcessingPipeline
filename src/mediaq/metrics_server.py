"""A tiny `/metrics` HTTP server, shared by any process that is a
multiprocess (or thread-based) *parent* rather than the thing doing the
work itself.

The worker pool has no natural single process to answer an HTTP scrape —
the supervisor never touches the queue itself, and the children come and
go as they respawn. So the supervisor, which is the one genuinely
long-lived process in the worker container, hosts `/metrics` on its own
thread. Each request builds a fresh `MultiProcessCollector` (see
metrics.py) that reads the current contents of `PROMETHEUS_MULTIPROC_DIR`
straight off disk, which is what actually picks up every child's
counters — the supervisor process's own in-memory registry would be
empty, since it never claims or processes a job itself. The housekeeper
container (services/__main__.py) uses the same server for a simpler
reason: its three loops run as threads sharing one process and one
in-memory registry, so multiprocess mode isn't strictly required there,
but reusing this server keeps every container's `/metrics` behaviour
identical rather than having one bespoke exception.

Deliberately not `prometheus_client.start_http_server`: that helper binds
metrics to a registry once at server-start time, but multiprocess mode
needs a *new* `MultiProcessCollector` per scrape (it snapshots whatever
`.db` files exist in the directory at construction time), so this uses a
plain `http.server` handler that rebuilds the registry on every request
instead.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mediaq.config import Settings
from mediaq.logging import get_logger
from mediaq.metrics import render_latest

logger = get_logger(__name__)


def _make_handler(settings: Settings, role: str) -> type[BaseHTTPRequestHandler]:
    class MetricsHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's naming convention
            if self.path.rstrip("/") != "/metrics":
                self.send_response(404)
                self.end_headers()
                return
            try:
                body, content_type = render_latest(settings, role)
            except Exception:
                logger.exception("metrics_render_failed")
                self.send_response(500)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
            pass  # structlog is the logger of record; silence the default stderr access log.

    return MetricsHandler


def start_metrics_server(settings: Settings, role: str, port: int) -> ThreadingHTTPServer:
    """Starts the /metrics server on a background daemon thread and
    returns the server object so the caller can `.shutdown()` it during
    graceful drain."""
    server = ThreadingHTTPServer(("0.0.0.0", port), _make_handler(settings, role))  # noqa: S104
    thread = threading.Thread(target=server.serve_forever, name="metrics-server", daemon=True)
    thread.start()
    logger.info("metrics_server_started", port=port, role=role)
    return server
