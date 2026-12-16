"""Inline emoji for casual dictation: an emoji AFTER every matching word, with variety.

Pure module (no pynput, no threads, no network) so it is safe to import and test.
Words live in a plain JSON file Lijah can edit:  ~/.config/ai-controller/emoji_keywords.json
    {"settings": {"max_per_text": 0, "position": "before",       # 0 = no limit; position: before | after | mix
                  "replace_modes": ["casual", "bubbly", "bold", "big"]},   # modes where "replace" rules run
     "replace": [{"name": "...", "patterns": ["regex", ...], "emoji": ["🍦"]}],   # word -> emoji, WORD REMOVED
     "words": {"pizza": ["🍕", "😋", "🤤"], "gpu": ["🖥️", "🔥"]}}
Every emoji in the file goes through normalize_tone(): hand/person emoji always end up with exactly
ONE dark skin tone (a second tone renders as a loose colored box).
"""
from __future__ import annotations

import json
import random
import re
import shutil
from pathlib import Path
from typing import NamedTuple

DEFAULT_PATH = Path(__file__).resolve().with_name("emoji_keywords.default.json")
USER_PATH = Path.home() / ".config" / "ai-controller" / "emoji_keywords.json"

SKIN_TONE = "\U0001f3ff"  # Fitzpatrick type 6 (dark)
FITZPATRICK = {chr(c) for c in range(0x1F3FB, 0x1F400)}
TONEABLE = {
    "\U0001f44b", "✌", "\U0001f64c", "\U0001f919", "\U0001f64f",
    "\U0001f647", "\U0001f44d", "\U0001f44e", "\U0001f44c", "\U0001f937",
}
_EMOJI_START = re.compile(r"[←-⯿〰〽㊗㊙\U0001f000-\U0001faff]")


def normalize_tone(emoji: str) -> str:
    """Give every toneable base exactly one dark tone; leave everything else alone."""
    out, chars, i = [], list(emoji), 0
    while i < len(chars):
        ch = chars[i]
        if ch in TONEABLE:
            out.append(ch)
            j = i + 1
            while j < len(chars) and chars[j] in FITZPATRICK:  # swallow ALL existing tones (even doubled)
                j += 1
            out.append(SKIN_TONE)
            if j < len(chars) and chars[j] == "️":
                out.append("️")
                j += 1
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


class Config(NamedTuple):
    words: dict          # keyword -> [emoji, ...]
    max_per_text: int    # 0 = no limit
    position: str        # before | after | mix
    replace: list        # [(compiled_regex_list, [emoji, ...]), ...]
    replace_modes: tuple
    replace_emoji: frozenset = frozenset()   # emoji WE inserted for filtered words: never count as "already has an emoji"


DEFAULT_REPLACE_MODES = ("casual", "bubbly", "bold", "big")


def _rules(raw):
    rules = []
    for r in raw or []:
        try:
            rx = [re.compile(p, re.IGNORECASE) for p in r.get("patterns", [])]
            emo = [normalize_tone(e) for e in r.get("emoji", []) if e]
            if rx and emo:
                rules.append((rx, emo))
        except (re.error, AttributeError, TypeError):
            continue  # a bad rule never breaks dictation
    return rules


def load(user_path: Path = USER_PATH, default_path: Path = DEFAULT_PATH) -> Config:
    """Read the word list. First run copies the default file so Lijah has one of his own to edit.
    A broken file never breaks dictation: it falls back to the default, then to nothing."""
    try:
        if not user_path.exists() and default_path.exists():
            user_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(default_path, user_path)
    except OSError:
        pass
    for p in (user_path, default_path):
        try:
            data = json.loads(Path(p).read_text(encoding="utf-8"))
            words = {
                str(k).strip().lower(): [normalize_tone(e) for e in (v if isinstance(v, list) else [v]) if e]
                for k, v in data.get("words", {}).items()
                if str(k).strip()
            }
            words = {k: v for k, v in words.items() if v}
            st = data.get("settings", {})
            cap = max(int(st.get("max_per_text", 0) or 0), 0)
            pos = str(st.get("position", "before")).lower()
            modes = st.get("replace_modes", DEFAULT_REPLACE_MODES)
            rules = _rules(data.get("replace"))
            if words or rules:
                return Config(words, cap, pos if pos in ("before", "after", "mix") else "before",
                              rules, tuple(modes) if isinstance(modes, (list, tuple)) else DEFAULT_REPLACE_MODES,
                              frozenset(e for _, emo in rules for e in emo))
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return Config({}, 0, "before", [], DEFAULT_REPLACE_MODES, frozenset())


def replace_words(text: str, rules, rng=random):
    """Swap each filtered word (any spelling the patterns cover) for an emoji. The word is REMOVED.
    Returns (new_text, count)."""
    count = 0
    for patterns, emoji in rules:
        for rx in patterns:
            text, n = rx.subn(lambda m: rng.choice(emoji), text)
            count += n
    return text, count


_RX_CACHE: dict = {}


def _compile(words: dict):
    key = (id(words), len(words))
    hit = _RX_CACHE.get(key)
    if hit is not None:
        return hit
    keys = sorted(words, key=len, reverse=True)  # longest first: "thank you" beats "thank"
    alt = "|".join(re.escape(k).replace(r"\ ", r"\s+") for k in keys)
    rx = re.compile(rf"(?<![\w'])({alt})(?:s|es)?(?![\w'])", re.IGNORECASE)
    _RX_CACHE.clear()  # keep only the newest list
    _RX_CACHE[key] = rx
    return rx


def _is_emojiish(ch: str) -> bool:
    return bool(_EMOJI_START.match(ch)) or ch == "\ufe0f" or ch in FITZPATRICK


def add_inline(text: str, words: dict, rng=random, max_per_text: int = 0, position: str = "before",
               neutral=frozenset()):
    """Put one emoji next to each matching word: BEFORE it (default, reads as hand-written), AFTER it,
    or MIX (random per word). Returns (new_text, count). Varies the pick per match and never repeats
    the same emoji back to back. A word that already has an emoji touching it is left alone, except emoji in
    `neutral` (the ones we inserted for filtered words), which do not count."""
    if not text or not words:
        return text, 0
    rx = _compile(words)
    out, last_end, count, prev = [], 0, 0, None
    for m in rx.finditer(text):
        if max_per_text and count >= max_per_text:
            break
        head, tail = text[max(0, m.start() - 8):m.start()], text[m.end():m.end() + 8]
        for nz in neutral:
            head, tail = head.replace(nz, ""), tail.replace(nz, "")
        head, tail = head.rstrip(), tail.lstrip()
        if (head and _is_emojiish(head[-1])) or (tail and _is_emojiish(tail[0])):
            continue
        options = words[re.sub(r"\s+", " ", m.group(1).lower())]
        pool = [e for e in options if e != prev] or options
        pick = rng.choice(pool)
        side = position if position in ("before", "after") else rng.choice(("before", "after"))
        if side == "before":
            out.append(text[last_end:m.start()])
            out.append(pick + " ")
            out.append(text[m.start():m.end()])
        else:
            out.append(text[last_end:m.end()])
            out.append(" " + pick)
        last_end, prev, count = m.end(), pick, count + 1
    out.append(text[last_end:])
    return "".join(out), count
