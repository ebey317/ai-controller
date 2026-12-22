#!/usr/bin/env python3
"""Phone voice front door: one page + a key-safe proxy to the voice bridge.

Lijah's phone loads the Hermes Web UI from the gateway on :9120, whose
served SPA (hermes_cli/web_dist) has no microphone code at all, and a
browser only grants getUserMedia on a secure context. This small server
fixes both without touching the gateway:

* it serves a standalone hold-to-talk page (static/phone_voice.html);
* it proxies ONLY three fixed routes to the loopback-only voice bridge
  (127.0.0.1:8002) — POST /api/listen, GET /api/events (SSE), and
  GET /api/audio/<32-hex id> — so the phone never needs direct bridge
  access and the bridge API key (if one is set) never reaches the browser;
* it binds 127.0.0.1 itself: the tailnet HTTPS front (tailscale serve)
  is the only network door, which is also what makes the page a secure
  context so the microphone works from the phone.

Upstream is always loopback (same rule as the bridge itself); this can
never become an open proxy because only the three fixed paths forward.
"""

from __future__ import annotations

import os
import re
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BRIDGE_ENV = "TAHUTI_BRIDGE_URL"
DEFAULT_BRIDGE = "http://127.0.0.1:8002"
KEY_ENV = "VOICE_BRIDGE_API_KEY"
BIND_ENV = "PHONE_VOICE_BIND"
DEFAULT_BIND = "127.0.0.1"
PORT_ENV = "PHONE_VOICE_PORT"
DEFAULT_PORT = 9121

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
STATIC_FILES = {
    "/": ("phone_voice.html", "text/html; charset=utf-8"),
    "/phone_voice.js": ("phone_voice.js", "application/javascript; charset=utf-8"),
    "/phone_voice.css": ("phone_voice.css", "text/css; charset=utf-8"),
}
LISTEN_PATH = "/api/listen"
EVENTS_PATH = "/api/events"
AUDIO_PREFIX = "/api/audio/"
_ID = re.compile(r"^[0-9a-f]{32}$")


def bridge_base() -> str:
    raw = os.environ.get(BRIDGE_ENV, DEFAULT_BRIDGE).strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"{BRIDGE_ENV} must be an http loopback URL")
    return raw


def _headers(extra: dict | None = None) -> dict:
    headers = dict(extra or {})
    key = os.environ.get(KEY_ENV, "").strip()
    if key:
        headers["x-api-key"] = key
    return headers


def _send(handler, status: int, content_type: str, body: bytes) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if body:
        handler.wfile.write(body)


def _serve_static(handler, parsed) -> bool:
    entry = STATIC_FILES.get(parsed.path)
    if not entry:
        return False
    name, content_type = entry
    path = STATIC_DIR / name
    if path.name != name or not path.is_file():
        _send(handler, 404, "text/plain", b"not found")
        return True
    try:
        _send(handler, 200, content_type, path.read_bytes())
    except OSError:
        _send(handler, 500, "text/plain", b"unreadable")
    return True


def handle_post(handler, parsed) -> bool:
    if parsed.path != LISTEN_PATH:
        return False
    try:
        base = bridge_base()
    except ValueError as exc:
        _send(handler, 500, "application/json", ('{"error":"' + str(exc) + '"}').encode())
        return True
    try:
        length = int(handler.headers.get("Content-Length", 0))
    except (TypeError, ValueError):
        length = 0
    raw = handler.rfile.read(length) if length > 0 else b""
    if not raw:
        _send(handler, 400, "application/json", b'{"error":"empty upload"}')
        return True
    content_type = handler.headers.get("Content-Type", "application/octet-stream")
    request = urllib.request.Request(
        base + "/tahuti/listen",
        data=raw,
        method="POST",
        headers=_headers({"Content-Type": content_type}),
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as upstream:
            _send(handler, upstream.status,
                  upstream.headers.get("Content-Type", "application/json"),
                  upstream.read())
    except urllib.error.HTTPError as exc:
        _send(handler, exc.code, "application/json",
              exc.read() or b'{"error":"upstream"}')
    except Exception:
        _send(handler, 502, "application/json", b'{"error":"voice bridge unavailable"}')
    return True


def handle_get(handler, parsed) -> bool:
    if _serve_static(handler, parsed):
        return True
    if parsed.path == EVENTS_PATH:
        return _relay_events(handler)
    if not parsed.path.startswith(AUDIO_PREFIX):
        return False
    goal_id = parsed.path[len(AUDIO_PREFIX):]
    if not _ID.fullmatch(goal_id):
        _send(handler, 400, "application/json", b'{"error":"bad goal id"}')
        return True
    try:
        base = bridge_base()
    except ValueError as exc:
        _send(handler, 500, "application/json", ('{"error":"' + str(exc) + '"}').encode())
        return True
    request = urllib.request.Request(base + "/tahuti/audio/" + goal_id, headers=_headers())
    try:
        with urllib.request.urlopen(request, timeout=60) as upstream:
            _send(handler, upstream.status,
                  upstream.headers.get("Content-Type", "audio/mpeg"),
                  upstream.read())
    except urllib.error.HTTPError as exc:
        _send(handler, exc.code, "application/json",
              exc.read() or b'{"error":"upstream"}')
    except Exception:
        _send(handler, 502, "application/json", b'{"error":"voice bridge unavailable"}')
    return True


def _relay_events(handler) -> bool:
    try:
        base = bridge_base()
    except ValueError as exc:
        _send(handler, 500, "application/json", ('{"error":"' + str(exc) + '"}').encode())
        return True
    request = urllib.request.Request(base + "/tahuti/events", headers=_headers())
    try:
        upstream = urllib.request.urlopen(request, timeout=30)
    except Exception:
        _send(handler, 503, "text/plain", b"")
        return True
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.end_headers()
    try:
        while True:
            line = upstream.readline()
            if not line:
                break
            handler.wfile.write(line)
            if line in (b"\n", b"\r\n"):
                handler.wfile.flush()
    except Exception:
        pass
    finally:
        try:
            upstream.close()
        except Exception:
            pass
    return True


class _ProxyHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if not handle_get(self, urlparse(self.path)):
            _send(self, 404, "text/plain", b"not found")

    def do_POST(self):
        if not handle_post(self, urlparse(self.path)):
            _send(self, 404, "text/plain", b"not found")


def main(argv: list | None = None) -> int:
    bind = os.environ.get(BIND_ENV, DEFAULT_BIND).strip() or DEFAULT_BIND
    try:
        port = int(os.environ.get(PORT_ENV, str(DEFAULT_PORT)))
    except ValueError:
        port = DEFAULT_PORT
    if bind not in ("127.0.0.1", "localhost", "::1"):
        print(f"refusing non-loopback bind {bind!r} — tailscale serve is the network door", file=sys.stderr)
        return 2
    server = ThreadingHTTPServer((bind, port), _ProxyHandler)
    print(f"phone voice proxy on http://{bind}:{port} (upstream {DEFAULT_BRIDGE})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
