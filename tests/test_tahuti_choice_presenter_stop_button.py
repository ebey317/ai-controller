"""Behavioral test: run card STOP button calls tahuti_stop.stop()."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def test_output_mode_stop_button_calls_tahuti_stop(monkeypatch):
    """The STOP button in output mode invokes tahuti_stop.stop()."""
    import tahuti_choice_presenter as presenter
    import tahuti_stop

    stop_called = {"count": 0, "args": None, "kwargs": None}

    def mock_stop(*args, **kwargs):
        stop_called["count"] += 1
        stop_called["args"] = args
        stop_called["kwargs"] = kwargs

    monkeypatch.setattr(tahuti_stop, "stop", mock_stop)

    # Mock Card to capture the buttons callback
    captured_callback = {}

    class MockCard:
        def __init__(self):
            self.on_key = None
            self._opened = False
            self._loop = None

        def open(self, text):
            self._opened = True

        def buttons(self, labels, callback):
            captured_callback["labels"] = labels
            captured_callback["callback"] = callback

        def close(self):
            self._opened = False

        def text(self, t):
            pass

        def advance(self, d):
            return False

        def overflow(self):
            return False

    monkeypatch.setattr(presenter, "Card", MockCard)

    # Mock _run_loop to not block - just run tick once
    def mock_run_loop(card, tick, tick_ms, deadline):
        # Call tick once to set up the card
        tick()

    monkeypatch.setattr(presenter, "_run_loop", mock_run_loop)

    # Mock external dependencies
    monkeypatch.setattr(presenter, "speak", lambda *a, **k: True)
    monkeypatch.setattr(presenter, "tts_playing", lambda: False)
    monkeypatch.setattr(presenter.sb, "spoken_digest", lambda *a: "digest")
    monkeypatch.setattr(presenter.time, "time", lambda: 1000.0)

    # Create a card and call mode_output
    card = MockCard()
    result = presenter.mode_output(card, "pane", "/test", "output text")

    # Verify the STOP button exists in the labels
    assert "stop" in captured_callback["labels"]
    assert captured_callback["labels"]["stop"] == "⏹ STOP"

    # Trigger the STOP button callback
    captured_callback["callback"]("stop")

    # Verify tahuti_stop.stop was called
    assert stop_called["count"] == 1
    assert stop_called["args"] == ()
    assert stop_called["kwargs"] == {}

    # Verify the result
    assert result["ok"] is True
    assert result["mode"] == "output"
    assert result["action"] == "shown"
