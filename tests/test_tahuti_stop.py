"""Tahuti's STOP: asks the agent to cancel, drops unstarted work, closes the card."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tahuti_stop  # noqa: E402


def test_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(tahuti_stop.subprocess, "run", lambda *a, **k: None)
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "a.json").write_text("{}")
    caption = tmp_path / "caption.json"
    tahuti_stop.stop(tmp_path, caption)
    assert (tmp_path / "stop").exists()
    assert not list((tmp_path / "inbox").iterdir())
    assert json.loads(caption.read_text())["state"] == "idle"
