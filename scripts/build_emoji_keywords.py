#!/usr/bin/env python3
"""Rebuild emoji_keywords.default.json from the Unicode CLDR English annotations (en.xml).

    python3 -I build_emoji_keywords.py /path/to/en.xml /path/to/emoji-variation-sequences.txt

Source: https://github.com/unicode-org/cldr/blob/main/common/annotations/en.xml (Unicode License v3,
attribution: "Copyright © 1991-2026 Unicode, Inc."). Stdlib only. Reads data, never executes it.

Keeps Lijah's hand-picked words FIRST (CURATED + the old map already in the default file), then adds the
Unicode keywords, dropping words so common that every sentence would light up (STOP) or that point at
too many emoji to mean anything (MAX_EMOJI_PER_WORD).
"""
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "emoji_keywords.default.json"
MAX_EMOJI_PER_WORD = 8     # a word that matches more emoji than this is too vague to mean one thing
MAX_OPTIONS = 6            # options kept per word
FITZ = {chr(c) for c in range(0x1F3FB, 0x1F400)}

STOP = set("""
the and for are but not you all any can had her was one our out day get has him his how man new now old see two way who
boy did its let put say she too use that with have this will your from they know want been good much some time very when
come here just like long make many more only over such take than them well were what back call came each even find give
hand high keep last life look made most move must name need next part play said same seem show side tell turn upon used
went work year also away because before being below between both bring cause could does done down during else every first
found great group half hard head help home house into just kind large later learn leave left light line little live
might mind miss never number often once open order other people place point right round should small still sure thing
think those three through today under until upon using where which while whole world would write young about after again
against almost along already always among another around ask asked away became become began behind best better big
body book both bring built call called case change child children city close come coming common course create cut dark
different doing door early earth easy end enough ever example eye face fact fall family far fast feel feet few fire
follow food form free front full gave general girl given going gone got government ground grow happen head hear heard
held hold idea important include inside instead kept kid known lady land large late lead less let letter level lie
lift list lot love low main man matter mean meet member mile morning mother mouth move near nothing number off oil
person picture plan power present press problem program public pull question quick quite rather reach read ready real
reason record red rest result room run second sense set several short shown simple since sir sit size sleep
sometimes soon sound special stand start state stay stop story strong student study system table taken talk team
tell ten test thank their then there these thing thought thus together took top toward town tree try type unit
upon use usually various view voice wait walk war watch water week white within without woman women word words
wrong yes yet zero one two three four five six seven eight nine ten symbol sign mark button square circle
sound speaker face hand person people man woman boy girl animal object other flag symbol arrow
""".split())

# Hand-picked words. Always first. Tech words get circuit/chip style emoji. (The older hand-made map is read from
# the existing default file so nothing Lijah already had is lost.)
CURATED = {
    "gpu": ["🖥️", "🔌", "⚡", "🧠", "💻"], "cpu": ["🧠", "🔌", "⚡"], "ram": ["🧠", "💾"], "chip": ["🔌", "🖥️"],
    "circuit": ["🔌", "🖥️"], "circuits": ["🔌", "🖥️"], "computer": ["💻", "🖥️", "⌨️"], "laptop": ["💻"],
    "keyboard": ["⌨️"], "server": ["🖥️", "☁️", "🔌"], "code": ["💻", "⌨️", "🧑‍💻"], "coding": ["💻", "⌨️"],
    "programming": ["💻", "⌨️"], "developer": ["🧑‍💻", "💻"], "software": ["💻", "💾"], "hardware": ["🔌", "🖥️"],
    "bug": ["🐛", "🪲"], "debug": ["🐛", "🔍"], "python": ["🐍"], "linux": ["🐧"], "terminal": ["💻", "⌨️"],
    "pizza": ["🍕", "😋", "🤤"], "tens": ["🔟", "💯"], "world": ["🌍", "🌎", "🌏"], "coffee": ["☕", "🫘"],
    "ai": ["🤖", "🧠"], "model": ["🤖", "🧠"], "data": ["📊", "💾"], "money": ["💰", "💸", "🤑"],
    "law": ["⚖️"], "legal": ["⚖️"], "lawyer": ["⚖️", "👔"], "court": ["⚖️", "🏛️"], "judge": ["⚖️", "🏛️"],
    "justice": ["⚖️"], "rights": ["⚖️", "✊🏿"], "evict": ["🏠", "📄"], "eviction": ["🏠", "📄"], "rent": ["🏠", "💸"],
    "launch": ["🚀"], "ship": ["🚢", "🚀"], "deploy": ["🚀"], "fire": ["🔥", "💥"], "fast": ["⚡", "🏎️"],
}


