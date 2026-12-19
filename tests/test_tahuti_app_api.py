"""Tahuti panel backend: one brain, no secrets, browser-playable answer."""

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

_SPEC = importlib.util.spec_from_file_location(
    "real_voice_bridge_for_tahuti_app", SCRIPTS / "voice_bridge.py"
)
vb = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = vb
_SPEC.loader.exec_module(vb)

from fastapi.testclient import TestClient  # noqa: E402


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(vb, "TAHUTI_GOALS_DIR", tmp_path / "goals")
    monkeypatch.setattr(vb, "TAHUTI_AUDIO_DIR", tmp_path / "audio")
    monkeypatch.setattr(vb, "VOICE_BRIDGE_API_KEY", "")
    vb._TAHUTI_QUEUES.clear()
    return TestClient(vb.app)


async def _fake_chain(path):
    return "open the inbox", "mimo"


def test_listen_writes_a_real_goal_and_returns_its_id(tmp_path, monkeypatch):
    monkeypatch.setattr(vb, "_transcribe_chain", _fake_chain)
    client = _client(tmp_path, monkeypatch)
    response = client.post(
        "/tahuti/listen", files={"audio": ("take.wav", b"x" * 4000, "audio/wav")}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transcript"] == "open the inbox" and body["speech_provider"] == "mimo"
    assert len(body["goal_id"]) == 32
    goal = json.loads((tmp_path / "goals" / f"{body['goal_id']}.json").read_text())
    assert goal["source"] == "tahuti_app" and goal["goal"] == "open the inbox"
    assert goal["transcript"] == "open the inbox" and goal["type"] == "task"
    assert goal["time"] > 0


def test_events_stream_state_without_secrets(tmp_path, monkeypatch):
    # The SSE route is an infinite stream; assert its registered path and
    # exercise the real publisher/subscriber it streams from.
    paths = {getattr(route, "path", "") for route in vb.app.routes}
    assert "/tahuti/events" in paths
    subscriber = vb._tahuti_subscribe()
    vb._tahuti_publish("speaking", "On it.", "Done.", "g" * 32)
    event = subscriber.get_nowait()
    assert event["state"] == "speaking" and event["answer"] == "Done."
    assert "key" not in json.dumps(event).lower()
    vb._tahuti_unsubscribe(subscriber)


def test_audio_endpoint_serves_mp3_and_rejects_bad_ids(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    goal_id = "a" * 32
    goals = tmp_path / "goals"
    (goals / "done").mkdir(parents=True)
    (goals / "done" / f"{goal_id}.json").write_text(
        json.dumps({"response": "Here is the answer."})
    )

    def fake_generate(text, out):
        Path(out).write_bytes(b"ID3" + text.encode())

    monkeypatch.setattr(vb, "_generate_edge", fake_generate)
    bad = client.get("/tahuti/audio/not-a-uuid")
    assert bad.status_code == 400
    missing = client.get("/tahuti/audio/" + "b" * 32)
    assert missing.status_code == 404
    response = client.get("/tahuti/audio/" + goal_id)
    assert response.status_code == 200
    assert response.content.startswith(b"ID3")
