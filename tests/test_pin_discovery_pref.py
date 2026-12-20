"""The AUTO-PIN button must really control the model call, and default to off.

Wrong behaviours caught: a fresh install calling a model on the first pin,
the toggle not surviving a restart, a damaged settings file turning it on.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pin_discovery_pref as pref  # noqa: E402


def test_default_is_off_and_label_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert pref.enabled() is False
    assert pref.label() == "AUTO-PIN OFF"


def test_toggle_flips_and_is_remembered_by_a_fresh_read(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert pref.toggle() is True
    assert pref.enabled() is True and pref.label() == "AUTO-PIN ON"
    assert pref.toggle() is False
    assert pref.enabled() is False


def test_a_damaged_file_means_off(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    pref.set_enabled(True)
    Path(pref.pref_path()).write_bytes(b"\xff\xfe garbage")
    assert pref.enabled() is False
