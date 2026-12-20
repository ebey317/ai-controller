"""Right trigger alone must not become an L+R agent take after Ctrl sticks.

2026-12-19 live log: after a Ctrl+Shift+V paste, every right-trigger press
logged "Ctrl+F13 PRESSED - agent take" for about three minutes.
Key codes come from linux/input-event-codes.h (KEY_LEFTCTRL 29,
KEY_RIGHTCTRL 97) and X11 evdev keycodes (code + 8: 37, 105).
"""

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ctrl_state as cs  # noqa: E402


def keymap_with(*keycodes):
    bitmap = [0] * 32
    for k in keycodes:
        bitmap[k // 8] |= 1 << (k % 8)
    return bitmap


def test_a_stuck_flag_is_overruled_when_nothing_is_held():
    assert cs.ctrl_down([], keymap_with(), remembered=True) is False


def test_left_trigger_ctrl_on_the_controller_counts():
    assert cs.ctrl_down([29], keymap_with(), remembered=False) is True
    assert cs.ctrl_down([97, 183], None, remembered=False) is True


def test_keyboard_ctrl_seen_by_x_counts():
    assert cs.ctrl_down([], keymap_with(37), remembered=False) is True
    assert cs.ctrl_down(None, keymap_with(105), remembered=False) is True


def test_other_keys_down_are_not_ctrl():
    assert cs.ctrl_down([42, 183], keymap_with(50, 191), remembered=True) is False


def test_with_no_device_readable_the_old_flag_is_the_only_evidence():
    assert cs.ctrl_down(None, None, remembered=True) is True
    assert cs.ctrl_down(None, None, remembered=False) is False


def test_live_reads_the_device_and_closes_it():
    closed = []
    dev = types.SimpleNamespace(active_keys=lambda: [], close=lambda: closed.append(1))
    assert cs.live_ctrl_down(lambda: dev, remembered=True, read_x=lambda: None) is False
    assert closed == [1]


def test_live_survives_a_device_that_errors():
    def boom():
        raise OSError("ENODEV")

    assert cs.live_ctrl_down(boom, remembered=False, read_x=lambda: keymap_with(37)) is True
