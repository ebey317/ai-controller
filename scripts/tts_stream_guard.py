"""Force the AI_TTS_BARGE stream to 100% unmuted when it starts.

PulseAudio's stream-restore database remembers volume by application name
(`sink-input-by-application-name:mpv Media Player`). If that remembered value
ever became 0%, every later TTS stream started silent even though the mute flag
was off. The guard finds the tagged stream and sets volume to 100% explicitly.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

TAG = "AI_TTS_BARGE"
_HEADER = re.compile(r"^\s*Sink Input #(\d+)")


def parse_sink_inputs(text: str) -> list[tuple[int, str]]:
    """(index, media/application name) for every sink input in pactl output."""
    found: list[tuple[int, str]] = []
    index = None
    name = ""
    for line in (text or "").splitlines():
        header = _HEADER.match(line)
        if header:
            if index is not None:
                found.append((index, name))
            index, name = int(header.group(1)), ""
            continue
        if index is None:
            continue
        stripped = line.strip()
        if stripped.startswith("media.name = "):
            name = stripped.split("=", 1)[1].strip().strip('"')
        elif not name and stripped.startswith("application.name = "):
            name = stripped.split("=", 1)[1].strip().strip('"')
    if index is not None:
        found.append((index, name))
    return found


def find_tts_index(text: str) -> int | None:
    for index, name in parse_sink_inputs(text):
        if TAG.lower() in name.lower():
            return index
    return None


def volume_commands(index: int) -> list[list[str]]:
    return [
        ["pactl", "set-sink-input-volume", str(index), "100%"],
        ["pactl", "set-sink-input-mute", str(index), "0"],
    ]


def force_volume(index: int, runner=None) -> bool:
    run = runner or subprocess.run
    ok = True
    for command in volume_commands(index):
        try:
            result = run(command, capture_output=True, text=True, timeout=5)
            ok = ok and result.returncode == 0
        except Exception:
            ok = False
    return ok


def guard(timeout: float = 8.0, interval: float = 0.2, runner=None) -> bool:
    """Wait briefly for the tagged stream, then force it audible."""
    run = runner or subprocess.run
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = run(["pactl", "list", "sink-inputs"],
                         capture_output=True, text=True, timeout=5)
            index = find_tts_index(result.stdout or "")
            if index is not None:
                return force_volume(index, runner=run)
        except Exception:
            pass
        time.sleep(interval)
    return False


if __name__ == "__main__":
    print("ok" if guard() else "no TTS stream found")
