"""Local static host. Pair once per code, never persist a Workbench token."""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit

from .recovery import clean, require
from . import progress


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *args):
        pass

    def _reply(self, status, content=b"", kind="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(content)

    def _host(self):
        return self.headers.get_all("Host") == [self.server.address]

    def do_POST(self):
        if (not self._host() or self.path != "/_local/pair" or
                self.headers.get_all("Origin") != [self.server.origin] or
                self.headers.get_all("Content-Length") != ["8"] or
                self.headers.get("Transfer-Encoding") or self.headers.get("X-NexaWeave-Pair") != "1"):
            return self._reply(403)
        answer = self.server.exchange(self.rfile.read(8))
        if not answer:
            return self._reply(403)
        self._reply(200, json.dumps(answer).encode(), "application/json")

    def do_GET(self):
        if not self._host():
            return self._reply(403)
        path = urlsplit(self.path).path
        if path in ("/", "/research", "/original", "/index.html"):
            data = (self.server.dist / "index.html").read_bytes()
            data = data.replace(b"</head>", b'<meta name="nexaweave-personal" content="1"></head>', 1)
            self._reply(200, data, "text/html; charset=utf-8")
            self.server.page_sent()
            return
        if not path.startswith("/") or any(c in path for c in ("%", "\\", ":")):
            return self._reply(404)
        try:
            item = clean(self.server.dist / path[1:])
            require(item.is_relative_to(self.server.dist) and item.is_file(), "asset")
            data = item.read_bytes()
        except (ValueError, OSError):
            return self._reply(404)
        kind = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}.get(item.suffix)
        self._reply(200, data, kind or mimetypes.guess_type(item.name)[0] or "application/octet-stream")


class Browser(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = False
    verify_pair = None

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.address = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.address
        self.lock = threading.Lock()
        self.worker = None
        self.connections = set()
        self.session = {}
        self.trace = progress.current()
        self.first_page = False

    def launch(self, dist, connection, notify):
        self.dist = clean(dist)
        self.session = {"origin": "http://127.0.0.1:" + str(connection["port"]), "token": connection["token"]}
        self.notify = notify
        self._rotate()
        self.worker = threading.Thread(target=self.serve_forever, daemon=True)
        self.worker.start()
        return self.origin + "/research?entry=open"

    def _rotate(self):
        previous = getattr(self, "pin", None)
        while True:
            self.pin = f"{secrets.randbelow(100_000_000):08}"
            if self.pin != previous:
                break
        self.deadline = time.monotonic() + 600
        self.attempts = 0
        self.notify("pair", self.pin)

    def page_sent(self):
        with self.lock:
            if not self.first_page and self.trace:
                self.trace.emit("first_page", "ok")
                self.first_page = True

    def service_actions(self):
        with self.lock:
            if self.session and time.monotonic() >= self.deadline:
                self._rotate()
                if self.trace:
                    self.trace.emit("pairing", "expired")

    def exchange(self, supplied):
        with self.lock:
            if not self.session:
                return None
            self.attempts += 1
            if time.monotonic() >= self.deadline or self.attempts > 5:
                self._rotate()
                return None
            if not hmac.compare_digest(supplied, self.pin.encode()):
                return None
            self._rotate()
            if self.verify_pair:
                try:
                    self.verify_pair()
                except Exception:
                    if self.trace:
                        self.trace.emit("pairing", "failed", reason="access_denied_project")
                    return None
            if self.trace:
                self.trace.emit("paired", "ok")
            return self.session.copy()

    def process_request(self, request, client_address):
        with self.lock:
            self.connections.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self.lock:
                self.connections.discard(request)

    def close(self):
        if self.worker and self.worker.ident is not None:
            with self.lock:
                self.session = {}
                self.pin = None
            self.shutdown()
            self.worker.join()
            self.worker = None
            with self.lock:
                for connection in self.connections:
                    try:
                        connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass  # Finished between shutdown and the handler's close.
        self.server_close()

    def __exit__(self, *args):
        self.close()
