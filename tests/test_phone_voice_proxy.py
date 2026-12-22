"""Phone voice proxy: page served, three fixed routes forwarded, key never
in the browser, loopback-only upstream, no open proxy."""

import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phone_voice_proxy as proxy  # noqa: E402

KEY = "server-only-key-9f7a"


class FakeBridge(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def _reply(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).requests.append(("POST", self.path, raw,
                                    self.headers.get("Content-Type"),
                                    self.headers.get("x-api-key")))
        self._reply(json.dumps({"transcript": "hello", "goal_id": "a" * 32}).encode(),
                    "application/json")

    def do_GET(self):
        type(self).requests.append(("GET", self.path, b"", None, self.headers.get("x-api-key")))
        if self.path.startswith("/tahuti/audio/"):
            self._reply(b"ID3mp3", "audio/mpeg")
        elif self.path == "/tahuti/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'event: tahuti_state\ndata: {"state":"idle"}\n\n')
        else:
            self.send_response(404)
            self.end_headers()


class Handler:
    def __init__(self, body=b"", headers=None):
        self.rfile = io.BytesIO(body)
        self.headers = headers or {}
        self.wfile = io.BytesIO()
        self.status = None
        self.sent = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.sent[key] = value

    def end_headers(self):
        pass


def _server(monkeypatch):
    FakeBridge.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("TAHUTI_BRIDGE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("VOICE_BRIDGE_API_KEY", KEY)
    return server, thread


def test_page_and_assets_served(monkeypatch):
    monkeypatch.delenv("TAHUTI_BRIDGE_URL", raising=False)
    handler = Handler()
    assert proxy.handle_get(handler, urlparse("/")) is True
    assert handler.status == 200
    body = handler.wfile.getvalue()
    assert b"Hold to talk" in body
    assert (handler.sent.get("Content-Type") or "").startswith("text/html")
    for path, marker in (("/phone_voice.js", b"startMic"),
                         ("/phone_voice.css", b"pv-orb")):
        h = Handler()
        assert proxy.handle_get(h, urlparse(path)) is True
        assert h.status == 200
        assert marker in h.wfile.getvalue()


def test_listen_forwards_audio_and_adds_server_key(monkeypatch):
    server, thread = _server(monkeypatch)
    try:
        body = b"--form audio bytes--"
        handler = Handler(
            body,
            {"Content-Length": str(len(body)),
             "Content-Type": "multipart/form-data; boundary=x"},
        )
        assert proxy.handle_post(handler, urlparse("/api/listen")) is True
        assert handler.status == 200
        method, path, raw, ctype, key = FakeBridge.requests[-1]
        assert (method, path) == ("POST", "/tahuti/listen")
        assert raw == body and ctype.startswith("multipart/form-data")
        assert key == KEY  # server-side only; never in the browser
        reply = json.loads(handler.wfile.getvalue())
        assert reply["transcript"] == "hello"
    finally:
        server.shutdown()
        server.server_close()


def test_audio_forwarded_and_bad_id_refused(monkeypatch):
    server, thread = _server(monkeypatch)
    try:
        handler = Handler()
        assert proxy.handle_get(handler, urlparse("/api/audio/" + "a" * 32)) is True
        assert handler.status == 200
        assert handler.wfile.getvalue() == b"ID3mp3"
        assert (handler.sent.get("Content-Type") or "").startswith("audio/mpeg")
        assert FakeBridge.requests[-1][1] == "/tahuti/audio/" + "a" * 32

        for bad in ("/api/audio/" + "z" * 32, "/api/audio/../etc/passwd",
                    "/api/audio/short"):
            h = Handler()
            assert proxy.handle_get(h, urlparse(bad)) is True
            assert h.status == 400, bad
            assert len(FakeBridge.requests) == 1, bad  # only the good one forwarded
    finally:
        server.shutdown()
        server.server_close()


def test_events_relayed_as_sse(monkeypatch):
    server, thread = _server(monkeypatch)
    try:
        handler = Handler()
        assert proxy.handle_get(handler, urlparse("/api/events")) is True
        assert handler.status == 200
        assert (handler.sent.get("Content-Type") or "").startswith("text/event-stream")
        assert b"tahuti_state" in handler.wfile.getvalue()
    finally:
        server.shutdown()
        server.server_close()


def test_not_an_open_proxy(monkeypatch):
    server, thread = _server(monkeypatch)
    try:
        for path in ("/other", "/tahuti/listen", "/api/other"):
            assert proxy.handle_get(Handler(), urlparse(path)) is False, path
            assert proxy.handle_post(Handler(), urlparse(path)) is False, path
        assert len(FakeBridge.requests) == 0
    finally:
        server.shutdown()
        server.server_close()


def test_refuses_non_loopback_upstream(monkeypatch):
    monkeypatch.setenv("TAHUTI_BRIDGE_URL", "http://100.101.249.96:8002")
    handler = Handler(b"x", {"Content-Length": "1"})
    assert proxy.handle_post(handler, urlparse("/api/listen")) is True
    assert handler.status == 500  # fail closed, nothing forwarded
