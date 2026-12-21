"""Floating legend lights what's pressed/held (Lijah 2026-12-20)."""

import pad_state as ps

EV_KEY, EV_ABS = 1, 3
# Codes from linux/input-event-codes.h (independent of pad_state's table).
BTN_SOUTH, BTN_NORTH, BTN_SELECT, ABS_Z, ABS_RZ, ABS_HAT0Y = 304, 307, 314, 2, 5, 17


def test_a_button_lights_while_held_and_goes_out_on_release():
    s = ps.PadState()
    assert s.handle(EV_KEY, BTN_SOUTH, 1) and ps.is_lit("A", s.held)
    assert not s.handle(EV_KEY, BTN_SOUTH, 2) and ps.is_lit("A", s.held)  # autorepeat: still held
    assert s.handle(EV_KEY, BTN_SOUTH, 0) and not ps.is_lit("A", s.held)


def test_x_and_view_buttons_use_the_legend_names():
    s = ps.PadState()
    s.handle(EV_KEY, BTN_NORTH, 1)
    s.handle(EV_KEY, BTN_SELECT, 1)
    assert ps.is_lit("X", s.held) and ps.is_lit("⧉", s.held)


def test_triggers_light_past_a_light_pull_not_on_a_brush():
    s = ps.PadState(trigger_max=1023)
    s.handle(EV_ABS, ABS_Z, 40)          # resting finger
    assert not ps.is_lit("LT", s.held)
    s.handle(EV_ABS, ABS_RZ, 900)        # RT pulled: talk
    assert ps.is_lit("RT", s.held) and not ps.is_lit("LT", s.held)
    s.handle(EV_ABS, ABS_RZ, 0)
    assert not ps.is_lit("RT", s.held)


def test_ctrl_plus_dpad_down_chord_lights_only_when_both_are_held():
    s = ps.PadState(trigger_max=1023)
    s.handle(EV_ABS, ABS_Z, 1023)        # LT held
    assert not ps.is_lit("LT+▼", s.held)
    s.handle(EV_ABS, ABS_HAT0Y, 1)       # D-pad down
    assert ps.is_lit("LT+▼", s.held) and ps.is_lit("D↕", s.held)
    s.handle(EV_ABS, ABS_HAT0Y, 0)
    assert not ps.is_lit("LT+▼", s.held)
