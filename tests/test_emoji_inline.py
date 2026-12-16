"""Casual-mode inline emoji: an emoji next to EVERY matching word, varied, one skin tone max."""
import json
import random
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import emoji_inline as ei  # noqa: E402

WORDS = {"pizza": ["🍕", "😋", "🤤"], "gpu": ["🖥️", "🔥"], "thank you": ["🙏🏿"], "thank": ["💐"],
         "tens": ["🔟"], "hello": ["👋🏿"], "world": ["🌍", "🌎"]}


def run(text, position="before", cap=0, seed=1, words=WORDS):
    return ei.add_inline(text, words, random.Random(seed), cap, position)


def test_before_puts_the_emoji_directly_in_front_of_each_match():
    out, n = run("i love pizza and the gpu", "before")
    assert n == 2
    assert re.search(r"[🍕😋🤤] pizza", out) and re.search(r"[🖥🔥]️? gpu", out)


def test_after_puts_it_behind_the_word_and_before_punctuation():
    out, _ = run("pizza, gpu.", "after")
    assert re.search(r"pizza [🍕😋🤤],", out) and re.search(r"gpu [🖥🔥]️?\.", out)


def test_before_keeps_punctuation_where_it_was():
    out, _ = run("hello, world.", "before")
    assert ", " in out and out.rstrip().endswith("world.")


def test_every_match_gets_one_when_there_is_no_cap():
    _, n = run("pizza pizza gpu world hello tens", cap=0)
    assert n == 6


def test_cap_limits_the_count():
    _, n = run("pizza pizza gpu world hello tens", cap=2)
    assert n == 2


def test_mix_uses_both_sides():
    out, _ = run(" ".join(["pizza"] * 40), "mix", seed=7)
    assert re.search(r"[🍕😋🤤] pizza", out) and re.search(r"pizza [🍕😋🤤]", out)


def test_never_the_same_emoji_twice_in_a_row():
    for seed in range(30):
        out, _ = run("pizza pizza pizza pizza pizza pizza", seed=seed)
        picks = re.findall(r"[🍕😋🤤]", out)
        assert all(a != b for a, b in zip(picks, picks[1:]))


def test_longest_phrase_wins():
    out, n = run("thank you so much", "after")
    assert n == 1 and "🙏🏿" in out and "💐" not in out


def test_whole_words_only():
    for text in ("tensor flow", "gpuz", "pizzeria", "worldwide"):
        assert run(text) == (text, 0), text


def test_plurals_match():
    out, n = run("two pizzas", "after")
    assert n == 1 and out.startswith("two pizzas ")


def test_case_is_preserved_and_matching_ignores_case():
    out, n = run("Pizza GPU", "after")
    assert n == 2 and "Pizza " in out and "GPU " in out


def test_a_word_that_already_has_an_emoji_is_left_alone():
    assert run("pizza 🍕 now")[1] == 0
    assert run("🔥 gpu now")[1] == 0
    assert run("gpu🔥 now")[1] == 0


def test_no_match_or_empty_returns_the_text_untouched():
    assert run("nothing to see") == ("nothing to see", 0)
    assert run("") == ("", 0)
    assert ei.add_inline("pizza", {}, random, 0, "before") == ("pizza", 0)


def test_hand_emoji_never_carry_two_tones():
    out, _ = run("hello hello hello thank you", "mix", seed=3)
    assert not re.search("[\U0001f3fb-\U0001f3ff]{2}", out)


@pytest.mark.parametrize("given", ["\U0001f44b", "\U0001f44b\U0001f3ff", "\U0001f44d\U0001f3fb", "✌️"])
def test_normalize_tone_gives_exactly_one_tone_and_is_idempotent(given):
    once = ei.normalize_tone(given)
    assert sum(ch in ei.FITZPATRICK for ch in once) == 1
    assert ei.normalize_tone(once) == once


def test_default_word_file_is_healthy():
    cfg = ei.load(Path("/nonexistent/x.json"), ei.DEFAULT_PATH)
    words, cap, pos = cfg.words, cfg.max_per_text, cfg.position
    assert len(words) >= 3000 and cap == 0 and pos == "before"
    for k, opts in words.items():
        assert all(not re.search("[\U0001f3fb-\U0001f3ff]{2}", e) for e in opts), k
    assert {"pizza", "gpu", "tens", "world"} <= set(words)


def test_first_run_copies_the_default_so_lijah_has_a_file_to_edit(tmp_path):
    user = tmp_path / "cfg" / "emoji_keywords.json"
    ei.load(user, ei.DEFAULT_PATH)
    assert user.exists() and json.loads(user.read_text(encoding="utf-8"))["words"]


