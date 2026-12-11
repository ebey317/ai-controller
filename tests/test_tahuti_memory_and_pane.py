"""Follow-up questions keep context; private turns stay home; the pane opens on request."""

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tahuti_goal_runner as runner  # noqa: E402


@pytest.fixture
def history(tmp_path, monkeypatch):
    path = tmp_path / "history.json"
    monkeypatch.setattr(runner, "CONVERSATION_HISTORY_FILE", path)
    runner._turn_private.value = False
    return path


def _pinned_history(monkeypatch, trusted):
    """Run one pinned-model turn and return the history the provider received."""
    seen = {}

    def fake_run(pin, system, hist, user, tools, execute):
        seen["history"] = hist
        return "ok"

    monkeypatch.setattr(runner.sensei_model, "run", fake_run)
    monkeypatch.setattr(runner, "_trusted_providers", lambda: trusted)
    monkeypatch.setattr(runner, "_write_answer_to_thread", lambda *a: None)
    runner._call_pinned_model(("openrouter", "m"), "and the cheapest one?", "g", 0.0)
    return seen["history"]


def test_untrusted_model_gets_earlier_ordinary_turns_only(history, monkeypatch):
    runner._save_conversation_turn("find trailer lots", "Found three.")
    runner._save_conversation_turn("read my mail", "SECRET", private=True)
    assert _pinned_history(monkeypatch, set()) == [
        {"role": "user", "content": "find trailer lots"},
        {"role": "assistant", "content": "Found three."},
    ]


def test_unmarked_old_turns_are_not_sent_to_untrusted_model(history, monkeypatch):
    history.write_text('[{"role": "user", "content": "old"}]', encoding="utf-8")
    assert _pinned_history(monkeypatch, set()) == []


def test_trusted_model_gets_everything(history, monkeypatch):
    runner._save_conversation_turn("read my mail", "SECRET", private=True)
    assert [m["content"] for m in _pinned_history(monkeypatch, {"openrouter"})] == [
        "read my mail",
        "SECRET",
    ]
    assert runner._turn_private.value is True


@pytest.mark.parametrize(
    "said",
    [
        "Show me your pane.",
        "show me your pain",
        "Hey Tahuti, let me see your pane",
        "Can I see Tahuti's pane?",
    ],
)
def test_pane_requests_match(said):
    assert runner._SHOW_PANE_RE.match(said)


@pytest.mark.parametrize(
    "said",
    ["I have a pain in my back", "show me your best trailer lots", "open youtube"],
)
def test_other_speech_does_not_open_the_pane(said):
    assert not runner._SHOW_PANE_RE.match(said)


def test_concurrent_saves_keep_every_turn(history):
    n = 5
    barrier = threading.Barrier(n)

    def save(i):
        barrier.wait()
        runner._save_conversation_turn(f"user {i}", f"reply {i}")

    threads = [threading.Thread(target=save, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    contents = {m["content"] for m in json.loads(history.read_text())}
    assert {f"user {i}" for i in range(n)} <= contents
    assert {f"reply {i}" for i in range(n)} <= contents
