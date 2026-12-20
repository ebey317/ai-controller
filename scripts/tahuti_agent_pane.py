"""Tahuti's own Master AI, running headless in its own tmux session.

Voice goals are handed to it through files (see master-ai-cli's agent_pane.py);
nothing is ever typed into a tmux pane. It keeps its own conversation, mode and
approvals under the "tahuti" Master AI profile, and asks before it acts.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path

SESSION = "tahuti-agent"
PROFILE = "tahuti"
AGENT_DIR = Path.home() / ".tahuti" / "agent"
PROFILE_DIR = Path.home() / ".master_ai_profiles" / PROFILE
MASTER_AI = Path.home() / "scripts" / "master_ai.py"
CARD_PROGRAM = Path(__file__).resolve().parent / "tahuti_pane_card.py"
BOOT_TIMEOUT_S = 90.0
# 2026-12-13: a job whose approval card was closed (or never shown) waits in
# the pane forever, and every later goal bounced with "I'm still on your last
# request" -- for a whole day once (Dec 11 15:34 -> Dec 12). Past this age a
# job that is still blocking new goals counts as stuck.
try:
    STUCK_AFTER_S = float(os.environ.get("TAHUTI_STUCK_AFTER_S", "1800"))
except ValueError:
    STUCK_AFTER_S = 1800.0


def _working_file() -> Path:
    return AGENT_DIR / "working_since"


def stuck_for() -> float:
    """Seconds the pane has held its current job, if that is past STUCK_AFTER_S;
    else 0. Only meaningful while the pane is refusing new messages."""
    try:
        since = float(_working_file().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0.0
    age = time.time() - since
    return age if age > STUCK_AFTER_S else 0.0


class NotDelivered(Exception):
    """The agent never received the message, so another path may answer it."""


class Busy(Exception):
    """The agent is still on earlier work; the message was taken back."""


def enabled() -> bool:
    """Every goal goes to his own pane. Only an explicit TAHUTI_PANE_AGENT=0
    turns that off."""
    return os.environ.get("TAHUTI_PANE_AGENT", "1") != "0"


def _power_file() -> Path:
    return Path.home() / ".config" / "ai-controller" / "tahuti_agent_power"


def powered_on() -> bool:
    """The on/off button on the slide keyboard. On unless explicitly switched off,
    so nothing changes for anyone who never touches it."""
    try:
        return _power_file().read_text(encoding="utf-8").strip().lower() != "off"
    except (OSError, ValueError):
        return True


def set_power(on: bool) -> None:
    """Off: stop the pane (frees its memory) and keep it from restarting itself.
    On: bring it back."""
    _power_file().parent.mkdir(parents=True, exist_ok=True)
    _power_file().write_text("on" if on else "off", encoding="utf-8")
    if on:
        ensure()
    else:
        _tmux("kill-session", "-t", f"={SESSION}")
        _working_file().unlink(missing_ok=True)  # its old job died with it


def restart() -> None:
    """Take the pane down and bring it back up, for a pane that will not answer."""
    if not powered_on():
        raise NotDelivered("Tahuti is switched off")
    _tmux("kill-session", "-t", f"={SESSION}")
    _working_file().unlink(missing_ok=True)  # its old job died with it
    ensure()


def _tmux(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=10)


def running() -> bool:
    return _tmux("has-session", "-t", f"={SESSION}").returncode == 0


def _prepare_profile() -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    # The first-run permission walkthrough would sit waiting with nobody there.
    (PROFILE_DIR / "permissions_done").touch()
    mode = PROFILE_DIR / "mode"
    if not mode.exists():
        mode.write_text("review", encoding="utf-8")  # asks before each action


def _command() -> str:
    run = (
        f"env MASTER_AI_PROFILE={PROFILE} MASTER_AI_AGENT_DIR={shlex.quote(str(AGENT_DIR))} "
        # Tahuti's own one-box card (session memory) instead of Master AI's
        # once-only one. See tahuti_pane_card.py.
        f"MASTER_AI_APPROVAL_CARD={shlex.quote(str(CARD_PROGRAM))} "
        f"/usr/bin/python3 {shlex.quote(str(MASTER_AI))}"
    )
    # Same restart loop as the main Sensei: 99 is a deliberate quit.
    return f"cd ~ && while true; do {run}; [ $? -eq 99 ] && break; sleep 3; done"


def ensure() -> None:
    """Start the agent session if it is not already up."""
    if not powered_on():
        raise NotDelivered("Tahuti is switched off")
    if running():
        return
    if not MASTER_AI.exists():
        raise NotDelivered("Master AI is not installed")
    _prepare_profile()
    cmd = ["tmux", "new-session", "-d", "-s", SESSION, "-x", "140", "-y", "40"]
    cmd.append(_command())
    # If this starts the tmux server, keep it out of the runner's own service
    # so restarting the runner never kills the agent.
    if _tmux("list-sessions").returncode != 0 and shutil.which("systemd-run"):
        cmd = ["systemd-run", "--user", "--scope", "--quiet", *cmd]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if done.returncode != 0:
        raise NotDelivered(f"could not start the agent: {done.stderr.strip()[:200]}")


def ask(text: str, timeout: float = 150.0) -> str | None:
    """Send one message. Returns the reply, or None if the agent has it but has
    not finished (working, or waiting for an answer in its pane)."""
    ensure()
    name = f"{uuid.uuid4().hex}.json"
    inbox, outbox = AGENT_DIR / "inbox", AGENT_DIR / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    # A starting agent empties its inbox, so wait until it is up before writing.
    ready = AGENT_DIR / "history.json"
    deadline = time.time() + BOOT_TIMEOUT_S
    while not ready.exists() or ready.stat().st_mtime < _session_started():
        if time.time() > deadline:
            raise NotDelivered("the agent did not finish starting")
        time.sleep(0.5)
    message = inbox / name
    tmp = message.with_suffix(".tmp")
    tmp.write_text(json.dumps({"text": text}), encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, message)

    reply = outbox / name
    start = time.time()
    picked_up = False
    while time.time() - start < timeout:
        if reply.exists():
            answer = json.loads(reply.read_text(encoding="utf-8")).get("reply", "")
            reply.unlink(missing_ok=True)
            _working_file().unlink(missing_ok=True)
            return answer or "Done. The details are in my pane."
        if not picked_up and not message.exists():
            picked_up = True  # the pane took it: this is now its job
            _working_file().write_text(str(time.time()), encoding="utf-8")
        # Still unread after a while: it is busy with something else. Take the
        # message back so it cannot run later, unannounced.
        if message.exists() and time.time() - start > 20:
            try:
                message.unlink()
            except FileNotFoundError:
                continue  # it was picked up just now
            raise Busy()
        time.sleep(0.5)
    return None


def _session_started() -> float:
    out = _tmux("display", "-p", "-t", f"={SESSION}:", "#{session_created}").stdout
    try:
        return float(out.strip())
    except ValueError:
        return 0.0
