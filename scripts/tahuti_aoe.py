#!/usr/bin/env python3
"""tahuti_aoe.py -- let Tahuti SUPERVISE an Agent of Empires session, not just start one.

2026-12-15 audit: Tahuti could fire `aoe add` through its shell but had nothing that
sent a follow-up and checked it landed, waited for the session to finish, read the
result back, or showed the pane. These verbs are those missing steps. Each is one
short command, so the pane agent (Master AI under the "tahuti" profile) can chain
them out of a plain voice request such as "open a session, run a code review, show
me your work".

    python3 tahuti_aoe.py list
    python3 tahuti_aoe.py send  <session> <message...>   # and make sure it was submitted
    python3 tahuti_aoe.py wait  <session> [--timeout-s 100]
    python3 tahuti_aoe.py read  <session> [-n 80]
    python3 tahuti_aoe.py show  <session>                # opens its pane, view only

<session> is an aoe id or title. `wait` gives up after --timeout-s and says so: a
voice goal only waits about 150 seconds for the pane, so the agent calls `wait`
again (or `read`) instead of blocking for a whole review.

`hint_for(goal)` is the one line the goal runner adds when a goal is about agent
sessions, so the pane agent knows these verbs exist.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import send_to_chat  # noqa: E402  (verified send: presses Enter if the text sat in the box)

READ_CHARS = 6000  # keeps a captured pane inside what the pane agent can take in
START_WAIT_S = 8  # after a send, give the session this long to start working
ENDED = ("idle", "waiting", "error")

_TOPIC = re.compile(
    r"\baoe\b|agent[- ]of[- ]empires|\b(?:agent |aoe )?sessions?\b|\bcode review|\bchats?\b",
    re.IGNORECASE,
)

HINT = (
    " [Agent sessions: use `python3 ~/ai-controller/scripts/tahuti_aoe.py` --"
    " `list`; `send <session> <message>` (it checks the message was submitted);"
    " `wait <session>` (returns when the session is idle, waiting or errored, or"
    " after 100 s -- if it says still working, call it again); `read <session>`"
    " (what its pane says now); `show <session>` (opens its pane for the operator,"
    " view only). To open a new one: `aoe add <dir> -t <title> --tool <agent>"
    ' --prompt "<task>" -l`. Do not say it is done until `read` shows it finished.'
    " When asked to show your work, call `show`, then say the result in a sentence.]"
)


class AoeError(Exception):
    """Something Tahuti can say out loud: no such session, aoe missing, and so on."""


def hint_for(goal: str) -> str:
    """The line to add to a goal that is about agent sessions; '' for every other goal."""
    return HINT if _TOPIC.search(goal or "") else ""


def _aoe(*args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["aoe", *args], capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError as exc:
        raise AoeError("aoe isn't installed on this machine") from exc
    except subprocess.TimeoutExpired as exc:
        raise AoeError(f"aoe {args[0]} didn't answer in {timeout:.0f} seconds") from exc


def resolve(name: str) -> dict:
    """The session's details, or AoeError. An empty name is refused: `aoe session show`
    with no name guesses from the caller's own tmux, which here would be the wrong pane.
    """
    name = (name or "").strip()
    if not name:
        raise AoeError("which session? give its id or title")
    r = _aoe("session", "show", name, "--json")
    if r.returncode != 0:
        raise AoeError(f"I can't find a session called {name}")
    try:
        info = json.loads(r.stdout)
    except json.JSONDecodeError as exc:
        raise AoeError(f"aoe gave me something I couldn't read about {name}") from exc
    if not isinstance(info, dict) or not info.get("id"):
        raise AoeError(f"I can't find a session called {name}")
    return info


def list_sessions() -> str:
    r = _aoe("ps")
    if r.returncode != 0:
        raise AoeError(f"aoe ps failed: {(r.stderr or r.stdout).strip()[:120]}")
    return r.stdout.strip() or "No sessions are running."


def send(name: str, message: str) -> str:
    if not (message or "").strip():
        raise AoeError("what should I tell it?")
    info = resolve(name)
    return send_to_chat.send(info["id"], message)


def wait(name: str, timeout_s: float = 100) -> str:
    """Block until the session stops working, or timeout_s runs out. Right after a send
    the session can still read idle for a moment, so first give it a chance to start."""
    info = resolve(name)
    sid, title = info["id"], info.get("title") or name
    # Ignore the answer: a session that never shows "running" is just already finished.
    _aoe(
        "session",
        "wait",
        sid,
        "--until",
        "running",
        "--timeout",
        str(START_WAIT_S * 1000),
        timeout=START_WAIT_S + 10,
    )
    ms = max(1, int(timeout_s * 1000))
    cmd = [
        "session",
        "wait",
        sid,
        *[a for s in ENDED for a in ("--until", s)],
        "--timeout",
        str(ms),
    ]
    r = _aoe(*cmd, timeout=timeout_s + 15)
    if r.returncode == 0:
        state = resolve(sid).get("status", "idle")
        if state == "waiting":
            return (
                f"{title} stopped and is waiting on someone -- read it to see what for."
            )
        if state == "error":
            return f"{title} hit an error -- read it to see what."
        return f"{title} is finished and idle -- read it for the result."
    if r.returncode == 124:
        return f"{title} is still working after {timeout_s:.0f} seconds -- wait again or read what it has so far."
    if r.returncode == 1:
        return f"{title} has stopped."
    raise AoeError(f"waiting failed: {(r.stderr or r.stdout).strip()[:120]}")


def read(name: str, lines: int = 80) -> str:
    info = resolve(name)
    r = _aoe("session", "capture", info["id"], "--strip-ansi", "-n", str(max(1, lines)))
    if r.returncode != 0:
        raise AoeError(
            f"I couldn't read {name}: {(r.stderr or r.stdout).strip()[:120]}"
        )
    text = "\n".join(ln.rstrip() for ln in r.stdout.splitlines()).strip()
    if len(text) > READ_CHARS:
        text = "...\n" + text[-READ_CHARS:]
    return text or f"{info.get('title') or name} has nothing on its pane yet."


def show(name: str) -> str:
    """Open a terminal on the session's pane, view only (tmux attach -r), so a stray
    key on the operator's side can never type into a running agent."""
    info = resolve(name)
    title = info.get("title") or name
    tmux_name = send_to_chat.tmux_session_for(info["id"])
    if not tmux_name:
        return f"{title} isn't running, so there's no pane to show."
    attach = f"tmux attach-session -r -t ={tmux_name}"
    if not os.environ.get("DISPLAY"):
        return f"No screen here. To watch {title}, run: {attach}"
    try:
        subprocess.Popen(
            ["gnome-terminal", f"--title={title}", "--", "bash", "-c", attach],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise AoeError("I couldn't open a terminal") from exc
    return f"Here's {title}, view only."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("list")
    p = sub.add_parser("send")
    p.add_argument("session")
    p.add_argument("message", nargs="+")
    p = sub.add_parser("wait")
    p.add_argument("session")
    p.add_argument("--timeout-s", type=float, default=100)
    p = sub.add_parser("read")
    p.add_argument("session")
    p.add_argument("-n", "--lines", type=int, default=80)
    p = sub.add_parser("show")
    p.add_argument("session")
    a = ap.parse_args(argv)
    try:
        if a.verb == "list":
            out = list_sessions()
        elif a.verb == "send":
            out = send(a.session, " ".join(a.message))
        elif a.verb == "wait":
            out = wait(a.session, a.timeout_s)
        elif a.verb == "read":
            out = read(a.session, a.lines)
        else:
            out = show(a.session)
    except AoeError as exc:
        print(str(exc))
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
