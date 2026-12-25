#!/usr/bin/env python3
"""Stop Tahuti now: silence the voice, cancel his agent's work, close the card.

Any question the agent is waiting on is answered "no".
"""

import json
import subprocess
import time
from pathlib import Path

AGENT_DIR = Path.home() / ".tahuti" / "agent"
CAPTION = Path.home() / ".config" / "ai-controller" / "tahuti_caption.json"
SPEECH_PATTERNS = ("[A]I_TTS_BARGE", "[h]ermes_tts_play")


def stop(agent_dir: Path = AGENT_DIR, caption: Path = CAPTION) -> None:
    for pattern in SPEECH_PATTERNS:
        subprocess.run(["pkill", "-f", pattern], check=False)
    if agent_dir.is_dir():
        (agent_dir / "stop").touch()
        # Anything not yet picked up must not start after a stop.
        for waiting in (agent_dir / "inbox").glob("*.json"):
            waiting.unlink(missing_ok=True)
    caption.parent.mkdir(parents=True, exist_ok=True)
    caption.write_text(
        json.dumps({"text": "", "state": "idle", "time": time.time()}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    stop()