def test_edits_in_the_users_file_win(tmp_path):
    user = tmp_path / "u.json"
    user.write_text(json.dumps({"settings": {"max_per_text": 3, "position": "after"},
                                "words": {"taco": ["🌮"]}}), encoding="utf-8")
    cfg = ei.load(user, ei.DEFAULT_PATH)
    assert cfg.words == {"taco": ["🌮"]} and cfg.max_per_text == 3 and cfg.position == "after"


def test_a_broken_user_file_falls_back_to_the_default_not_a_crash(tmp_path):
    user = tmp_path / "u.json"
    user.write_text("{ not json", encoding="utf-8")
    assert "pizza" in ei.load(user, ei.DEFAULT_PATH).words


def test_unknown_position_falls_back_to_before(tmp_path):
    user = tmp_path / "u.json"
    user.write_text(json.dumps({"settings": {"position": "sideways"}, "words": {"a": ["🅰️"]}}), encoding="utf-8")
    assert ei.load(user, ei.DEFAULT_PATH).position == "before"


def test_edited_hand_emoji_in_the_users_file_is_normalized(tmp_path):
    user = tmp_path / "u.json"
    user.write_text(json.dumps({"words": {"yo": ["\U0001f44b\U0001f3ff\U0001f3ff", "\U0001f44b"]}}), encoding="utf-8")
    opts = ei.load(user, ei.DEFAULT_PATH).words["yo"]
    assert all(sum(c in ei.FITZPATRICK for c in e) == 1 for e in opts)


# ---- big word list ----------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def default_cfg():
    return ei.load(Path("/nonexistent/x.json"), ei.DEFAULT_PATH)


def test_default_list_is_big_and_varied(default_cfg):
    distinct = {e for opts in default_cfg.words.values() for e in opts}
    assert len(default_cfg.words) >= 3000 and len(distinct) >= 1000


def test_lijahs_words_are_covered(default_cfg):
    for w in ("pizza", "gpu", "tens", "world", "circuit", "computer", "lawyer"):
        assert w in default_cfg.words, w
    assert "🔌" in default_cfg.words["circuit"] or "🖥️" in default_cfg.words["circuit"]


def test_text_style_symbols_carry_the_color_marker_and_color_emoji_do_not(default_cfg):
    # Symbols that default to black-and-white text need U+FE0F to draw in color ...
    needs = {0x2602, 0x2764, 0x2696, 0x2328, 0x1F5A5, 0x1F327, 0x26C8, 0x2699, 0x2601, 0x1F3DE}
    # ... while emoji that are already color must NOT carry it (some terminals draw a stray box for it).
    must_not = {0x1F924, 0x1F4AF, 0x1F680, 0x1F355, 0x1F525, 0x1F977, 0x1F366}
    for w, opts in default_cfg.words.items():
        for e in opts:
            base = ord(e[0])
            if base in needs and len(e) == 1:
                raise AssertionError(f"{w}: {e!r} is a text-style symbol without U+FE0F")
            if base in must_not and "\ufe0f" in e:
                raise AssertionError(f"{w}: {e!r} wrongly carries U+FE0F")


def test_a_whole_paragraph_with_the_full_list_is_fast(default_cfg):
    import time
    text = ("i want pizza for the gpu launch in the world with some coffee and a computer circuit " * 20)
    ei.add_inline(text, default_cfg.words, random.Random(1), 0, "before")  # first call compiles
    t0 = time.perf_counter()
    for _ in range(20):
        ei.add_inline(text, default_cfg.words, random.Random(1), 0, "before")
    assert (time.perf_counter() - t0) / 20 < 0.25


# ---- filtered words: replaced by an emoji, the WORD IS REMOVED ---------------------------------------------
# The words are assembled from fragments so this file never spells them out.
N = "n"
NWORD = [N + "i" + "gg" + s for s in ("er", "ers", "a", "as", "az", "ah", "a's", "uh", "et")] + [N + "1" + "gga"]
NOT_NWORD = ["niger", "nigeria", "snigger", "nigel", "bigger", "trigger", "tigger", "digger", "ninja"]
SWORD = ["sh" + "it", "sh" + "its", "sh" + "itty", "sh" + "iit", "SH" + "IT", "sh" + "itting"]
BULL = ["bull" + "sh" + "it", "bull sh" + "it", "bull-sh" + "it", "BULL" + "SH" + "IT", "bull" + "sh" + "itter"]
NOT_SWORD = ["shiitake", "shifty", "shirt", "shitake", "ship", "shot", "shut", "shine"]


def _apply(text, cfg):
    return ei.replace_words(text, cfg.replace, random.Random(1))


