"""L+R: Ctrl seen on the controller's own device must make the take an agent take.

ptt_pynput is unsafe to import in a test process (singleton lock, listener
threads), so the listener is lifted out of the module and run on its own.
"""

import ast
import os
import struct
import time
import types
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "ptt_pynput.py"


class _Stop(BaseException):
    pass


def test_ctrl_then_f13_on_controller_device(tmp_path):
    # Linux input_event records: EV_KEY, KEY_LEFTCTRL (29) down, KEY_F13 (183) down.
    device = tmp_path / "event"
    device.write_bytes(
        struct.pack("llHHi", 0, 0, 1, 29, 1) + struct.pack("llHHi", 0, 0, 1, 183, 1)
    )
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    listener = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_run_evdev_listener"
    )
    seen = []

    def press(_key):
        seen.append(ns["_ctrl_held"])
        raise _Stop

    quiet = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)
    ns = {
        "os": os,
        "time": time,
        "log": quiet,
        "_ctrl_held": False,
        "_make_fake_key": lambda: None,
        "_find_antimicrox_keyboard": lambda: types.SimpleNamespace(
            path=str(device), name="fake"
        ),
        "on_press": press,
        "on_release": lambda _key: None,
    }
    exec(compile(ast.Module([listener], []), str(SOURCE), "exec"), ns)
    with pytest.raises(_Stop):
        ns["_run_evdev_listener"]()
    assert seen == [True]
