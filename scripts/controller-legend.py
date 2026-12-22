#!/usr/bin/env python3
"""
Controller Legend HUD — horizontal strip below cursor with smoke pointer.
Supports pagination (Left/Right to scroll through button mapping pages).
"""

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import fcntl
import glob
import os
import sys
import xml.etree.ElementTree as ET

from theme import hex_to_rgb, load_theme

_ACCENT_RGB = hex_to_rgb(load_theme().accent)
_ACCENT_HEX = load_theme().accent

import cairo
from gi.repository import Gdk, GLib, Gtk

# Singleton: bail out if another instance is already running.
_singleton_fd = os.open("/tmp/controller-legend.lock", os.O_CREAT | os.O_RDWR)
try:
    fcntl.flock(_singleton_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("Another controller-legend instance is already running; exiting.", flush=True)
    sys.exit(0)

# Make shared helpers available regardless of cwd.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
from ai_controller_paths import config_dir, ensure_config_dir
from keyboard_dock import dock_position, keyboard_rect

try:  # lights legend entries while their button is held; never fatal
    import pad_state
except Exception:  # pragma: no cover
    pad_state = None

ensure_config_dir()
PROFILE_STATE = os.path.join(config_dir(), "controller_current_profile")
PAGE_STATE = os.path.join(config_dir(), "controller_legend_page")
TYPING_STATE_FILE = "/tmp/ptt_typing_state"

# 2026-09-07: "desktop" used to be a hand-typed snapshot ("Matches
# good_1n.gamecontroller.amgp") that silently drifted out of sync with the
# real, locked-read-only profile actually in use
# (~/.config/antimicrox/dont delete .gamecontroller.amgp) -- confirmed live:
# this list already said Back->Kbd/X->Del (what SHOULD be true) while the
# real file on disk still had Back->Delete/X->ai-rofi-launcher.sh (what WAS
# true) until that file was fixed. The HUD was describing an intention, not
# reading reality. load_desktop_layout() below replaces the hand-typed list
# by parsing the actual profile at startup, so this can't drift again --
# the hardcoded list stays only as a fallback if that file goes missing or
# fails to parse.
_DESKTOP_FALLBACK = [
    ("A", "Click"),
    ("B", "Bksp"),
    ("X", "Del"),
    ("Y", "Super"),
    ("LB", "Shift"),
    ("RB", "R·Clk"),
    ("LT", "Ctrl"),
    ("RT", "Talk"),
    ("⧉", "Kbd"),  # View/Back = toggle on-screen keyboard
    ("☰", "Tab"),  # Start = Tab
    ("LS", "Esc"),  # LS click = Escape
    ("RS", "Enter"),  # RS click = Return
]

LOCKED_PROFILE_PATH = os.path.join(
    os.path.expanduser("~/.config/antimicrox"), "dont delete .gamecontroller.amgp"
)

# AntiMicroX <button index> for an Xbox controller, standard SDL mapping
# (SDL_CONTROLLER_BUTTON_* is 0-indexed; AntiMicroX's index is that +1).
# D-pad directions are handled via <vdpadButtonAssociations>, not plain
# <button> entries, so they're deliberately not in this table. Index 6
# (Guide/Xbox button) is deliberately not in LEGEND_SLOT_ORDER below -- it
# has never had a HUD slot, kept that way per the 2026-09-07 request that
# it stay empty regardless of what the profile binds it to.
LEGEND_SLOT_ORDER = [
    ("A", ("button", 1)),
    ("B", ("button", 2)),
    ("X", ("button", 3)),
    ("Y", ("button", 4)),
    ("LB", ("button", 10)),
    ("RB", ("button", 11)),
    ("LT", ("trigger", 5)),
    ("RT", ("trigger", 6)),
    ("⧉", ("button", 5)),  # Back / View
    ("☰", ("button", 7)),  # Start
    ("LS", ("stick", 1)),  # left-stick click
    ("RS", ("stick", 2)),  # right-stick click
]

# Qt key codes this specific profile actually emits -> short display label.
# Deliberately not a general Qt-keycode table: an unrecognized code shows
# its raw hex instead of silently guessing a wrong label.
_KEY_LABELS = {
    "0x1000000": "Esc",
    "0x1000001": "Tab",
    "0x1000003": "Bksp",
    "0x1000007": "Del",
    "0x1000004": "Enter",
    "0x1000020": "Shift",
    "0x1000021": "Ctrl",
    "0x100003c": "Talk",  # F13, wired to push-to-talk
    "0x61000028": "Enter",  # observed on RS-click (AntiMicroX keypad-flagged Enter)
}
# 2026-09-07: verified in full against AntiMicroX's actual source
# (eventhandlers/uinputeventhandler.cpp sendMouseButtonEvent, matching this
# profile's --eventgen uinput runtime). The previous version had 2/3
# swapped (real bug: broke RB's right-click into middle-click, which
# closes browser tabs) AND mislabeled 4/5 as side buttons when they're
# actually scroll wheel up/down -- side buttons are 8/9. Don't edit this
# without re-checking that source file; it is not the generic X11
# 1=left/2=right/3=middle convention.
_MOUSE_LABELS = {
    "1": "Click",
    "2": "M·Clk",
    "3": "R·Clk",
    "4": "Whl↑",
    "5": "Whl↓",
    "6": "Whl←",
    "7": "Whl→",
    "8": "Side1",
    "9": "Side2",
}
# execute-mode script basename -> short display label. Extend as new
# scripts get bound to buttons; unknown scripts fall back to a truncated
# filename rather than disappearing silently.
_SCRIPT_LABELS = {
    "ai-rofi-launcher.sh": "Super",
    "toggle-slide-keyboard.sh": "Kbd",
    "settle_wiggle.sh": "Click",
}


def _slot_label(slot_el):
    if slot_el is None:
        return None
    mode = (slot_el.findtext("mode") or "").strip()
    if mode == "keyboard":
        code = (slot_el.findtext("code") or "").strip()
        return _KEY_LABELS.get(code, code or None)
    if mode == "execute":
        name = os.path.basename((slot_el.findtext("path") or "").strip())
        return _SCRIPT_LABELS.get(name, (name[:8] or None))
    if mode == "mousebutton":
        code = (slot_el.findtext("code") or "").strip()
        return _MOUSE_LABELS.get(code, f"M{code}" if code else None)
    return None  # "pause" slots and anything else aren't a display label


def _first_label(container_el):
    """First slot under a <button>/<triggerbutton>/<stickbutton> that
    actually renders a label -- a button can have multiple slots (e.g. a
    script then a pause then a click), only the first meaningful one is
    shown in the HUD."""
    if container_el is None:
        return None
    for slot in container_el.findall("./slots/slot"):
        label = _slot_label(slot)
        if label:
            return label
    return None


def load_desktop_layout(path=LOCKED_PROFILE_PATH):
    """Build the 'desktop' legend layout by reading the real, locked
    AntiMicroX profile instead of a hand-typed snapshot of it. Returns None
    on any failure so the caller can fall back to _DESKTOP_FALLBACK."""
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return None
    set_el = root.find("./sets/set")
    if set_el is None:
        return None

    buttons = {
        int(b.get("index", "0")): _first_label(b) for b in set_el.findall("button")
    }
    triggers = {}
    for trig in set_el.findall("trigger"):
        idx = int(trig.get("index", "0"))
        triggers[idx] = _first_label(trig.find("triggerbutton"))
    sticks = {}
    for stick in set_el.findall("stick"):
        idx = int(stick.get("index", "0"))
        sticks[idx] = _first_label(stick.find("stickbutton[@index='2']"))

    sources = {"button": buttons, "trigger": triggers, "stick": sticks}
    layout = []
    for position, (kind, idx) in LEGEND_SLOT_ORDER:
        label = sources[kind].get(idx)
        if label:
            layout.append((position, label))
    return layout or None


# All button mappings organized by profile (can span multiple pages)
ALL_LAYOUTS = {
    # + Alt (Lijah 2026-12-20): hold LT (Ctrl) and press D-pad down while the
    # slide keyboard is open -- the controller has no Alt button of its own.
    "desktop": (load_desktop_layout() or _DESKTOP_FALLBACK) + [("LT+▼", "Alt⌨")],
    "browser": [
        ("A", "Click"),
        ("B", "Back"),
        ("X", "Reload"),
        ("Y", "New Tab"),
        ("○●", "Address"),
        ("●○", "Bookmark"),
        ("LB", "← Tab"),
        ("RB", "Tab →"),
        ("LT", "R·Clk"),
        ("RT", "Talk"),
        ("L3", "Space"),
        ("D↔", "Bk/Fwd"),
        ("D↑", "Scroll↑"),
        ("D↓", "Scroll↓"),
    ],
    "iptv": [
        ("A", "▶ ‖"),
        ("B", "Stop"),
        ("X", "Info"),
        ("Y", "Full"),
        ("○●", "Menu"),
        ("●○", "Guide"),
        ("LB", "Ch ↑"),
        ("RB", "Ch ↓"),
        ("LT", "◀◀"),
        ("RT", "▶▶"),
        ("L3", "Space"),
        ("D↕", "Ch/Vol"),
        ("D←", "Prev"),
        ("D→", "Next"),
    ],
}

LEGEND_BOX_SCALE = 0.42  # shrink the chrome/margins of the legend
LEGEND_FONT_SCALE = 1.05  # make button/action text readable
BUTTONS_PER_PAGE = 14  # Fit desktop layout on a single page
POINTER_H = 4  # height of the smoke triangle above the box
TYPING_SIZE = 210  # square size for the typing indicator box

CSS = b"""
window {
    background-color: transparent;
}
"""


class Legend(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_app_paintable(True)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.set_visual(visual)

        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.connect("draw", self.on_draw)
        self.connect("realize", self._make_clickthrough)
        self.connect("map-event", self._make_clickthrough)

        # Outer box with padding for the pointer triangle
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.set_margin_top(POINTER_H)
        self.add(outer)

        # Content block (grid + profile/page labels) centered vertically.
        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_box.set_valign(Gtk.Align.CENTER)
        outer.pack_start(self.content_box, True, True, 0)

        # Main strip
        self.grid = Gtk.Grid()
        self.grid.set_column_spacing(9)
        self.grid.set_row_spacing(0)
        self.grid.set_margin_start(4)
        self.grid.set_margin_end(4)
        self.grid.set_margin_top(0)
        self.grid.set_margin_bottom(0)
        self.content_box.pack_start(self.grid, False, False, 0)

        # Profile badge top-right
        self.mode_lbl = Gtk.Label()
        self.mode_lbl.set_halign(Gtk.Align.END)
        self.content_box.pack_start(self.mode_lbl, False, False, 0)

        # Page indicator bottom-right
        self.page_lbl = Gtk.Label()
        self.page_lbl.set_markup(
            f'<span font_family="monospace" font_size="{int(6000 * LEGEND_BOX_SCALE)}" foreground="#666666">1/1</span>'
        )
        self.page_lbl.set_halign(Gtk.Align.END)
        self.content_box.pack_start(self.page_lbl, False, False, 0)

        # Typing indicator overlay: replaces the grid while Unicode modes emit.
        # Shown as a centered square while text emits.
        self.typing_lbl = Gtk.Label()
        self.typing_lbl.set_halign(Gtk.Align.CENTER)
        self.typing_lbl.set_valign(Gtk.Align.CENTER)
        self.typing_lbl.set_line_wrap(True)
        self.typing_lbl.set_justify(Gtk.Justification.CENTER)
        self.typing_lbl.set_markup(
            '<span font_family="monospace" weight="bold" '
            f'font_size="16000" foreground="{_ACCENT_HEX}">✨  Typing...</span>'
        )
        outer.pack_start(self.typing_lbl, True, True, 0)
        self.typing_lbl.hide()

        # Initialize button and action label lists (max 24 slots)
        self.btn_labels = []
        self.act_labels = []
        # One page's worth of slots. No layout in ALL_LAYOUTS exceeds
        # BUTTONS_PER_PAGE entries, so a second page's worth of hidden grid
        # columns was permanently reserving ~150px of empty width on the
        # right of the HUD for content that can never appear.
        for i in range(BUTTONS_PER_PAGE):
            bl = Gtk.Label()
            bl.set_xalign(0.5)
            bl.set_halign(Gtk.Align.CENTER)
            al = Gtk.Label()
            al.set_xalign(0.5)
            al.set_halign(Gtk.Align.CENTER)
            self.grid.attach(bl, i, 0, 1, 1)
            self.grid.attach(al, i, 1, 1, 1)
            self.btn_labels.append(bl)
            self.act_labels.append(al)

        self._profile = ""
        self._held = frozenset()
        if pad_state is not None:
            try:
                pad_state.start_reader(self._on_held)
            except Exception:
                pass
        self._cx = 0  # cursor x relative to window for pointer
        self._docked = False  # True while parked beside the open slide keyboard
        self._current_page = 0
        self._current_layout = []
        self._typing_active = False
        self.show_all()
        GLib.timeout_add(100, self.tick)

    def _make_clickthrough(self, widget, event=None):
        region = cairo.Region()
        self.input_shape_combine_region(region)
        gdkwin = self.get_window()
        if gdkwin:
            gdkwin.set_pass_through(True)

    def on_draw(self, widget, cr):
        w = widget.get_allocated_width()
        h = widget.get_allocated_height()

        # Clear
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        # Main box (below pointer)
        bx, by = 0, POINTER_H
        bw, bh = w, h - POINTER_H

        # Background
        cr.set_source_rgba(0.05, 0.05, 0.11, 0.72)
        self._rounded_rect(cr, bx, by, bw, bh, 6)
        cr.fill()

        # Orange border
        cr.set_source_rgba(*_ACCENT_RGB, 0.85)
        cr.set_line_width(1.0)
        self._rounded_rect(cr, bx + 0.5, by + 0.5, bw - 1.0, bh - 1.0, 6)
        cr.stroke()

        # Smoke triangle pointer — tip at cursor x, base on top of box.
        # Not while docked beside the slide keyboard: there it points at nothing.
        if not self._docked:
            tip_x = max(16, min(self._cx, w - 16))
            cr.set_source_rgba(0.05, 0.05, 0.11, 0.72)
            cr.move_to(tip_x, 0)
            cr.line_to(tip_x - 8, POINTER_H)
            cr.line_to(tip_x + 8, POINTER_H)
            cr.close_path()
            cr.fill()

            # Triangle outline
            cr.set_source_rgba(*_ACCENT_RGB, 0.85)
            cr.set_line_width(1.0)
            cr.move_to(tip_x, 1)
            cr.line_to(tip_x - 7, POINTER_H)
            cr.move_to(tip_x + 7, POINTER_H)
            cr.line_to(tip_x, 1)
            cr.stroke()

        # Page navigation arrows (if multiple pages exist)
        total_pages = self._get_total_pages(self._current_layout)
        if total_pages > 1:
            # Left arrow
            if self._current_page > 0:
                cr.set_source_rgba(*_ACCENT_RGB, 0.6)
                cr.move_to(25, by + bh / 2)
                cr.line_to(20, by + bh / 2 - 8)
                cr.line_to(20, by + bh / 2 + 8)
                cr.close_path()
                cr.fill()
            # Right arrow
            if self._current_page < total_pages - 1:
                cr.set_source_rgba(*_ACCENT_RGB, 0.6)
                cr.move_to(w - 25, by + bh / 2)
                cr.line_to(w - 20, by + bh / 2 - 8)
                cr.line_to(w - 20, by + bh / 2 + 8)
                cr.close_path()
                cr.fill()

        return False

    def _rounded_rect(self, cr, x, y, w, h, r):
        cr.arc(x + r, y + r, r, 3.14, 1.5 * 3.14)
        cr.arc(x + w - r, y + r, r, 1.5 * 3.14, 0)
        cr.arc(x + w - r, y + h - r, r, 0, 0.5 * 3.14)
        cr.arc(x + r, y + h - r, r, 0.5 * 3.14, 3.14)
        cr.close_path()

    def _get_total_pages(self, layout):
        return max(1, (len(layout) + BUTTONS_PER_PAGE - 1) // BUTTONS_PER_PAGE)

    def _get_page_layout(self, layout, page):
        start = page * BUTTONS_PER_PAGE
        end = start + BUTTONS_PER_PAGE
        return layout[start:end]

    def _on_held(self, held):
        """From the pad reader thread: repaint on the GTK thread."""
        def apply():
            if held != self._held:
                self._held = held
                self.update_content(self._profile, force=True)
            return False
        GLib.idle_add(apply)

    def update_content(self, profile, force=False):
        if profile == self._profile and not force:
            return
        self._profile = profile
        layout = ALL_LAYOUTS.get(profile, ALL_LAYOUTS["desktop"])
        self._current_layout = layout
        total_pages = self._get_total_pages(layout)
        self.page_lbl.set_markup(
            f'<span font_family="monospace" font_size="6000" foreground="#666666">{self._current_page + 1}/{total_pages}</span>'
        )
        self.mode_lbl.set_markup(
            f'<span font_family="monospace" weight="bold" '
            f'font_size="{int(6000 * LEGEND_BOX_SCALE)}" foreground="{_ACCENT_HEX}">{profile.upper()}</span>'
        )
        # Update button labels for current page
        page_layout = self._get_page_layout(layout, self._current_page)
        for i, (bl, al) in enumerate(zip(self.btn_labels, self.act_labels)):
            if i < len(page_layout):
                b, a = page_layout[i]
                bl.show()
                al.show()
                # Pressed or held = lit: accent background, dark text (Lijah
                # 2026-12-20: "anything on the floating legend should light
                # up when I press it, and if I hold it, it should be held").
                lit = pad_state is not None and pad_state.is_lit(b, self._held)
                b_colors = f'foreground="#111111" background="{_ACCENT_HEX}"' if lit else f'foreground="{_ACCENT_HEX}"'
                a_colors = f'foreground="#111111" background="{_ACCENT_HEX}"' if lit else 'foreground="#eeeeee"'
                bl.set_markup(
                    f'<span font_family="monospace" weight="bold" '
                    f'font_size="{int(9000 * LEGEND_FONT_SCALE)}" {b_colors}> {b} </span>'
                )
                al.set_markup(
                    f'<span font_family="monospace" weight="{"bold" if lit else "normal"}" '
                    f'font_size="{int(8000 * LEGEND_FONT_SCALE)}" {a_colors}> {a} </span>'
                )
            else:
                bl.hide()
                al.hide()

    def next_page(self):
        """Go to next page."""
        layout = ALL_LAYOUTS.get(self._profile, ALL_LAYOUTS["desktop"])
        total_pages = self._get_total_pages(layout)
        if self._current_page < total_pages - 1:
            self._current_page += 1
            save_page(self._current_page)
            self.update_content(self._profile, force=True)

    def prev_page(self):
        """Go to previous page."""
        if self._current_page > 0:
            self._current_page -= 1
            save_page(self._current_page)
            self.update_content(self._profile, force=True)

    def tick(self):
        # Auto-detect: hide when no controller plugged in
        controller_present = bool(glob.glob("/dev/input/js*"))
        if not controller_present:
            if self.get_visible():
                self.hide()
            return True
        if not self.get_visible():
            self.show_all()
        # Re-assert every tick, not just on show: GTK/X11 can silently drop
        # the input shape (resize, compositor remap, theme change) with no
        # event that would otherwise trigger a re-apply, leaving the overlay
        # eating clicks meant for the window underneath until next restart.
        self._make_clickthrough(self)

        # Don't fight the typing banner placement while Unicode modes emit.
        if self._typing_active:
            self.update_content(get_profile())
            self._check_typing_state()
            return True

        display = Gdk.Display.get_default()
        seat = display.get_default_seat()
        ptr = seat.get_pointer()
        _, cx, cy = ptr.get_position()

        w, h = self.get_size()
        sw = self.get_screen().get_width()
        sh = self.get_screen().get_height()

        OFFSET_X = 60  # pixels right of cursor
        OFFSET_Y = 2  # keep legend tight under the cursor

        # While the slide keyboard is open the pointer is over its keys, so
        # following the pointer would cover them: dock beside the keyboard.
        kb = keyboard_rect()
        self._docked = kb is not None
        if kb is not None:
            px, py = dock_position(kb, w, h, sw, sh)
        else:
            # If legend would go off the bottom, flip it above the cursor.
            if cy + OFFSET_Y + h + 4 > sh:
                py = max(4, cy - h - 10)
            else:
                py = cy + OFFSET_Y

            px = min(cx + OFFSET_X, sw - w - 4)
            px = max(0, px)

        self._cx = cx - px  # pointer offset within window
        self.move(px, py)
        self.queue_draw()

        self.update_content(get_profile())
        self._check_typing_state()
        return True

    def _typing_state(self) -> tuple[str, str]:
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

    def _set_typing_indicator(self, mode: str):
        labels = {
            "bubbly": "✨  Typing cursive...",
            "bold": "𝐁  Typing bold...",
            "big": "𝕿  Typing Old English...",
        }
        self.typing_lbl.set_markup(
            f'<span font_family="monospace" weight="bold" '
            f'font_size="16000" foreground="{_ACCENT_HEX}">'
            f'{labels.get(mode, "✨  Typing...")}</span>'
        )

    def _check_typing_state(self):
        state, mode = self._typing_state()
        currently_typing = self.typing_lbl.get_visible()
        if state == "typing" and not currently_typing:
            self._typing_active = True
            self._set_typing_indicator(mode)
            # Expand the HUD into a centered square while text emits.
            self.typing_lbl.set_size_request(TYPING_SIZE, TYPING_SIZE)
            self.content_box.hide()
            self.typing_lbl.show()
        elif state == "idle" and currently_typing:
            self._typing_active = False
            self.typing_lbl.hide()
            self.typing_lbl.set_size_request(-1, -1)
            self.content_box.show()
            self.set_size_request(-1, -1)
            # Force the window to shrink back to the legend's natural size after
            # the square typing indicator expands it.
            self.resize(1, 1)
            self.queue_resize()


def get_profile():
    try:
        return open(PROFILE_STATE).read().strip().lower()
    except Exception:
        return "desktop"


def load_page():
    try:
        return int(open(PAGE_STATE).read().strip())
    except Exception:
        return 0


def save_page(page):
    try:
        with open(PAGE_STATE, "w") as f:
            f.write(str(page))
    except Exception:
        pass


if __name__ == "__main__":
    win = Legend()
    win.connect("destroy", Gtk.main_quit)
    Gtk.main()
