"""The keyboard must follow the screen size, not the one measured at start."""

from types import SimpleNamespace

import slide_keyboard as sk


class FakeKeyboard:
    WIDTH, HEIGHT, POP_OFFSET = 680, 276, 36
    _remeasure_screen = sk.SlideKeyboard._remeasure_screen

    def __init__(self, sw, sh, visible):
        self.sw, self.sh = sw, sh
        self.center_x = (sw - self.WIDTH) // 2
        self.center_y = (sh - self.HEIGHT) // 2
        self.hidden_y = self.center_y + self.POP_OFFSET
        self.visible_state = visible
        self._anim_id = None
        self.moves = []

    def move(self, x, y):
        self.moves.append((x, y))

    def set_opacity(self, value):
        self.opacity = value


def screen(w, h):
    return SimpleNamespace(get_width=lambda: w, get_height=lambda: h)


def on_screen(x, y, w, h):
    return 0 <= x and x + 680 <= w and 0 <= y and y + 276 <= h


def test_smaller_screen_brings_open_keyboard_back_into_view():
    kb = FakeKeyboard(3840, 2160, visible=True)
    kb._remeasure_screen(screen(1440, 900))
    assert on_screen(*kb.moves[-1], 1440, 900)
    assert kb.opacity == 1.0


def test_hidden_keyboard_stays_hidden_and_opens_on_screen():
    kb = FakeKeyboard(3840, 2160, visible=False)
    kb._remeasure_screen(screen(1440, 900))
    assert kb.opacity == 0.0
    assert on_screen(kb.center_x, kb.center_y, 1440, 900)


def test_unchanged_screen_keeps_dragged_position():
    kb = FakeKeyboard(1440, 900, visible=True)
    kb.center_x, kb.center_y = 12, 34
    kb._remeasure_screen(screen(1440, 900))
    assert (kb.center_x, kb.center_y, kb.moves) == (12, 34, [])
