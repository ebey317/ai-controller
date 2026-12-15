"""The suite must never open a real terminal window on the operator's screen."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

QUIET = ("gnome-terminal", "x-terminal-emulator", "xterm")


@pytest.mark.parametrize("name", QUIET)
def test_a_terminal_launcher_on_the_path_is_the_silent_stand_in(
    name, quiet_terminal_dir
):
    found = shutil.which(name)
    assert found is not None and Path(found).parent == quiet_terminal_dir
    done = subprocess.run(
        [name, "--", "echo", "should-never-run"], capture_output=True, text=True
    )
    assert done.returncode == 0  # code that launches a terminal sees it succeed...
    assert (
        done.stdout == "" and done.stderr == ""
    )  # ...but nothing ran and nothing opened


def test_the_goal_runners_terminal_opener_reaches_only_the_stand_in(
    monkeypatch, quiet_terminal_dir
):
    import tahuti_goal_runner as runner

    monkeypatch.setenv(
        "DISPLAY", ":0"
    )  # a screen is available, as it is for the gate's reviewer
    reached: list[str | None] = []
    real_popen = subprocess.Popen

    def spy(cmd, *args, **kwargs):
        reached.append(shutil.which(cmd[0]))
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spy)
    assert runner._open_terminal("echo hi", "no screen") == "Here's my pane."
    assert reached and all(Path(p).parent == quiet_terminal_dir for p in reached)
