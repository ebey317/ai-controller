"""Regression: dictation emoji must carry exactly ONE skin tone, never two.

Bug (present since 2026-07-04, fixed 2026-12-16): _apply_skin_tone added the dark tone after every
hand emoji, but the maps already held pre-toned emoji, so the tone doubled and the extra modifier
rendered as a loose colored box. ptt_pynput is unsafe to import in tests (singleton lock, listener
threads), so the emoji code is pulled out of the module's syntax tree and run in a clean namespace.
"""
import ast
import re
from pathlib import Path

import pytest

PTT_SRC = Path(__file__).resolve().parent.parent / "scripts" / "ptt_pynput.py"
WANT_ASSIGN = {"_EMOJI_MAP", "_CASUAL_EMOJIS", "_SKIN_TONE", "_FITZPATRICK", "_TONEABLE_BASES"}
WANT_FUNC = {"_apply_skin_tone"}


@pytest.fixture(scope="module")
def ns():
    tree = ast.parse(PTT_SRC.read_text(encoding="utf-8"))
    keep = []
    for node in tree.body:  # keep source order: the maps are re-assigned after the function is defined
        if isinstance(node, ast.FunctionDef) and node.name in WANT_FUNC:
            keep.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in WANT_ASSIGN for t in node.targets
        ):
            keep.append(node)
    space = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(PTT_SRC), "exec"), space)
    return space


def _tones(text, ns):
    return sum(1 for ch in text if ch in ns["_FITZPATRICK"])


def test_no_entry_in_the_real_maps_has_two_tones_in_a_row(ns):
    entries = list(ns["_EMOJI_MAP"].values()) + list(ns["_CASUAL_EMOJIS"])
    assert entries, "emoji maps came back empty: the extraction is broken"
    bad = [e for e in entries if re.search("[\U0001f3fb-\U0001f3ff]{2}", e)]
    assert bad == []


@pytest.mark.parametrize(
    "given",
    ["\U0001f44b", "\U0001f44b\U0001f3ff", "\U0001f44d\U0001f3fb", "✌️", "✌\U0001f3ff️"],
)
def test_every_toneable_emoji_ends_with_exactly_one_tone(ns, given):
    out = ns["_apply_skin_tone"](given)
    assert _tones(out, ns) == 1


def test_an_input_with_two_tones_collapses_to_one(ns):
    assert ns["_apply_skin_tone"]("\U0001f44b\U0001f3ff\U0001f3ff") == "\U0001f44b\U0001f3ff"


def test_already_dark_emoji_is_unchanged(ns):
    assert ns["_apply_skin_tone"]("\U0001f44b\U0001f3ff") == "\U0001f44b\U0001f3ff"


def test_function_is_idempotent(ns):
    f = ns["_apply_skin_tone"]
    for e in ["\U0001f44b", "\U0001f919", "✌️", "\U0001f64f"]:
        assert f(f(e)) == f(e)


def test_variation_selector_stays_after_the_tone(ns):
    assert ns["_apply_skin_tone"]("✌️") == "✌\U0001f3ff️"


def test_faces_and_other_emoji_get_no_tone(ns):
    for e in ["\U0001f60a", "☕", "✨", "\U0001f525"]:
        assert ns["_apply_skin_tone"](e) == e