@pytest.mark.parametrize("word", NWORD)
def test_n_word_variants_become_a_ninja_and_the_word_is_gone(default_cfg, word):
    for sentence in (f"hey {word} what up", f"{word}.", f"what {word.upper()}, no", f"{word.capitalize()} please"):
        out, n = _apply(sentence, default_cfg)
        assert n == 1 and "🥷" in out
        assert word.lower() not in out.lower() and word.upper() not in out


@pytest.mark.parametrize("word", NOT_NWORD)
def test_lookalike_words_are_not_touched(default_cfg, word):
    assert _apply(f"say {word} now", default_cfg) == (f"say {word} now", 0)


@pytest.mark.parametrize("word", SWORD)
def test_s_word_variants_become_smiling_poo_and_the_word_is_gone(default_cfg, word):
    out, n = _apply(f"oh {word} again", default_cfg)
    assert n == 1 and "💩" in out and "🐂" not in out and word.lower() not in out.lower()


@pytest.mark.parametrize("word", BULL)
def test_bull_variants_become_bull_plus_poo_once(default_cfg, word):
    out, n = _apply(f"that is {word} man", default_cfg)
    assert n == 1 and out == "that is 🐂💩 man", out


@pytest.mark.parametrize("word", NOT_SWORD)
def test_s_word_lookalikes_are_not_touched(default_cfg, word):
    assert _apply(f"a {word} here", default_cfg) == (f"a {word} here", 0)


def test_several_filtered_words_in_one_sentence(default_cfg):
    s = f"{NWORD[0]} {SWORD[0]} {NWORD[2]} and {BULL[0]}"
    out, n = _apply(s, default_cfg)
    assert n == 4 and out.count("🥷") == 2 and out.count("💩") == 2 and out.count("🐂💩") == 1
    assert not re.search("[a-z]{4,}", out.replace("and", ""))


def test_replace_modes_cover_casual_not_pro(default_cfg):
    assert "casual" in default_cfg.replace_modes and "pro" not in default_cfg.replace_modes


def test_users_own_replace_rule_works_and_a_bad_rule_is_skipped(tmp_path):
    user = tmp_path / "u.json"
    user.write_text(json.dumps({"replace": [{"patterns": ["(unclosed"], "emoji": ["💥"]},
                                            {"patterns": [r"\bdarn\b"], "emoji": ["🙈"]}],
                                "words": {"a": ["🅰️"]}}), encoding="utf-8")
    cfg = ei.load(user, ei.DEFAULT_PATH)
    assert ei.replace_words("well darn it", cfg.replace)[0] == "well 🙈 it"


def test_full_pipeline_replace_then_inline(default_cfg):
    s = f"this {SWORD[0]} gpu is {NWORD[1]} fast"
    out, _ = _apply(s, default_cfg)
    out, n = ei.add_inline(out.lower(), default_cfg.words, random.Random(2), 0, "before", default_cfg.replace_emoji)
    assert "💩" in out and "🥷" in out and "gpu" in out and n >= 2
    assert SWORD[0] not in out and NWORD[1] not in out


def test_emoji_we_inserted_do_not_block_the_next_word(default_cfg):
    out, n = ei.add_inline("💩 gpu 🥷 pizza", default_cfg.words, random.Random(1), 0, "before", default_cfg.replace_emoji)
    assert n == 2
    out2, n2 = ei.add_inline("🎉 gpu", default_cfg.words, random.Random(1), 0, "before", default_cfg.replace_emoji)
    assert n2 == 0  # an emoji the speaker already placed still blocks it


# ---- technical / literal meanings: the word goes, the emoji shows what the thing literally is -------------
def _mk(*parts):
    return "".join(parts)  # assembled from fragments so this file never spells the slurs out


DOG = ["b" + "itch", "b" + "itches", "b" + "itchy", "b" + "itching", "B" + "ITCH"]
NOT_DOG = ["bit", "bitten", "bitcoin", "biting", "glitch", "pitch", "switch", "bench", "beach", "batch", "birch"]
DIKE = ["d" + "yke", "d" + "ike", "d" + "ykes", "d" + "ikes", "D" + "YKE"]
NOT_DIKE = ["bike", "like", "hike", "dime", "dire", "dyer", "dykeman", "pike", "mike"]
STUD = ["st" + "ud", "st" + "uds", "ST" + "UD"]
NOT_STUD = ["student", "studio", "stuff", "studded", "study", "stub", "stun", "stu", "stood"]
FAGOT = ["fa" + "ggot", "fa" + "ggots", "fa" + "got", "fa" + "gots", "fa" + "ggit"]
NOT_FAGOT = ["fagin", "fagus", "faggy", "figot", "forgot", "faint", "fact", "fast"]
FAG = ["f" + "ag", "f" + "ags"]
NOT_FAG = ["fog", "flag", "fig", "fan", "fame", "fair", "fact"]


