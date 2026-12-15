"""Consumer approval-scope regression tests; all side effects are stubbed."""

import tahuti_goal_runner as runner


def test_session_approval_does_not_write_persistent_grant(monkeypatch, tmp_path):
    grants = tmp_path / "grants.json"
    monkeypatch.setattr(runner, "GRANTS_FILE", grants)
    monkeypatch.setattr(runner, "_present_approval", lambda *a, **k: "session")
    assert (
        runner._gate_desktop_action(
            "g1", "tahuti:open_url:background", "Open https://example.com", "not opened"
        )
        is None
    )
    assert not grants.exists()


def test_legacy_broad_grant_does_not_approve_other_url(monkeypatch, tmp_path):
    grants = tmp_path / "grants.json"
    grants.write_text('{"patterns":{"tahuti:open_url:background":"always"}}')
    monkeypatch.setattr(runner, "GRANTS_FILE", grants)
    calls = []
    monkeypatch.setattr(
        runner, "_present_approval", lambda *a, **k: calls.append(a) or "deny"
    )
    result = runner._gate_desktop_action(
        "g2", "tahuti:open_url:background", "Open https://other.example", "not opened"
    )
    assert calls
    assert result is not None and result["status"] == "denied"


def test_always_verdict_is_treated_as_session_no_grant(monkeypatch, tmp_path):
    """The approval box has no 'always' button; 'Always for this session'
    returns 'session'. If 'always' is ever returned, it is treated as
    'session' — proceed but never persist a grant."""
    grants = tmp_path / "grants.json"
    monkeypatch.setattr(runner, "GRANTS_FILE", grants)
    monkeypatch.setattr(runner, "_present_approval", lambda *a, **k: "always")
    assert (
        runner._gate_desktop_action(
            "g3", "tahuti:open_url:background", "Open https://example.com", "not opened"
        )
        is None
    )
    # 'always' should be treated as 'session' — no grant saved
    assert not grants.exists()


def test_existing_grant_still_works(monkeypatch, tmp_path):
    """A pre-existing 'always' grant (from older behavior) still auto-approves."""
    grants = tmp_path / "grants.json"
    grants.write_text(
        '{"patterns":{"tahuti:open_url:background:example.com":"always"}}'
    )
    monkeypatch.setattr(runner, "GRANTS_FILE", grants)
    calls = []
    monkeypatch.setattr(
        runner, "_present_approval", lambda *a, **k: calls.append(a) or "deny"
    )
    assert (
        runner._gate_desktop_action(
            "g4", "tahuti:open_url:background", "Open https://example.com", "not opened"
        )
        is None
    )
    assert not calls


def test_app_grant_is_app_specific(monkeypatch, tmp_path):
    grants = tmp_path / "grants.json"
    grants.write_text('{"patterns":{"tahuti:open_app:background:chrome":"always"}}')
    monkeypatch.setattr(runner, "GRANTS_FILE", grants)
    calls = []
    monkeypatch.setattr(
        runner, "_present_approval", lambda *a, **k: calls.append(a) or "deny"
    )
    result = runner._gate_desktop_action(
        "g5", "tahuti:open_app:background", "Open files", "not opened"
    )
    assert calls
    assert result is not None and result["status"] == "denied"


def test_broad_app_grant_is_ignored(monkeypatch, tmp_path):
    grants = tmp_path / "grants.json"
    grants.write_text('{"patterns":{"tahuti:open_app:background":"always"}}')
    monkeypatch.setattr(runner, "GRANTS_FILE", grants)
    calls = []
    monkeypatch.setattr(
        runner, "_present_approval", lambda *a, **k: calls.append(a) or "deny"
    )
    result = runner._gate_desktop_action(
        "g6", "tahuti:open_app:background", "Open chrome", "not opened"
    )
    assert calls
    assert result is not None and result["status"] == "denied"
