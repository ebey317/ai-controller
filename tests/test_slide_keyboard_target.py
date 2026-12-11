"""The slide keyboard must follow the user's real window when its target closed."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import slide_keyboard as sk  # noqa: E402


def test_closed_target_window_retargets_to_the_active_one(monkeypatch):
    # Regression 2026-12-11: the keyboard opened while a short-lived popup was
    # active, kept that id, and every key failed with "could not focus".
    monkeypatch.setattr(sk.focus_guard, "active_window", lambda: "222")
    monkeypatch.setattr(sk, "_window_exists", lambda w: w != "111")
    assert sk._resolve_target("111") == "222"


def test_live_target_window_is_kept(monkeypatch):
    monkeypatch.setattr(sk.focus_guard, "active_window", lambda: "222")
    monkeypatch.setattr(sk, "_window_exists", lambda w: True)
    monkeypatch.setattr(sk, "_window_wm_classes", lambda w: set())
    assert sk._resolve_target("111") == "111"


def test_unknown_liveness_keeps_the_old_target(monkeypatch):
    monkeypatch.setattr(sk.focus_guard, "active_window", lambda: None)
    assert sk._resolve_target("111") == "111"
