#!/usr/bin/env python3
import fcntl
import json
import logging
import logging.handlers
import os
import random
import re
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from datetime import datetime
from typing import Dict, Optional

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import avatar_pulse  # noqa: E402  (shared, verified avatar-pulse kill)
import voice_goal_schema as vgs  # noqa: E402

# Headless mode (opt-in): AI_CONTROLLER_HEADLESS=1 keeps audio capture, STT,
# the evdev trigger path, goal takes, and TTS — but skips everything that
# needs X11 (pynput listener, X11 F13 grab, focus snapshot, xdotool typing).
# Unset (default) = current GUI behavior, byte-for-byte.
HEADLESS = os.environ.get("AI_CONTROLLER_HEADLESS", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def _import_keyboard(attempts: int = 60, delay: float = 1.0):
    """pynput's keyboard module. Right after boot the X display often refuses
    connections for a few seconds, so keep trying before giving up."""
    for attempt in range(attempts):
        try:
            from pynput import keyboard as module

            return module
        except Exception:
            if attempt == attempts - 1:
                raise
            for name in [m for m in sys.modules if m.split(".")[0] == "pynput"]:
                del sys.modules[name]
            time.sleep(delay)


try:
    if HEADLESS:
        raise ImportError("headless: pynput X11 listener disabled")
    keyboard = _import_keyboard()
except Exception:
    # Minimal stub so the evdev path (which synthesizes its own F13 key
    # object via _make_fake_key) keeps working without the X11 client
    # library. Only used when HEADLESS is set or pynput is uninstallable.
    class _HeadlessKey:
        ctrl_l = "ctrl_l"
        ctrl_r = "ctrl_r"
        f13 = "f13"

    class _HeadlessKeyboard:
        Key = _HeadlessKey

    keyboard = _HeadlessKeyboard()  # type: ignore

# Persistent file log for dictation pipeline debugging. Rotated -- this
# process runs for days at a time and an unbounded FileHandler here grows
# without limit for the life of the uptime.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.handlers.RotatingFileHandler(
            "/tmp/ptt-pynput.log", maxBytes=5 * 1024 * 1024, backupCount=2
        ),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("ptt_pynput")

