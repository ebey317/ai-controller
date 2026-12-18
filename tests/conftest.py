"""Pytest bootstrap: make both import conventions work.

Working convention in this repo is bare imports with an explicit
sys.path insert per test module (see test_tahuti_goal_runner.py).
Newer files use ``from scripts.x import ...`` (repo-root convention).
This conftest puts the repo root on sys.path so both styles collect.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# CI / fresh machine: Sensei (~/master-ai-cli) is not beside this repo. The slash
# parser needs its command registry, so fall back to a frozen copy for TESTS only.
# On the operator's machine the real registry is used.
def _use_frozen_registry_when_sensei_absent():
    scripts = os.path.join(_ROOT, "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import pathlib

    import sensei_slash

    if not sensei_slash.REGISTRY_PATH.exists():
        sensei_slash.REGISTRY_PATH = (
            pathlib.Path(_ROOT) / "tests" / "fixtures" / "command_registry.py"
        )


_use_frozen_registry_when_sensei_absent()


# ── Tests must never touch the operator's real Tahuti ─────────────────────────
# 2026-11-05: a test ("show the inbox", answer "here is the inbox") POSTed to the
# REAL voice bridge, so every suite run SPOKE aloud, and each run dropped ~16 files
# into the real ~/.tahuti/thread_output. Isolate every real-world side channel the
# goal runner has: speech bridge, thread output, caption file, history, grants.
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _tahuti_runner_is_sandboxed(tmp_path_factory, monkeypatch):
    try:
        import tahuti_goal_runner as runner
    except (
        Exception
    ):  # modules that cannot import in this env (e.g. no GTK) are skipped
        yield
        return
    # Disable the pane agent so tests use the model path, not the headless pane.
    monkeypatch.setenv("TAHUTI_PANE_AGENT", "0")
    monkeypatch.setattr(
        runner, "BRIDGE_URL", "http://127.0.0.1:9"
    )  # closed port: never speaks
    sandbox = tmp_path_factory.mktemp("tahuti-sandbox")  # not the test's own tmp_path
    monkeypatch.setattr(runner, "_AGENT_THREAD_DIR", sandbox / "thread_output")
    monkeypatch.setattr(runner, "CAPTION_FILE", sandbox / "tahuti_caption.json")
    monkeypatch.setattr(
        runner, "CONVERSATION_HISTORY_FILE", sandbox / "conversation_history.json"
    )
    monkeypatch.setattr(runner, "GRANTS_FILE", sandbox / "grants.json")
    # The operator's REAL Sensei model pin must never steer a test (a valid pin
    # sends the runner down the pinned-provider path and hits the network).
    # active_pin's default path is bound at def time, so patch the default.
    monkeypatch.setattr(
        runner.sensei_model.active_pin, "__defaults__", (sandbox / "no_pin",)
    )
    yield


# ── Tests must never open real windows ────────────────────────────────────────
# 2026-12-15: the no-mistakes reviewer runs this suite from its own worktree with the
# operator's screen available, and nine tests reach the real terminal launcher
# (_pop_text_terminal, _open_terminal, the open-app table). Each pass opened 14-19
# windows; three passes left 43 on the screen. Put a launcher that succeeds and
# shows nothing first on PATH, so the code under test behaves as if a terminal
# opened while no window ever appears. Tests that need to see the launch still
# patch subprocess/shutil themselves; this only stops the real one from running.
import stat  # noqa: E402

QUIET_TERMINALS = ("gnome-terminal", "x-terminal-emulator", "xterm")


@pytest.fixture(scope="session")
def quiet_terminal_dir(tmp_path_factory):
    folder = tmp_path_factory.mktemp("quiet-terminals")
    for name in QUIET_TERMINALS:
        stand_in = folder / name
        stand_in.write_text("#!/bin/sh\nexit 0\n")
        stand_in.chmod(
            stand_in.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
    return folder


@pytest.fixture(autouse=True)
def _no_real_terminal_windows(monkeypatch, quiet_terminal_dir):
    monkeypatch.setenv(
        "PATH", f"{quiet_terminal_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    )


@pytest.fixture(autouse=True)
def _reset_stt_provider_skips(monkeypatch):
    """Each test starts with no provider in the 60-second skip window."""
    try:
        import stt_chain
    except ImportError:
        return
    monkeypatch.setattr(stt_chain, "_skipped_until", {})
