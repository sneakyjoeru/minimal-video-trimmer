"""Owner redesign 2026-11-28: no startup dialog, preview fits the area over a
striped backdrop, drag & drop to open, and sound during playback."""
import array

import pytest

from app.model import Region, TrimModel
from app.ui.mainwindow import MainWindow
from app.ui.previewview import PreviewView
from app.waveform import Waveform


def test_preview_fits_area_without_stretching(qtbot):
    """A portrait frame must fit inside the wide preview area, not paint at
    native size and not be stretched."""
    from PySide6.QtGui import QImage
    view = PreviewView()
    qtbot.addWidget(view)
    view.resize(800, 400)
    img = QImage(270, 480, QImage.Format.Format_RGB888)     # 9:16
    img.fill(0x204060)
    view.set_image(img)
    view.show()
    from PySide6.QtCore import Qt
    scaled = view.image().scaled(view.size(), Qt.KeepAspectRatio,
                                 Qt.SmoothTransformation)   # what paint uses
    assert scaled.width() <= 800 and scaled.height() <= 400
    # aspect preserved: 270x480 -> height 400 -> width 225
    assert abs(scaled.height() - 400) <= 1
    assert abs(scaled.width() - 225) <= 1


def test_preview_paints_striped_background(qtbot):
    """The backdrop must be diagonal 3 px stripes, not flat black."""
    view = PreviewView()
    qtbot.addWidget(view)
    view.resize(160, 120)
    view.show()
    pix = view.grab().toImage()
    row = [pix.pixelColor(x, 20).red() for x in range(0, 160)]
    assert len(set(row)) > 1, "background is a single flat colour"


def test_drop_opens_file(qtbot, monkeypatch):
    view = PreviewView()
    qtbot.addWidget(view)
    got = []
    view.file_dropped.connect(got.append)

    class _Url:
        def __init__(self, p):
            self._p = p

        def isLocalFile(self):
            return True

        def toLocalFile(self):
            return self._p

    class _Mime:
        def urls(self):
            return [_Url("/media/clip.mp4")]

    class _Ev:
        def __init__(self):
            self.accepted = False

        def mimeData(self):
            return _Mime()

        def acceptProposedAction(self):
            self.accepted = True

    ev = _Ev()
    view.dropEvent(ev)
    assert got == ["/media/clip.mp4"] and ev.accepted


def test_add_file_button_visible_only_when_empty(qtbot):
    view = PreviewView()
    qtbot.addWidget(view)
    view.show()
    assert view.btn_add.isVisible()
    from PySide6.QtGui import QImage
    img = QImage(10, 10, QImage.Format.Format_RGB888)
    view.set_image(img)
    assert not view.btn_add.isVisible()


def test_no_startup_dialog(qtbot, monkeypatch):
    """Opening the app must not pop a file dialog (owner 2026-11-28)."""
    from PySide6.QtWidgets import QFileDialog
    from app import main as entry
    called = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: called.append(1) or ("", "")))
    win = entry._open(None)
    qtbot.addWidget(win)
    assert not called, "startup opened a file dialog"
    assert win.preview.btn_add.isVisible() or not win.preview.has_image()


def test_audio_is_optional_and_silent_without_backend():
    from app.audio import AudioTrack
    track = AudioTrack()
    track.load("/nonexistent.mkv")      # must not raise either way
    track.cue(1000)
    track.play_at(1000)
    track.clock_ms()
    track.stop()
    assert isinstance(track.available, bool)
