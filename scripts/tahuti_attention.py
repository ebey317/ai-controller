"""Write one plain line to the overseer's attention file when Tahuti needs a human.

No secrets, no audio, no transcript — just the fact that the agent's own
session ended or went idle with nothing left in its goals queue. Repeated
checks do not repeat the line; it is written once per idle transition.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

ATTENTION_FILE = Path.home() / ".master-ai-overseer" / "attention.txt"


def note(message: str, *, path=None, now=None) -> bool:
    """Append `message` once. Returns True only when it was actually written."""
    target = Path(path or ATTENTION_FILE)
    text = str(message or "").strip()
    if not text:
        return False
    try:
        previous = target.read_text(encoding="utf-8") if target.exists() else ""
        if text in previous:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        stamp = now or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with target.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp}  {text}\n")
        return True
    except OSError:
        return False


def idle_message(session: str, state: str, queue_size: int) -> str:
    return (
        f"Tahuti: own OpenCode session {session} is {state} with "
        f"{queue_size} queued goals — give it a new goal or take over."
    )
