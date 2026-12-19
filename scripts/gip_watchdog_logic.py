"""Decide when a repeating xone-gip wedge needs a deep (module reload) reset.

The wedge is kernel-side: it keeps logging `gip_send_audio_samples: get buffer
failed: -28` even with the controller card in input-only profile, and a
shallow PulseAudio profile cycle only holds it for about 13-25 minutes. The
old 900s escalation window was shorter than that recurrence, so a shallow
reset always looked "recent enough" and deep reset never ran.
"""

from __future__ import annotations

import sys

ESCALATE_WINDOW = 1800  # 30 minutes: covers the observed ~1500s recurrence


def should_escalate(last_shallow: float, now: float) -> bool:
    """True when a shallow reset ran recently and the wedge has come back."""
    return last_shallow > 0 and 0 <= (now - last_shallow) < ESCALATE_WINDOW


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "window":
        print(ESCALATE_WINDOW)
    elif len(sys.argv) > 3 and sys.argv[1] == "escalate":
        print("yes" if should_escalate(float(sys.argv[2]), float(sys.argv[3])) else "no")
