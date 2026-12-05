"""Voice goals reach Tahuti's own agent through files, never twice."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tahuti_agent_pane as pane  # noqa: E402
import tahuti_goal_runner as runner  # noqa: E402


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(pane, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(pane, "ensure", lambda: None)
    monkeypatch.setattr(pane, "_session_started", lambda: 0.0)
    (tmp_path / "history.json").write_text("[]")
    return tmp_path


def _fake_agent(root, reply):
    def run():
        deadline = time.time() + 5
        while time.time() < deadline:
            for message in (root / "inbox").glob("*.json"):
                message.unlink()
                if reply is not None:
                    (root / "outbox").mkdir(exist_ok=True)
                    (root / "outbox" / message.name).write_text(
                        json.dumps({"reply": reply})
                    )
                return
            time.sleep(0.05)

    threading.Thread(target=run, daemon=True).start()


def test_reply_comes_back(agent):
    _fake_agent(agent, "Found three.")
    assert pane.ask("find trailer lots", timeout=5) == "Found three."


def test_delivered_but_unfinished_returns_none(agent):
    _fake_agent(agent, None)
    assert pane.ask("long job", timeout=1) is None


def test_unavailable_agent_falls_back_to_direct_answer(monkeypatch):
    def down(_text):
        raise pane.NotDelivered("down")

    monkeypatch.setenv("TAHUTI_PANE_AGENT", "1")
    monkeypatch.setattr(pane, "ask", down)
    monkeypatch.setattr(runner.sensei_model, "active_pin", lambda: None)
    monkeypatch.setattr(runner, "_call_model_muse", lambda *a: ("direct", "m", "", 0, "r"))
    assert runner._call_model("hello")[0] == "direct"


def test_enabled_agent_answers_and_turn_stays_private(monkeypatch):
    monkeypatch.setenv("TAHUTI_PANE_AGENT", "1")
    monkeypatch.setattr(pane, "ask", lambda _t: "from the pane")
    assert runner._call_model("hello")[0] == "from the pane"
    assert runner._turn_private is True
