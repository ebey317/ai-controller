"""Keep the floating controller legend off the slide keyboard's keys.

The legend normally rides just under the mouse pointer. While the slide
keyboard is open the pointer is over the keys, so the legend landed on top of
them (Lijah, 2026-12-22: "the slide keyboard legend covering the keys").

slide_keyboard.py writes its on-screen box to RECT_FILE while it is open
("x y w h pid", one line) and removes it when it closes. The legend reads it
here and docks just above the keyboard instead, or just below it when there
is no room above.
"""

import os

RECT_FILE = "/tmp/slide_keyboard_rect"
GAP = 6  # pixels between the legend and the keyboard edge
EDGE = 4  # pixels kept clear of the screen edge


def keyboard_rect(path=RECT_FILE):
    """The open slide keyboard's (x, y, w, h), or None while it is closed.

    A keyboard that crashed leaves its file behind, so the owner pid must
    still be alive for the box to count.
    """
    try:
        with open(path, encoding="utf-8") as f:
            x, y, w, h, pid = (int(v) for v in f.read().split())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return x, y, w, h


def dock_position(kb, w, h, sw, sh):
    """Top-left (x, y) for a w x h legend beside keyboard box kb.

    Centered over the keyboard, just above it; just below it when the
    keyboard sits too close to the top of the screen. Always on screen.
    """
    kx, ky, kw, kh = kb
    px = max(0, min(kx + (kw - w) // 2, sw - w - EDGE))
    py = ky - h - GAP
    if py < 0:
        py = max(0, min(ky + kh + GAP, sh - h - EDGE))
    return px, py
