import json

from scripts import tahuti_goal_runner as gr


def test_archiving_an_answered_goal_ends_the_working_state(tmp_path, monkeypatch):
    cap = tmp_path / "cap.json"
    monkeypatch.setattr(gr, "CAPTION_FILE", cap)
    monkeypatch.setattr(gr, "DONE_DIR", tmp_path / "done")
    monkeypatch.setattr(gr, "FAILED_DIR", tmp_path / "failed")
    gr._write_caption("what's the weather", "working")
    assert json.loads(cap.read_text())["state"] == "working"
    claim = tmp_path / "g.json"
    claim.write_text("{}")
    gr._archive(claim, "g1", "done", response="Overcast, 33F.", model="deterministic-weather")
    d = json.loads(cap.read_text())
    assert d["state"] == "done" and "Overcast" in d["text"]
