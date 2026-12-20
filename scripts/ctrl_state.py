"""Is Ctrl down right now? Asked of the devices, not remembered.

2026-12-19, Lijah: "tahuti is coming on with only r trigger". The listener
kept a Ctrl flag that a Ctrl press set and a Ctrl release cleared. One missed
release (in the log, right after a long dictation was pasted with
Ctrl+Shift+V) left it stuck on, and every right-trigger press after that was
treated as L+R, an agent take. Both the controller's own keyboard device and
the X server can say which keys are down at this moment, so ask them.
"""

from __future__ import annotations

from typing import Callable, Iterable, Optional

EVDEV_CTRL = (29, 97)  # Linux input codes KEY_LEFTCTRL, KEY_RIGHTCTRL
X_CTRL = (37, 105)  # X11 keycodes for Control_L, Control_R (evdev + 8)


def ctrl_down(
    controller_keys: Optional[Iterable[int]],
    x_keymap: Optional[Iterable[int]],
    remembered: bool,
) -> bool:
    """controller_keys: key codes held on the controller's keyboard device,
    or None if it could not be read. x_keymap: the X server's 32-byte key
    bitmap, or None. remembered: the old flag, used only when neither device
    can be read."""
    if controller_keys is None and x_keymap is None:
        return bool(remembered)
    if controller_keys is not None and any(c in EVDEV_CTRL for c in controller_keys):
        return True
    if x_keymap is not None:
        bitmap = list(x_keymap)
        return any(bitmap[k // 8] >> (k % 8) & 1 for k in X_CTRL)
    return False


def read_controller_keys(find_device: Callable[[], object]) -> Optional[list]:
    try:
        dev = find_device()
        if dev is None:
            return None
        try:
            return list(dev.active_keys())
        finally:
            dev.close()
    except Exception:
        return None


def read_x_keymap() -> Optional[list]:
    try:
        from Xlib import display

        d = display.Display()
        try:
            return list(d.query_keymap())
        finally:
            d.close()
    except Exception:
        return None


def live_ctrl_down(
    find_device: Callable[[], object],
    remembered: bool,
    read_x: Callable[[], Optional[list]] = read_x_keymap,
) -> bool:
    return ctrl_down(read_controller_keys(find_device), read_x(), remembered)
