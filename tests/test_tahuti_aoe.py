"""Supervising Agent of Empires sessions: send, wait, read, show, and the goal hint."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tahuti_aoe as aoe  # noqa: E402

SID = "33b583baa12d4e7f"
INFO = {"id": SID, "title": "Review chat", "status": "idle"}


class FakeAoe:
    """Stands in for the aoe binary: records every call, answers from a script."""

    def __init__(self, status: str = "idle", wait_rc: int = 0, known: bool = True):
        self.calls: list[tuple[str, ...]] = []
        self.status = status
        self.wait_rc = wait_rc
        self.known = known
        self.capture_out = "line one\nline two\n"

    def __call__(self, *args: str, timeout: float = 30):
        self.calls.append(args)
        if args[:2] == ("session", "show"):
            if not self.known:
                return subprocess.CompletedProcess(args, 1, "", "not found")
            return subprocess.CompletedProcess(
                args, 0, json.dumps({**INFO, "status": self.status}), ""
            )
        if args[:2] == ("session", "wait"):
            # the first wait is "until running" (best effort); the second is the real one
            if "running" in args:
                return subprocess.CompletedProcess(args, 124, "", "")
            return subprocess.CompletedProcess(args, self.wait_rc, "", "")
        if args[:2] == ("session", "capture"):
            return subprocess.CompletedProcess(args, 0, self.capture_out, "")
        if args[:1] == ("ps",):
            return subprocess.CompletedProcess(
                args, 0, "SESSION  STATE\n33b583ba  idle\n", ""
            )
        raise AssertionError(f"unexpected aoe call {args}")


@pytest.fixture
def fake(monkeypatch):
    f = FakeAoe()
    monkeypatch.setattr(aoe, "_aoe", f)
    return f


# --- the one line a goal carries --------------------------------------------


@pytest.mark.parametrize(
    "goal",
    [
        "open a session, run a code review, show me your work",
        "send a message to the review chat",
        "what is aoe doing",
        "check on my agent sessions",
        "tell Agent of Empires to restart",
    ],
)
def test_goals_about_sessions_get_the_hint(goal):
    assert "tahuti_aoe.py" in aoe.hint_for(goal)


@pytest.mark.parametrize("goal", ["what's the weather", "open my projects folder", ""])
def test_other_goals_get_nothing(goal):
    assert aoe.hint_for(goal) == ""


def test_hint_names_every_verb():
    for verb in ("list", "send", "wait", "read", "show"):
        assert f"`{verb}" in aoe.HINT


# --- resolving a session ----------------------------------------------------


def test_unknown_session_is_said_plainly(fake):
    fake.known = False
    with pytest.raises(aoe.AoeError, match="can't find a session called nope"):
        aoe.resolve("nope")


def test_empty_name_never_reaches_aoe(fake):
    with pytest.raises(aoe.AoeError):
        aoe.resolve("  ")
    assert (
        fake.calls == []
    )  # `aoe session show` with no name would guess the wrong pane


def test_missing_aoe_binary_is_said_plainly(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("aoe")

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(aoe.AoeError, match="isn't installed"):
        aoe.resolve("x")


# --- send -------------------------------------------------------------------


def test_send_goes_through_the_verified_sender(fake, monkeypatch):
    sent = []
    monkeypatch.setattr(
        aoe.send_to_chat,
        "send",
        lambda sid, msg: sent.append((sid, msg)) or "sent and submitted",
    )
    assert (
        aoe.send("Review chat", "please review voice_bridge.py") == "sent and submitted"
    )
    assert sent == [(SID, "please review voice_bridge.py")]


def test_send_refuses_an_empty_message(fake):
    with pytest.raises(aoe.AoeError):
        aoe.send("Review chat", "   ")


# --- wait -------------------------------------------------------------------


def test_wait_waits_for_the_start_before_waiting_for_the_end(fake):
    aoe.wait("Review chat", timeout_s=5)
    waits = [c for c in fake.calls if c[:2] == ("session", "wait")]
    assert "running" in waits[0]  # a fresh send still reads idle for a moment
    assert {"idle", "waiting", "error"} <= set(waits[1])
    assert waits[1][waits[1].index("--timeout") + 1] == "5000"


@pytest.mark.parametrize(
    ("status", "said"),
    [
        ("idle", "finished"),
        ("waiting", "waiting on someone"),
        ("error", "hit an error"),
    ],
)
def test_wait_says_which_way_it_ended(fake, status, said):
    fake.status = status
    assert said in aoe.wait("Review chat", timeout_s=5)


def test_wait_timeout_says_still_working(fake):
    fake.wait_rc = 124
    out = aoe.wait("Review chat", timeout_s=5)
    assert "still working" in out and "wait again" in out


def test_wait_reports_a_stopped_session(fake):
    fake.wait_rc = 1
    assert "has stopped" in aoe.wait("Review chat", timeout_s=5)


def test_wait_surfaces_an_unexpected_failure(fake):
    fake.wait_rc = 2
    with pytest.raises(aoe.AoeError, match="waiting failed"):
        aoe.wait("Review chat", timeout_s=5)


# --- read -------------------------------------------------------------------


def test_read_returns_the_pane_without_ansi(fake):
    assert aoe.read("Review chat", lines=40) == "line one\nline two"
    cap = next(c for c in fake.calls if c[:2] == ("session", "capture"))
    assert "--strip-ansi" in cap and cap[cap.index("-n") + 1] == "40"


def test_read_keeps_only_the_end_of_a_huge_pane(fake):
    fake.capture_out = "x" * 20000 + "THE-END"
    out = aoe.read("Review chat")
    assert out.endswith("THE-END") and len(out) < aoe.READ_CHARS + 10


def test_read_of_an_empty_pane_says_so(fake):
    fake.capture_out = "\n\n"
    assert "nothing on its pane" in aoe.read("Review chat")


# --- show -------------------------------------------------------------------


def test_show_opens_the_pane_view_only(fake, monkeypatch):
    opened = []
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(
        aoe.send_to_chat, "tmux_session_for", lambda sid: "aoe_Review_33b583ba"
    )
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: opened.append(cmd))
    assert aoe.show("Review chat") == "Here's Review chat, view only."
    assert (
        "tmux attach-session -r -t =aoe_Review_33b583ba" in opened[0][-1]
    )  # -r: it cannot type


def test_show_without_a_screen_gives_the_command(fake, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(
        aoe.send_to_chat, "tmux_session_for", lambda sid: "aoe_Review_33b583ba"
    )
    assert "tmux attach-session -r -t =aoe_Review_33b583ba" in aoe.show("Review chat")


def test_show_of_a_session_that_is_not_running(fake, monkeypatch):
    monkeypatch.setattr(aoe.send_to_chat, "tmux_session_for", lambda sid: None)
    assert "isn't running" in aoe.show("Review chat")


# --- the command line -------------------------------------------------------


def test_main_prints_plain_errors_and_exits_1(fake, capsys):
    fake.known = False
    assert aoe.main(["read", "nope"]) == 1
    assert "can't find a session called nope" in capsys.readouterr().out


def test_main_list(fake, capsys):
    assert aoe.main(["list"]) == 0
    assert "33b583ba" in capsys.readouterr().out


# --- the goal runner carries the hint ---------------------------------------


def test_the_goal_runner_hands_the_pane_the_hint(monkeypatch):
    import tahuti_goal_runner as runner

    seen = []
    monkeypatch.setattr(
        runner.tahuti_agent_pane, "ask", lambda text, **k: seen.append(text) or "ok"
    )
    runner._call_pane_agent("open a session and run a code review", 0.0)
    runner._call_pane_agent("what's the weather", 0.0)
    assert "tahuti_aoe.py" in seen[0] and seen[0].startswith(
        "open a session and run a code review"
    )
    assert seen[1] == "what's the weather"  # other goals are untouched
