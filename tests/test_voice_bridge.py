"""Tests for the voice bridge."""

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

# Use the project venv packages and make voice_bridge importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

os.environ.setdefault("GROQ_API_KEY", "test-groq-key")
os.environ.setdefault("VOICE_BRIDGE_API_KEY", "")

import voice_bridge as vb  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Optional[dict] = None):
        self.status_code = status_code
        self._json = json_data or {}

    def json(self) -> dict:
        return self._json

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx

            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=None,
                response=self,
            )


def _set_mock_response(response: _FakeResponse) -> None:
    """Patch voice_bridge's httpx.AsyncClient so all posts return `response`."""

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return response

    vb.httpx.AsyncClient = _FakeClient


client = TestClient(vb.app)
# Prevent the bridge from trying to speak during execute-mode tests.
vb._speak = lambda text: None


def test_transcribe_only_with_text():
    r = client.post("/voice", data={"text": "hello world", "mode": "transcribe_only"})
    assert r.status_code == 200
    assert r.json()["text"] == "hello world"


def test_stt_mode_with_audio():
    _set_mock_response(_FakeResponse(200, {"text": " dictated words "}))
    # Fake WAV payload large enough to pass the 2000-byte check.
    fake_audio = b"RIFF" + b"\x00" * 3000
    r = client.post(
        "/voice",
        files={"audio": ("audio.wav", fake_audio, "audio/wav")},
        data={"mode": "transcribe_only"},
    )
    assert r.status_code == 200
    assert r.json()["text"] == "dictated words"


def test_stt_groq_error():
    _set_mock_response(_FakeResponse(500, {}))
    fake_audio = b"RIFF" + b"\x00" * 3000
    r = client.post(
        "/voice",
        files={"audio": ("audio.wav", fake_audio, "audio/wav")},
        data={"mode": "transcribe_only"},
    )
    assert r.status_code == 502
    assert "Groq STT HTTP 500" in r.json()["error"]


def _scripted_groq(monkeypatch, outcomes: dict) -> list:
    """Fake Groq: answer each model with its scripted response; return the models asked."""
    asked: list = []

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            model = kwargs["data"]["model"]
            asked.append(model)
            return outcomes[model]

    monkeypatch.setattr(vb.httpx, "AsyncClient", _Client)
    return asked


_FAKE_AUDIO = b"RIFF" + b"\x00" * 3000


def test_stt_uses_the_next_whisper_model_when_groq_rate_limits(monkeypatch):
    """Groq counts requests per model per day (observed live 2026-12-15: turbo 429 while
    whisper-large-v3 answered 200), so a 429 on turbo must not kill dictation."""
    asked = _scripted_groq(
        monkeypatch,
        {
            "whisper-large-v3-turbo": _FakeResponse(429, {}),
            "whisper-large-v3": _FakeResponse(
                200, {"text": " second model heard you "}
            ),
        },
    )
    r = client.post(
        "/voice",
        files={"audio": ("audio.wav", _FAKE_AUDIO, "audio/wav")},
        data={"mode": "transcribe_only"},
    )
    assert r.status_code == 200
    assert r.json()["text"] == "second model heard you"
    assert asked == ["whisper-large-v3-turbo", "whisper-large-v3"]


def test_stt_uses_local_whisper_when_every_groq_model_is_rate_limited(monkeypatch):
    asked = _scripted_groq(
        monkeypatch,
        {
            "whisper-large-v3-turbo": _FakeResponse(429, {}),
            "whisper-large-v3": _FakeResponse(429, {}),
        },
    )
    monkeypatch.setattr(vb, "_local_transcribe", lambda path: "heard offline")
    r = client.post(
        "/voice",
        files={"audio": ("audio.wav", _FAKE_AUDIO, "audio/wav")},
        data={"mode": "transcribe_only"},
    )
    assert r.status_code == 200
    assert r.json()["text"] == "heard offline"
    assert asked == ["whisper-large-v3-turbo", "whisper-large-v3"]


