"""A trigger press must reach the mic, not be refused as its own repeat.

2026-12-19 live: after a restart every press logged "F13 PRESSED" and never
"Recording...": on_press stamps _last_f13_time, then start_recording's own
repeat check saw that stamp and returned. ptt_pynput is unsafe to import in
tests (singleton lock, listener threads), so start_recording is lifted out
and run against stand-ins; _mute_tts is the first thing it does past the
check, so reaching it means the press got through.
"""

import ast
import threading
import time
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "ptt_pynput.py"


class _ReachedMic(BaseException):
    pass


def _start_recording():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_recording"
    )

    def reached():
        raise _ReachedMic

    ns = {
        "time": time,
        "lock": threading.Lock(),
        "_processing_lock": threading.Lock(),
        "recording": False,
        "_DEBOUNCE_MS": 400,
        "_last_f13_time": time.time(),  # on_press just stamped this press
        "_mute_tts": reached,
    }
    exec(compile(ast.Module([fn], []), str(SOURCE), "exec"), ns)
    return ns["start_recording"]


def test_the_press_on_press_accepted_opens_the_mic():
    with pytest.raises(_ReachedMic):
        _start_recording()(accepted_by_press=True)


def test_an_unaccepted_call_inside_the_window_is_still_refused():
    assert _start_recording()() is None
