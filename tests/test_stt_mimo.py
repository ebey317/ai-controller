"""MiMo ASR first, with a fake local server and no real spend."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import stt_chain  # noqa: E402

KEY = "tp-" + "FakeKeyForTestsOnly1234567890"


class FakeMimo(BaseHTTPRequestHandler):
    calls = []
    status = 200

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        type(self).calls.append((self.path, body, self.headers.get("api-key", "")))
        if type(self).status == 429:
            self.send_response(429)
            self.end_headers()
            return
        payload = {"choices": [{"message": {"content": "hello from mimo"}}]}
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture(autouse=True)
def _isolated_usage_log(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_chain, "USAGE_LOG", tmp_path / "stt_usage.log")


@pytest.fixture
def fake_mimo(tmp_path):
    wav = tmp_path / "sample.wav"
    import wave

    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(b"\x00\x00" * 24000 * 2)
    FakeMimo.calls = []
    FakeMimo.status = 200
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeMimo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", wav
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_mimo_request_shape_and_transcript(fake_mimo, capsys):
    base, wav = fake_mimo
    text = stt_chain.mimo_transcribe(wav, key=KEY, base=base)
    assert text == "hello from mimo"
    path, body, auth = FakeMimo.calls[0]
    assert path == "/v1/chat/completions"
    assert auth == KEY
    assert body["model"] == "mimo-v2.5-asr"
    part = body["messages"][0]["content"][0]
    assert part["type"] == "input_audio"
    assert part["input_audio"]["data"].startswith("data:audio/wav;base64,")
    assert body["asr_options"] == {"language": "auto"}
    assert KEY not in capsys.readouterr().out


def test_rate_limited_mimo_falls_through_to_groq(fake_mimo):
    base, wav = fake_mimo
    FakeMimo.status = 429
    calls = []

    def mimo(path):
        calls.append("mimo")
        raise stt_chain.ProviderError("rate limited", rate_limited=True)

    def groq(path):
        calls.append("groq")
        return "groq heard you"

    def offline(path):
        calls.append("offline")
        return "should not run"

    text, provider = stt_chain.transcribe_chain(
        wav, [("mimo", mimo), ("groq", groq), ("offline", offline)], now=1000
    )
    assert (text, provider) == ("groq heard you", "groq")
    assert calls == ["mimo", "groq"]
    assert stt_chain.is_skipped("mimo", now=1000)


def test_skipped_provider_is_not_retried_for_60s(fake_mimo):
    base, wav = fake_mimo
    calls = []

    def failing(path):
        calls.append("called")
        raise stt_chain.ProviderError("failed")

    stt_chain.transcribe_chain(wav, [("mimo", failing)], now=1000)
    stt_chain.transcribe_chain(wav, [("mimo", failing)], now=1059)
    assert calls == ["called"]
    stt_chain.transcribe_chain(wav, [("mimo", failing)], now=1061)
    assert calls == ["called", "called"]


def test_usage_log_has_seconds_only(tmp_path, monkeypatch):
    target = tmp_path / "stt_usage.log"
    monkeypatch.setattr(stt_chain, "USAGE_LOG", target)
    stt_chain.log_audio_seconds("mimo", 2.0, now=1000)
    line = json.loads(target.read_text().splitlines()[0])
    assert line["provider"] == "mimo" and line["audio_seconds"] == 2.0
    assert KEY not in target.read_text()
