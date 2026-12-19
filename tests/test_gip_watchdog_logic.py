"""The repeating xone-gip wedge escalates to a deep reset when it returns."""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gip_watchdog_logic as watchdog  # noqa: E402


def test_window_covers_the_observed_recurrence():
    # Watchdog log: shallow resets at 19:25:44 and 19:50:47 (1503s apart).
    assert watchdog.ESCALATE_WINDOW >= 1503
    assert watchdog.should_escalate(1000, 1000 + 1503)


def test_no_escalation_without_a_recent_shallow_reset():
    assert not watchdog.should_escalate(0, 2000)
    assert not watchdog.should_escalate(1000, 1000 - 10)  # clock skew
    assert not watchdog.should_escalate(1000, 1000 + watchdog.ESCALATE_WINDOW)


def test_escalation_is_true_anywhere_inside_the_window():
    for gap in (1, 300, 900, 1500, watchdog.ESCALATE_WINDOW - 1):
        assert watchdog.should_escalate(1000, 1000 + gap)
