"""The TAHUTI button must really stop the pane, keep it stopped, and say so.

Wrong behaviours caught: off that only changes a label while the pane keeps
holding memory, a voice goal restarting Tahuti behind your back, and a fresh
install starting out off.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tahuti_agent_pane as pane  # noqa: E402
import tahuti_goal_runner as runner  # noqa: E402
import tahuti_power  # noqa: E402


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(pane, "AGENT_DIR", tmp_path / "agent")
    calls = []
    monkeypatch.setattr(pane, "_tmux", lambda *a: calls.append(a) or type("R", (), {"returncode": 1, "stdout": "", "stderr": ""})())
    return calls


def test_default_is_on(box):
    assert pane.powered_on() is True


def test_off_kills_the_pane_session_and_stays_off(box):
    pane.set_power(False)
    assert ("kill-session", "-t", "=tahuti-agent") in box
    assert pane.powered_on() is False


def test_nothing_restarts_the_pane_while_off(box):
    pane.set_power(False)
    box.clear()
    with pytest.raises(pane.NotDelivered, match="switched off"):
        pane.ensure()
    with pytest.raises(pane.NotDelivered, match="switched off"):
        pane.restart()
    assert not any(c[0] in ("new-session", "kill-session") for c in box)


def test_on_starts_the_pane_again(box, monkeypatch):
    pane.set_power(False)
    started = []
    monkeypatch.setattr(pane, "ensure", lambda: started.append(1))
    pane.set_power(True)
    assert pane.powered_on() is True and started == [1]


def test_a_voice_goal_while_off_gets_a_plain_answer_and_starts_nothing(box, monkeypatch):
    monkeypatch.setenv("TAHUTI_PANE_AGENT", "1")
    pane.set_power(False)
    box.clear()
    text, provider, _, _, tag = runner._call_model("what time is it")
    assert tag == "pane-off" and "switched off" in text and "button" in text
    assert not any(c[0] == "new-session" for c in box)


def test_command_line_toggle_flips_and_prints_state(box, monkeypatch, capsys):
    monkeypatch.setattr(pane, "ensure", lambda: None)
    assert tahuti_power.main(["toggle"]) == 0
    assert capsys.readouterr().out.strip() == "off"
    assert tahuti_power.main(["toggle"]) == 0
    assert capsys.readouterr().out.strip() == "on"
    assert tahuti_power.main(["bogus"]) == 2
