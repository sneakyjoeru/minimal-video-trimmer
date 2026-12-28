"""Step 4 test (PLAN §7.4): UI shell offscreen — buttons, waveform widget,
six colored lanes, playhead; grab() PNG must be non-empty."""
import os
from fractions import Fraction

import pytest

from app.model import Region, TrimModel
from app.ui.mainwindow import MainWindow
from app.ui.waveformwidget import MIN_SPAN, WaveformWidget
from PySide6.QtGui import QColor
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from app.waveform import Waveform

import array


@pytest.fixture()
def model():
    return TrimModel(Fraction(25, 1), 500, [
        Region(100, 150, 0, True),    # red lane
        Region(200, 300, 3, True),    # orange lane
    ])


@pytest.fixture()
def wf():
    # synthetic peaks: 500 frames at 25 fps = 12.5 s -> 1250 peaks at 100/s
    peaks = array.array("h", [16000] * 1250)
    return Waveform(peaks, 100)


def test_shell_widgets(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.load(model, wf)
    for name in ("btn_marker", "btn_del_segment", "btn_restore",
                 "btn_play", "btn_finalize", "gpu_selector"):
        assert getattr(win, name) is not None
    # the fixture model carries two deleted regions -> cutting is available
    assert win.btn_finalize.isEnabled() and win.btn_precise.isEnabled()
    assert win.btn_marker.isEnabled() and win.btn_play.isEnabled()
    assert win.preview.message() == ""          # empty drop zone


def test_click_marker_time_base_consistent(qtbot, model, wf):
    """One time base must serve click, playhead and marker (flash review,
    2026-11-27): with a deleted region active, a click at pixel x must snap
    the marker to the frame the widget itself maps at x — click->marker and
    click->playhead may never disagree."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.load(model, wf)
    win.show()
    x = 400
    frame_expected = win.wave._frame_at_x(x)     # the widget's own map
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    QTest.mouseClick(win.wave, Qt.LeftButton, Qt.NoModifier, QPoint(x, 5))
    assert win._playhead_frame() == frame_expected, "click/marker time bases differ"


def test_offscreen_grab_nonempty(qtbot, model, wf, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.load(model, wf)
    win.show()
    pm = win.grab()
    assert pm.width() >= 800 and pm.height() >= 400
    img = pm.toImage()
    # "non-empty" must mean PAINTED content, not just a window:
    # 1) red lane pixels (red channel dominant) — lane 0 is 4..6 s of the kept
    #    timeline -> ~250 px wide at 800 px width;
    # 2) grey waveform/playhead pixels (lightness > 40 on the dark timeline).
    redish = greyish = 0
    for y in range(0, img.height(), 3):
        for x in range(0, img.width(), 3):
            c = img.pixelColor(x, y)
            if c.red() > 90 and c.red() > c.green() * 2 and c.red() > c.blue() * 2:
                redish += 1
            elif c.lightness() > 40:
                greyish += 1
    assert redish >= 60, "red delete lane not painted"
    assert greyish > 100, "waveform/playhead not painted"
    path = str(tmp_path / "shell.png")
    assert pm.save(path)
    assert os.path.getsize(path) > 100


def test_zoom_keeps_cursor_time_and_clamps(qtbot, model, wf):
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(800, 140)
    w.set_sources(model, wf)
    assert w.view == (0.0, w.duration)
    x = 400
    t_cursor = w.x_to_time(x)
    w.zoom_at(x, 0.5)  # zoom in
    s, e = w.view
    assert w.span == pytest.approx(w.duration / 2)
    assert w.x_to_time(x) == pytest.approx(t_cursor, abs=1e-6)
    for _ in range(30):
        w.zoom_at(x, 0.5)
    assert w.span >= MIN_SPAN - 1e-12  # 20 ms floor (PLAN §3), span is stored
    w.zoom_at(x, 4.0)  # zoom out past the duration
    assert 0.0 <= w.view[0] and w.view[1] <= w.duration + 1e-9
    assert w.span <= w.duration + 1e-12  # zoom clamp == duration


def test_playhead_drag_and_click_seek(qtbot, model, wf):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(800, 140)
    w.set_sources(model, wf)
    received = []
    w.seek_requested.connect(lambda f: received.append(f))
    # SOURCE axis (2026-11-28): click at x=400 of 800 -> ~10.0 s of the 20 s
    # clip -> frame 250. The timeline no longer compresses deleted regions.
    center = QPoint(400, 70)
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, center)
    assert received and abs(received[-1] - 250) <= 2
    assert w.playhead_sec == pytest.approx(400 / 799 * w.duration, abs=0.05)
    assert w.duration == pytest.approx(20.0, abs=0.1)   # source length, stable
    # drag the playhead right by 50 px: press on it, move, release
    px = int(w.time_to_x(w.playhead_sec))
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(px, 70))
    QTest.mouseMove(w, QPoint(px + 50, 70))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(px + 50, 70))
    assert w.playhead_sec > 6.25  # playhead followed the drag


def test_playhead_color_matches_region_track(qtbot, wf):
    """PLAN §3 'matching colored head' (review #4: set_playhead_color had
    no callers): the playhead line takes the color of the region track
    under it. Deleted regions collapse to a cut point, so the colored case
    is a NON-deleted segment region (kept frames the playhead can reach)."""
    model = TrimModel(Fraction(25, 1), 500, [
        Region(100, 150, 0, True),          # red lane, deleted
        Region(200, 300, 3, True),          # orange lane, deleted
        Region(320, 480, 1, False),         # GREEN segment, kept frames
    ])
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.load(model, wf)
    win.show()
    w = win.wave
    w.set_playhead(w._model.frame_to_seconds(50))     # kept, no region
    assert w._playhead_color_now().name() == QColor("white").name()
    w.set_playhead(w._model.frame_to_seconds(350))    # inside green
    c = w._playhead_color_now()
    assert c.green() > 150 and c.red() < 100 and c.blue() < 150


def test_hotkeys_io_delete_space(qtbot, model, wf, monkeypatch):
    """PLAN §8 borrowed hotkeys (review #6: keyPressEvent was missing):
    I/O cut a region, Del removes the region under the playhead, Space plays."""
    import app.preview as preview
    monkeypatch.setattr(preview, "scrub_png",
                        lambda p, f, fps, height=480: b"PNGDATA")
    wf = Waveform(wf.peaks, wf.peaks_per_sec,
                  "tests/fixtures/fixture_2a.mkv")  # Space->play needs a real
    # source on disk (_on_play guards on wf.path); scrub is monkeypatched
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.load(model, wf)
    win.show()
    w = win.wave
    w.set_playhead(w._model.frame_to_seconds(330))
    QTest.keyClick(win, Qt.Key.Key_I)       # markers only
    w.set_playhead(w._model.frame_to_seconds(400))
    QTest.keyClick(win, Qt.Key.Key_O)
    assert win._markers == [330, 400]
    assert len(model.regions) == 2          # markers never create regions
    w.set_playhead(w._model.frame_to_seconds(350))
    win._on_delete_segment()                # delete span 330..400
    assert len(model.regions) == 3          # deleted region added
    QTest.keyClick(win, Qt.Key.Key_Space)   # Space plays…
    assert win._playing is True
    QTest.keyClick(win, Qt.Key.Key_Space)   # …and pauses
    assert win._playing is False
    if win._engine is not None:
        win._engine.stop()


def test_seek_refreshes_preview(qtbot, model, wf, monkeypatch):
    """REQUIREMENTS 'preview of current frame': a waveform click/drag scrub
    must re-preview that frame (review #7: show_frame had no seek caller)."""
    import app.still as still_mod
    calls = []
    # the seek path is cache-first now: a miss extracts exactly one still via
    # app.still.extract_still (owner 2026-12-28); record the sought seconds
    def fake_still(path, seconds, height=480, src_width=0, src_height=0):
        calls.append(seconds)
        return b"\x40" * (640 * 480 * 3), 640, 480

    monkeypatch.setattr(still_mod, "extract_still", fake_still)
    wf = Waveform(wf.peaks, wf.peaks_per_sec,
                  "tests/fixtures/fixture_2a.mkv")  # real source on disk:
    # show_frame/_on_play guard on wf.path (the bare fixture has none)
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.load(model, wf)
    win.show()
    calls.clear()                      # load scrubbed frame 0 once
    win._on_seek(120)                  # same path the widget's seek emits
    fps = float(model.fps)
    qtbot.waitUntil(lambda: bool(calls), timeout=5000)
    assert calls and abs(calls[-1] - 120 / fps) < 0.01, calls
    # the still travels worker -> attribute -> 60 ms poll timer: wait for it
    qtbot.waitUntil(lambda: win.preview.has_image(), timeout=5000)


def test_start_waveform_is_async(qtbot, model):
    """Owner report 2026-11-28: the window must stay responsive and the
    waveform must appear without blocking the GUI thread."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 480)
    win.show()
    win.load(model)                              # no waveform yet
    win.start_waveform("tests/fixtures/fixture_2a.mkv")
    qtbot.waitUntil(lambda: win._wf is not None and len(win._wf.peaks) > 0,
                    timeout=20000)
    assert win._wf.path.endswith("fixture_2a.mkv")


def test_paint_before_any_file_does_not_crash(qtbot):
    """The window is shown before a file is loaded, so paintEvent runs with no
    wave/model. PySide6 has no drawText(int,int,str,flags): that raised inside
    paintEvent and killed the app (owner report 2026-11-28)."""
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(400, 120)
    w.show()
    pix = w.grab()                      # forces paintEvent
    assert pix.width() == 400


def test_paint_with_empty_waveform_does_not_crash(qtbot, model):
    import array
    from app.waveform import Waveform
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(400, 120)
    w.set_sources(model, Waveform(array.array("h"), 100, "/tmp/none.mkv"))
    w.show()
    assert w.grab().width() == 400


def test_record_exception_writes_log(tmp_path, monkeypatch):
    from app import diag
    monkeypatch.setattr(diag, "app_dir", lambda: str(tmp_path))
    try:
        1 / 0
    except ZeroDivisionError as exc:
        diag.record_exception("somewhere", exc)
    text = (tmp_path / "video-trimmer-error.log").read_text()
    assert "ZeroDivisionError" in text and "somewhere" in text


def test_playhead_exception_is_logged_not_fatal(qtbot, model, monkeypatch, tmp_path):
    """An exception inside the 25 Hz playhead slot used to abort the process
    with no message (owner report 2026-11-28) — it must be logged instead."""
    from app import diag
    monkeypatch.setattr(diag, "app_dir", lambda: str(tmp_path))
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model)
    monkeypatch.setattr(win, "seek_to_frame",
                        lambda f: (_ for _ in ()).throw(RuntimeError("boom")))
    win._on_engine_playhead(5)                    # must not raise
    assert "RuntimeError: boom" in (tmp_path / "video-trimmer-error.log").read_text()


def test_preview_bytes_stride_is_exact(qtbot, model):
    """Qt's raw QImage pads 3-byte scanlines to a 4-byte boundary; without an
    explicit bytesPerLine the preview shears ('skews and interlaces', owner
    2026-11-28). Each row here carries its index in the red channel."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model)
    w, h = win.PREVIEW_W, win.PREVIEW_H          # 854x480 -> 2562 B/row
    raw = bytearray()
    for y in range(h):
        raw += bytes([y % 256, 0, 0]) * w
    win.show_preview_bytes(bytes(raw))
    img = win.preview.image()
    for y in (0, 1, 123, h - 1):
        assert img.pixelColor(w - 1, y).red() == y % 256, f"row {y} sheared"


def test_title_shows_version(qtbot):
    """The window title carries the running version so "which copy am I on"
    is answerable without trusting the updater (owner 2026-12-12)."""
    from app.ui.mainwindow import MainWindow
    from app.version import VERSION
    win = MainWindow()
    qtbot.addWidget(win)
    assert VERSION in win.windowTitle()


def test_equal_version_update_is_skipped(qtbot, monkeypatch):
    """Clicking the update button when the pending release IS the running
    version must not queue a swap: that loop cost several update cycles
    (owner 2026-12-12)."""
    from app import update
    from app.ui.mainwindow import MainWindow
    from app.version import VERSION
    win = MainWindow()
    qtbot.addWidget(win)
    calls = []
    monkeypatch.setattr(update, "queue_update", lambda url: calls.append(url))
    win._pending_update = {"tag": f"v{VERSION}", "url": "http://x"}
    win._on_install_clicked()
    assert calls == []
    assert "up to date" in win.preview.message()
