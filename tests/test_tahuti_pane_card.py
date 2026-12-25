"""Tahuti's card for the headless pane: session memory over the one box."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tahuti_agent_pane as pane  # noqa: E402
import tahuti_pane_card as card  # noqa: E402

CLOUD_A = (
    "▍ Send private content to the cloud\n\n"
    "  Send private content to the cloud (nvidia/nemotron:free): "
    "private term: RUN git -C ~/a log\n\n  This leaves your computer. Deny keeps it local."
)
CLOUD_A_OTHER_TERM = CLOUD_A.replace("RUN git -C ~/a log", "READ ~/notes.txt")
CLOUD_B = CLOUD_A.replace("nvidia/nemotron:free", "other/provider")
RUN_CARD = (
    "▍ Run a command\n\n  $ git log --oneline -10\n\n  Read-only: nothing will change."
)
EDIT_CARD = "▍ Change a file\n\n  ~/a.py\n\n  Only the lines marked + and - change."


@pytest.fixture(autouse=True)
def _session_file(tmp_path, monkeypatch):
    monkeypatch.setattr(card, "SESSION_FILE", tmp_path / "session_approvals.json")


def _run(monkeypatch, capsys, text, verdict, *flags):
    """Drive main() with a stubbed box. Returns (stdout word, box was asked)."""
    asked = []

    def fake_present(c):
        asked.append(c)
        return verdict

    monkeypatch.setattr(card, "present", fake_present)
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    assert card.main(["--ask", "--once", *flags]) == 0
    return capsys.readouterr().out.strip(), bool(asked)


def test_session_keys_scope_what_a_yes_covers():
    assert card.session_key(CLOUD_A, False) == card.session_key(
        CLOUD_A_OTHER_TERM, False
    )
    assert card.session_key(CLOUD_A, False) != card.session_key(CLOUD_B, False)
    assert card.session_key(RUN_CARD, True) == "reads::any"
    # anything else is only the identical card, whitespace and case aside
    assert card.session_key(EDIT_CARD, False) == card.session_key(
        EDIT_CARD.upper().replace("  ", "   "), False
    )
    assert card.session_key(EDIT_CARD, False) != card.session_key(
        EDIT_CARD.replace("a.py", "b.py"), False
    )


def test_session_answer_is_remembered_so_the_next_card_never_shows(monkeypatch, capsys):
    out, asked = _run(monkeypatch, capsys, CLOUD_A, "session")
    assert (out, asked) == ("once", True)  # Master AI only knows once/deny/reads
    out, asked = _run(monkeypatch, capsys, CLOUD_A_OTHER_TERM, "deny")
    assert (out, asked) == ("once", False)  # same provider: no card, still approved


def test_a_different_provider_still_asks(monkeypatch, capsys):
    _run(monkeypatch, capsys, CLOUD_A, "session")
    out, asked = _run(monkeypatch, capsys, CLOUD_B, "deny")
    assert (out, asked) == ("deny", True)


def test_a_session_yes_to_one_file_change_does_not_cover_another(monkeypatch, capsys):
    _run(monkeypatch, capsys, EDIT_CARD, "session")
    out, asked = _run(monkeypatch, capsys, EDIT_CARD.replace("a.py", "b.py"), "deny")
    assert (out, asked) == ("deny", True)


def test_once_and_deny_are_never_remembered(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, CLOUD_A, "once") == ("once", True)
    assert _run(monkeypatch, capsys, CLOUD_A, "deny") == ("deny", True)
    assert not card.SESSION_FILE.exists()


def test_a_read_card_session_answer_becomes_allow_reads(monkeypatch, capsys):
    out, _ = _run(monkeypatch, capsys, RUN_CARD, "session", "--reads")
    assert out == "reads"  # Master AI's own "allow reads" word
    other = RUN_CARD.replace("git log --oneline -10", "ls -la ~/projects")
    out, asked = _run(monkeypatch, capsys, other, "deny", "--reads")
    assert (out, asked) == ("reads", False)


def test_always_is_treated_as_session_and_never_a_grant(monkeypatch, capsys, tmp_path):
    # Point the session file to a temp location so we don't touch the real ~/.tahuti/
    session_file = tmp_path / "session_approvals.json"
    monkeypatch.setattr(card, "SESSION_FILE", session_file)

    assert _run(monkeypatch, capsys, EDIT_CARD, "always")[0] == "once"
    assert card.covered(card.session_key(EDIT_CARD, False))

    # The pane card never writes to grants.json - only the goal runner does
    # Verify no grants.json was created anywhere under our temp path
    grants_files = list(tmp_path.rglob("grants.json"))
    assert not grants_files, f"Found unexpected grants.json: {grants_files}"


def test_session_answers_expire(tmp_path):
    f = tmp_path / "s.json"
    card.remember("k", now=1000.0, path=f)
    assert card.covered("k", now=1000.0 + 28799, path=f)
    assert not card.covered("k", now=1000.0 + 28801, path=f)


def test_ttl_zero_turns_memory_off(monkeypatch, tmp_path):
    monkeypatch.setenv("TAHUTI_SESSION_TTL_S", "0")
    f = tmp_path / "s.json"
    card.remember("k", path=f)
    assert not f.exists()


def test_corrupt_session_file_fails_closed(monkeypatch, capsys):
    card.SESSION_FILE.write_text("{not json", encoding="utf-8")
    assert _run(monkeypatch, capsys, CLOUD_A, "deny") == ("deny", True)


def test_session_file_is_private(monkeypatch, capsys):
    _run(monkeypatch, capsys, CLOUD_A, "session")
    assert (card.SESSION_FILE.stat().st_mode & 0o777) == 0o600


def test_unavailable_box_falls_back_to_master_ais_card(monkeypatch):
    used = []
    monkeypatch.setattr(card, "present", lambda c: None)
    monkeypatch.setattr(card, "fallback", lambda c, r: used.append((c, r)) or 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO(EDIT_CARD))
    assert card.main(["--ask", "--once"]) == 0
    assert used == [(EDIT_CARD, False)]


def test_empty_card_answers_nothing(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("  \n"))
    assert card.main(["--ask"]) == 2


def test_the_pane_is_launched_with_tahutis_card():
    cmd = pane._command()
    assert "MASTER_AI_APPROVAL_CARD=" in cmd
    assert str(pane.CARD_PROGRAM) in cmd
    assert pane.CARD_PROGRAM.is_file()
