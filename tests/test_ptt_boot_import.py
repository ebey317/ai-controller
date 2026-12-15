"""At boot the X display can refuse the first connections; PTT must wait."""

import ast
import sys
import time
import types
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "ptt_pynput.py"


def _load():
    # Importing ptt_pynput takes a singleton lock and exits, so lift the function.
    tree = ast.parse(SOURCE.read_text())
    fn = next(n for n in tree.body if getattr(n, "name", "") == "_import_keyboard")
    scope = {"sys": sys, "time": time}
    exec(compile(ast.Module([fn], []), str(SOURCE), "exec"), scope)
    return scope["_import_keyboard"]


def test_waits_for_the_display(monkeypatch):
    calls = []

    class Flaky(types.ModuleType):
        def __getattr__(self, name):
            if name != "keyboard":
                raise AttributeError(name)
            calls.append(1)
            if len(calls) < 3:
                raise ImportError("Invalid MIT-MAGIC-COOKIE-1 key")
            return "ready"

    load = _load()
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "pynput":
            return Flaky("pynput")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    assert load(attempts=5, delay=0) == "ready"
    assert len(calls) == 3
