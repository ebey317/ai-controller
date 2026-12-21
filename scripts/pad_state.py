"""Which controller buttons are held right now, by their floating-legend
names ("A", "LT", "RT", "⧉" ...), so the legend can light them up.

Lijah 2026-12-20: "anything on the floating legend should light up when I
press it, and if I hold it, it should be held." Reads the controller's
evdev events WITHOUT grabbing the device, so AntiMicroX and push-to-talk
keep getting every event exactly as before.
"""

import logging
import threading

log = logging.getLogger(__name__)

# evdev codes (linux/input-event-codes.h) -> legend name
KEY_NAMES = {
    304: "A",    # BTN_SOUTH
    305: "B",    # BTN_EAST
    307: "X",    # BTN_NORTH (= BTN_X)
    308: "Y",    # BTN_WEST  (= BTN_Y)
    310: "LB",   # BTN_TL
    311: "RB",   # BTN_TR
    314: "⧉",    # BTN_SELECT (View / Back)
    315: "☰",    # BTN_START
    317: "LS",   # BTN_THUMBL
    318: "RS",   # BTN_THUMBR
}
TRIGGERS = {2: "LT", 5: "RT"}  # ABS_Z, ABS_RZ
HAT_X, HAT_Y = 16, 17          # ABS_HAT0X, ABS_HAT0Y
EV_KEY, EV_ABS = 1, 3
TRIGGER_ON = 0.15              # fraction of full pull that counts as pressed


class PadState:
    def __init__(self, trigger_max=1023):
        self.held = set()
        self.trigger_max = max(1, trigger_max)

    def handle(self, etype, code, value):
        """Feed one event. Returns True when the held set changed."""
        before = set(self.held)
        if etype == EV_KEY and code in KEY_NAMES:
            (self.held.add if value else self.held.discard)(KEY_NAMES[code])
        elif etype == EV_ABS and code in TRIGGERS:
            on = value >= self.trigger_max * TRIGGER_ON
            (self.held.add if on else self.held.discard)(TRIGGERS[code])
        elif etype == EV_ABS and code == HAT_X:
            self.held -= {"D←", "D→"}
            if value:
                self.held.add("D←" if value < 0 else "D→")
        elif etype == EV_ABS and code == HAT_Y:
            self.held -= {"D↑", "D↓"}
            if value:
                self.held.add("D↑" if value < 0 else "D↓")
        return self.held != before


def is_lit(legend_name, held):
    """Should this legend entry light up? Handles chords ("LT+▼") and the
    D-pad shorthands the legend uses ("D↕", "D↔")."""
    if "+" in legend_name:
        return all(is_lit(part, held) for part in legend_name.split("+"))
    aliases = {
        "▼": {"D↓"}, "▲": {"D↑"}, "◀": {"D←"}, "▶": {"D→"},
        "D↕": {"D↑", "D↓"}, "D↔": {"D←", "D→"},
        "L3": {"LS"}, "R3": {"RS"},
    }
    names = aliases.get(legend_name, {legend_name})
    return bool(names & held)


def start_reader(on_change, find=None):
    """Background thread: calls on_change(frozenset_of_held) on every change.
    Reconnects if the controller drops. Never grabs the device."""
    def run():
        import time
        import evdev
        while True:
            try:
                dev = find() if find else _find_pad(evdev)
                if dev is None:
                    time.sleep(2)
                    continue
                tmax = 1023
                try:
                    tmax = dev.absinfo(5).max or tmax  # ABS_RZ
                except Exception:
                    pass
                state = PadState(tmax)
                for ev in dev.read_loop():
                    if state.handle(ev.type, ev.code, ev.value):
                        on_change(frozenset(state.held))
            except Exception:
                log.info("legend pad reader: controller gone, retrying", exc_info=True)
                on_change(frozenset())
                time.sleep(2)

    t = threading.Thread(target=run, name="legend-pad-state", daemon=True)
    t.start()
    return t


def _find_pad(evdev):
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        keys = dev.capabilities().get(evdev.ecodes.EV_KEY, [])
        if evdev.ecodes.BTN_SOUTH in keys and "antimicrox" not in dev.name.lower():
            return dev
        dev.close()
    return None
