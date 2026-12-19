"""Resume must not resurrect old PENDING approvals; only stale ones are cleared."""

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import prune_stale_approvals as prune  # noqa: E402

NOW = 1_800_000_000.0


def _line(entry_id, status, age_days, kind="cloud_send"):
    return json.dumps({
        "id": entry_id,
        "ts": NOW - age_days * 86400,
        "status": status,
        "type": kind,
        "what": "test",
    })


def _fixture(tmp_path):
    path = tmp_path / ".pending_actions.jsonl"
    path.write_text("\n".join([
        _line("old-pending", "PENDING", 30),
        _line("recent-pending", "PENDING", 1),
        _line("old-approved", "APPROVED", 30),
        "{not json",
    ]) + "\n")
    return path


def test_only_old_pending_entries_are_selected(tmp_path):
    path = _fixture(tmp_path)
    result = prune.prune(path, now=NOW, apply=False)
    assert result["removed"] == 1 and result["kept"] == 3
    assert result["by_type"] == {"cloud_send": 1}
    assert path.read_text().count("old-pending") == 1  # dry run changes nothing


def test_apply_writes_backup_and_preserves_everything_else(tmp_path):
    path = _fixture(tmp_path)
    result = prune.prune(path, now=NOW, apply=True)
    body = path.read_text()
    assert result["removed"] == 1 and Path(result["backup"]).exists()
    assert "old-pending" not in body
    assert "recent-pending" in body and "old-approved" in body and "{not json" in body
    assert Path(result["backup"]).read_text().count("old-pending") == 1


def test_missing_or_bad_timestamps_are_kept(tmp_path):
    path = tmp_path / "queue.jsonl"
    path.write_text(json.dumps({"id": "x", "status": "PENDING", "ts": "oops"}) + "\n")
    assert prune.prune(path, now=NOW, apply=True)["removed"] == 0
    assert "x" in path.read_text()
