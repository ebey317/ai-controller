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


def test_a_pane_that_will_not_answer_is_restarted_once_then_reported(monkeypatch):
    calls = {"ask": 0, "restart": 0}

    def down(_text):
        calls["ask"] += 1
        raise pane.NotDelivered("down")

    monkeypatch.delenv("TAHUTI_PANE_AGENT", raising=False)  # on by default
    monkeypatch.setattr(pane, "ask", down)
    monkeypatch.setattr(
        pane, "restart", lambda: calls.__setitem__("restart", calls["restart"] + 1)
    )
    monkeypatch.setattr(
        runner, "_call_model_muse", lambda *a: ("direct", "m", "", 0, "r")
    )
    monkeypatch.setattr(runner.sensei_model, "active_pin", lambda: ("opencode-go", "x"))
    text, _model, _t, _s, route = runner._call_model("hello")
    assert route == "pane-unavailable" and "pane" in text.lower()  # not "direct"
    assert calls == {"ask": 2, "restart": 1}
    assert runner._turn_private.value is True


def test_a_restarted_pane_gets_the_message(monkeypatch):
    answers = iter([pane.NotDelivered("down"), "back again"])

    def ask(_text):
        got = next(answers)
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.delenv("TAHUTI_PANE_AGENT", raising=False)
    monkeypatch.setattr(pane, "ask", ask)
    monkeypatch.setattr(pane, "restart", lambda: None)
    assert runner._call_model("hello")[0] == "back again"


def test_the_pane_is_on_unless_switched_off(monkeypatch):
    monkeypatch.delenv("TAHUTI_PANE_AGENT", raising=False)
    assert pane.enabled() is True
    monkeypatch.setenv("TAHUTI_PANE_AGENT", "0")
    assert pane.enabled() is False


def test_enabled_agent_answers_and_turn_stays_private(monkeypatch):
    monkeypatch.setenv("TAHUTI_PANE_AGENT", "1")
    monkeypatch.setattr(pane, "ask", lambda _t: "from the pane")
    assert runner._call_model("hello")[0] == "from the pane"
    assert runner._turn_private.value is True


# 2026-12-13: a job stuck on a closed approval card refused every goal for a
# day ("I'm still on your last request"). Past STUCK_AFTER_S the pane is
# restarted and the new goal delivered.


def test_pane_taking_a_job_records_it_and_answering_clears_it(agent):
    _fake_agent(agent, "Found three.")
    assert pane.ask("find trailer lots", timeout=5) == "Found three."
    assert not (agent / "working_since").exists()


def test_unfinished_job_stays_recorded(agent):
    _fake_agent(agent, None)
    assert pane.ask("long job", timeout=1) is None
    assert (agent / "working_since").exists()


def test_stuck_only_after_the_limit(agent, monkeypatch):
    monkeypatch.setattr(pane, "STUCK_AFTER_S", 1800.0)
    (agent / "working_since").write_text(str(time.time() - 600))
    assert pane.stuck_for() == 0.0  # 10 minutes: a real job, leave it
    (agent / "working_since").write_text(str(time.time() - 80000))
    assert pane.stuck_for() > 79000


def test_stuck_pane_is_restarted_and_new_goal_answered(monkeypatch):
    calls = {"ask": 0, "restart": 0}

    def ask(_text):
        calls["ask"] += 1
        if calls["ask"] == 1:
            raise pane.Busy()
        return "Kicked it."

    monkeypatch.setattr(pane, "ask", ask)
    monkeypatch.setattr(pane, "stuck_for", lambda: 80000.0)
    monkeypatch.setattr(
        pane, "restart", lambda: calls.__setitem__("restart", calls["restart"] + 1)
    )
    text, *_ = runner._call_pane_agent("kick my master ai session", time.time())
    assert calls["restart"] == 1
    assert "stuck for about 22 hours" in text and text.endswith("Kicked it.")


def test_busy_but_not_stuck_still_refuses_without_restarting(monkeypatch):
    restarted = []
    monkeypatch.setattr(pane, "ask", lambda _t: (_ for _ in ()).throw(pane.Busy()))
    monkeypatch.setattr(pane, "stuck_for", lambda: 0.0)
    monkeypatch.setattr(pane, "restart", lambda: restarted.append(1))
    text, *_ = runner._call_pane_agent("thank you", time.time())
    assert not restarted and "still on your last request" in text