SETTINGS = {"max_per_text": 0, "position": "before", "replace_modes": ["casual", "bubbly", "bold", "big"],
            "_note": "max_per_text 0 = an emoji for EVERY matching word. position: before | after | mix. "
                     "replace_modes = modes where the 'replace' rules run (pro stays raw)."}
# Words that are replaced by an emoji and REMOVED from the text. Written as patterns so spelling variations
# are covered; look-alike words (the country, "snigger", "shiitake"...) are protected by the tests.
REPLACE = [
    {"name": "n-word, any spelling -> ninja (word removed)",
     "patterns": [r"\bn+[i1!y]+g{2,}(?:[aeu]+r?h?|et)?(?:'?[sz])*\b"], "emoji": ["🥷"]},
    {"name": "bullshit -> bull + smiling poo (word removed); listed BEFORE the plain s-word rule",
     "patterns": [r"\bbull[\s-]?sh[i1!]+t(?:s|ty|ting|ted|ter|ters)?\b"], "emoji": ["🐂💩"]},
    {"name": "s-word -> smiling poo (word removed)",
     "patterns": [r"\bsh[i1!]+t(?:s|ty|ting|ted|head|heads|show)?\b"], "emoji": ["💩"]},
    # Technical / literal meanings (Lijah, 2026-12-16): the word is removed, the emoji shows what it literally is.
    {"name": "female dog",
     "patterns": [r"\bb[i1!]tch(?:es|y|ing|ed)?\b"], "emoji": ["🐕", "🐩"]},
    {"name": "dike/dyke: a ditch or embankment holding water",
     "patterns": [r"\bd[iy]kes?\b"], "emoji": ["🌊", "💧", "🏞️"]},
    {"name": "stud: a two-by-four in a wall frame",
     "patterns": [r"\bstuds?\b"], "emoji": ["🪵", "📏", "🪚"]},
    {"name": "fagot/faggot: a bundle of sticks (and, in British use, a cigarette)",
     "patterns": [r"\bf[a@]gg?[o0i]ts?\b"], "emoji": ["🪵", "🚬"]},
    {"name": "fag: a cigarette",
     "patterns": [r"\bfags?\b"], "emoji": ["🚬"]},
    # Other profanity (2026-12-16). Literal meaning where the word has one, else a neutral emoji.
    # "slave" is deliberately NOT here: Lijah said leave it alone (master/slave is also a technical term).
    {"name": "f-word family incl. motherfucker -> cursing face",
     "patterns": [r"\b(?:mother[\s-]?)?f+u+c+k(?:s|ed|er|ers|ing|in'?|head|heads|wit|face)?\b"], "emoji": ["🤬"]},
    {"name": "c-word -> speak-no-evil monkey",
     "patterns": [r"\bc+u+n+t(?:s|y)?\b"], "emoji": ["🙊"]},
    {"name": "cracker: the snack",
     "patterns": [r"\bcrackers?\b"], "emoji": ["🍪"]},
    {"name": "ass / asshole: the donkey",
     "patterns": [r"\bass(?:es)?\b", r"\bass[\s-]?holes?\b"], "emoji": ["🫏"]},
    {"name": "cock: the rooster",
     "patterns": [r"\bcocks?\b"], "emoji": ["🐓"]},
    {"name": "pussy: the cat",
     "patterns": [r"\bpuss(?:y|ies)\b"], "emoji": ["🐱"]},
    {"name": "dick: a detective",
     "patterns": [r"\bdicks?\b"], "emoji": ["🕵️"]},
    {"name": "prick: a thorn",
     "patterns": [r"\bpricks?\b"], "emoji": ["🌵"]},
    {"name": "piss: liquid",
     "patterns": [r"\bpiss(?:ed|es|ing)?\b"], "emoji": ["💦"]},
    {"name": "crap -> poo",
     "patterns": [r"\bcrap(?:s|py|ping)?\b"], "emoji": ["💩"]},
    {"name": "damn / goddamn -> cursing face",
     "patterns": [r"\b(?:god[\s-]?)?damn(?:ed|it)?\b"], "emoji": ["🤬"]},
    {"name": "hell: fire",
     "patterns": [r"\bhell\b"], "emoji": ["🔥"]},
    {"name": "hoe: the garden tool",
     "patterns": [r"\bhoes?\b"], "emoji": ["🌱", "⛏️"]},
    {"name": "whore / slut / twat -> speak-no-evil monkey",
     "patterns": [r"\bwhores?\b", r"\bsluts?\b", r"\btwats?\b"], "emoji": ["🙊"]},
]


