import os
import time

from scripts import voice_bridge as vb


def _touch(path, when):
    path.write_text("x")
    os.utime(path, (when, when))


def test_press_two_ms_after_the_request_does_not_silence_the_answer(tmp_path):
    f = tmp_path / "barge"
    t0 = time.time()
    _touch(f, t0 + 0.002)  # the exact race seen live at 22:11:04
    assert vb._barge_suppresses(t0, str(f)) is False


def test_real_interrupt_seconds_into_generation_still_silences(tmp_path):
    f = tmp_path / "barge"
    t0 = time.time()
    _touch(f, t0 + 2.0)
    assert vb._barge_suppresses(t0, str(f)) is True


def test_press_before_the_request_never_silences(tmp_path):
    f = tmp_path / "barge"
    t0 = time.time()
    _touch(f, t0 - 5)
    assert vb._barge_suppresses(t0, str(f)) is False


def test_missing_marker_file_means_no_barge(tmp_path):
    assert vb._barge_suppresses(time.time(), str(tmp_path / "none")) is False
