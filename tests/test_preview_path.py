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
    calls = []
    monkeypatch.setattr(preview, "scrub_png",
                        lambda p, f, fps, height=480: calls.append(f) or b"PNGDATA")
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    for f in (1, 2, 3, 4, 5):          # a drag fires one per mouse move
        win.show_frame(f)
    assert calls == []                  # nothing scrubbed synchronously
    qtbot.waitUntil(lambda: bool(calls), timeout=500)
    assert calls == [5]                 # only the LAST frame survives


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
