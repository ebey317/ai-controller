"""TTS streams start audible, and player failures reach the bridge log."""

import importlib.util
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import speech_text  # noqa: E402
import tts_stream_guard as guard  # noqa: E402

# test_voice_bridge.py installs a stub named "voice_bridge" in sys.modules.
_SPEC = importlib.util.spec_from_file_location(
    "real_voice_bridge_for_tts_guard", SCRIPTS / "voice_bridge.py"
)
vb = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = vb
_SPEC.loader.exec_module(vb)

PACTL = """Sink Input #12
    driver: <module-alsa-card.c>
    media.name = "Spotify"
Sink Input #34
    media.name = "AI_TTS_BARGE - mpv"
    Volume: front-left: 0 /   0% / -inf dB
"""


def test_finds_only_the_tagged_tts_stream():
    assert guard.parse_sink_inputs(PACTL) == [(12, "Spotify"), (34, "AI_TTS_BARGE - mpv")]
    assert guard.find_tts_index(PACTL) == 34
    assert guard.find_tts_index("Sink Input #1\n media.name = \"Spotify\"") is None


def test_guard_forces_volume_and_unmute():
    calls = []

    class Result:
        returncode = 0
        stdout = PACTL
        stderr = ""

    def runner(cmd, **kwargs):
        calls.append(cmd)
        return Result()

    assert guard.guard(timeout=1, interval=0, runner=runner)
    assert calls[0] == ["pactl", "list", "sink-inputs"]
    assert calls[1:] == guard.volume_commands(34)
    assert calls[1][-1] == "100%"


def test_player_output_goes_to_the_bridge_log(monkeypatch, tmp_path):
    player = tmp_path / "hermes_tts_play.sh"
    player.write_text("#!/bin/sh\n")
    captured = {}

    class FakeProc:
        def wait(self):
            return 0

    def fake_generate(text, path):
        Path(path).write_bytes(b"mp3")

    monkeypatch.setattr(vb, "spoken_form", speech_text.spoken_form)
    monkeypatch.setattr(vb, "_generate_edge", fake_generate)
    monkeypatch.setattr(vb, "HERMES_TTS_PLAY", str(player))
    monkeypatch.setattr(vb, "TTS_ENGINE", "edge")
    monkeypatch.setattr(vb, "ELEVENLABS_KEY", "")
    monkeypatch.setattr(vb.os.path, "getmtime", lambda path: 0)
    monkeypatch.setattr(
        vb.subprocess, "Popen",
        lambda *a, **kw: captured.update(kw) or FakeProc(),
    )

    vb._speak("A plain spoken sentence.")
    assert captured["stdout"] is not subprocess.DEVNULL
    assert captured["stderr"] is captured["stdout"]
    assert "voice-bridge.log" in captured["stdout"].name
