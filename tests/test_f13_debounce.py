"""Key-repeat and dual listeners must not fire an agent take three times."""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import f13_debounce as debounce  # noqa: E402


def test_first_press_is_always_accepted():
    assert debounce.should_accept(1000.0, 0.0)


def test_40ms_repeats_are_refused_like_the_live_log():
    # Live: Ctrl+F13 at 18:30:40.271, .311 and .351 (three 40ms-apart lines).
    last = 1000.271
    assert debounce.should_accept(last, 0.0)
    assert not debounce.should_accept(1000.311, last)
    assert not debounce.should_accept(1000.351, last)


def test_a_real_separate_press_after_the_window_is_accepted():
    assert debounce.should_accept(1000.800, 1000.271)
    assert not debounce.should_accept(1000.700, 1000.271)


def test_clock_skew_refuses_rather_than_repeats():
    assert not debounce.should_accept(999.0, 1000.0)