def parse(xml_path):
    tree = ET.parse(xml_path)
    names, kws = {}, {}
    for a in tree.getroot().iter("annotation"):
        cp, text = a.get("cp"), (a.text or "").strip()
        if not cp or not text:
            continue
        if a.get("type") == "tts":
            names[cp] = text.lower()
        else:
            kws[cp] = [k.strip().lower() for k in text.split("|") if k.strip()]
    return names, kws


def font_codepoints():
    """Codepoints the installed Noto Color Emoji can draw (a missing glyph shows as a colored box)."""
    import subprocess
    try:
        path = subprocess.run(["fc-match", "-f", "%{file}", "Noto Color Emoji"], capture_output=True, text=True).stdout
        cs = subprocess.run(["fc-query", "--format", "%{charset}", path], capture_output=True, text=True).stdout
    except OSError:
        return None
    out = set()
    for part in cs.split():
        lo, _, hi = part.partition("-")
        out.update(range(int(lo, 16), int(hi or lo, 16) + 1))
    return out or None


FONT = None


def wanted(cp):
    if "\u200d" in cp:                                    # joined sequences (professions, families): skip, weak matches
        return False
    if FONT is not None and not all(ord(c) in FONT for c in cp if c != "\ufe0f"):
        return False                                       # font cannot draw it -> would show as a box
    if any(c in FITZ for c in cp):
        return False
    if any(0x1F1E6 <= ord(c) <= 0x1F1FF for c in cp):      # flags
        return False
    if "⃣" in cp:                                     # keycaps
        return False
    return True


def okword(w):
    return 3 <= len(w) <= 24 and re.fullmatch(r"[a-z]+(?: [a-z]+){0,2}", w) is not None and w not in STOP


def main(xml_path, evs_path=None):
    global FONT
    FONT = font_codepoints()
    print("font codepoints:", len(FONT) if FONT else "unknown (no filter)")
    names, kws = parse(xml_path)
    # CLDR lists some emoji both with and without the emoji-presentation marker U+FE0F: keep the marked form.
    best = {}
    for cp in set(names) | set(kws):
        key = cp.replace("\ufe0f", "")
        if key not in best or "\ufe0f" in cp:
            best[key] = cp
    keep = set(best.values())
    names = {k: v for k, v in names.items() if k in keep}
    kws = {k: v for k, v in kws.items() if k in keep}
    cand = defaultdict(list)                               # word -> [(rank, emoji)]
    for cp, words in kws.items():
        if not wanted(cp):
            continue
        name = names.get(cp, "")
        ws = set(words)
        if name and ":" not in name:
            ws.add(name)
        for w in ws:
            if not okword(w):
                continue
            rank = 0 if w == name else (1 if w in name.split() else 2)
            cand[w].append((rank, cp))
    gen = {}
    for w, lst in cand.items():
        if len(lst) > MAX_EMOJI_PER_WORD and not any(r == 0 for r, _ in lst):
            continue
        lst.sort(key=lambda x: (x[0], x[1]))
        gen[w] = [e for _, e in lst][:MAX_OPTIONS]
    old = {}
    if OUT.exists():
        old = json.loads(OUT.read_text(encoding="utf-8")).get("words", {})
    # Hand-made first, then curated, then Unicode-generated (never duplicating an emoji).
    # Symbols that default to black-and-white need U+FE0F to draw in color. Unicode lists them in
    # emoji-variation-sequences.txt (pass its path as the 2nd argument).
    needs_fe0f = set()
    if evs_path:
        for line in Path(evs_path).read_text(encoding="utf-8").splitlines():
            m = re.match(r"([0-9A-F]{4,6}) FE0F\s*; emoji style", line)
            if m:
                needs_fe0f.add(chr(int(m.group(1), 16)))
    up = lambda e: e + "\ufe0f" if e in needs_fe0f else e
    old = {w: [up(e) for e in v] for w, v in old.items()}
    gen = {w: [up(e) for e in v] for w, v in gen.items()}
    CURATED_UP = {w: [up(e) for e in v] for w, v in CURATED.items()}
    merged = {}
    for src in (old, CURATED_UP, gen):
        for w, opts in src.items():
            cur = merged.setdefault(w, [])
            seen = {x.replace("\ufe0f", "") for x in cur}   # the same emoji with/without U+FE0F is one emoji
            for e in opts:
                k = e.replace("\ufe0f", "")
                if k not in seen:
                    seen.add(k)
                    cur.append(e)
    doc = {"settings": SETTINGS, "replace": REPLACE, "words": dict(sorted(merged.items()))}
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"words: {len(merged)}  (old {len(old)}, curated {len(CURATED)}, unicode {len(gen)})  -> {OUT.name}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
