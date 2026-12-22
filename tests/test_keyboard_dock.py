"""The floating legend must never sit on the open slide keyboard's keys.

Oracle: plain rectangle geometry. Sizes are the real ones measured on
Madam-Mary 2026-12-22 (xdotool): screen 1440x900, keyboard 644x302,
legend 669x48.
"""

import os

import keyboard_dock as kd

SCREEN = (1440, 900)
LEGEND = (669, 48)


def overlaps(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def place(kb):
    w, h = LEGEND
    x, y = kd.dock_position(kb, w, h, *SCREEN)
    return (x, y, w, h)


def on_screen(r):
    x, y, w, h = r
    return x >= 0 and y >= 0 and x + w <= SCREEN[0] and y + h <= SCREEN[1]


def test_room_above_docks_just_above_the_keys():
    kb = (380, 68, 644, 302)  # where it actually opened today
    legend = place(kb)
    assert not overlaps(legend, kb)
    assert on_screen(legend)
    assert legend[1] + legend[3] <= kb[1]  # above, not below


def test_keyboard_at_the_very_top_docks_below():
    kb = (380, 0, 644, 302)
    legend = place(kb)
    assert not overlaps(legend, kb)
    assert on_screen(legend)
    assert legend[1] >= kb[1] + kb[3]


def test_keyboard_dragged_to_a_corner_keeps_legend_on_screen():
    for kb in [(0, 20, 644, 302), (1440 - 644, 20, 644, 302),
               (0, 900 - 302, 644, 302), (1440 - 644, 900 - 302, 644, 302)]:
        legend = place(kb)
        assert on_screen(legend), kb
        assert not overlaps(legend, kb), kb


def test_rect_file_from_a_live_keyboard_counts(tmp_path):
    f = tmp_path / "rect"
    f.write_text(f"380 68 644 302 {os.getpid()}\n")
    assert kd.keyboard_rect(str(f)) == (380, 68, 644, 302)


def test_closed_or_crashed_keyboard_means_follow_the_pointer(tmp_path):
    assert kd.keyboard_rect(str(tmp_path / "missing")) is None
    dead = tmp_path / "dead"
    dead.write_text("380 68 644 302 999999999\n")  # no such pid
    assert kd.keyboard_rect(str(dead)) is None
    junk = tmp_path / "junk"
    junk.write_text("half-written")
    assert kd.keyboard_rect(str(junk)) is None
