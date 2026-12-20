#!/usr/bin/env python3
"""
slide_keyboard.py — Floating, centered on-screen keyboard.

Replaces Onboard (its accessibility "scanner" mode never moved off the
backtick key — confirmed broken independent of the controller, 2026-06-16).

No scanner, no highlight-and-select. Every key is a real GTK button:
click it (controller A + L-stick-as-mouse, or a real mouse) and it sends
that keystroke straight to whatever window currently has focus, via
xdotool. The keyboard window itself never takes focus
(set_accept_focus(False)), so the target window stays focused throughout.

Trigger: Guide button (AntiMicroX sends F14) pops it up centered on screen,
styled to match the controller-legend HUD (same dark/orange theme, rounded
panel) so it reads as part of the same floating-overlay family instead of
a separate full-width dock. Press F14 again to pop it back down.
"""

import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import warnings

import httpx

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

# GTK3 deprecation noise is not useful in production.
warnings.filterwarnings("ignore", category=DeprecationWarning)

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import focus_guard
import voice_toggle
from ai_controller_paths import config_dir, ensure_config_dir
from text_styles import to_bold, to_cursive, to_old_english
from theme import load_theme, next_theme, save_theme

# Shared with ptt_pynput.py: PRO = plain text, BUBBLY = cursive + emoji
ensure_config_dir()
PTT_MODE_FILE = os.path.join(config_dir(), "ptt_mode")
INPUT_TARGET_FILE = os.path.join(config_dir(), "ai_controller_input_target")
DICTATION_TARGET_FILE = os.path.join(config_dir(), "ai_controller_dictation_target")
TYPING_STATE_FILE = "/tmp/ptt_typing_state"

# Persistent snippet pins — separate from the OS clipboard (which a single
# new copy silently overwrites). These live in the empty strip to the right
# of the arrow/space row and survive until explicitly unpinned.
PINS_FILE = os.path.join(config_dir(), "pinned_snippets.json")
# 2026-09-07: pins moved to their own row (grid row -1, above row 0) --
# each pin is 2 grid-columns wide, so 7 slots + the 1-wide "+ pin" button
# = 15 columns, same width as row 0's number row.
PIN_SLOTS = 7
DEFAULT_PINS = [
    {"label": "hermes", "text": "gnome-terminal -- hermes --tui", "exec": True},
    {"label": "claude", "text": "gnome-terminal -- claude", "exec": True},
    {"label": "desktop", "text": "gnome-terminal -- hermes desktop", "exec": True},
    {"label": "sensei", "text": "xdg-open http://127.0.0.1:8796/", "exec": True},
    {"label": "qwen", "text": "gnome-terminal -- qwen", "exec": True},
    {"label": "dashboard", "text": "xdg-open http://127.0.0.1:8796/", "exec": True},
    {
        "label": "update",
        "text": "gnome-terminal -- bash -c \"python3 ~/ai-controller/scripts/whats_new.py; read -rp 'Press Enter to close '\"",
        "exec": True,
    },
]

# 2026-09-24: automatic per-pin variant discovery (Elijah: "we don't want to
# have to say add it. it naturally looks and sees if it has any other pins
# or toggles and adds them"). Every pinned command's --help text is handed
# to a local model, which decides which lines are real alternate launch
# modes (desktop/web/update/etc.) -- see _discover_variants_worker. Runs on
# a background thread from _on_pin_add so the keyboard UI never blocks on
# a model call; qwen3-vl:8b is the only general-purpose model actually
# installed on this machine right now (checked live, not from memory --
# the qwen2.5 models some scripts assume are NOT present).
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
VARIANT_DISCOVERY_MODEL = os.environ.get("VARIANT_DISCOVERY_MODEL", "qwen2.5vl:3b")
VARIANT_DISCOVERY_TIMEOUT = 240  # seconds -- qwen3-vl:8b is CPU-bound and slow;
# measured live: ~50-90s just for "reply with OK" (it always generates a full
# <think> block first, ~180 tokens, regardless of think:false -- this Ollama
# build doesn't honor that param for this model). The real prompt (help text
# + a JSON array) runs longer. Backgrounded via threading.Thread so this
# never blocks the keyboard UI either way.

