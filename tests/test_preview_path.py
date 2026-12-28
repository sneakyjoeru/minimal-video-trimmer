"""Review #2 fixes (2026-11-27): preview path — 60 ms scrub debounce with
stale-drop (PLAN §2 contract) and the preview fed from the playback pipe
(no ffmpeg re-scrub per presented frame)."""
from fractions import Fraction

import app.preview as preview
from app.model import TrimModel
from app.ui.mainwindow import MainWindow
from app.waveform import Waveform

import array
import pytest


@pytest.fixture()
def model():
    return TrimModel(Fraction(25, 1), 500, [])


@pytest.fixture()
def wf():
    return Waveform(array.array("h", [16000] * 1250), 100, "/tmp/clip.mkv")


def test_scrub_is_debounced(qtbot, model, wf, monkeypatch):
    import os
    import app.still as still_mod
    calls = []

    def fake_still(path, seconds, height=480, src_width=0, src_height=0):
        calls.append(seconds)
        return b"\x40" * (640 * 480 * 3), 640, 480

    monkeypatch.setattr(still_mod, "extract_still", fake_still)
    src = os.path.join(os.path.dirname(__file__), "fixtures",
                        "fixture_2a.mkv")
    wf = Waveform(wf.peaks, wf.peaks_per_sec, src)   # scrub needs a real path
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    calls.clear()                       # load scrubbed frame 0 (cache prime)
    # frames outside the primed 0-1 s window: the miss path extracts exactly
    for f in (100, 101, 102, 103, 120):
        win.show_frame(f)
    assert calls == []                  # nothing scrubbed synchronously
    fps = float(model.fps)
    qtbot.waitUntil(lambda: bool(calls), timeout=5000)
    assert calls and abs(calls[-1] - 120 / fps) < 0.01, calls   # last survives


def test_playback_preview_uses_pipe_bytes(qtbot, model, wf, monkeypatch):
    """show_preview_bytes must not start any ffmpeg: it paints the raw frame."""
    def no_scrub(*a, **k):
        raise AssertionError("scrub re-ran during playback preview")
    monkeypatch.setattr(preview, "scrub_png", no_scrub)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)                # load scrubs once (allowed)
    win.preview.set_message("sentinel")
    raw = bytes(win.PREVIEW_W * win.PREVIEW_H * 3)   # black frame
    win.show_preview_bytes(raw)
    assert win.preview.has_image()
    assert win.preview.image().width() == win.PREVIEW_W