def test_stt_fails_cleanly_when_every_model_is_rate_limited(monkeypatch):
    monkeypatch.setattr(vb, "_local_transcribe", lambda path: None)
    asked = _scripted_groq(
        monkeypatch,
        {
            "whisper-large-v3-turbo": _FakeResponse(429, {}),
            "whisper-large-v3": _FakeResponse(429, {}),
        },
    )
    r = client.post(
        "/voice",
        files={"audio": ("audio.wav", _FAKE_AUDIO, "audio/wav")},
        data={"mode": "transcribe_only"},
    )
    assert r.status_code == 502
    assert "Groq STT HTTP 429" in r.json()["error"]
    assert asked == [
        "whisper-large-v3-turbo",
        "whisper-large-v3",
    ]  # no loop, no third try


def test_stt_does_not_fall_back_on_errors_other_than_rate_limits(monkeypatch):
    asked = _scripted_groq(
        monkeypatch,
        {
            "whisper-large-v3-turbo": _FakeResponse(500, {}),
            "whisper-large-v3": _FakeResponse(200, {"text": "must not be used"}),
        },
    )
    r = client.post(
        "/voice",
        files={"audio": ("audio.wav", _FAKE_AUDIO, "audio/wav")},
        data={"mode": "transcribe_only"},
    )
    assert r.status_code == 502
    assert "Groq STT HTTP 500" in r.json()["error"]
    assert asked == ["whisper-large-v3-turbo"]


def test_empty_transcript_returns_400():
    r = client.post("/voice", data={"text": "   ", "mode": "execute"})
    assert r.status_code == 400
    assert "empty transcript" in r.json()["error"]


def test_task_verb_routes_to_goal(tmp_path):
    vb.GOALS_DIR = tmp_path / "goals"
    r = client.post("/voice", data={"text": "write a todo list", "mode": "execute"})
    assert r.status_code == 200
    body = r.json()
    assert body["transcript"] == "write a todo list"
    assert body["response"] == "On it"
    assert body["routed"] == "task"
    assert body["goal_type"] == "write"
    assert (tmp_path / "goals").exists()
    goals = list((tmp_path / "goals").glob("*.json"))
    assert len(goals) == 1
    payload = json.loads(goals[0].read_text())
    assert payload["transcript"] == "write a todo list"
    assert payload["type"] == "write"
    assert "time" in payload


def test_chat_shaped_transcript_also_routes_to_goal(tmp_path):
    """No more fork (2026-11-01): a plain conversational question gets the
    same goal-file path as a task verb, not a separate inline LLM call --
    see voice_bridge.py's "Everything is a Tahuti goal now" comment. This
    replaces test_chat_path_still_calls_llm / test_execute_mode_calls_groq
    / test_execute_mode_groq_error, which asserted the OLD inline-answer
    behavior that was deliberately removed; that code path no longer
    exists, so there is nothing left for a Groq-chat-call test to exercise."""
    vb.GOALS_DIR = tmp_path / "goals"
    r = client.post("/voice", data={"text": "what color is the sky", "mode": "execute"})
    assert r.status_code == 200
    body = r.json()
    assert body["transcript"] == "what color is the sky"
    assert body["response"] == "On it"
    assert body["routed"] == "task"
    goals = list((tmp_path / "goals").glob("*.json"))
    assert len(goals) == 1
    payload = json.loads(goals[0].read_text())
    assert payload["transcript"] == "what color is the sky"


if __name__ == "__main__":
    test_transcribe_only_with_text()
    test_stt_mode_with_audio()
    test_stt_groq_error()
    test_empty_transcript_returns_400()
    test_task_verb_routes_to_goal(Path(tempfile.mkdtemp()))
    test_chat_shaped_transcript_also_routes_to_goal(Path(tempfile.mkdtemp()))
    print("ok")