ROWS_LOWER = [
    ["`", "esc", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", "bksp"],
    ["tab", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "[", "]", "\\"],
    ["a", "s", "d", "f", "g", "h", "j", "k", "l", ";", "'", "enter"],
    ["shift", "z", "x", "c", "v", "b", "n", "m", ",", ".", "/", "shift"],
    ["left", "down", "up", "right", "space", "⇧tab"],
]
ROWS_UPPER = [
    ["~", "esc", "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "_", "+", "bksp"],
    ["tab", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", "{", "}", "|"],
    ["A", "S", "D", "F", "G", "H", "J", "K", "L", ":", '"', "enter"],
    ["shift", "Z", "X", "C", "V", "B", "N", "M", "<", ">", "?", "shift"],
    ["left", "down", "up", "right", "space", "⇧tab"],
]

# keys that send a named X11 key (xdotool key ...) instead of a literal char
SPECIAL = {
    "esc": "Escape",
    "bksp": "BackSpace",
    "tab": "Tab",
    "enter": "Return",
    "space": "space",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "⇧tab": "shift+Tab",
}
LABELS = {
    "esc": "Esc",
    "bksp": "⌫",
    "tab": "Tab ⇥",
    "enter": "Enter ↵",
    "space": "Space",
    "left": "←",
    "right": "→",
    "up": "↑",
    "down": "↓",
    "shift": "⇧",
    "⇧tab": "⇧Tab\n(cycle)",
}


# Same dark/orange family as controller-legend.py's HUD, so the two read as
# one floating-overlay system instead of unrelated widgets.
def _modifier_state():
    """Return (ctrl, alt, shift) from live X11 keyboard state.

    Query X11 directly via python-xlib rather than GTK. The keyboard window
    never takes focus (set_accept_focus(False)), so GTK/Gdk's modifier
    state can lag or miss synthetic modifier events from the controller.
    X11's global keymap state matches real-keyboard behaviour so
    Ctrl/Shift/Alt held by the controller are detected.
    """
    try:
        import Xlib.display

        disp = Xlib.display.Display()
        keymap = disp.query_keymap()
        # Standard X11 modifier keycodes:
        #   Control_L = 37, Control_R = 109
        #   Shift_L = 50, Shift_R = 62
        #   Alt_L (Mod1) = 64, Alt_R = 108
        ctrl = bool(keymap[37 >> 3] & (1 << (37 & 7))) or bool(
            keymap[109 >> 3] & (1 << (109 & 7))
        )
        shift = bool(keymap[50 >> 3] & (1 << (50 & 7))) or bool(
            keymap[62 >> 3] & (1 << (62 & 7))
        )
        alt = bool(keymap[64 >> 3] & (1 << (64 & 7))) or bool(
            keymap[108 >> 3] & (1 << (108 & 7))
        )
        disp.close()
        return ctrl, alt, shift
    except Exception:
        return False, False, False


HUD_ORANGE = load_theme().accent  # used by the "Typing…" markup strings


def _build_css(theme):
    hud = theme.accent
    return f"""
window {{ background-color: transparent; }}
#panel {{
    background-color: {theme.background};
    border: 2px solid {hud};
    border-radius: 16px;
}}
#drag-handle {{
    background-color: {theme.surface};
    border: 1px solid {theme.border};
    border-radius: 8px;
}}
.handle-label {{
    color: {theme.text_secondary};
    font-family: monospace;
    font-size: 9px;
}}
button {{
    background-image: none;
    background-color: {theme.surface};
    color: {theme.text};
    border: 1px solid {theme.border};
    border-radius: 5px;
    font-family: monospace;
    font-size: 11px;
    min-width: 26px;
    min-height: 26px;
    padding: 2px;
}}
button:hover {{ background-color: {theme.border}; }}
button.special {{ background-color: {theme.surface}; color: {hud}; border-color: {hud}; }}
button.mode {{ background-color: {theme.surface}; color: {hud}; border-color: {hud}; font-weight: bold; padding: 1px 7px; }}
button.mode-active {{ background-color: {hud}; color: {theme.surface}; border-color: {hud}; font-weight: bold; padding: 1px 7px; }}
button.mode-toggle {{ background-color: {theme.surface}; color: {hud}; border-color: {hud}; font-weight: bold; font-size: 20px; letter-spacing: 2px; min-width: 100px; min-height: 34px; padding: 3px 10px; }}
.shelf-title {{ color: {hud}; font-weight: bold; font-size: 9px; margin-bottom: 3px; }}
button.pin {{ background-color: {theme.surface}; color: {theme.pin}; border-color: {theme.border}; font-size: 9px; }}
button.pin:hover {{ background-color: {theme.border}; }}
button.pin-add {{ background-color: {theme.surface}; color: {theme.text_secondary}; border-color: {theme.border}; }}
button.pin-add:hover {{ background-color: {theme.border}; color: {theme.pin}; }}
""".encode()


CSS = _build_css(load_theme())


_AUTH_PROMPT_CLASSES = {"gcr-prompter", "polkit-gnome-authentication-agent-1"}


def _window_wm_classes(window_id):
    """Return the lowercased WM_CLASS instance/class strings for a window.

    xdotool on this machine (3.20160805.1) has no `getwindowclassname`
    subcommand -- confirmed via `xdotool help` (only getactivewindow/
    getwindowfocus/getwindowname/getwindowpid/getwindowgeometry exist), so
    a naive `xdotool getwindowclassname` check always raises and silently
    fails closed. Shells out to `xprop` instead, which is present and gives
    ground-truth WM_CLASS.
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


def _window_exists(window_id):
    """True if the X window id is still alive (xwininfo fails for a gone one)."""
    try:
        return (
            subprocess.run(
                ["xwininfo", "-id", str(window_id)],
                env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            ).returncode
            == 0
        )
    except Exception:
        return True  # can't tell: keep the old behaviour


def _resolve_target(frozen_win):
    """If a recognized security prompt has become active since the keyboard
    opened, retarget to it instead of chasing the stale snapshot.

    Bug: _focus_target_win is captured once, in _toggle_main_thread, when
    the keyboard opens. If a keyring/polkit dialog appears *after* that --
    the normal case: open the keyboard, then click something that triggers
    the prompt -- every key click calls focus_guard.guarded_type/guarded_key
    against the stale window. ensure_focus() tries to reactivate that old
    window, fails (the dialog holds focus), and raises FocusLostError, which
    send() catches and only logs -- so keys appear to silently do nothing.
    Confirmed live 2026-09-04 alongside the identical bug in ptt_pynput.py's
    PTT dictation path.
    """
    current = focus_guard.active_window()
    # The window captured at open can be gone by the time a key is tapped (a
    # short-lived popup such as Tahuti's run card was active when the keyboard
    # opened). Every key then failed with "could not focus" and nothing typed
    # for days (confirmed live 2026-12-11). Follow the user's real window.
    if (
        current
        and frozen_win
        and current != frozen_win
        and not _window_exists(frozen_win)
    ):
        log.info(f"Typing target {frozen_win} is gone — retargeting to {current}")
        return current
    if not current or current == frozen_win:
        return frozen_win
    matched = _window_wm_classes(current) & _AUTH_PROMPT_CLASSES
    if not matched:
        return frozen_win
    log.info(
        f"Auth prompt appeared while keyboard open ({next(iter(matched))}) — retargeting"
    )
    return current


def send(key, ctrl=False, alt=False, shift=False, target_win=None):
    """Send `key` to `target_win`, verified focused first.

    The keyboard window never takes focus (see class docstring), so every
    keystroke used to fire at whatever xdotool considered "active" with no
    check at all. If anything nudged focus elsewhere between opening the
    keyboard and this click -- confirmed live: a typed sequence once landed
    in an unrelated terminal instead of the intended dialog -- it went
    wherever focus actually was, silently. Now it either lands where the
    user is looking at, or it's skipped and logged -- never a silent
    mistype into the wrong window.
    """
    if key == "shift":
        return
    log.info(
        "tap key=%r target=%s active=%s",
        key,
        target_win,
        focus_guard.active_window(),
    )
    try:
        if ctrl or alt or shift:
            prefix = (
                ("ctrl+" if ctrl else "")
                + ("alt+" if alt else "")
                + ("shift+" if shift else "")
            )
            key_spec = prefix + (SPECIAL[key] if key in SPECIAL else key.lower())
            focus_guard.guarded_key(target_win, key_spec)
        elif key in SPECIAL:
            focus_guard.guarded_key(target_win, SPECIAL[key])
        else:
            focus_guard.guarded_type(target_win, key)
    except focus_guard.FocusLostError as exc:
        log.warning(f"{exc} — key '{key}' not sent")


# tmux's named-key spellings differ from xdotool's (SPECIAL above uses
# xdotool names, e.g. "Return"/"BackSpace") -- only maps the keys SPECIAL
# already defines, plus the one modifier combo it already handles.
_TMUX_KEY_NAMES = {
    "Escape": "Escape",
    "BackSpace": "BSpace",
    "Tab": "Tab",
    "Return": "Enter",
    "space": "Space",
    "Left": "Left",
    "Right": "Right",
    "Up": "Up",
    "Down": "Down",
    "shift+Tab": "S-Tab",
}


def _agent_session_name() -> str:
    """Same lookup order as master_ai_autostart.sh, so this always targets
    whichever session that script actually started Sensei in."""
    name = os.environ.get("SENSEI_SESSION_NAME", "").strip()
    if name:
        return name
    try:
        with open(
            os.path.expanduser("~/.master_ai_session_name"), "r", encoding="utf-8"
        ) as f:
            name = f.read().strip()
            if name:
                return name
    except Exception:
        pass
    return "master-ai"


def _send_to_agent(key, ctrl=False, alt=False, shift=False) -> None:
    """Forward a slide-keyboard keystroke into the Sensei terminal (a tmux
    session, see _agent_session_name) instead of injecting it into
    whatever X11 window has focus -- the 'agent' input-target mode.

    tmux send-keys uses its own C-/M-/S- modifier syntax, not xdotool's
    "ctrl+"/"alt+"/"shift+" prefixes send() above uses, so this builds its
    own key-spec rather than reusing send()'s. Plain text (a single
    character, or a whole pinned snippet) goes through -l so tmux treats
    it as literal typed text and never tries to interpret it as a key
    name.
    """
    if key == "shift":
        return
    session = _agent_session_name()
    try:
        if key in SPECIAL or ctrl or alt:
            if key in SPECIAL:
                name = _TMUX_KEY_NAMES.get(SPECIAL[key], SPECIAL[key])
            elif shift:
                name = key.upper()
            else:
                name = key.lower()
            prefix = ("C-" if ctrl else "") + ("M-" if alt else "")
            subprocess.run(
                ["tmux", "send-keys", "-t", session, prefix + name], check=False
            )
        else:
            text = key.upper() if shift and len(key) == 1 else key
            subprocess.run(
                ["tmux", "send-keys", "-t", session, "-l", "--", text], check=False
            )
    except Exception:
        log.warning("agent-target send failed", exc_info=True)


_VARIANT_DISCOVERY_PROMPT = """Task: read a CLI tool's --help text and pull out its alternate launch
subcommands as a JSON array. A "launch subcommand" is any line in the
Commands/Usage list that starts a genuinely different mode of the same
tool -- a GUI/desktop mode, a web-server mode, an update/upgrade action,
a TUI mode. Skip flags for output formatting, help, completion scripts,
or anything that isn't really "a different way to run this tool."

Worked example. Given this help text for a tool called "widget":

  Commands:
    widget completion       generate shell completion
    widget [project]        start widget tui   [default]
    widget web               start widget server and open web interface
    widget upgrade [target]  upgrade widget to the latest version

The correct output is exactly:
[{{"suffix": "Web", "text": "widget web"}}, {{"suffix": "Upd", "text": "widget upgrade"}}]

("completion" was skipped -- it's not a launch mode. "[project]" was
skipped -- that's the plain default invocation, already handled
separately.)

Now do the same for the real tool "{cmd}". Reply with ONLY the JSON array,
nothing else -- no explanation, no markdown fences. Return at most 3
elements. Return [] only if truly nothing like this exists.

--- help text for {cmd} ---
{help_text}
--- end help text ---

JSON array:"""


def _discover_pin_variants(base_cmd):
    """Given a pinned command string (e.g. "hermes" or "hermes --tui"),
    try to discover its real alternate launch modes by reading --help and
    asking a local model which lines are genuine variants. Returns a list
    of {suffix, text} dicts (possibly empty) -- never raises, never blocks
    longer than VARIANT_DISCOVERY_TIMEOUT plus a few seconds for --help
    itself. Safe to call from a background thread (does no GTK/file I/O).
    """
    first_token = (base_cmd or "").strip().split(None, 1)[:1]
    if not first_token:
        return []
    exe = first_token[0]
    if not shutil.which(exe):
        return []  # not a real command on PATH -- e.g. an xdg-open/curl one-liner

    help_text = ""
    for flag in ("--help", "-h"):
        try:
            r = subprocess.run([exe, flag], capture_output=True, text=True, timeout=10)
            help_text = (r.stdout or "") + (r.stderr or "")
            if help_text.strip():
                break
        except Exception:
            continue
    if not help_text.strip():
        return []

    help_text = help_text[:6000]  # keep the prompt bounded for a slow local model

    try:
        r = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": VARIANT_DISCOVERY_MODEL,
                "messages": [
                    {
                        "role": "user",
                        "content": _VARIANT_DISCOVERY_PROMPT.format(
                            cmd=exe, help_text=help_text
                        ),
                    }
                ],
                "stream": False,
            },
            timeout=VARIANT_DISCOVERY_TIMEOUT,
        )
        r.raise_for_status()
        reply = r.json().get("message", {}).get("content", "")
    except Exception:
        log.warning("variant discovery: ollama call failed", exc_info=True)
        return []

    match = re.search(r"\[.*\]", reply, re.DOTALL)
    if not match:
        return []
    try:
        raw = json.loads(match.group(0))
    except Exception:
        return []

    variants = []
    for item in raw[:3]:
        if not isinstance(item, dict):
            continue
        suffix = str(item.get("suffix", "")).strip()[:10]
        text = str(item.get("text", "")).strip()
        if not text or not suffix:
            continue
        # 2026-09-24: the model doesn't reliably keep the "{cmd} " prefix on
        # `text` even though the prompt asks for it (measured live: correct
        # for "opencode", dropped for "hermes" -> just "dashboard" instead
        # of "hermes dashboard", which would type the bare word instead of
        # running the command). Guarantee it in code instead of trusting
        # the model to follow that instruction every time.
        if text.split(None, 1)[0] != exe:
            text = f"{exe} {text}"
        variants.append({"suffix": suffix, "text": text})
    return variants


class SlideKeyboard(Gtk.Window):
    # Width fits the key grid and mode bar only (no voice-profile shelf).
    # 2026-09-07: condensed from 860x300 -- was taking up far more screen
    # than the key grid needed, scaled down together with the button/font
    # CSS below so nothing clips or overflows.
    WIDTH = 680
    HEIGHT = 276  # +14 for the bigger mode-toggle button (Olde legibility, 2026-09-07)
    POP_OFFSET = 36  # px it rises from on pop-in, for the "pop" feel

    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)  # NEVER steal focus from the target window
        self.set_app_paintable(True)
        # Drag state for grab-anywhere moves on this override-redirect popup.
        self._drag_active = False
        self._drag_offset_x = 0
        self._drag_offset_y = 0

        # RGBA visual so the window background can be fully transparent —
        # without this the rounded #panel corners would show square behind
        # them (same pattern as controller-legend.py / hud_keyboard_gui.py).
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.set_visual(visual)

        self.css_provider = Gtk.CssProvider()
        self.css_provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, self.css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.shift_on = False

        # Outer styled panel (the rounded orange-bordered box) wraps the key
        # grid, matching the legend HUD's visual language.
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.panel.set_name("panel")
        self.panel.set_margin_start(7)
        self.panel.set_margin_end(7)
        self.panel.set_margin_top(7)
        self.panel.set_margin_bottom(7)
        self.add(self.panel)

        # DRAG HANDLE — a thin labeled bar at the very top of the panel.
        # The keyboard is dense buttons; without a dedicated non-button area,
        # the window-level drag never fires (every click lands on a button
        # widget that swallows the event). This handle gives a visible
        # grabbable target anywhere along the top of the keyboard.
        self.drag_handle = Gtk.EventBox()
        self.drag_handle.set_name("drag-handle")
        self.drag_handle.set_above_child(False)
        self.drag_handle.connect("realize", self._on_drag_handle_realize)
        handle_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        handle_row.set_margin_start(6)
        handle_row.set_margin_end(6)
        handle_row.set_margin_top(3)
        handle_row.set_margin_bottom(3)
        handle_label = Gtk.Label(label="\u2261  drag")
        handle_label.set_xalign(0.5)
        handle_label.get_style_context().add_class("handle-label")
        handle_row.pack_start(handle_label, True, True, 0)
        self.drag_handle.add(handle_row)
        self.drag_handle.connect("button-press-event", self._on_handle_drag_begin)
        self.drag_handle.connect("motion-notify-event", self._on_handle_drag_motion)
        self.drag_handle.connect("button-release-event", self._on_handle_drag_end)
        self.panel.pack_start(self.drag_handle, False, False, 0)

        # CONTENT ROW: the existing button grid + typing indicator go here.
        self.content_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.panel.pack_start(self.content_row, True, True, 0)

        # LEFT COLUMN: mode bar across the top + key grid below it.
        self.left_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_row.pack_start(self.left_col, True, True, 0)

        # Mode bar: buttons left-to-right, ending at PRO.
        self.mode_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.mode_bar.set_margin_start(6)
        self.mode_bar.set_margin_end(6)
        self.mode_bar.set_margin_top(4)
        self.mode_bar.set_spacing(6)
        self.left_col.pack_start(self.mode_bar, False, False, 0)

        # One button, cycling, same shape as the voice toggle next to it --
        # 2026-09-07: used to be 5 separate buttons crammed side by side,
        # which left no room for Olde's Fraktur glyphs to actually be
        # readable. Now there's one button sized like the old "casual"
        # button, showing only the active mode at full size.
        self.mode_btn = Gtk.Button(
            label=self._mode_display_label(self._load_ptt_mode())
        )
        self.mode_btn.get_style_context().add_class("mode-toggle")
        self.mode_btn.connect("clicked", self._on_mode_cycle)
        self.mode_bar.pack_start(self.mode_btn, False, False, 0)

        # SETUP: same wide toggle shape as the other mode-bar buttons.
        # Reopens the setup wizard (controller_setup.py) in a terminal --
        # voice tuning on the shared profile, avatar settings, Telegram --
        # so setup is one tap from the keyboard, never a hunt for a command.
        self.setup_btn = Gtk.Button(label="SETUP")
        self.setup_btn.get_style_context().add_class("mode")
        self.setup_btn.connect("clicked", self._on_setup)
        self.mode_bar.pack_start(self.setup_btn, False, False, 0)

        # Voice toggle: cycles between unlocked voice packs (aria ↔ joe).
        self.voice_btn = Gtk.Button(label=self._voice_label())
        self.voice_btn.get_style_context().add_class("mode")
        self.voice_btn.connect("clicked", self._on_voice_toggle)
        self.mode_bar.pack_end(self.voice_btn, False, False, 0)

        # TAHUTI: on/off for his own agent (a ~130 MB process). Off frees the
        # memory and keeps it from restarting itself; on wakes him.
        self.tahuti_btn = Gtk.Button(label=self._tahuti_label())
        self.tahuti_btn.get_style_context().add_class("mode")
        self.tahuti_btn.connect("clicked", self._on_tahuti_toggle)
        self.mode_bar.pack_end(self.tahuti_btn, False, False, 0)

        # Input target toggle: type directly vs copy to clipboard only.
        self.target_btn = Gtk.Button(label=self._target_label())
        self.target_btn.get_style_context().add_class("mode")
        self.target_btn.connect("clicked", self._on_target_toggle)
        self.mode_bar.pack_end(self.target_btn, False, False, 0)

        # Theme toggle: cycles through the 7 belts live (no restart).
        self.theme_btn = Gtk.Button(label="🎨 " + load_theme().name)
        self.theme_btn.get_style_context().add_class("mode")
        self.theme_btn.connect("clicked", self._on_theme_toggle)
        self.mode_bar.pack_end(self.theme_btn, False, False, 0)

        self.grid = Gtk.Grid(column_spacing=4, row_spacing=4)
        self.grid.set_margin_start(6)
        self.grid.set_margin_end(6)
        self.grid.set_margin_top(4)
        self.grid.set_margin_bottom(6)
        self.left_col.pack_start(self.grid, True, True, 0)
        self._build_keys()

        # TYPING INDICATOR: replaces the keyboard content while Unicode modes
        # emit long text. Centered in the panel, same dark/orange theme.
        self.typing_indicator = Gtk.Label(label="")
        self.typing_indicator.set_name("typing-indicator")
        self.typing_indicator.set_markup(
            f'<span font="16" weight="bold" color="{HUD_ORANGE}">✨  Typing...</span>'
        )
        self.typing_indicator.set_margin_start(40)
        self.typing_indicator.set_margin_end(40)
        self.typing_indicator.set_margin_top(30)
        self.typing_indicator.set_margin_bottom(30)
        self.content_row.pack_start(self.typing_indicator, True, True, 0)
        self.typing_indicator.hide()

        self.sw = screen.get_width()
        self.sh = screen.get_height()
        self.center_x = (self.sw - self.WIDTH) // 2
        self.center_y = (self.sh - self.HEIGHT) // 2
        self.hidden_y = self.center_y + self.POP_OFFSET

        # Gtk.WindowType.POPUP windows are override-redirect — the window
        # manager never sizes them, so set_default_size() before realization
        # is a no-op (this is why the window showed up as a stray 10x10 box
        # at 10,10). Force the size with resize(), then show_all() once to
        # realize it, then move off-screen (opacity 0) and park centered.
        # Toggling pops it in/out via combined move + fade, no further
        # show()/hide() calls, which sidesteps any more realize-timing
        # surprises.
        self.resize(self.WIDTH, self.HEIGHT)
        self.show_all()
        self.move(self.center_x, self.hidden_y)
        self.set_opacity(0.0)
        self.visible_state = False
        self._anim_id = None
        self._focus_target_win = None  # snapshotted when the keyboard opens

        # This window sits mapped and centered on-screen at all times, even
        # in its "hidden" (opacity 0) resting state -- an invisible window is
        # still solid to the mouse unless its input shape says otherwise, so
        # every click/hover under its footprint (whatever app that happens to
        # be) silently never reached the real target. Same bug class as the
        # controller-legend HUD, just never fixed here in the first place.
        self.connect(
            "realize", lambda *_: self._apply_input_passthrough(not self.visible_state)
        )
        self.connect(
            "map-event",
            lambda *_: self._apply_input_passthrough(not self.visible_state),
        )
        self._apply_input_passthrough(True)

        # The screen can change size after we start (a TV settling its mode at
        # boot, a resolution change), which left the keyboard parked off-screen.
        screen.connect("size-changed", self._remeasure_screen)
        screen.connect("monitors-changed", self._remeasure_screen)

        # Poll typing state from ptt_pynput.py so the keyboard can transform
        # into a typing indicator while Unicode modes emit.
        self._typing_poll_id = GLib.timeout_add(100, self._check_typing_state)

        # Mouse events on the popup itself handle window dragging (since
        # override-redirect windows have no WM titlebar). Any drag that doesn't
        # land on a clickable widget (button, etc.) moves the whole keyboard.
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON_MOTION_MASK
        )
        self.connect("button-press-event", self._on_window_button_press)
        self.connect("button-release-event", self._on_window_button_release)
        self.connect("motion-notify-event", self._on_window_motion)

    def _on_window_button_press(self, widget, event):
        # Only primary button drags the window; ignore clicks on actual buttons
        # (they have their own handlers and event propagation stops there).
        if event.button == 1 and not self._drag_active:
            # Record offset so the window doesn't snap to the top-left of click.
            self._drag_offset_x = int(event.x)
            self._drag_offset_y = int(event.y)
            self._drag_active = True
        return False

    def _on_window_button_release(self, widget, event):
        if event.button == 1:
            self._drag_active = False
        return False

    def _on_window_motion(self, widget, event):
        if not self._drag_active:
            return False
        # event.x_root/y_root are in screen coordinates.
        new_x = int(event.x_root - self._drag_offset_x)
        new_y = int(event.y_root - self._drag_offset_y)
        new_x, new_y = self._clamp_to_screen(new_x, new_y)
        self.move(new_x, new_y)
        # Update center tracking so the next pop animation stays relative to
        # wherever the user placed it.
        self.center_x = new_x
        self.center_y = new_y
        self.hidden_y = self.center_y + self.POP_OFFSET
        return False

    # ─── DRAG HANDLE ────────────────────────────────────────────────
    # The keyboard is dense buttons; the window-level handlers above only
    # fire on empty (non-button) regions, of which there are none. The
    # handle bar at the top of the panel is non-interactive chrome, so
    # button-press events reach our handler and we can drag from there.

    def _on_handle_drag_begin(self, _widget, event):
        if event.button == 1:
            pos_x, pos_y = self.get_position()
            self._drag_offset_x = int(event.x_root - pos_x)
            self._drag_offset_y = int(event.y_root - pos_y)
            self._drag_active = True
            # Don't propagate — we want the drag to start here, not fall
            # through to the window-level handler.
            return True
        return False

    def _on_handle_drag_motion(self, _widget, event):
        if not self._drag_active:
            return False
        new_x = int(event.x_root - self._drag_offset_x)
        new_y = int(event.y_root - self._drag_offset_y)
        new_x, new_y = self._clamp_to_screen(new_x, new_y)
        self.move(new_x, new_y)
        self.center_x = new_x
        self.center_y = new_y
        self.hidden_y = self.center_y + self.POP_OFFSET
        return True

    def _on_handle_drag_end(self, _widget, _event):
        self._drag_active = False
        return True

    def _on_drag_handle_realize(self, widget):
        try:
            widget.get_window().set_cursor(
                Gdk.Cursor.new_from_name(Gdk.Display.get_default(), "grab")
            )
        except Exception:
            pass

    def _clamp_to_screen(self, x: int, y: int):
        """Keep the keyboard at least 40px on-screen so it can't be lost
        off a screen edge during drag."""
        margin = 40
        if x < -self.WIDTH + margin:
            x = -self.WIDTH + margin
        if y < -self.HEIGHT + margin:
            y = -self.HEIGHT + margin
        if x > self.sw - margin:
            x = self.sw - margin
        if y > self.sh - margin:
            y = self.sh - margin
        return x, y

    def _load_ptt_mode(self) -> str:
        try:
            with open(PTT_MODE_FILE, "r", encoding="utf-8") as f:
                mode = f.read().strip().lower()
                if mode in ("pro", "bubbly", "casual", "bold", "big"):
                    return mode
        except Exception:
            pass
        return "pro"

    def _save_ptt_mode(self, mode: str) -> None:
        os.makedirs(os.path.dirname(PTT_MODE_FILE), exist_ok=True)
        with open(PTT_MODE_FILE, "w", encoding="utf-8") as f:
            f.write(mode)

    # Cycle order for the single mode-toggle button. "bubbly" is the mode
    # value ptt_pynput.py's MODE_FILE actually expects (see _load_ptt_mode)
    # -- only the on-screen label calls it "cursive", which is what it is.
    _MODE_ORDER = ("pro", "bubbly", "casual", "bold", "big")

    def _mode_display_label(self, mode: str) -> str:
        # Each label is rendered in the actual style it applies, so the
        # font itself says what the mode does -- no legend to cross-
        # reference. CASUAL has no distinct Unicode block (its real
        # transform just lowercases + adds an emoji), so its label is
        # lowercased too, matching that real behavior. PRO stays plain
        # ASCII on purpose: plain is what it does.
        labels = {
            "pro": "PRO",
            "bubbly": "✨ " + to_cursive("Cursive"),
            "casual": "☕ casual",
            "bold": to_bold("Bold"),
            "big": to_old_english("Old-E"),  # bold Fraktur, was fullwidth "BIG"
        }
        return labels.get(mode, mode)

    def _on_mode_cycle(self, _widget):
        current = self._load_ptt_mode()
        idx = self._MODE_ORDER.index(current) if current in self._MODE_ORDER else 0
        new_mode = self._MODE_ORDER[(idx + 1) % len(self._MODE_ORDER)]
        self._save_ptt_mode(new_mode)
        self.mode_btn.set_label(self._mode_display_label(new_mode))

    def _load_input_target(self) -> str:
        try:
            with open(INPUT_TARGET_FILE, "r", encoding="utf-8") as f:
                t = f.read().strip().lower()
                if t in ("type", "clipboard"):
                    return t
        except Exception:
            pass
        return "type"

    def _save_input_target(self, target: str) -> None:
        os.makedirs(os.path.dirname(INPUT_TARGET_FILE), exist_ok=True)
        with open(INPUT_TARGET_FILE, "w", encoding="utf-8") as f:
            f.write(target)

    def _load_dictation_target(self) -> str:
        # Shared with ptt_pynput.py: 'agent' routes takes to the agent
        # (bridge execute + spoken response); anything else types.
        try:
            with open(DICTATION_TARGET_FILE, "r", encoding="utf-8") as f:
                t = f.read().strip().lower()
                if t in ("type", "agent"):
                    return t
        except Exception:
            pass
        return "type"

    def _save_dictation_target(self, target: str) -> None:
        os.makedirs(os.path.dirname(DICTATION_TARGET_FILE), exist_ok=True)
        with open(DICTATION_TARGET_FILE, "w", encoding="utf-8") as f:
            f.write(target)

    def _target_label(self) -> str:
        if self._load_dictation_target() == "agent":
            return "AGENT"
        return "CLIPBOARD" if self._load_input_target() == "clipboard" else "TYPE"

    TAHUTI_POWER_FILE = os.path.join(config_dir(), "tahuti_agent_power")
    TAHUTI_POWER_CLI = os.path.expanduser("~/ai-controller/scripts/tahuti_power.py")

    def _tahuti_label(self) -> str:
        try:
            with open(self.TAHUTI_POWER_FILE, encoding="utf-8") as fh:
                off = fh.read().strip().lower() == "off"
        except (OSError, ValueError):
            off = False
        return "TAHUTI OFF" if off else "TAHUTI ON"

    def _on_tahuti_toggle(self, _widget):
        # Start/stop takes a moment (tmux + Master AI boot), so run it off the
        # GTK thread and refresh the label when it finishes.
        self.tahuti_btn.set_sensitive(False)
        self.tahuti_btn.set_label("TAHUTI …")

        def work():
            try:
                subprocess.run(
                    [os.path.expanduser("~/ai-controller/.venv/bin/python3"),
                     self.TAHUTI_POWER_CLI, "toggle"],
                    capture_output=True, timeout=60,
                )
            except Exception:
                log.warning("tahuti power toggle failed", exc_info=True)
            GLib.idle_add(self._tahuti_refresh)

        threading.Thread(target=work, daemon=True).start()

    def _tahuti_refresh(self):
        self.tahuti_btn.set_label(self._tahuti_label())
        self.tahuti_btn.set_sensitive(True)
        return False

    def _on_target_toggle(self, _widget):
        # 3-state cycle: TYPE → CLIPBOARD → AGENT → TYPE. AGENT persists
        # ai_controller_dictation_target (ptt_pynput.py routes takes to the
        # agent); TYPE/CLIPBOARD persist ai_controller_input_target and clear
        # the dictation file back to type.
        if self._load_dictation_target() == "agent":
            self._save_dictation_target("type")
            self._save_input_target("type")
        elif self._load_input_target() == "clipboard":
            self._save_dictation_target("agent")
        else:
            self._save_input_target("clipboard")
        self.target_btn.set_label(self._target_label())

    def _on_theme_toggle(self, _widget):
        """Cycle to the next belt, re-apply the keyboard CSS live, and sync the legend."""
        nxt = next_theme(load_theme())
        save_theme(nxt.name)
        self.css_provider.load_from_data(_build_css(nxt))
        self.theme_btn.set_label("🎨 " + nxt.name)
        # The legend HUD is a separate process that resolves its colors at
        # startup — restart it so it picks up the same belt (brief flicker).
        try:
            subprocess.Popen(
                ["systemctl", "--user", "restart", "controller-legend.service"]
            )
        except Exception as exc:
            logging.warning("legend theme sync failed: %s", exc)

    def _voice_label(self) -> str:
        """Show the active voice name with a speaker icon."""
        try:
            active = voice_toggle.load_voice()
            v = voice_toggle.get_voice(active)
            name = v["name"] if v else active.title()
        except Exception:
            name = "?"
        return f"🔊 {name}"

    def _on_setup(self, _widget):
        """Open the setup wizard (controller_setup.py) in a terminal.

        The terminal wizard is the full-featured setup experience: avatar
        selection, voice tuning, Telegram, doctor checks, and the graphical
        voice board. The GTK Setup Center (setup_panel.py) is available from
        the wizard's option 6 or the launcher's Diagnostics button.
        """
        script = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "controller_setup.py"
        )
        # Launch in a terminal so the interactive menus work
        for term_cmd in (
            [
                "gnome-terminal",
                "--",
                "bash",
                "-lc",
                f"{shlex.quote(sys.executable)} {shlex.quote(script)}; exec bash",
            ],
            [
                "x-terminal-emulator",
                "-e",
                "bash",
                "-lc",
                f"{shlex.quote(sys.executable)} {shlex.quote(script)}; exec bash",
            ],
            [
                "xterm",
                "-e",
                "bash",
                "-lc",
                f"{shlex.quote(sys.executable)} {shlex.quote(script)}; exec bash",
            ],
        ):
            if shutil.which(term_cmd[0]):
                try:
                    subprocess.Popen(term_cmd)
                    return
                except Exception as exc:
                    log.warning(
                        "SETUP wizard failed to open in %s: %s", term_cmd[0], exc
                    )
        # Fallback: run without a terminal (won't be interactive)
        try:
            subprocess.Popen([sys.executable, script])
        except Exception as exc:
            log.warning("SETUP wizard failed to open: %s", exc)

    def _on_voice_toggle(self, _widget):
        """Cycle to the next unlocked voice and speak a confirmation."""
        try:
            new_voice = voice_toggle.toggle()
            if new_voice:
                self.voice_btn.set_label(self._voice_label())
                voice_toggle.speak(f"Switched to {new_voice}.", voice_id=new_voice)
        except Exception:
            pass

    # 2026-09-07: row 4 (arrows/space) used to only fill cols 0-6 of the
    # 15-wide grid, with pins crammed into cols 7-14 of that same row to use
    # the rest -- which is what made the pins tiny and hard to hit. Pins now
    # get their own row above the grid (see _build_pins), so row 4's own
    # keys are widened here to use the full 15 columns themselves instead
    # of leaving them empty.
    ROW4_WIDTHS = {"left": 2, "down": 2, "up": 2, "right": 2, "space": 4, "⇧tab": 3}

    def _build_keys(self):
        for child in self.grid.get_children():
            self.grid.remove(child)
        rows = ROWS_UPPER if self.shift_on else ROWS_LOWER
        last_row = len(rows) - 1
        for r, row in enumerate(rows):
            col = 0
            for key in row:
                label = LABELS.get(key, key)
                btn = Gtk.Button(label=label)
                if key in SPECIAL or key == "shift":
                    btn.get_style_context().add_class("special")
                width = self.ROW4_WIDTHS.get(key, 1) if r == last_row else 1
                if width > 1:
                    btn.set_hexpand(True)
                    btn.set_halign(Gtk.Align.FILL)
                btn.connect("clicked", self._on_key, key)
                self.grid.attach(btn, col, r, width, 1)
                col += width
        self._build_pins()
        self.grid.show_all()

    def _on_key(self, _widget, key):
        if key == "shift":
            self.shift_on = not self.shift_on
            self._build_keys()
            return
        ctrl, alt, shift = _modifier_state()
        # Same toggle state the mode button already cycles (see
        # _on_target_toggle): "agent" routes keystrokes -- Ctrl+C and all
        # -- into the Sensei terminal instead of the X11-focused window.
        if self._load_dictation_target() == "agent":
            _send_to_agent(key, ctrl=ctrl, alt=alt, shift=shift)
        else:
            target = _resolve_target(self._focus_target_win)
            send(key, ctrl=ctrl, alt=alt, shift=shift, target_win=target)
        if self.shift_on:
            self.shift_on = False
            self._build_keys()

    # -- Pinned snippets: the empty strip to the right of arrows/space on
    # row 4. Left-click types the pinned text out, right-click unpins it.
    # These persist across shift toggles and restarts -- unlike the OS
    # clipboard, pinning one doesn't get wiped out by the next Ctrl+C. --

    def _load_pins(self):
        try:
            with open(PINS_FILE, "r", encoding="utf-8") as f:
                raw = f.read().strip()
                if not raw:
                    return list(DEFAULT_PINS)
                pins = json.loads(raw)
            if isinstance(pins, list):
                return pins
        except FileNotFoundError:
            return list(DEFAULT_PINS)
        except Exception:
            log.warning("pinned_snippets.json unreadable, ignoring", exc_info=True)
        return []

    def _save_pins(self, pins):
        os.makedirs(os.path.dirname(PINS_FILE), exist_ok=True)
        with open(PINS_FILE, "w", encoding="utf-8") as f:
            json.dump(pins, f, indent=2)

    def _build_pins(self):
        # Own row now, attached at grid row -1 (GtkGrid supports negative
        # indices -- this inserts a row above row 0, i.e. the very top of
        # the key grid, directly under the mode bar). Each pin gets 2
        # columns instead of 1, so labels have room and the row is a real
        # target to hit instead of a sliver next to the arrow keys.
        pins = self._load_pins()
        col = 0
        pin_width = 2
        for i, pin in enumerate(pins[:PIN_SLOTS]):
            btn = Gtk.Button(label=self._pin_display_label(pin))
            btn.get_style_context().add_class("pin")
            btn.set_tooltip_text(pin.get("text", ""))
            btn.set_hexpand(True)
            btn.set_halign(Gtk.Align.FILL)
            btn.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
            btn.connect("button-press-event", self._on_pin_press, i)
            self.grid.attach(btn, col, -1, pin_width, 1)
            col += pin_width
        add_btn = Gtk.Button(label="+ pin")
        add_btn.get_style_context().add_class("pin-add")
        add_btn.set_tooltip_text("Pin current clipboard contents")
        add_btn.connect("clicked", self._on_pin_add)
        self.grid.attach(add_btn, col, -1, 1, 1)

    def _pin_display_label(self, pin):
        # Base label stays recognizable; an active non-regular variant gets
        # a short "·SUFFIX" tag appended so it's clear which one is loaded
        # after a press, without losing the pin's identity at a glance.
        label = pin.get("label", pin.get("text", "?"))[:10]
        variants = pin.get("variants")
        if variants:
            idx = pin.get("variant_index", 0)
            if 0 <= idx < len(variants):
                suffix = variants[idx].get("suffix", "")
                if suffix:
                    return f"{label}·{suffix}"[:14]
        return label

    def _on_pin_press(self, _widget, event, index):
        # One handler for all pin mouse interaction, so a cycling pin can
        # tell "browse" from "commit" apart:
        #   - right-click: unpin (unchanged)
        #   - shift + left-click: cycle to the next variant, relabel, but
        #     DON'T type anything -- browsing must not spam keystrokes into
        #     whatever window is focused.
        #   - plain left-click: type whatever variant is currently shown,
        #     without advancing it. Non-cycling pins only ever get here.
        pins = self._load_pins()
        if not (0 <= index < len(pins)):
            return False
        pin = pins[index]

        if event.button == 3:
            removed = pins.pop(index)
            self._save_pins(pins)
            self._build_keys()
            try:
                voice_toggle.speak(f"Unpinned {removed.get('label', 'that')}.")
            except Exception:
                pass
            return True

        if event.button != 1:
            return False

        variants = pin.get("variants")
        ctrl, alt, shift = _modifier_state()
        browsing = shift
        if variants and browsing:
            pin["variant_index"] = (pin.get("variant_index", 0) + 1) % len(variants)
            pin["text"] = variants[pin["variant_index"]].get("text", "")
            self._save_pins(pins)
            self._build_keys()  # relabel to show the newly-browsed variant
            return True

        text = pin.get("text", "")
        if text:
            if pin.get("exec"):
                try:
                    # Run exec pins with shell=False and a tokenized command to
                    # avoid shell-injection if the pin file is ever tampered.
                    # Popen, not run(): this fires on the GTK main thread, so a
                    # blocking wait (even with a timeout) freezes the whole
                    # keyboard -- unclosable, undraggable -- for as long as the
                    # command takes. Fire-and-forget matches what every exec
                    # pin actually needs (launch and move on), the same way
                    # gnome-terminal itself returns immediately regardless of
                    # how long the thing inside the new window runs.
                    cmd = shlex.split(os.path.expanduser(text))
                    if cmd:
                        subprocess.Popen(cmd, start_new_session=True)
                except Exception:
                    log.warning("exec pin failed", exc_info=True)
            elif self._load_dictation_target() == "agent":
                _send_to_agent(text)
            else:
                target = _resolve_target(self._focus_target_win)
                send(text, target_win=target)
        return True

    def _discover_variants_worker(self, label, base_cmd):
        """Runs off the GTK main thread (called via threading.Thread from
        _on_pin_add). Fetches base_cmd's --help, asks the local model which
        lines are genuine alternate launch modes, and merges the result
        into the live pins file via GLib.idle_add so the write and the
        _build_keys() relabel both happen back on the main thread.
        """
        variants = _discover_pin_variants(base_cmd)
        if not variants:
            return
        GLib.idle_add(self._merge_discovered_variants, label, variants)

    def _merge_discovered_variants(self, label, variants):
        # Runs on the main thread (via idle_add). Re-reads pins fresh
        # rather than reusing a stale list captured before the model call
        # finished -- the user could have added/removed/browsed pins
        # during the (up to 90s) wait.
        pins = self._load_pins()
        idx = next((i for i, p in enumerate(pins) if p.get("label") == label), None)
        if idx is None:
            return False  # pin was removed while discovery was running
        if pins[idx].get("variants"):
            return False  # already has variants (e.g. re-added while running)
        base_text = pins[idx].get("text", label)
        pins[idx]["variants"] = [{"suffix": "", "text": base_text}] + variants
        pins[idx]["variant_index"] = 0
        self._save_pins(pins)
        self._build_keys()
        try:
            voice_toggle.speak(
                f"Found {len(variants)} variant{'s' if len(variants) != 1 else ''} for {label}."
            )
        except Exception:
            pass
        return False  # GLib.idle_add: don't repeat

    def _on_pin_add(self, _widget):
        pins = self._load_pins()
        if len(pins) >= PIN_SLOTS:
            try:
                voice_toggle.speak("Pin slots full. Unpin one first.")
            except Exception:
                pass
            return
        try:
            proc = subprocess.run(
                ["xclip", "-selection", "clipboard", "-o"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            text = proc.stdout.decode("utf-8", errors="replace").strip()
        except Exception:
            text = ""
        if not text:
            try:
                voice_toggle.speak("Clipboard is empty, nothing to pin.")
            except Exception:
                pass
            return
        label = text if len(text) <= 10 else text[:9] + "…"
        pins.append({"label": label, "text": text})
        self._save_pins(pins)
        self._build_keys()
        try:
            voice_toggle.speak(f"Pinned {label}.")
        except Exception:
            pass
        # 2026-09-24: automatic variant discovery -- the pin shows up
        # immediately in its plain form; if the local model finds real
        # alternate launch modes it relabels itself a few seconds later.
        # Backgrounded so this never blocks the keyboard UI.
        threading.Thread(
            target=self._discover_variants_worker,
            args=(label, text),
            daemon=True,
        ).start()

    def _remeasure_screen(self, screen=None):
        """Recenter if the screen size differs from what we last measured.
        An unchanged size keeps wherever the user dragged the keyboard."""
        screen = screen or self.get_screen()
        size = (screen.get_width(), screen.get_height())
        if size == (self.sw, self.sh):
            return
        self.sw, self.sh = size
        self.center_x = (self.sw - self.WIDTH) // 2
        self.center_y = (self.sh - self.HEIGHT) // 2
        self.hidden_y = self.center_y + self.POP_OFFSET
        # Typing mode returns to this anchor afterwards; the old one is stale.
        self._anchor_x, self._anchor_y = self.center_x, self.center_y
        if self._anim_id:
            GLib.source_remove(self._anim_id)
            self._anim_id = None
        self.move(self.center_x, self.center_y if self.visible_state else self.hidden_y)
        self.set_opacity(1.0 if self.visible_state else 0.0)

    def toggle(self):
        GLib.idle_add(self._toggle_main_thread)

    def _toggle_main_thread(self):
        opening = not self.visible_state
        if opening:
            self._remeasure_screen()  # in case a change signal was missed
            # Snapshot whatever's focused right now -- this is where every
            # keystroke should land for as long as the keyboard stays open,
            # since the keyboard itself never takes focus (set_accept_focus).
            self._focus_target_win = focus_guard.active_window()
        target_y = self.center_y if opening else self.hidden_y
        target_op = 1.0 if opening else 0.0
        self._animate_to(target_y, target_op)
        self.visible_state = opening
        self._apply_input_passthrough(not opening)
        return False

    def _animate_to(self, target_y, target_opacity):
        if self._anim_id:
            GLib.source_remove(self._anim_id)
        steps = {"n": 0}

        def step():
            steps["n"] += 1
            _, cur_y = self.get_position()
            dy = target_y - cur_y
            cur_op = self.get_opacity()
            dop = target_opacity - cur_op
            done = abs(dy) < 4 and abs(dop) < 0.05
            if done or steps["n"] > 20:
                self.move(self.center_x, target_y)
                self.set_opacity(target_opacity)
                self._anim_id = None
                return False
            self.move(self.center_x, int(cur_y + dy * 0.45))
            self.set_opacity(max(0.0, min(1.0, cur_op + dop * 0.45)))
            return True

        self._anim_id = GLib.timeout_add(15, step)

    def _typing_state(self) -> tuple[str, str]:
        """Read typing state file written by ptt_pynput.py."""
        try:
            with open(TYPING_STATE_FILE, "r", encoding="utf-8") as f:
                parts = f.read().strip().split(":")
                state = parts[0]
                mode = parts[1] if len(parts) > 1 else ""
                if state in ("typing", "idle"):
                    return state, mode
        except Exception:
            pass
        return "idle", ""

    def _cursor_position(self) -> tuple[int, int]:
        """Return current mouse pointer position as a proxy for text cursor."""
        try:
            out = subprocess.check_output(
                ["xdotool", "getmouselocation"],
                env={**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")},
                stderr=subprocess.DEVNULL,
                timeout=1,
            ).decode()
            x = int(out.split()[0].split(":")[1])
            y = int(out.split()[1].split(":")[1])
            return x, y
        except Exception:
            return self.center_x, self.center_y

    def _show_typing_indicator(self, mode: str):
        labels = {
            "bubbly": "✨  Typing cursive...",
            "bold": "𝐁  Typing bold...",
            "big": "𝕿  Typing Old English...",
        }
        self.typing_indicator.set_markup(
            f'<span font="16" weight="bold" color="{HUD_ORANGE}">'
            f"{labels.get(mode, 'Typing...')}</span>"
        )
        self.mode_bar.hide()
        self.grid.hide()
        self.typing_indicator.show()
        # Move near cursor; keep window roughly on screen.
        cx, cy = self._cursor_position()
        pad = 20
        x = max(0, min(self.sw - self.WIDTH, cx - self.WIDTH // 2))
        y = max(0, min(self.sh - self.HEIGHT, cy - self.HEIGHT - pad))
        self.move(x, y)
        # Remember user-anchored position so the keyboard returns there after.
        self._anchor_x = self.center_x
        self._anchor_y = self.center_y
        self.center_x = x
        self.center_y = y
        self.hidden_y = y + self.POP_OFFSET

    def _show_keyboard_content(self):
        self.typing_indicator.hide()
        self.mode_bar.show()
        self.grid.show()
        # Return to the last user-anchored position if we were in typing mode.
        if hasattr(self, "_anchor_x"):
            self.center_x = self._anchor_x
            self.center_y = self._anchor_y
            self.hidden_y = self.center_y + self.POP_OFFSET
        self.move(self.center_x, self.center_y if self.visible_state else self.hidden_y)

    def _check_typing_state(self):
        state, mode = self._typing_state()
        currently_typing = self.typing_indicator.get_visible()
        if state == "typing" and not currently_typing:
            self._show_typing_indicator(mode)
        elif state == "idle" and currently_typing:
            self._show_keyboard_content()
        # Re-assert every tick, not just on realize/toggle: same self-healing
        # need as controller-legend.py -- nothing guarantees the input shape
        # survives every GTK/X11 event that could reset it over a long
        # session, and the cost of checking is negligible.
        self._apply_input_passthrough(not self.visible_state)
        return True  # keep polling

    def _apply_input_passthrough(self, passthrough):
        gdkwin = self.get_window()
        if not gdkwin:
            return
        if passthrough:
            self.input_shape_combine_region(cairo.Region())
        else:
            self.input_shape_combine_region(None)
        gdkwin.set_pass_through(passthrough)


PIDFILE = "/tmp/slide_keyboard.pid"

if __name__ == "__main__":
    win = SlideKeyboard()
    win.connect("destroy", Gtk.main_quit)
    # Own our PID file so external togglers always know which process to signal.
    try:
        with open(PIDFILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    # ptt_pynput.py owns the F14 listener (it already runs persistently) and
    # toggles us via SIGUSR1 — avoids two competing F14 listeners.
    signal.signal(signal.SIGUSR1, lambda *_: win.toggle())
    if "--show" in sys.argv:
        GLib.idle_add(win.toggle)
    Gtk.main()
