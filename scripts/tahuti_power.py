"""Command line for the keyboard's Tahuti on/off button.

    tahuti_power.py status | on | off | toggle

Prints the new state ("on" or "off"). All logic lives in tahuti_agent_pane so
the voice runner and this button can never disagree.
"""

from __future__ import annotations

import sys

import tahuti_agent_pane as pane


def main(argv: list[str]) -> int:
    action = argv[0] if argv else "status"
    if action not in ("status", "on", "off", "toggle"):
        print("usage: tahuti_power.py status|on|off|toggle", file=sys.stderr)
        return 2
    try:
        if action == "on" or (action == "toggle" and not pane.powered_on()):
            pane.set_power(True)
        elif action == "off" or action == "toggle":
            pane.set_power(False)
    except Exception as exc:  # starting can fail (no Master AI, no tmux)
        print(f"error: {exc}", file=sys.stderr)
        print("on" if pane.powered_on() else "off")
        return 1
    print("on" if pane.powered_on() else "off")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