@pytest.mark.parametrize("words,emoji", [(DOG, "🐕🐩"), (DIKE, "🌊💧🏞️"), (STUD, "🪵📏🪚"),
                                         (FAGOT, "🪵🚬"), (FAG, "🚬")])
def test_literal_meaning_words_become_their_emoji_and_the_word_is_gone(default_cfg, words, emoji):
    for w in words:
        for s in (f"that {w} is here", f"{w}.", f"{w.capitalize()}, yes"):
            out, n = _apply(s, default_cfg)
            assert n == 1, (s, out)
            assert any(e in out for e in re.findall(r"[^\ufe0f]\ufe0f?", emoji)), (s, out)
            assert w.lower() not in out.lower(), (s, out)


@pytest.mark.parametrize("w", NOT_DOG + NOT_DIKE + NOT_STUD + NOT_FAGOT + NOT_FAG)
def test_everyday_lookalikes_are_not_replaced(default_cfg, w):
    s = f"i said {w} today"
    assert _apply(s, default_cfg) == (s, 0), w


def test_every_literal_meaning_emoji_is_in_the_default_rules(default_cfg):
    joined = "".join(default_cfg.replace_emoji)
    for e in "🐕🐩🌊💧🪵📏🪚🚬🥷💩🐂":
        assert e in joined, e


def test_filter_runs_in_every_style_mode_and_no_filtered_letters_survive():
    """Styled modes (cursive, bold, big) must not leak the word: filter runs before styling."""
    import ast
    src = Path(__file__).resolve().parents[1].joinpath("scripts/ptt_pynput.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_transform_text")
    body = ast.get_source_segment(src, fn)
    assert body.index("_apply_replacements") < body.index('mode == "casual"') < body.index('mode == "bubbly"')
    cfg = ei.load(Path("/nonexistent/x.json"), ei.DEFAULT_PATH)
    for m in ("casual", "bubbly", "bold", "big"):
        assert m in cfg.replace_modes


# ---- the rest of the profanity (words assembled from fragments) ---------------------------------------------
def _w(*p):
    return "".join(p)


MORE = {
    "🤬": [_w("f", "uck"), _w("f", "ucking"), _w("f", "ucked"), _w("f", "ucker"), _w("mother", "f", "ucker"),
           _w("mother-f", "ucker"), _w("MOTHER", "F", "UCKER"), _w("god", "damn"), _w("da", "mn"), _w("da", "mned")],
    "🙊": [_w("c", "unt"), _w("c", "unts"), _w("wh", "ore"), _w("sl", "ut"), _w("tw", "at")],
    "🍪": [_w("crack", "er"), _w("crack", "ers")],
    "🫏": [_w("as", "s"), _w("as", "shole"), _w("as", "s-hole"), _w("as", "ses")],
    "🐓": [_w("co", "ck"), _w("co", "cks")],
    "🐱": [_w("pu", "ssy"), _w("pu", "ssies")],
    "🕵️": [_w("di", "ck")],
    "🌵": [_w("pri", "ck"), _w("pri", "cks")],
    "💦": [_w("pi", "ss"), _w("pi", "ssed")],
    "💩": [_w("cr", "ap"), _w("cr", "appy")],
    "🔥": [_w("he", "ll")],
    "🌱": [_w("h", "oe"), _w("h", "oes")],
}
SAFE = ["class", "classic", "assess", "assist", "assume", "grass", "pass", "mass", "bass", "glass", "assets",
        "hello", "shell", "helmet", "cockpit", "peacock", "hancock", "firecracker", "nutcracker", "crackerjack",
        "scunthorpe", "document", "damnation", "cuntry", "dickens", "pricker", "pissarro", "crapshoot",
        "hoeing", "shoe", "shoes", "horseshoe", "hope", "hoedown", "slave", "slaves", "enslaved", "master", "mother", "motherboard", "fuchsia", "luck", "duck", "truck", "puss"]


@pytest.mark.parametrize("emoji,words", list(MORE.items()))
def test_each_profanity_becomes_its_emoji_and_the_word_is_gone(default_cfg, emoji, words):
    for w in words:
        out, n = _apply(f"oh {w} again", default_cfg)
        assert n == 1 and emoji in out, (w, out)
        assert w.lower() not in out.lower(), (w, out)


@pytest.mark.parametrize("w", SAFE)
def test_innocent_look_alikes_and_the_word_slave_are_left_alone(default_cfg, w):
    s = f"the {w} is here"
    assert _apply(s, default_cfg) == (s, 0), w


def test_motherfucker_is_one_replacement_not_two(default_cfg):
    out, n = _apply(_w("that mother", "f", "ucker", " is gone"), default_cfg)
    assert (out, n) == ("that 🤬 is gone", 1)
