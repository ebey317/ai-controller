"""One physical F13 hold produces many key events; only the first counts."""

from __future__ import annotations

DEFAULT_DEBOUNCE_MS = 500


def should_accept(now: float, last: float, window_ms: float = DEFAULT_DEBOUNCE_MS) -> bool:
    """True only when enough time has passed since the last accepted press."""
    if now <= 0 or last <= 0:
        return True  # no accepted press yet
    return (now - last) * 1000 >= window_ms
