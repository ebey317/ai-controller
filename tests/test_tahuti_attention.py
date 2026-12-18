"""Tahuti notices its own idle session and writes one attention line."""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tahuti_attention  # noqa: E402
import tahuti_goal_runner as runner  # noqa: E402


def test_note_is_written_once_and_has_no_key_text(tmp_path):
    target = tmp_path / "attention.txt"
    assert tahuti_attention.note("Tahuti is idle", path=target, now="2026-12-18 12:00:00")
    assert not tahuti_attention.note("Tahuti is idle", path=target, now="2026-12-18 12:01:00")
    body = target.read_text()
    assert body == "2026-12-18 12:00:00  Tahuti is idle\n"
    assert "sk-" not in body and "tp-" not in body


def test_idle_transition_writes_once_for_empty_queue(tmp_path, monkeypatch):
    target = tmp_path / "attention.txt"
    monkeypatch.setattr(tahuti_attention, "ATTENTION_FILE", target)
    monkeypatch.setattr(runner, "_last_own_session_state", None)
    monkeypatch.setattr(
        runner.tahuti_aoe, "resolve",
        lambda session: {"id": session, "status": "idle"},
    )

    runner._check_own_session_idle([])
    runner._check_own_session_idle([])
    body = target.read_text()
    assert body.count("own OpenCode session") == 1
    assert "empty" not in body  # the line says 0 queued goals, plainly
    assert "0 queued goals" in body


def test_running_session_or_nonempty_queue_does_not_notify(tmp_path, monkeypatch):
    target = tmp_path / "attention.txt"
    monkeypatch.setattr(tahuti_attention, "ATTENTION_FILE", target)
    monkeypatch.setattr(runner, "_last_own_session_state", None)
    state = {"status": "running"}
    monkeypatch.setattr(runner.tahuti_aoe, "resolve", lambda session: state)
    runner._check_own_session_idle([])
    assert not target.exists()

    state["status"] = "idle"
    runner._check_own_session_idle([object()])  # a goal is waiting
    assert not target.exists()

    # A subsequent idle + empty queue still reports the transition.
    runner._check_own_session_idle([])
    assert target.exists()
