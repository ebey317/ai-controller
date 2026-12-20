"""On/off switch for the slide keyboard's automatic pin-variant discovery.

When a pin is added, the keyboard hands its --help text to a local model
(Ollama) to look for alternate launch modes. That costs memory and time
for a feature that is often unused, so it gets its own button.
Default is OFF: nothing calls a model unless the user turns it on.
The setting is one word in a file so the keyboard and tests share it.
"""

from __future__ import annotations

import os

from ai_controller_paths import config_dir


def pref_path() -> str:
    return os.path.join(config_dir(), "ai_controller_pin_discovery")


def enabled() -> bool:
    try:
        with open(pref_path(), encoding="utf-8") as fh:
            return fh.read().strip().lower() == "on"
    except (OSError, ValueError):
        return False


def set_enabled(on: bool) -> None:
    os.makedirs(os.path.dirname(pref_path()), exist_ok=True)
    with open(pref_path(), "w", encoding="utf-8") as fh:
        fh.write("on" if on else "off")


def toggle() -> bool:
    """Flip the switch; returns the new state."""
    new = not enabled()
    set_enabled(new)
    return new


def label() -> str:
    return "AUTO-PIN ON" if enabled() else "AUTO-PIN OFF"