# Singleton: bail out if another instance is already running.
_singleton_fd = os.open("/tmp/ptt_pynput.lock", os.O_CREAT | os.O_RDWR)
try:
    fcntl.flock(_singleton_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    log.warning("Another ptt_pynput instance is already running; exiting.")
    sys.exit(0)

# Make shared helpers available regardless of cwd.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
# Shared TTS control: stream-level barge-in, driver selection, and the wedge
# check that decides whether a card profile cycle is warranted. Imported after
# SCRIPT_DIR is on sys.path (above) since it lives alongside this file.
import tts_control  # noqa: E402
from f13_debounce import should_accept  # noqa: E402  (one physical press counts once)
from ctrl_state import live_ctrl_down  # noqa: E402  (L+R = Ctrl down right now)
from ai_controller_paths import config_dir, ensure_config_dir, load_env

endpoint = "http://localhost:8002/voice"

# Audio input source is configurable so the installer works on any machine.
_AUDIO_INPUT = load_env().get("AUDIO_INPUT", "")
_PAREC_DEVICE_ARGS = ["--device", _AUDIO_INPUT] if _AUDIO_INPUT else []
BRIDGE_URL = os.environ.get("BRIDGE_URL", "http://127.0.0.1:8002")
SENSEI_SESSION = os.environ.get("SENSEI_SESSION", "focus-engine")

# Tahuti goal fork: default OFF. When TAHUTI_GOALS=1 and Ctrl is held during an
# F13 take, the transcript is written to ~/.tahuti/goals/ instead of typed.
TAHUTI_GOALS = os.environ.get("TAHUTI_GOALS", "") == "1"
GOALS_DIR = os.path.expanduser("~/.tahuti/goals")
TRANSCRIPT_LOG_FILE = os.path.join(config_dir(), "transcript_log.jsonl")

# ---------------------------------------------------------------------------
# Transcription style toggle (controlled by slide_keyboard.py mode button)
# ---------------------------------------------------------------------------
ensure_config_dir()
MODE_FILE = os.path.join(config_dir(), "ptt_mode")
VOCAB_FILE = os.path.join(config_dir(), "ptt_vocabulary.json")
INPUT_TARGET_FILE = os.path.join(config_dir(), "ai_controller_input_target")
DICTATION_TARGET_FILE = os.path.join(config_dir(), "ai_controller_dictation_target")
# Live caption for the avatar prompt box (2026-10-31): ptt publishes what it
# heard + where it went; the avatar pulse displays it so the operator sees
# words land and render to a model. Never raises.
CAPTION_FILE = os.path.join(config_dir(), "tahuti_caption.json")


def _write_caption(text: str, state: str) -> float | None:
    """Write the caption and RETURN the timestamp that actually went to disk
    (None on failure). round-4 finding #1: callers that must later recognise
    THEIR OWN caption (the agent take's "sending" → "idle" clear) compare
    against this — a separate `time.time()` call from the writer's stamps
    always differs and the guard never fired, leaving the avatar stuck on
    "sending" again."""
    ts = time.time()
    try:
        with open(CAPTION_FILE, "w", encoding="utf-8") as f:
            json.dump({"text": text[:300], "state": state, "time": ts}, f)
        return ts
    except Exception as exc:
        log.warning(f"caption write failed: {exc}")
        return None


def _read_caption(max_age: float = 60.0) -> dict:
    try:
        with open(CAPTION_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - float(data.get("time", 0)) > max_age:
            return {}
        return data
    except Exception:
        return {}


TYPING_STATE_FILE = "/tmp/ptt_typing_state"

# ---------------------------------------------------------------------------
# Hermex (iPhone) push notifications via hermes-webui /api/notify
# ---------------------------------------------------------------------------
# 2026-09-15: extracted into ptt_notify.py -- see that module's docstring
# for the full history (commit 7ca6144 put blocking network I/O directly in
# this file's PTT hot path) and tests/test_ptt_notify.py for the regression
# test. Kept as a module-level alias here so every existing call site in
# this file (`_notify_hermex(...)`) keeps working unchanged.
from ptt_notify import notify_hermex as _notify_hermex
from ptt_notify import sanitize_for_notify as _sanitize_for_notify

# Unicode font maps (standalone, no dependencies)
_CURSIVE_LOWER = "𝓪𝓫𝓬𝓭𝓮𝓯𝓰𝓱𝓲𝓳𝓴𝓵𝓶𝓷𝓸𝓹𝓺𝓻𝓼𝓽𝓾𝓿𝔀𝔁𝔂𝔃"
_CURSIVE_UPPER = "𝓐𝓑𝓒𝓓𝓔𝓕𝓖𝓗𝓘𝓙𝓚𝓛𝓜𝓝𝓞𝓟𝓠𝓡𝓢𝓣𝓤𝓥𝓦𝓧𝓨𝓩"
_CURSIVE_MAP = {
    **{chr(0x61 + i): _CURSIVE_LOWER[i] for i in range(26)},
    **{chr(0x41 + i): _CURSIVE_UPPER[i] for i in range(26)},
}

_BOLD_LOWER = "𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳"
_BOLD_UPPER = "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙"
_BOLD_MAP = {
    **{chr(0x61 + i): _BOLD_LOWER[i] for i in range(26)},
    **{chr(0x41 + i): _BOLD_UPPER[i] for i in range(26)},
}

# Sans-serif italic — cursive-like but renders faster and more complete than script
_ITALIC_LOWER = "𝘢𝘣𝘤𝘥𝘦𝘧𝘨𝘩𝘪𝘫𝘬𝘭𝘮𝘯𝘰𝘱𝘲𝘳𝘴𝘵𝘶𝘷𝘸𝘹𝘺𝘻"
_ITALIC_UPPER = "𝘈𝘉𝘊𝘋𝘌𝘍𝘎𝘏𝘐𝘑𝘒𝘓𝘔𝘕𝘖𝘗𝘘𝘙𝘚𝘛𝘜𝘝𝘞𝘟𝘠𝘡"
_ITALIC_MAP = {
    **{chr(0x61 + i): _ITALIC_LOWER[i] for i in range(26)},
    **{chr(0x41 + i): _ITALIC_UPPER[i] for i in range(26)},
}

# Old English (blackletter) -- Unicode MATHEMATICAL BOLD FRAKTUR block
# (U+1D56C), replacing the old "big"/fullwidth mode 2026-09-07. Bold
# Fraktur specifically, not plain Fraktur: plain Fraktur (U+1D504) has the
# same legacy gap problem as plain Script (missing C/H/I/R/Z, aliased to
# pre-existing Letterlike Symbols) -- same class of bug as the BUBBLY/
# cursive fix earlier tonight. Bold Fraktur is a contiguous, fully
# populated 52-codepoint block with no aliasing.
_FRAKTUR_LOWER = "𝖆𝖇𝖈𝖉𝖊𝖋𝖌𝖍𝖎𝖏𝖐𝖑𝖒𝖓𝖔𝖕𝖖𝖗𝖘𝖙𝖚𝖛𝖜𝖝𝖞𝖟"
_FRAKTUR_UPPER = "𝕬𝕭𝕮𝕯𝕰𝕱𝕲𝕳𝕴𝕵𝕶𝕷𝕸𝕹𝕺𝕻𝕼𝕽𝕾𝕿𝖀𝖁𝖂𝖃𝖄𝖅"
_FRAKTUR_MAP = {
    **{chr(0x61 + i): _FRAKTUR_LOWER[i] for i in range(26)},
    **{chr(0x41 + i): _FRAKTUR_UPPER[i] for i in range(26)},
}

# Big standalone emoji keyword map — no LLM, no network, instant
_EMOJI_MAP = {
    # emotions
    "happy": "happy 😊",
    "sad": "sad 😢",
    "love": "love ❤️",
    "hate": "hate 😠",
    "heart": "heart ❤️",
    "excited": "excited 🤩",
    "bored": "bored 😐",
    "angry": "angry 😠",
    "mad": "mad 🤬",
    "tired": "tired 😴",
    "sleepy": "sleepy 😴",
    "sick": "sick 🤒",
    "surprised": "surprised 😲",
    "shocked": "shocked 😱",
    "confused": "confused 😕",
    "worried": "worried 😟",
    "proud": "proud 🥹",
    "embarrassed": "embarrassed 😳",
    "scared": "scared 😨",
    "lonely": "lonely 🥺",
    # reactions
    "lol": "lol 😂",
    "haha": "haha 😂",
    "lmao": "lmao 🤣",
    "wow": "wow 🤯",
    "omg": "omg 😱",
    "yay": "yay 🎉",
    "woo": "woo 🥳",
    "yikes": "yikes 😬",
    "ugh": "ugh 😩",
    "meh": "meh 😒",
    "hm": "hm 🤔",
    "hmm": "hmm 🤔",
    # greetings / goodbyes
    "hello": "hello 👋🏿",
    "hi": "hi 👋🏿",
    "hey": "hey 👋🏿",
    "goodbye": "goodbye 👋🏿",
    "bye": "bye 👋🏿",
    "see you": "see you 👋🏿",
    "good morning": "good morning 🌅",
    "good night": "good night 🌙",
    "thank you": "thank you 🙏🏿",
    "thanks": "thanks 🙏🏿",
    "please": "please 🥺",
    "sorry": "sorry 😔",
    "apologize": "apologize 🙇🏿",
    # quality
    "fire": "fire 🔥",
    "cool": "cool 😎",
    "nice": "nice ✨",
    "great": "great 🎉",
    "awesome": "awesome 🤩",
    "amazing": "amazing 🤩",
    "perfect": "perfect 💯",
    "good": "good 👍🏿",
    "bad": "bad 👎🏿",
    "ok": "ok 👌🏿",
    "okay": "okay 👌🏿",
    "yes": "yes ✅",
    "no": "no ❌",
    "maybe": "maybe 🤷🏿",
    "definitely": "definitely 💯",
    "check": "check ✅",
    "done": "done ✅",
    "finished": "finished ✅",
    # food / drink
    "hungry": "hungry 🍔",
    "coffee": "coffee ☕",
    "beer": "beer 🍺",
    "wine": "wine 🍷",
    "pizza": "pizza 🍕",
    "taco": "taco 🌮",
    "burger": "burger 🍔",
    "fries": "fries 🍟",
    "cake": "cake 🍰",
    "ice cream": "ice cream 🍦",
    "chocolate": "chocolate 🍫",
    "water": "water 💧",
    "tea": "tea 🍵",
    "breakfast": "breakfast 🍳",
    "dinner": "dinner 🍽️",
    # objects / tech
    "phone": "phone 📱",
    "computer": "computer 💻",
    "laptop": "laptop 💻",
    "game": "game 🎮",
    "controller": "controller 🎮",
    "music": "music 🎵",
    "book": "book 📚",
    "movie": "movie 🎬",
    "tv": "tv 📺",
    "money": "money 💰",
    "idea": "idea 💡",
    "light": "light 💡",
    "warning": "warning ⚠️",
    "rocket": "rocket 🚀",
    "time": "time ⏰",
    "date": "date 📅",
    "mail": "mail 📧",
    "email": "email 📧",
    # nature / animals
    "sun": "sun ☀️",
    "moon": "moon 🌙",
    "star": "star ⭐",
    "rain": "rain 🌧️",
    "snow": "snow ❄️",
    "ghost": "ghost 👻",
    "skull": "skull 💀",
    "cat": "cat 🐱",
    "dog": "dog 🐶",
    "bird": "bird 🐦",
    "fish": "fish 🐟",
    # events
    "party": "party 🎉",
    "birthday": "birthday 🎂",
    "congratulations": "congratulations 🎉",
    "weekend": "weekend 🎉",
    "work": "work 💼",
    "job": "job 💼",
}


def _load_ptt_mode() -> str:
    """Return current PTT style mode: 'pro', 'bubbly', 'casual', 'bold', or 'big'."""
    try:
        with open(MODE_FILE, "r", encoding="utf-8") as f:
            mode = f.read().strip().lower()
            if mode in ("pro", "bubbly", "casual", "bold", "big"):
                return mode
    except Exception:
        pass
    return "pro"


def _load_input_target() -> str:
    """Return input target: 'type' (default) or 'clipboard' (copy only)."""
    try:
        with open(INPUT_TARGET_FILE, "r", encoding="utf-8") as f:
            target = f.read().strip().lower()
            if target in ("type", "clipboard"):
                return target
    except Exception:
        pass
    return "type"


def _load_dictation_target() -> str:
    """Return dictation target: 'type' (default) or 'agent' (execute mode).

    Shared with slide_keyboard.py's mode-bar toggle, which persists the same
    file. The L+R trigger (Ctrl held) promotes a single take to agent
    regardless of this file; the file persists the button state.
    """
    try:
        with open(DICTATION_TARGET_FILE, "r", encoding="utf-8") as f:
            target = f.read().strip().lower()
            if target in ("type", "agent"):
                return target
    except Exception:
        pass
    return "type"


def _is_hermes_tui_window(window_pid: int) -> bool:
    """Return True if window_pid (or any descendant) hosts the Hermes TUI.

    The Hermes TUI runs inside a GNOME Terminal: a parent terminal process whose
    descendants include ``hermes --tui`` and ``tui_gateway.entry``. We need to
    activate the right terminal window before typing, otherwise xdotool sends
    dictation to whatever terminal last had focus.
    """
    try:
        import psutil  # type: ignore
    except ImportError:
        psutil = None

    def iter_cmdline_pids(patterns):
        for pid_str in os.listdir("/proc"):
            if not pid_str.isdigit():
                continue
            try:
                with open(f"/proc/{pid_str}/cmdline", "rb") as f:
                    cmd = f.read().replace(b"\x00", b" ").decode("utf-8", "replace")
                if any(p in cmd for p in patterns):
                    yield int(pid_str)
            except (OSError, ValueError):
                continue

    tui_pids = set(iter_cmdline_pids(["tui_gateway.entry", "hermes --tui"]))
    if not tui_pids:
        return False

    if psutil is not None:
        for tui_pid in tui_pids:
            try:
                proc = psutil.Process(tui_pid)
                for ancestor in proc.parents():
                    if ancestor.pid == window_pid:
                        return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    # /proc fallback without psutil
    def parents(pid: int):
        seen = set()
        while pid > 1 and pid not in seen:
            seen.add(pid)
            try:
                with open(f"/proc/{pid}/stat") as f:
                    parts = f.read().split()
                    # field 4 is ppid
                    pid = int(parts[3])
                    yield pid
            except (OSError, ValueError, IndexError):
                break

    for tui_pid in tui_pids:
        if window_pid in parents(tui_pid):
            return True
    return False


def _find_hermes_tui_window() -> Optional[str]:
    """Find the GNOME Terminal window ID that hosts the Hermes TUI, or None.

    Multiple GNOME Terminal windows share the same process PID, so we can't
    distinguish them by PID. We match title patterns instead: the Hermes TUI
    title contains the model/provider separator `` · `` (e.g.
    ``Topic · kimi-k2.7-code · ~``). We avoid the "Recover closed session"
    terminal.
    """
    env = {**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")}
    try:
        out = subprocess.check_output(
            ["xdotool", "search", "--onlyvisible", "--class", "gnome-terminal"],
            env=env,
            text=True,
            timeout=3,
        ).strip()
    except Exception:
        return None
    candidates = []
    active = _active_window()
    for wid in out.split("\n"):
        wid = wid.strip()
        if not wid:
            continue
        try:
            name = subprocess.check_output(
                ["xdotool", "getwindowname", wid], env=env, text=True, timeout=2
            ).strip()
        except Exception:
            continue
        # Reject the non-TUI terminal
        if "recover closed session" in name.lower():
            continue
        # Hermes TUI titles contain the conversation/model separator.
        if " · " in name and " · kimi" in name:
            return wid
        # Save fallback candidates: any gnome-terminal that isn't the recover one
        candidates.append(wid)
        # Prefer the currently active window if it looks like a TUI terminal
        if wid == active and " · " in name:
            return wid
    return candidates[0] if candidates else None


def _type_text_fast(
    text: str, mode: str = "pro", target_window: Optional[str] = None
) -> None:
    """Type text into the focused or target window.

    Plain ASCII (PRO mode) is injected with xdotool type for speed.
    Any non-ASCII output — styled Unicode or emoji — is copied to the
    X11 clipboard and pasted with Ctrl+Shift+V. xdotool type sends multi-byte
    characters one at a time and the Hermes TUI's terminal input buffer drops
    or merges bytes, so clipboard paste is the reliable path for Unicode.
    """
    env = {**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")}

    # Ensure the target window has focus before we type or paste.
    if target_window:
        subprocess.run(
            ["xdotool", "windowactivate", target_window],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.03)

    if any(ord(ch) >= 128 for ch in text):
        # Unicode / emoji: clipboard paste. xdotool type per-character is
        # unreliable for multi-byte UTF-8 in the TUI terminal input buffer.
        if _set_clipboard_text(text) and _wait_for_clipboard(text):
            subprocess.run(
                ["xdotool", "key", "ctrl+shift+v"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            # Clipboard failed, or never became readable in time — fall back
            # to slow character typing rather than racing a paste against an
            # X11 selection that hasn't registered its owner yet (that race,
            # lost, is what drops a bare 'v' into the focused window: an
            # unbound/failed Ctrl+Shift+V falls through to the plain key).
            delay = 55 if mode == "bubbly" else 35
            subprocess.run(
                ["xdotool", "type", "--clearmodifiers", f"--delay={delay}", "--", text],
                env=env,
            )
        return

    # Plain ASCII: fast direct typing.
    cmd = [
        "xdotool",
        "type",
        "--clearmodifiers",
        f"--delay={_XDOTOOL_TYPE_DELAY_MS}",
        "--",
        text,
    ]
    subprocess.run(cmd, env=env)


def _typing_hud(mode: str, text: str):
    """Launch a transient HUD for slow Unicode typing modes. Returns Popen handle or None."""
    if mode not in ("bubbly", "bold", "big"):
        return None
    if len(text) < 25:
        return None
    labels = {
        "bubbly": "✨  Typing cursive...",
        "bold": "𝐁  Typing bold...",
        "big": "𝕿  Typing Old English...",
    }
    try:
        return subprocess.Popen(
            [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "typing_hud.py"),
                labels.get(mode, "Typing..."),
                mode,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
        )
    except Exception:
        return None


def _close_typing_hud(hud):
    """Close the typing HUD if it was opened."""
    if hud is None:
        return
    try:
        hud.terminate()
        hud.wait(timeout=1)
    except Exception:
        try:
            hud.kill()
        except Exception:
            pass


def _set_typing_state(state: str, mode: str = "") -> None:
    """Write typing state for slide_keyboard.py to consume.

    state: 'idle' or 'typing'
    """
    try:
        with open(TYPING_STATE_FILE, "w", encoding="utf-8") as f:
            f.write(f"{state}:{mode}" if mode else state)
    except Exception:
        pass


def _to_cursive(text: str) -> str:
    """Map ASCII letters to cursive script Unicode."""
    return "".join(_CURSIVE_MAP.get(ch, ch) for ch in text)


def _to_bold(text: str) -> str:
    """Map ASCII letters to bold mathematical Unicode."""
    return "".join(_BOLD_MAP.get(ch, ch) for ch in text)


def _to_italic(text: str) -> str:
    """Map ASCII letters to sans-serif italic Unicode."""
    return "".join(_ITALIC_MAP.get(ch, ch) for ch in text)


def _to_old_english(text: str) -> str:
    """Map ASCII letters to Old English (bold Fraktur) Unicode."""
    return "".join(_FRAKTUR_MAP.get(ch, ch) for ch in text)


def _add_emojis(text: str) -> str:
    """Append an emoji when a known keyword is present. Preserves full text."""
    lowered = text.lower()
    # Longer phrases first so 'thank you' beats 'thanks'
    for phrase in sorted(_EMOJI_MAP, key=len, reverse=True):
        if phrase in lowered:
            # Strip the keyword prefix from the mapped value to get just the emoji
            emoji = _EMOJI_MAP[phrase][len(phrase) :].strip()
            return f"{text} {emoji}"
    return text


# Casual-mode emoji boost: appended when no keyword emoji already fired.
_CASUAL_EMOJIS = ["👋🏿", "☕", "😊", "✌🏿️", "🙌🏿", "🤙🏿", "😎", "✨", "💯", "🔥", "🫡"]

# Fitzpatrick type-6 (dark) skin tone modifier for hand/person emojis.
# Face emojis (😊, 😎, etc.) do not support skin tones in Unicode.
_SKIN_TONE = "🏿"
# All five Fitzpatrick modifiers (U+1F3FB..U+1F3FF): light to dark.
_FITZPATRICK = {chr(c) for c in range(0x1F3FB, 0x1F400)}
_TONEABLE_BASES = {
    "\U0001f44b",  # 👋🏿 waving hand
    "\u270c",  # ✌🏿 victory hand
    "\U0001f64c",  # 🙌🏿 raising hands
    "\U0001f919",  # 🤙🏿 call me hand
    "\U0001f64f",  # 🙏🏿 folded hands
    "\U0001f647",  # 🙇🏿 person bowing
    "\U0001f44d",  # 👍🏿 thumbs up
    "\U0001f44e",  # 👎🏿 thumbs down
    "\U0001f44c",  # 👌🏿 OK hand
    "\U0001f937",  # 🤷🏿 shrug
}


def _apply_skin_tone(emoji: str) -> str:
    """Append the dark skin tone modifier to hand/person emojis."""
    out = []
    chars = list(emoji)
    i = 0
    while i < len(chars):
        ch = chars[i]
        if ch in _TONEABLE_BASES:
            out.append(ch)
            j = i + 1
            # Already toned (the maps hold pre-toned emoji like \ud83d\udc4b\ud83c\udfff)? Keep exactly one tone,
            # never add a second: a lone extra modifier renders as a loose colored box.
            while j < len(chars) and chars[j] in _FITZPATRICK:  # swallow ALL existing tones (even doubled)
                j += 1
            out.append(_SKIN_TONE)
            # Keep any emoji-variation selector after the tone.
            if j < len(chars) and chars[j] == "\ufe0f":
                out.append("\ufe0f")
                j += 1
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


# Apply skin tone to all hand/person emojis in the maps.
_EMOJI_MAP = {k: _apply_skin_tone(v) for k, v in _EMOJI_MAP.items()}
_CASUAL_EMOJIS = [_apply_skin_tone(e) for e in _CASUAL_EMOJIS]


def _casual_emoji_boost(text: str) -> str:
    """Append a casual emoji if the text doesn't already end with one."""
    if any(text.endswith(emoji) for emoji in _EMOJI_MAP.values()):
        return text
    return f"{text} {random.choice(_CASUAL_EMOJIS)}"


# Casual mode: an emoji next to EVERY matching word (position/cap/words come from the editable
# ~/.config/ai-controller/emoji_keywords.json — see emoji_inline.py). Re-read when the file changes.
try:
    import emoji_inline as _emoji_inline
except Exception:  # never let a styling module break dictation
    _emoji_inline = None
_INLINE_STATE = {"mtime": None, "data": None}


def _inline_config():
    path = _emoji_inline.USER_PATH
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = None
    if _INLINE_STATE["data"] is None or mtime != _INLINE_STATE["mtime"]:
        _INLINE_STATE["data"] = _emoji_inline.load()
        try:
            _INLINE_STATE["mtime"] = path.stat().st_mtime
        except OSError:
            _INLINE_STATE["mtime"] = None
    return _INLINE_STATE["data"]


def _apply_replacements(text: str, mode: str) -> str:
    """Filtered words (see "replace" in emoji_keywords.json) become an emoji and the word is removed.
    Runs before any style, so a word can never leak through cursive/bold/etc. Pro mode stays raw."""
    if _emoji_inline is None:
        return text
    try:
        cfg = _inline_config()
        if mode in cfg.replace_modes and cfg.replace:
            return _emoji_inline.replace_words(text, cfg.replace, random)[0]
    except Exception:
        pass
    return text


def _casual_text(text: str) -> str:
    """Lowercase, then put emoji by every keyword. Old end-of-sentence behavior is the fallback."""
    lowered = text.lower()
    if _emoji_inline is not None:
        try:
            cfg = _inline_config()
            out, n = _emoji_inline.add_inline(lowered, cfg.words, random, cfg.max_per_text, cfg.position,
                                                cfg.replace_emoji)
            if n:
                return out
        except Exception:
            pass
    return _casual_emoji_boost(_add_emojis(lowered))



def _transform_text(text: str, mode: str) -> str:
    """Apply style to transcript based on active mode.

    PRO returns the raw transcript with no changes. BUBBLY uses cursive
    Unicode. CASUAL lowercases everything and gets an extra emoji boost.
    BOLD and BIG (Old English / bold Fraktur, 2026-09-07) use their
    respective Unicode letter blocks.
    """
    if mode == "pro":
        return text
    text = _apply_replacements(text, mode)
    if mode == "casual":
        return _casual_text(text)
    text = _add_emojis(text)
    if mode == "bubbly":
        # 2026-09-07: was _to_italic() -- sans-serif italic, not cursive at
        # all, despite the typing indicator already (correctly) labeling
        # this mode "Typing cursive..." (see _set_typing_indicator). The
        # real _to_cursive() existed the whole time, built on the Unicode
        # Mathematical BOLD SCRIPT block (U+1D4D0), which is fully
        # populated -- unlike the plain (non-bold) Script block, which has
        # known gaps for B/E/F/H/I/L/M/R and e/g/o. It just was never
        # wired into the mode dispatch.
        text = _to_cursive(text)
    elif mode == "bold":
        text = _to_bold(text)
    elif mode == "big":
        text = _to_old_english(text)
    return text


def _load_vocabulary() -> dict[str, str]:
    """Load personal STT vocabulary corrections."""
    try:
        with open(VOCAB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("replacements", {})
    except Exception:
        return {}


_VOCAB_CACHE: Optional[Dict[str, str]] = None
_VOCAB_RE: Optional[re.Pattern] = None


def _apply_vocabulary(text: str) -> str:
    """Fast personal-vocabulary autocorrect. No LLM, no network."""
    global _VOCAB_CACHE, _VOCAB_RE
    if _VOCAB_CACHE is None:
        _VOCAB_CACHE = _load_vocabulary()
        if _VOCAB_CACHE:
            # Build regex that matches any vocabulary key with word boundaries
            pattern = "|".join(re.escape(k) for k in _VOCAB_CACHE)
            _VOCAB_RE = re.compile(r"(?i)\b(" + pattern + r")\b")
        else:
            _VOCAB_RE = None
    if not _VOCAB_CACHE or _VOCAB_RE is None:
        return text

    def replace_match(m: re.Match) -> str:
        key = m.group(1).lower()
        return _VOCAB_CACHE.get(key, m.group(1))

    return _VOCAB_RE.sub(replace_match, text)


def _active_window_class():
    """Return WM_CLASS of active X11 window, or ''."""
    try:
        out = subprocess.check_output(
            ["xdotool", "getactivewindow", "getwindowclassname"],
            env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode().strip().lower()
    except Exception:
        return ""


def _is_browser_window():
    cls = _active_window_class()
    return cls in (
        "google-chrome",
        "chrome",
        "firefox",
        "librewolf",
        "brave-browser",
        "chromium",
    )


DISCORD_QUEUE = os.path.expanduser("~/.cache/ptt_discord_queue.txt")


def _is_discord_voice_window():
    """Return True if the active window is Discord (voice channel has no text field).

    Discord's WM_CLASS is 'discord'. The safest behavior in any Discord window is
    to avoid auto-typing into a possibly-wrong channel. The transcript is copied
    to the clipboard so the user can paste it where they want with Y (paste).
    """
    cls = _active_window_class()
    return cls == "discord"


def _set_clipboard_text(text):
    """Copy text to the X11 CLIPBOARD. Uses xclip if available; otherwise no-op."""
    try:
        subprocess.run(
            ["xclip", "-selection", "clipboard", "-in"],
            input=text.encode("utf-8"),
            env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=True,
        )
        return True
    except Exception as exc:
        log.warning(f"clipboard set failed: {exc}")
        return False


def _wait_for_clipboard(text, retries=6, delay=0.02):
    """Poll the X11 CLIPBOARD until it actually holds `text`.

    xclip forks a background process to own the CLIPBOARD selection; its
    parent can return before that fork has registered as selection owner.
    Firing Ctrl+Shift+V before that registration lands loses the paste
    race — see the caller in _type_text_fast for what that looks like.
    """
    env = {**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")}
    for _ in range(retries):
        try:
            out = subprocess.run(
                ["xclip", "-selection", "clipboard", "-out"],
                env=env,
                capture_output=True,
                timeout=1,
            )
            if out.returncode == 0 and out.stdout.decode("utf-8", "replace") == text:
                return True
        except Exception:
            pass
        time.sleep(delay)
    return False


def _queue_discord_text(text):
    """Save transcript for Discord so it can be pasted later."""
    os.makedirs(os.path.dirname(DISCORD_QUEUE), exist_ok=True)
    with open(DISCORD_QUEUE, "a", encoding="utf-8") as f:
        line = datetime.now().isoformat() + "	" + text + "\n"
        f.write(line)
    log.info(f"Queued for Discord: {text}")


def _send_browser_text(text):
    """Send transcript to Sensei focus engine in the active browser tab."""
    url = f"{BRIDGE_URL}/extension/queue"
    escaped = json.dumps(text)
    code = f"window.__senseiFocus('set-text', {{text: {escaped}}})"
    body = {
        "session_id": SENSEI_SESSION,
        "actions": [
            {
                "kind": "BROWSER_JS",
                "target": code,
                "extras": {"source": "ptt_pynput", "command": "focus-set-text"},
            }
        ],
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err = exc.read().decode("utf-8")
        except Exception:
            err = "unknown HTTP error"
        return {"ok": False, "error": err}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _speak_headless(text: str) -> None:
    """Speak text through the voice bridge /speak endpoint (headless output path).

    GUI takes type into the focused window; headless has no window, so the
    transcript is spoken back instead. Failures only warn — the transcript is
    already logged by the caller, so a dead bridge must not fail the take.
    The x-api-key header is sent only when VOICE_BRIDGE_API_KEY is set
    (unset today; added so a future 401 is a one-line diagnosis, not a bug).
    """
    if not text:
        return
    cmd = [
        "curl",
        "-s",
        "-X",
        "POST",
        f"{BRIDGE_URL}/speak",
        "-F",
        f"text={text[:500]}",
    ]
    api_key = os.environ.get("VOICE_BRIDGE_API_KEY", "")
    if api_key:
        cmd += ["-H", f"x-api-key: {api_key}"]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except Exception as exc:
        log.warning(f"Headless /speak POST failed: {exc}")


def _write_goal(text: str) -> None:
    """Write a Tahuti goal JSON file from a Ctrl+F13 take.

    Uses the shared voice_goal_schema payload so the runner's validation
    accepts it (plain {id,transcript,timestamp} payloads fail as missing
    type/time — observed 2026-10-31, takes silently died). Atomic temp+rename
    into the queue directory the headless runner watches."""
    try:
        payload = vgs.build_goal_payload(text)
        payload["source"] = "ptt_pynput"
        goal_id = payload["id"]
        os.makedirs(GOALS_DIR, exist_ok=True)
        path = os.path.join(GOALS_DIR, f"{goal_id}.json")
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_path, path)
        log.info(f"Goal written: {path}")
        _notify_hermex("Goal captured", text[:120], urgency="normal")
    except Exception as exc:
        log.error(f"Failed to write goal: {exc}")
        _notify_hermex("Goal failed", str(exc)[:120], urgency="high", sound=True)


def _append_transcript_log(
    transcript: str, response: str = "", target: str = ""
) -> None:
    """Append one JSONL line to the shared transcript log.

    Never raises: a log failure must not break a take (the goal file and
    spoken response are the real outputs; this is the audit trail).
    """
    try:
        os.makedirs(os.path.dirname(TRANSCRIPT_LOG_FILE), exist_ok=True)
        entry = {
            "timestamp": datetime.now().isoformat(),
            "transcript": transcript,
            "response": response,
            "target": target,
            "source": "ptt_pynput",
        }
        with open(TRANSCRIPT_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        log.warning(f"transcript log append failed: {exc}")


# Controller headset mic is 24000 Hz mono s16le. Capture at native rate
# through PulseAudio (parec) to avoid ALSA resampling artifacts.
SAMPLE_RATE = 24000
CHANNELS = 1
SAMPLE_WIDTH = 2  # s16le

# Debug: keep every recording so we can inspect failures later.
DEBUG_DIR = os.path.expanduser("/tmp/ptt-debug")
os.makedirs(DEBUG_DIR, exist_ok=True)

recording = False
rec_proc = None
rawfile = None
wavfile = None
lock = threading.Lock()
# Prevents ghost recordings: stop_and_send must fully complete before
# start_recording can run again. Without this, a fast double-tap
# starts a new recording while the previous take's STT round-trip
# is still in flight — the mic opens and captures room audio that
# gets sent as a ghost utterance.
_processing_lock = threading.Lock()
_focus_window = None  # saved at recording start so we can restore focus before typing

# Recorder readiness: parec can take >1s to actually attach to the PulseAudio
# source. If the user releases F13 before it is capturing, the late-started
# recorder would run free until the next press — a "ghost recording". We track
# whether parec has produced its first bytes and only accept audio if it was
# ready before release.
_recorder_ready = threading.Event()
_recorder_ready.set()  # idle state

# xone-gip card reset, deferred out of the capture window. The reset cycles the
# PulseAudio card profile off -> 0.7s -> on; running it while parec is attached
# (or about to attach) destroys the take. See _mute_tts / _fire_deferred_audio_reset.
_pending_audio_reset = False
_audio_reset_proc = None

# Debounce F13 chatter from the controller trigger.
_last_f13_time = 0.0
_DEBOUNCE_MS = 500
# Avatar summon clock (2026-10-31): one physical L+R hold fires ~6 on_press
# events; summon exactly once per hold.
_last_agent_summon = 0.0
# Time for the user's finger to come off the controller before we inject keys.
_TYPE_SETTLE_MS = 50
# xdotool delay. 0 drops characters in the Hermes TUI's terminal input handling.
# 12ms is the fastest reliable value on this box for clean dictation.
_XDOTOOL_TYPE_DELAY_MS = 12
# Short accidental trigger presses often hallucinate these words from fan/mic noise.
_SHORT_HALLUCINATIONS = {
    "thank you",
    "thanks",
    "thank",
    "check",
    "yellow",
    "yep",
    "yup",
    "mm",
    "hmm",
    "um",
    "uh",
    "mhm",
    "okay",
    "ok",
}

# Modifier / goal-fork state. Ctrl is tracked both by pynput (X11) and the
# evdev fallback so Ctrl+F13 works whichever path delivers F13.
_ctrl_held = False
_goal_take = False
# One take per release (round-4 review #2): a counter captured by on_release
# and by the impl, so a LATE first-take thread can never reset the flag or
# clear the caption of a take that already superseded it.
take_seq = 0


def _active_window():
    """Return the currently focused X11 window ID, or None."""
    try:
        out = subprocess.check_output(
            ["xdotool", "getactivewindow"],
            env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode().strip()
    except Exception:
        return None


# Exact WM_CLASS allowlist for security prompts worth retargeting to.
# Deliberately exact-match, not a title/substring heuristic: a loose match
# (e.g. title contains "password") would also fire on ordinary AntiMicroX/
# overlay focus changes and reintroduce the bug the frozen-window restore
# in stop_and_send() exists to prevent. Anything not on this list is treated
# as an ordinary focus change, not a prompt to chase.
_AUTH_PROMPT_CLASSES = {"gcr-prompter", "polkit-gnome-authentication-agent-1"}


def _window_wm_classes(window_id):
    """Return the lowercased WM_CLASS instance/class strings for a window.

    xdotool on this machine (3.20160805.1) has no `getwindowclassname`
    subcommand -- confirmed via `xdotool help` (only getactivewindow/
    getwindowfocus/getwindowname/getwindowpid/getwindowgeometry exist), so
    a naive `xdotool getwindowclassname` check always raises and silently
    fails closed. Shells out to `xprop` instead, which is present and gives
    ground-truth WM_CLASS. (NOTE: `_active_window_class()` above has this
    exact same latent bug for browser/Discord detection -- separate issue,
    not fixed here, flagging for a future pass.)
    """
    try:
        out = subprocess.check_output(
            ["xprop", "-id", window_id, "WM_CLASS"],
            env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
            stderr=subprocess.DEVNULL,
            timeout=2,
        ).decode()
    except Exception:
        return set()
    return {s.lower() for s in re.findall(r'"([^"]+)"', out)}


def _resolve_type_target(frozen_window):
    """Decide whether to type into `frozen_window` (active when recording
    started) or retarget to a security prompt that appeared mid-recording.

    Bug this fixes (confirmed live 2026-09-04): the gnome-keyring "Unlock
    Login Keyring" dialog (gcr-prompter) and polkit's auth dialog take real,
    measurable time to appear after the action that triggers them (a Chrome
    login, a Google Photos OAuth flow, pkexec, etc.) -- a D-Bus round trip
    plus spawning gcr-prompter as a fresh process, not instant. If the user
    starts holding the PTT trigger right as they click the thing that
    summons the prompt (the natural gesture -- click, then immediately talk),
    `_focus_window` freezes on whatever was focused *before* the prompt
    existed. stop_and_send() then explicitly restores focus to that frozen
    window before typing (see the block below), on purpose, to survive
    AntiMicroX/overlay focus-stealing -- so the dictated password lands in
    the old window and the actual keyring/auth field never receives it.
    Manual xdotool testing directly against the real gcr-prompter dialog
    confirms xdotool CAN type into it fine once it's the active window --
    this is a stale-target bug, not an X11/GTK input-injection limitation.

    Only retarget for a window that's identifiably a security prompt --
    anything else changing focus mid-recording is exactly the
    AntiMicroX/overlay case the frozen-window restore already guards
    against, and blindly following focus there would reintroduce that bug.
    """
    current = _active_window()
    if not current or current == frozen_window:
        return frozen_window
    matched = _window_wm_classes(current) & _AUTH_PROMPT_CLASSES
    if not matched:
        return frozen_window
    log.info(
        f"Auth prompt appeared mid-recording ({next(iter(matched))}) — retargeting to it"
    )
    return current


def _build_wav(raw_path: str, wav_path: str):
    """Wrap raw s16le PCM in a WAV container."""
    with open(raw_path, "rb") as f:
        data = f.read()
    with wave.open(wav_path, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(data)


def _mute_tts():
    """Stop agent speech the instant the trigger is pressed (barge-in).

    2026-09-30 rewrite. The previous implementation killed *processes*: it
    walked /proc for anything named mpv/ffplay/aplay/paplay and fired seven
    `pkill -f` regexes at command lines it hoped held a temp filename. That
    only ever worked while every player was a separate process with a
    recognisable argv.

    Hermes no longer is one. `tools/tts_tool_speaker.py` plays TTS through a
    sounddevice OutputStream opened *inside the Hermes python process*, so
    there is no ffplay and no child process to kill -- every pattern matched
    nothing and the trigger silently did nothing. Four earlier fix attempts
    (see references/tts-barge-in-static-investigation-2026-07-29.md) failed
    for the same reason: they patched a list aimed at a process model that no
    longer existed.

    PulseAudio tracks every playback stream regardless of which program opened
    it, so the interrupt now silences the *stream* instead of guessing at a
    process. See scripts/tts_control.py.

    The tombstone file is unchanged and still needed: edge_tts generation takes
    ~4s, so a press inside that window has no stream to silence and the speech
    would start after the user asked for silence. voice_bridge compares this
    file's mtime against the time its request began and skips playback.
    """
    try:
        with open("/tmp/ai_tts_barge", "w") as _f:
            _f.write(str(time.time()))
    except OSError:
        pass

    global _pending_audio_reset
    try:
        silenced, players = tts_control.mute_tts()
    except Exception as exc:  # never let a barge-in failure break dictation
        log.warning("tts interrupt failed: %s", exc)
        return

    if not silenced and not players:
        log.debug("barge-in: nothing was playing")
        return

    log.info(
        "barge-in: silenced %d TTS stream(s), signalled %d player(s)",
        silenced,
        len(players),
    )

    # 2026-09-30: the card profile cycle used to fire here, on the strength of
    # "a TTS process was killed". Those are unrelated events. Cycling the
    # profile rips the controller mic out of PulseAudio for 0.7s and replugs
    # it, and it fired 728 times in the PTT log -- putting the front of the
    # user's take at risk every single time they interrupted the agent.
    #
    # The cycle is a RECOVERY for a driver wedge, so it now runs only when the
    # kernel is actually reporting the buffer failures that define one. TTS
    # barge-in no longer implies a wedged mic.
    try:
        if tts_control.controller_audio_wedged():
            _pending_audio_reset = True
            log.info(
                "barge-in during a real audio wedge; reset deferred until mic closes"
            )
    except Exception as exc:
        log.warning("wedge check failed: %s", exc)


def _fire_deferred_audio_reset():
    """Run a pending xone-gip card reset. Safe only once the mic is closed."""
    global _pending_audio_reset, _audio_reset_proc
    if not _pending_audio_reset:
        return
    _pending_audio_reset = False
    log.info("running deferred xone-gip audio reset")
    _audio_reset_proc = subprocess.Popen(
        [
            "bash",
            os.path.expanduser("~/ai-controller/scripts/reset-controller-audio.sh"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _await_audio_reset(timeout=6.0):
    """Block until any in-flight card-profile cycle has finished.

    Without this the deferred reset just moves the race later: a fast second
    press would open parec while the previous take's reset was still cycling.
    """
    global _audio_reset_proc
    p = _audio_reset_proc
    if p is None:
        return
    if p.poll() is None:
        log.info("waiting for in-flight audio reset before opening mic")
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning(
                "audio reset still running after %.1fs — opening mic anyway", timeout
            )
    _audio_reset_proc = None


def _warmup_mic():
    """Send a short dummy capture stream to PulseAudio so an auto-suspended
    Xbox headset source resumes before the real recording starts."""
    if not _AUDIO_INPUT:
        return
    try:
        subprocess.run(
            [
                "parec",
                "--device",
                _AUDIO_INPUT,
                "--rate",
                str(SAMPLE_RATE),
                "--channels",
                str(CHANNELS),
                "--format",
                "s16le",
                "--raw",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=0.3,
        )
    except Exception:
        pass


def start_recording(accepted_by_press: bool = False):
    """accepted_by_press: on_press() already ran the repeat check and stamped
    _last_f13_time for this very press. 2026-12-19: without this flag the
    check below saw that fresh stamp, took the press for its own repeat and
    returned before opening the mic -- no STT at all (live from the first
    restart after 6015746, 12-18, which moved the stamp into on_press)."""
    global recording, rec_proc, rawfile, wavfile, _last_f13_time, _focus_window
    # Block until any in-flight stop_and_send completes. This is the
    # ghost-recording fix: without it, a rapid second press opens the
    # mic while the previous take's STT round-trip is still running,
    # and the captured room audio becomes a phantom utterance.
    _processing_lock.acquire()
    try:
        with lock:
            if recording:
                return
            now = time.time()
            if not accepted_by_press and (now - _last_f13_time) * 1000 < _DEBOUNCE_MS:
                return
            _last_f13_time = now
            # Mute any agent TTS before we open the mic.
            _mute_tts()
            # 2026-09-15: re-enabled after finding this commented out,
            # uncommitted, with no test evidence it was safe. Its own
            # docstring explains why it exists: without it, a fast second
            # press opens parec while the previous take's card-profile
            # reset is still cycling, which the earlier CONTROLLER_AUDIO_PROFILE=input
            # fix (retiring the "combined" profile's speaker-output reset)
            # already made rarer and faster — but on_press() now also fires
            # _mute_tts() immediately on press (see below), which can still
            # trigger a fresh deferred reset, so the wait stays.
            _await_audio_reset()
            # PulseAudio may have auto-suspended the Xbox headset source; wake it
            # with a short dummy stream so the real capture gets actual audio.
            _warmup_mic()
            # Save the currently focused window so we can restore focus before typing.
            # AntiMicroX or other apps may steal focus during recording.
            # Headless: no window to snapshot and no xdotool to send with —
            # takes are spoken, never typed.
            if HEADLESS:
                _focus_window = None
                log.info("skipping focus snapshot + auto-space (headless)")
            else:
                _focus_window = _active_window()
            # Auto-space before dictation so consecutive utterances don't run together.
            # 2026-09-07: removed TUI skip. Hermes, Anthropic, and Sensei all benefit
            # from a leading space; the previous title-based TUI detection was
            # suppressing the space in Hermes and breaking the user's muscle memory.
            # Goal takes skip the auto-space because nothing is typed.
            if HEADLESS:
                pass
            elif _focus_window is not None and not _goal_take:
                subprocess.run(
                    ["xdotool", "key", "space"],
                    env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
            elif _goal_take:
                log.info("skipping auto-space (goal take)")
            else:
                log.info("skipping auto-space (no focus window)")
            fd, rawfile = tempfile.mkstemp(suffix=".raw", dir="/tmp")
            os.close(fd)
            fd, wavfile = tempfile.mkstemp(suffix=".wav", dir="/tmp")
            os.close(fd)
            rec_cmd = [
                "stdbuf",
                "-o0",
                "parec",
                "--rate",
                str(SAMPLE_RATE),
                "--channels",
                str(CHANNELS),
                "--format",
                "s16le",
                "--raw",
            ] + _PAREC_DEVICE_ARGS
            rec_proc = subprocess.Popen(
                rec_cmd, stdout=open(rawfile, "wb"), stderr=subprocess.DEVNULL
            )
            recording = True
            _recorder_ready.clear()
            log.info("Recording...")
            # Wait for parec to actually attach and emit bytes. If it doesn't
            # start before the user releases F13, stop_and_send() will see
            # _recorder_ready is False and kill it as a ghost.
            threading.Thread(
                target=_wait_recorder_ready,
                args=(rec_proc, rawfile),
                daemon=True,
            ).start()
    finally:
        _processing_lock.release()


def _wait_recorder_ready(proc, raw_path):
    """Set _recorder_ready once parec has produced audio bytes or died."""
    deadline = time.time() + 2.0
    try:
        while time.time() < deadline:
            if proc.poll() is not None:
                # Recorder exited early — nothing to capture.
                _recorder_ready.set()
                return
            try:
                if os.path.exists(raw_path) and os.path.getsize(raw_path) > 0:
                    _recorder_ready.set()
                    return
            except OSError:
                pass
            time.sleep(0.05)
    finally:
        # Ensure the gate is open even on unexpected errors so we don't deadlock.
        _recorder_ready.set()


def _wav_stats(path):
    """Return (duration_seconds, rms) for a WAV file."""
    try:
        with wave.open(path, "rb") as wf:
            raw = wf.readframes(wf.getnframes())
            rate = wf.getframerate()
        if len(raw) < 2 or rate == 0:
            return 0.0, 0.0
        samples = struct.unpack(f"<{len(raw)//2}h", raw[: len(raw) & ~1])
        rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
        return len(samples) / rate, rms
    except Exception:
        return 0.0, 0.0


def _is_silence(path, rms_threshold=100):
    """Return True if the wav contains only silence (mic was physically off)."""
    _, rms = _wav_stats(path)
    if rms < rms_threshold:
        log.info(f"Silence check RMS={rms:.1f} (threshold {rms_threshold})")
        return True
    return False


def _kill_recorder():
    """Stop the parec recorder and reap it. Must never leave a live capture.

    terminate() alone is not enough: if parec is blocked writing to its output
    file it can ignore SIGTERM long enough to outlive us, and an abandoned
    capture holds the controller mic open indefinitely. So: TERM, bounded
    wait, then KILL.
    """
    global rec_proc
    if rec_proc is None:
        return
    try:
        rec_proc.terminate()
        try:
            rec_proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            log.warning("parec ignored SIGTERM — killing it")
            rec_proc.kill()
            rec_proc.wait(timeout=1)
    except Exception as e:
        log.warning("recorder teardown failed: %s", e)
    finally:
        try:
            if rec_proc.stdout:
                rec_proc.stdout.close()
        except Exception:
            pass
        rec_proc = None


def _cleanup_temp_files():
    """Drop the raw/wav scratch files for a take we are discarding."""
    global rawfile, wavfile
    for attr in ("rawfile", "wavfile"):
        path = globals().get(attr)
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
            globals()[attr] = None


def _reap_orphan_recorders():
    """Kill any parec left holding our capture device by an earlier crash.

    Runs at startup: a leaked recorder from a previous instance survives a
    service restart and will keep clicking the headset until reaped.
    """
    try:
        me = os.getpid()
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == me:
                continue
            try:
                with open(f"/proc/{pid}/comm", "r") as f:
                    if f.read().strip() != "parec":
                        continue
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmd = f.read()
                if _AUDIO_INPUT and _AUDIO_INPUT.encode() not in cmd:
                    continue
                os.kill(int(pid), signal.SIGKILL)
                log.warning("reaped orphaned parec pid=%s", pid)
            except (OSError, ValueError):
                continue
    except Exception:
        pass


def stop_and_send(
    was_agent_take: bool = False, sending_time: float = 0.0, take_id: int = 0
):
    """Send the take. Whatever happens (too short, silent, debounced, ghost
    recording...), an agent take must not leave the avatar waiting on "sending":
    on_release already wrote that state, and the avatar now stays up for it
    (review finding, 2026-11-04). Success writes "heard"/"working" itself.

    round-4 finding #2: `take_id` is the take counter captured at release —
    passed into the impl so a LATE run of an older take can never reset the
    global `_goal_take` out from under a newer take. `sending_time` is the
    timestamp `_write_caption` actually stamped (round-4 #1): the finally
    clears to "idle" only when the caption on disk is still THIS release's
    exact "sending" write."""
    try:
        _stop_and_send_impl(was_agent_take, take_id)
    finally:
        if (
            was_agent_take
            and _take_still_current(take_id)
            and _should_clear_to_idle(_read_caption(max_age=120.0), sending_time)
        ):
            _write_caption("", "idle")


def _take_still_current(take_id: int) -> bool:
    """True when THIS release is still the newest take (round-4 #2): take
    #2's release bumped the counter, so take #1's late cleanup no longer
    touches the flag or the caption — take #2's own thread owns them now."""
    return take_id == take_seq


def _should_clear_to_idle(caption: dict, sending_time: float) -> bool:
    """Pure decision for stop_and_send's finally (kept function-level so the
    test can exercise the race without importing this side-effectful
    module): a "sending" caption may be replaced with "idle" only when the
    caption on disk is STILL the one this release wrote — same state, same
    timestamp. A separate time.time() from the writer never matches (round-4
    #1); the compared stamp is _write_caption's OWN return value. Anything
    else ("heard" from this take's own progress, or a newer take's
    "sending") is live state and must be left alone."""
    try:
        return caption.get("state") == "sending" and float(
            caption.get("time", 0)
        ) == float(sending_time)
    except (TypeError, ValueError):
        return False


def _stop_and_send_impl(was_agent_take: bool = False, take_id: int = 0):
    """`was_agent_take` is the value on_release captured — NOT a global read:
    by the time this runs, the next take's on_press may already have flipped
    `_goal_take` back to True (round-3 finding A). Every `_goal_take = False`
    reset below is guarded by `_take_still_current(take_id)` (round-4 #2):
    a LATE run of an older take must never clobber a newer take's flag."""
    global recording, rec_proc, rawfile, wavfile, _last_f13_time, _goal_take
    _processing_lock.acquire()
    try:
        with lock:
            if not recording:
                return
            now = time.time()
            if (now - _last_f13_time) * 1000 < _DEBOUNCE_MS:
                # Debounced chatter: discard this take. But NEVER return without
                # stopping the recorder first.
                _kill_recorder()
                recording = False
                _recorder_ready.set()
                _fire_deferred_audio_reset()
                _cleanup_temp_files()
                return
            _last_f13_time = now
            _kill_recorder()
            recording = False

            # If parec never actually started before release, this is a ghost
            # recording. Kill it and bail before any STT or typing happens.
            if not _recorder_ready.is_set():
                log.info("Recorder never became ready — ghost recording prevented")
                _fire_deferred_audio_reset()
                _cleanup_temp_files()
                _recorder_ready.set()
                return

            # Mic is closed — safe to cycle the card now. Async: the STT round-trip
            # below runs in parallel, and the next press gates on _await_audio_reset.
            _fire_deferred_audio_reset()

        # Build WAV from raw PCM
        _build_wav(rawfile, wavfile)
        try:
            os.unlink(rawfile)
        except FileNotFoundError:
            pass
        rawfile = None

        # Minimum ~0.5s of audio
        if (
            not wavfile
            or not os.path.exists(wavfile)
            or os.path.getsize(wavfile) < 16000
        ):
            log.info("Too short — skipped.")
            if wavfile and os.path.exists(wavfile):
                os.unlink(wavfile)
            wavfile = None
            return

        # Silence check: if mic was off (power button), the WAV is flat zeros
        if _is_silence(wavfile):
            log.info("Silence detected (mic off?) — skipped.")
            if wavfile and os.path.exists(wavfile):
                os.unlink(wavfile)
            wavfile = None
            return

        duration, rms = _wav_stats(wavfile)
        log.info(f"Sending... ({duration:.2f}s RMS={rms:.1f})")
        _notify_hermex(
            "Voice recording sent",
            f"Sent {duration:.1f}s audio for transcription",
            urgency="low",
        )

        # For Unicode modes, show the typing indicator immediately on trigger
        # release so the operator gets feedback while STT runs.
        mode = _load_ptt_mode()
        show_indicator = mode in ("bubbly", "bold", "big")
        if show_indicator:
            _set_typing_state("typing", mode)

        transcript = ""
        try:
            # Timeout scales with audio length: Groq Whisper generally needs
            # roughly real-time-ish processing plus upload overhead. Use
            # max(30s, 5 * duration + 30s) so long paragraphs don't get killed
            # at a hard 60s wall.
            stt_timeout = max(30, int(duration * 5) + 30)
            # Agent takes (L+R trigger, or the slide-keyboard AGENT toggle)
            # go to the bridge in execute mode so the response is spoken;
            # text takes stay transcribe-only.
            file_agent = _load_dictation_target() == "agent"
            bridge_mode = (
                "execute" if (was_agent_take or file_agent) else "transcribe_only"
            )
            r = subprocess.run(
                [
                    "curl",
                    "-s",
                    "-X",
                    "POST",
                    endpoint,
                    "-F",
                    f"audio=@{wavfile}",
                    "-F",
                    f"mode={bridge_mode}",
                    "-H",
                    "Accept: application/json",
                ],
                capture_output=True,
                text=True,
                timeout=stt_timeout,
            )
            data = json.loads(r.stdout)
            # transcribe_only returns {"text": ...}; execute returns {"transcript": ..., "response": ...}
            # Task-routed takes also carry {"routed": "task"} — the bridge already
            # filed the enriched goal, so ptt must NOT file a duplicate.
            transcript = data.get("text", data.get("transcript", ""))
            response = data.get("response", data.get("error", "")).strip()
            routed_task = data.get("routed", "") == "task"

            # Short accidental trigger presses often produce hallucinated single words
            # from controller/mic noise. Skip them instead of typing garbage.
            clean = transcript.lower().strip(".,!?;:\"'")
            if duration < 1.5 and clean in _SHORT_HALLUCINATIONS:
                log.info(f"Skipped short-noise hallucination: '{transcript}'")
                transcript = ""

            # Fast personal-vocabulary autocorrect (applies to PRO and BUBBLY)
            transcript = _apply_vocabulary(transcript)

            # Goal fork: preserve the vocab-corrected transcript before style
            # transforms (bubbly/bold/etc.) so goals get content, not formatting.
            # The slide-keyboard AGENT toggle counts as an agent take too.
            agent_take = (was_agent_take or file_agent) and bool(transcript)
            goal_text = transcript if (agent_take and transcript) else None
            if agent_take and goal_text:
                # Avatar prompt box: show what was heard going to the agent.
                _write_caption(goal_text, "heard")
            elif was_agent_take:
                # Agent take heard nothing: release the avatar (event-driven
                # window would otherwise wait on "sending" forever).
                _write_caption("", "idle")

            # Apply PRO / BUBBLY / CASUAL / BOLD / BIG style toggle (set by slide_keyboard.py mode button)
            if mode in ("bubbly", "casual", "bold", "big") and transcript:
                transcript = _transform_text(transcript, mode)

            if response:
                log.info(f"Response: {response}")
                if agent_take:
                    # Agent take answered: queue the goal file and the shared
                    # transcript log (slide-keyboard notepad) alongside the
                    # spoken response. Non-agent takes never reach here with
                    # a response (transcribe_only returns text only).
                    # Task-routed takes excluded: the bridge filed the enriched
                    # goal already; filing here would duplicate the queue.
                    if goal_text is not None:
                        if routed_task:
                            log.info(
                                "Task routed — goal filed by bridge, skipping duplicate"
                            )
                        else:
                            _write_goal(goal_text)
                        _append_transcript_log(
                            goal_text, response=response, target="agent"
                        )
                        _notify_hermex(
                            "Agent transcript", goal_text[:120], urgency="normal"
                        )
                if _take_still_current(take_id):
                    _goal_take = False
            elif transcript:
                if agent_take:
                    if goal_text is not None:
                        _write_goal(goal_text)
                        _append_transcript_log(goal_text, response="", target="agent")
                        _notify_hermex(
                            "Agent transcript", goal_text[:120], urgency="normal"
                        )
                    if _take_still_current(take_id):
                        _goal_take = False
                elif HEADLESS:
                    # No window to type into — speak instead. Goal takes above
                    # behave identically headless or not (file write, no
                    # /speak POST, no xdotool).
                    log.info(f"Output (headless/spoken): {transcript}")
                    _notify_hermex(
                        "Transcript ready", transcript[:120], urgency="normal"
                    )
                    _speak_headless(transcript)
                    _append_transcript_log(transcript, response="", target="headless")
                else:
                    target = _load_input_target()

                    # Only explicit clipboard target skips typing. Everything else goes
                    # through xdotool type — clipboard auto-paste proved unreliable in
                    # the operator's target windows.
                    use_clipboard = target == "clipboard"

                    log.info(
                        f"Output ({'clipboard' if use_clipboard else 'type'}): {transcript}"
                    )
                    _notify_hermex(
                        "Transcript ready", transcript[:120], urgency="normal"
                    )
                    time.sleep(_TYPE_SETTLE_MS / 1000.0)

                    if use_clipboard:
                        _set_clipboard_text(transcript)
                    elif _is_browser_window():
                        result = _send_browser_text(transcript)
                        if not result.get("ok"):
                            log.warning(f"Browser inject failed: {result.get('error')}")
                    else:
                        # Type into the window that was active when recording started.
                        # AntiMicroX or other overlays may have moved focus since then,
                        # so we restore it explicitly before typing. We do NOT search
                        # for the Hermes TUI — if the user clicked a different window,
                        # their voice goes there, not here.
                        global _focus_window
                        target_window = _resolve_type_target(_focus_window)
                        if target_window:
                            try:
                                subprocess.run(
                                    ["xdotool", "windowfocus", "--sync", target_window],
                                    env={
                                        **os.environ,
                                        "DISPLAY": os.environ.get("DISPLAY", ":0"),
                                    },
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    timeout=2,
                                )
                            except Exception:
                                pass

                        # Leading space was already decided before capture started.
                        _type_text_fast(transcript, mode, target_window=target_window)
            else:
                log.info("(nothing heard)")
                if _take_still_current(take_id):
                    _goal_take = False
        except Exception as ex:
            log.error(f"Error: {ex}")
            # Strip the home directory before this goes into a phone push
            # notification -- the full local path (or a transcript/stderr
            # fragment an exception happens to carry) has no business
            # leaving the machine. Local logs above keep the raw text.
            _notify_hermex(
                "Dictation failed",
                _sanitize_for_notify(str(ex)),
                urgency="high",
                sound=True,
            )
        finally:
            if show_indicator:
                _set_typing_state("idle")
    finally:
        _processing_lock.release()

    # Save a debug copy for later inspection.
    try:
        ts = time.strftime("%Y%m%d_%H%M%S")
        safe_text = (
            "".join(c if c.isalnum() else "_" for c in transcript)[:40]
            or "no_transcript"
        )
        debug_path = os.path.join(
            DEBUG_DIR, f"ptt_{ts}_{duration:.1f}s_rms{int(rms)}_{safe_text}.wav"
        )
        os.replace(wavfile, debug_path)
    except Exception:
        if wavfile and os.path.exists(wavfile):
            os.unlink(wavfile)


def on_press(key):
    global _ctrl_held, _goal_take, _last_f13_time
    log.debug("Key pressed: %s (vk=%s)", key, getattr(key, "vk", None))
    if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
        _ctrl_held = True
        return
    if key == keyboard.Key.f13:
        # 2026-09-15: reproduced live -- X11/antimicrox key-repeat fires
        # on_press() repeatedly for a single physical hold (observed: 11
        # F13 PRESSED events in ~1.15s, ~110ms apart) once the OS's normal
        # key-repeat kicks in on a held key. This function had no debounce
        # guard at all, so every repeat re-fired _mute_tts() and re-spawned
        # a start_recording() thread -- symptom: "only works for a split
        # second... it's not cutting off." start_recording() itself already
        # debounces on _last_f13_time/_DEBOUNCE_MS (see line ~959); reusing
        # that same clock here (read-only, no lock -- a debounce heuristic
        # tolerates the tiny race with start_recording()'s write) keeps a
        # key-repeat flood from doing anything at all past the first press.
        now = time.time()
        if not should_accept(now, _last_f13_time, _DEBOUNCE_MS):
            return
        # Own the clock here: start_recording() is not called on a Ctrl+F13
        # agent take, so without this the 40ms key-repeat events all passed
        # the read-only check above (observed 3 Ctrl+F13 lines 40ms apart).
        _last_f13_time = now
        # Dual trigger: L+R (Ctrl held) = agent take, R alone (F13) = text.
        # Ungated: Ctrl held during the press always routes to the agent
        # (bridge execute + spoken response + goal file). TAHUTI_GOALS=1 is
        # kept as a legacy alias for the same behavior.
        # Ask the devices whether Ctrl is down now; the remembered flag can
        # stick on after a missed release (ctrl_state.py, 2026-12-19).
        _goal_take = live_ctrl_down(_find_antimicrox_keyboard, _ctrl_held)
        if _goal_take:
            # Repeat-press guard (2026-10-31): one physical hold fires ~6
            # on_press events; only the first may summon/reset anything.
            global _last_agent_summon
            _fresh = (time.time() - _last_agent_summon) * 1000 > 1500
            _last_agent_summon = time.time()
            log.info("Ctrl+F13 PRESSED — agent take")
            if _fresh:
                _write_caption("", "listening")
            # L+R summons the avatar: pulse the Tahuti overlay animation so
            # the press is visible. Singleton via pidfile — key-repeat +
            # dual listeners fire on_press ~6x per physical hold, and
            # stacked overlays spam "Working" (seen 2026-10-31).
            # Fire-and-forget — a dead overlay must never break voice.
            #
            # Always reuse a live pulse now (fixed 2026-10-31) — this used
            # to kill-and-respawn on every genuinely separate press more
            # than 1.5s apart (the _fresh check below), even if the prior
            # pulse's 12s window was still showing. That wiped the first
            # take's "Done" state off-screen mid-flight and left a brief
            # window-less gap during kill/respawn — the actual cause of
            # "avatar timing is off" / "can't make calls back to back".
            # avatar_approval.py's --pulse now extends its own lifetime on
            # fresh caption activity instead of a fixed deadline, so simply
            # writing a new caption (done above) is enough for a second
            # real take to show up in the SAME still-open window. Only
            # spawn a new process when the old one actually isn't alive.
            try:
                _pp = "/tmp/tahuti-pulse.pid"
                _reuse = False
                try:
                    _old = int(open(_pp).read().strip())
                    # Zombie check (2026-10-31): start_new_session children
                    # are never reaped, so dead pulses linger as zombies and
                    # os.kill(pid, 0) wrongly reports them alive — nothing
                    # ever respawned. State Z = dead, reap and replace.
                    with open(f"/proc/{_old}/stat") as _sf:
                        _state = _sf.read().split()[2]
                    if _state != "Z":
                        os.kill(_old, 0)
                        _reuse = True
                    else:
                        try:
                            os.waitpid(_old, os.WNOHANG)
                        except Exception:
                            pass
                except Exception:
                    _reuse = False
                if not _reuse:
                    _proc = subprocess.Popen(
                        [
                            "/usr/bin/python3",
                            os.path.expanduser(
                                "~/master-ai-cli/ninja/avatar_approval.py"
                            ),
                            "--pulse",
                            "60",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
                    )
                    open(_pp, "w").write(str(_proc.pid))
            except Exception as exc:
                log.warning(f"avatar pulse failed: {exc}")
        else:
            log.info("F13 PRESSED — starting recording")
        # Mute TTS IMMEDIATELY on press — do not wait for the recording thread.
        # This is the barge-in interrupt: RT press should stop agent speech instantly.
        _mute_tts()
        # Ensure the recorder-ready gate is idle before starting, otherwise a
        # stale event from a previous failed take could let a ghost through.
        _recorder_ready.set()
        threading.Thread(
            target=start_recording, kwargs={"accepted_by_press": True}, daemon=True
        ).start()


def on_release(key):
    global _ctrl_held, _goal_take, take_seq
    log.debug("Key released: %s (vk=%s)", key, getattr(key, "vk", None))
    if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
        _ctrl_held = False
        return
    if key == keyboard.Key.f13:
        log.info("F13 RELEASED — stopping and sending")
        # Hold-to-show (2026-10-31): the avatar lives exactly as long as the
        # hold. Release dismisses the summon pulse; tool calls raise their
        # own windows via the runner. Never blocks the send path.
        # 2026-11-03 (operator spec): an AGENT take no longer kills the avatar
        # on release — the window is event-driven (avatar_approval.py) and
        # stays through sending/working/speaking, leaving when that is done.
        # A plain dictation take never had a pulse to keep, so it still ends here.
        # round-4 #3: the dictation branch kills the pulse through the shared
        # VERIFIED helper (uid + avatar_approval cmdline check), not blind.
        was_agent_take = False
        this_take = 0
        sending_time = 0.0
        if _goal_take:
            was_agent_take = True
            # round-5 finding #4: the take counter must advance ONLY on agent
            # takes. It used to bump every release, so a dictation take taken
            # later superseded the agent take's id and _take_still_current()
            # went False for a take that was still the newest AGENT take —
            # its finally never cleared the 'sending' caption again.
            take_seq = take_seq + 1  # this AGENT release owns a take id
            this_take = take_seq
            # round-4 finding #1: capturing a FRESH time.time() here always
            # differed from the stamp _write_caption writes a moment later,
            # so the "clear to idle" guard never matched. Use the stamp the
            # writer actually put on disk instead.
            sending_time = _write_caption("", "sending") or 0.0
        else:
            avatar_pulse.kill_avatar_pulse()
        threading.Thread(
            target=stop_and_send,
            args=(was_agent_take, sending_time, this_take),
            daemon=True,
        ).start()


log.info("Push-to-talk dictation (pynput — Hold RT to speak, release to type)")
log.info("F13=dictation")
log.info("Ctrl+C to quit.")


# ---------------------------------------------------------------------------
# Evdev fallback: pynput's X11 grab cannot see F13 injected by antimicrox
# (a uinput device).  Listen directly on the antimicrox keyboard event device.
# ---------------------------------------------------------------------------
def _make_fake_key():
    """Return the same singleton that pynput's own listener would pass to
    on_press/on_release for a physical F13. Using a bare _Fake class wouldn't
    equal `keyboard.Key.f13` under `==`, so the existing handler would drop it.
    keyboard.Key.f13 is a pynput Key enum member with vk=65482 — identical to
    what pynput's own x11 grab would deliver."""
    return keyboard.Key.f13


def _find_antimicrox_keyboard():
    """Re-enumerate /dev/input and return the antimicrox Keyboard Emulation device, or None.
    Called in a loop so that if antimicrox restarts and the uinput device gets
    re-numbered, we automatically re-attach without killing ptt_pynput."""
    try:
        import evdev  # type: ignore
    except ImportError:
        return None
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except (OSError, FileNotFoundError):
            continue
        if "antimicrox" in dev.name.lower() and "keyboard" in dev.name.lower():
            return dev
    return None


def _run_evdev_listener():
    """Listen for F13 on the antimicrox uinput keyboard device.

    NOTE: We deliberately do NOT use evdev.InputDevice.read_loop() — it
    silently fails to deliver events from certain uinput devices (proven on
    this box: raw os.read sees F13 press/release, evdev.read_loop sees
    nothing). Instead we do a manual select+os.read on the underlying fd
    and parse the 24-byte input_event struct ourselves."""
    import select as _select
    import struct as _struct

    # Without this the Ctrl state below stays local to this thread and L+R
    # (Ctrl+F13) is taken as plain dictation.
    global _ctrl_held

    f13 = _make_fake_key()
    backoff = 1.0
    while True:
        target = _find_antimicrox_keyboard()
        if target is None:
            log.warning(
                "antimicrox keyboard device not found; retrying in %.1fs", backoff
            )
            time.sleep(backoff)
            backoff = min(backoff * 2, 10.0)
            continue
        path = target.path
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as e:
            log.warning("Evdev fallback could not open %s: %s", path, e)
            time.sleep(1.0)
            continue
        # NOTE: We no longer grab the device exclusively. Instead, we read all
        # events passively and only act on F13. Other keys (Escape, Enter, etc.)
        # flow through to X11 normally so AntiMicroX button mappings work.
        backoff = 1.0
        log.info(
            "Evdev fallback listening on %s (%s) for F13 (passive mode)",
            path,
            target.name,
        )
        try:
            while True:
                r, _, _ = _select.select([fd], [], [], 0.5)
                if not r:
                    continue
                try:
                    buf = os.read(fd, 24)
                except BlockingIOError:
                    continue
                if len(buf) < 24:
                    continue
                # struct input_event { long tv_sec; long tv_usec; __u16 type; __u16 code; __s32 value; }
                _, _, ev_type, ev_code, ev_value = _struct.unpack("llHHi", buf)
                # EV_KEY = 1, KEY_F13 = 0xb7 (183)
                # Track Ctrl on the antimicrox device so Ctrl+F13 can be detected
                # as a goal take regardless of whether X11/pynput saw the modifier.
                if ev_type == 1 and ev_code in (29, 97):  # KEY_LEFTCTRL, KEY_RIGHTCTRL
                    _ctrl_held = ev_value in (1, 2)
                    continue
                # Only handle F13 — let all other keys pass through to X11
                if ev_type == 1 and ev_code == 0xB7:
                    if ev_value == 1:
                        on_press(f13)
                    elif ev_value == 0:
                        on_release(f13)
        except OSError as e:
            # ENODEV or similar — antimicrox restarted and the uinput node
            # went away. Close the dead handle, loop back, re-enumerate.
            log.warning(
                "Evdev listener lost device %s: %s — will re-enumerate", path, e
            )
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            time.sleep(0.3)


# Both overlaid to the F13 keysym by fix-f13-keymap.sh / controller-profile-switcher.sh
# (`xmodmap -e "keycode 191 = F13"` and `... 202 = F13`). Two raw X11 keycodes carry
# F13 here because antimicrox's uinput backend can synthesize this trigger as either
# kernel KEY_F13 (evdev 183 -> X11 keycode 191) or KEY_F24 (evdev 194 -> X11 keycode
# 202) depending on which slot/profile state fired — see trigger index="6" vs "5" in
# the loaded .amgp. keysym_to_keycode() only ever resolves ONE of the two (2026-10-06:
# confirmed it picked 191), so a grab built from it silently left the other keycode
# ungrabbed and X11 kept delivering literal "F13" to whatever window had focus every
# time the trigger happened to fire through that second path. Grab both, unconditionally.
_F13_KEYCODES = (191, 202)


def _run_x11_f13_grab():
    """Globally grab both F13-overlaid KEYCODES (not the device, not just one
    keysym resolution) so X11 stops delivering either of them to whatever
    window has focus.

    2026-09-08: reproduced live — F13 presses were landing as literal "F13"
    text in the focused window (a terminal with no F13 binding), because the
    evdev fallback above deliberately reads passively (see its comment) so
    every OTHER AntiMicroX-mapped key keeps flowing to X11 normally. An
    exclusive EVIOCGRAB on the device was tried before and reverted for
    exactly that reason — it would silence every button on this device, not
    just F13. XGrabKey is the selective tool: it grabs a keycode server-wide
    regardless of which device injects it, and leaves everything else alone.
    The actual PTT start/stop logic still comes entirely from the evdev
    listener above — this thread only has to keep draining the grabbed
    keys' events off this connection so they never escape to focus.

    Grabbing by raw keycode (not a keysym lookup) also means this no longer
    needs to wait for the xmodmap overlay to land first: XGrabKey operates
    on the keycode itself, independent of whatever symbol X11 currently
    maps it to."""
    try:
        from Xlib import X
        from Xlib import display as _xdisplay
    except ImportError:
        log.warning(
            "python-xlib not available — F13 will keep leaking to focused windows"
        )
        return
    backoff = 1.0
    while True:
        try:
            disp = _xdisplay.Display()
            root = disp.screen().root
            grabbed = []
            for keycode in _F13_KEYCODES:
                try:
                    root.grab_key(
                        keycode, X.AnyModifier, True, X.GrabModeAsync, X.GrabModeAsync
                    )
                    grabbed.append(keycode)
                except Exception as e:
                    log.warning("X11 F13 grab failed for keycode=%s (%s)", keycode, e)
            if not grabbed:
                log.warning(
                    "Could not grab any F13 keycode %s — retrying in %.1fs",
                    _F13_KEYCODES,
                    backoff,
                )
                disp.close()
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
                continue
            disp.sync()
            log.info(
                "X11 F13 grab active (keycodes=%s) — F13 will no longer reach focused windows",
                grabbed,
            )
            backoff = 1.0
            while True:
                disp.next_event()  # drain grabbed KeyPress/KeyRelease; PTT logic lives in the evdev thread
        except Exception as e:
            log.warning("X11 F13 grab lost/failed (%s) — retrying in %.1fs", e, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 10.0)


# A leaked recorder from a previous instance survives a service restart and
# keeps the controller mic open, clicking the headset. Clear them before we
# start listening.
_reap_orphan_recorders()

# Start evdev listener thread (does the actual F13 capture)
import threading as _thr

_evdev_thread = _thr.Thread(target=_run_evdev_listener, daemon=True, name="evdev-f13")
_evdev_thread.start()

# Start X11 F13 grab thread (stops F13 from leaking into focused windows —
# purely a suppression layer, the evdev thread above still does the PTT work).
# Headless: no X server to grab from and no pynput listener to run — the evdev
# thread above is the whole trigger path. Park the main thread so the daemon
# threads stay alive.
if HEADLESS or not hasattr(keyboard, "Listener"):
    log.info("skipping X11 F13 grab + pynput listener (no X listener: evdev only)")
    try:
        _thr.Event().wait()
    except KeyboardInterrupt:
        log.info("Stopped.")
else:
    _x11_grab_thread = _thr.Thread(
        target=_run_x11_f13_grab, daemon=True, name="x11-f13-grab"
    )
    _x11_grab_thread.start()

    with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
        try:
            listener.join()
        except KeyboardInterrupt:
            log.info("Stopped.")
