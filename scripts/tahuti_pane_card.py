#!/usr/bin/env python3
"""Tahuti's card for the headless Tahuti pane: the one box, with session memory.

The pane (tahuti_agent_pane.py) runs a Master AI process. Master AI's own
card program is launched with --once, so it can only offer Approve once or
Deny, and every command, file change and cloud send raised a fresh card --
ten for one prompt (2026-12-15). The pane lets the launching product name its
own card program (MASTER_AI_APPROVAL_CARD); this is Tahuti's.

Wire protocol (what Master AI's agent_pane.approval_card expects):
  argv    --ask [--once] [--reads]    --once is ignored here: the point of this
                                      card is that it can say "session".
  stdin   the card text.
  stdout  one word, exit 0:  once | deny | reads
          Anything else, or a non-zero exit, answers nothing and the question
          stays open in the pane (fail closed).

What a session answer covers (in memory of ~/.tahuti/agent/session_approvals.json,
expires after TAHUTI_SESSION_TTL_S, default 8h, 0 turns it off; never a grant):
  * a cloud send        -> every cloud send to that same provider
  * a read-only command -> every read-only command ("reads", Master AI's own
                           look-only class, widened from "this job" to the session)
  * anything else       -> only the identical card text
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
PRESENTER = HERE / "tahuti_approval_presenter.py"
SESSION_FILE = Path.home() / ".tahuti" / "agent" / "session_approvals.json"
# Longer than the box's own answer window (tahuti_avatar.TIMEOUT_SECONDS = 120).
PRESENT_TIMEOUT_S = 180.0


def _ttl() -> float:
    try:
        return float(os.environ.get("TAHUTI_SESSION_TTL_S", "28800"))
    except ValueError:
        return 28800.0


def session_key(card: str, reads: bool) -> str:
    """What a session answer to this card is remembered under."""
    if reads:
        return "reads::any"
    flat = " ".join(card.lower().split())
    if "send private content to the cloud" in flat:
        m = re.search(r"to the cloud \(([^)]+)\)", flat)
        if m:
            return "cloud-send::" + m.group(1)
    return "card::" + flat


def _load(path: Path) -> dict[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in data.items()}
    except Exception:
        return {}


def covered(key: str, now: Optional[float] = None, path: Optional[Path] = None) -> bool:
    now = time.time() if now is None else now
    return _load(path or SESSION_FILE).get(key, 0.0) > now


def remember(
    key: str, now: Optional[float] = None, path: Optional[Path] = None
) -> None:
    ttl = _ttl()
    if ttl <= 0:
        return
    now = time.time() if now is None else now
    path = path or SESSION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two cards can be answered at once
        data = {k: v for k, v in _load(path).items() if v > now}
        data[key] = now + ttl
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)


def present(card: str) -> Optional[str]:
    """Ask through Tahuti's one box (the same presenter the goal runner uses).

    Returns once | session | always | deny, or None when no box could be shown.
    """
    description = re.sub(r"^\s*▍\s*", "", card, count=1).strip()
    request = {
        "pattern_key": "tahuti:agent_pane:background",
        "description": description,
        "extra": {
            "action": "agent pane",
            "mode": "background",
            "why": "Tahuti's agent pane needs your okay before it acts",
        },
    }
    try:
        done = subprocess.run(
            [sys.executable, str(PRESENTER)],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            timeout=PRESENT_TIMEOUT_S,
            env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
        )
    except subprocess.TimeoutExpired:
        return "deny"  # the box itself denies at its timeout; fail closed
    except Exception:
        return None
    lines = [ln.strip() for ln in done.stdout.splitlines() if ln.strip()]
    if not lines or lines[0] != "READY":
        return None  # UNAVAILABLE (no display / box off) or a broken presenter
    verdict = lines[1].lower() if len(lines) > 1 else "deny"
    return verdict if verdict in ("once", "session", "always", "deny") else "deny"


def fallback(card: str, reads: bool) -> int:
    """Tahuti's box could not be shown: use Master AI's own card, as before."""
    master = Path(os.path.realpath(Path.home() / "scripts" / "master_ai.py"))
    default = master.parent / "ninja" / "avatar_approval.py"
    if not default.is_file():
        return 2
    flags = ["--ask", "--once"] + (["--reads"] if reads else [])
    done = subprocess.run(
        ["/usr/bin/python3", str(default), *flags],
        input=card,
        capture_output=True,
        text=True,
        env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
    )
    sys.stdout.write(done.stdout)
    return done.returncode


def main(argv: list[str]) -> int:
    reads = "--reads" in argv
    card = sys.stdin.read()
    if not card.strip():
        return 2
    key = session_key(card, reads)
    if covered(key):
        print("reads" if reads else "once", flush=True)
        return 0
    verdict = present(card)
    if verdict is None:
        return fallback(card, reads)
    if verdict in (
        "session",
        "always",
    ):  # both are session-only (session file with TTL), never grants.json
        remember(key)
        print("reads" if reads else "once", flush=True)
    elif verdict == "once":
        print("once", flush=True)
    else:
        print("deny", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
