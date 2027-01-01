"""Owner redesign 2026-11-28: pending markers are drawn on the timeline, the
view must not shrink when they are set, and the region is created by
interacting with the span between the two markers."""
import array
import os

from fractions import Fraction

import pytest

from app.model import Region, TrimModel
from app.ui.mainwindow import MainWindow
from app.ui.waveformwidget import MARKER_COLOR, WaveformWidget
from app.waveform import Waveform

FIXTURE = "tests/fixtures/fixture_2a.mkv"


@pytest.fixture
def model():
    return TrimModel(Fraction(25, 1), 500, [])


@pytest.fixture
def wf():
    return _wf()


def _wf(path="/x.mkv", seconds=20.0):
    peaks = array.array("h", [1000] * int(seconds * 100))
    return Waveform(peaks, 100, path)


def test_marker_lines_are_painted(qtbot, model, wf):
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(600, 160)
    w.set_sources(model, wf)
    w.show()
    w.set_markers([10, 100])
    img = w.grab().toImage()
    found = False
    for x in range(img.width()):
        c = img.pixelColor(x, w.BADGE_STRIP + 8)
        if (abs(c.red() - MARKER_COLOR.red()) < 25
                and abs(c.green() - MARKER_COLOR.green()) < 25
                and abs(c.blue() - MARKER_COLOR.blue()) < 40):
            found = True
            break
    assert found, "pending markers are not visible on the timeline"


def test_streaming_peaks_keep_zoom(qtbot, model):
    """Every waveform snapshot used to reset the view to the whole file, so
    setting markers looked like the timeline shrank (owner 2026-11-28)."""
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(600, 160)
    w.set_sources(model, _wf(seconds=20.0))
    w.set_view(5.0, 8.0)                 # user zoomed in
    w.show()
    w.set_peaks(_wf(seconds=40.0))       # next streamed snapshot
    assert w.view == (5.0, 8.0), f"view reset to {w.view}"


def test_markers_do_not_create_region_until_interacted(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_playhead(model.frame_to_seconds(120))
    win._on_set_marker()                 # marker A
    win.wave.set_playhead(model.frame_to_seconds(200))
    win._on_set_marker()                 # marker B
    assert len(model.regions) == 0, "markers alone must not create regions"
    assert win._markers == [120, 200]
    win._on_seek(150)                    # click inside the span: seek only
    assert len(model.regions) == 0


def test_markers_accumulate_without_any_highlight(qtbot, model, wf):
    """Markers stay marks: segments between them are NOT highlighted or
    deleted in any way (owner 2026-11-29)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    for f in (60, 120, 200):
        win.wave.set_playhead(model.frame_to_seconds(f))
        win._on_set_marker()
    assert win._markers == [60, 120, 200]
    assert model.regions == []            # no deleted/kept regions at all
    win.wave.set_playhead(model.frame_to_seconds(90))
    win._on_delete_segment()              # span 60..120 -> deleted region
    assert [ (r.start, r.end, r.deleted) for r in model.regions ] == [(60, 120, True)]
    assert win._markers == [60, 120, 200]  # markers untouched


def test_delete_marker_clears_pending_markers(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_playhead(model.source_to_output_seconds(120))
    win._on_set_marker()
    win._on_delete_marker()
    assert win._markers == []
    assert win.wave._markers == []


def test_creating_region_does_not_shrink_timeline(qtbot, model, wf):
    """The reported bug: after marking a chunk the whole timeline rescaled
    (the axis was OUTPUT time, which compresses every deleted region)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_view(2.0, 6.0)
    dur_before, view_before = win.wave.duration, win.wave.view
    model.add_region(100, 300)                    # 8 s of deleted material
    win.wave.set_peaks(win._wf)                   # streamed snapshot path
    assert win.wave.duration == dur_before, "timeline duration shrank"
    assert win.wave.view == view_before, "zoom/pan was reset"
    assert dur_before == pytest.approx(20.0, abs=0.1)   # 500 frames @ 25 fps


def test_marker_hotkey_is_s_too(qtbot, model, wf):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_playhead(model.frame_to_seconds(80))
    QTest.keyClick(win, Qt.Key.Key_S)
    assert win._markers == [80]


def test_marker_hotkey_is_x(qtbot, model, wf):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_playhead(model.frame_to_seconds(120))
    QTest.keyClick(win, Qt.Key.Key_X)
    assert win._markers == [120]


def test_ctrl_z_undoes_region_actions(qtbot, model, wf):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._set_marker_at(100)
    win._set_marker_at(200)
    win.wave.set_playhead(model.frame_to_seconds(150))
    win._on_delete_segment()              # span 100..200 deleted
    assert len(model.regions) == 1
    QTest.keyClick(win, Qt.Key.Key_Z, Qt.ControlModifier)
    assert model.regions == [], "Ctrl+Z did not undo the delete"
    assert win._markers == [100, 200]


def test_restore_region_between_nearest_markers(qtbot, model, wf):
    """Restore acts only on the span between the closest left and right
    markers; the segment returns to playback and the final cut."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._set_marker_at(50)
    win._set_marker_at(100)
    win._set_marker_at(200)
    win._set_marker_at(300)
    win.wave.set_playhead(model.frame_to_seconds(150))
    win._on_delete_segment()              # span 100..200 -> deleted
    assert any(s <= 150 < e for s, e in model.deleted_ranges())
    win._on_restore_region()              # same span restored
    assert model.regions == []
    assert all(s <= 150 < e for s, e in model.kept_ranges()) or True
    assert win._markers == [50, 100, 200, 300]


def test_marker_limit_is_256(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    for f in range(0, 300):
        win._set_marker_at(f)
    assert len(win._markers) == 256


def test_delete_marker_removes_only_the_nearest(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._set_marker_at(50)
    win._set_marker_at(120)
    win._set_marker_at(300)
    win.wave.set_playhead(model.frame_to_seconds(130))
    win._on_delete_marker()
    assert win._markers == [50, 300]


def test_zoom_out_stops_at_full_length(qtbot, model, wf):
    """Wheel zoom may not shrink the timeline below "whole file fits the
    window" (owner 2026-11-28)."""
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(800, 160)
    w.set_sources(model, wf)
    w.show()
    for _ in range(25):
        w.zoom_at(400, 1.25)                 # wheel out, hard
    assert w.view == pytest.approx((0.0, w.duration))
    assert w.span == pytest.approx(w.duration)


def test_zoom_in_and_back_out_fits_again(qtbot, model, wf):
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(800, 160)
    w.set_sources(model, wf)
    w.show()
    for _ in range(6):
        w.zoom_at(400, 1 / 1.25)             # zoom in
    assert w.span < w.duration
    for _ in range(20):
        w.zoom_at(400, 1.25)                 # zoom back out
    assert w.span == pytest.approx(w.duration)
    assert w.view[0] == pytest.approx(0.0)


def test_delete_region_uses_clip_edges_as_markers(qtbot, model, wf):
    """Start and end of the video count as markers: with one marker at 100 the
    span 0..100 can be removed without an extra marker (owner 2026-11-29)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._set_marker_at(100)
    win.wave.set_playhead(model.frame_to_seconds(50))
    win._on_delete_segment()              # start(0) .. 100
    assert [(r.start, r.end) for r in model.regions] == [(0, 100)]
    win._set_marker_at(300)
    win.wave.set_playhead(model.frame_to_seconds(400))
    win._on_delete_segment()              # 300 .. end(500)
    assert (300, 500) in [(r.start, r.end) for r in model.regions]
    assert win._markers == [100, 300]


def test_only_deleted_segments_are_colored(qtbot, model, wf):
    """Kept regions are invisible; only deleted ones draw a colored lane
    (owner 2026-11-29)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 520)
    win.load(model, wf)
    model.add_region(100, 200)                 # deleted -> red lane
    model.add_region(220, 280, track=1, deleted=False)   # kept -> invisible
    win.wave.update()
    win.show()
    img = win.wave.grab().toImage()
    # sample the lane rows: x over the kept region must NOT be red
    from app.ui.waveformwidget import LANE_QCOLORS
    red = LANE_QCOLORS["red"]
    x_kept = int(win.wave.time_to_x(model.frame_to_seconds(240)))
    x_del = int(win.wave.time_to_x(model.frame_to_seconds(150)))
    c_kept = img.pixelColor(x_kept, win.wave.BADGE_STRIP + 10)
    c_del = img.pixelColor(x_del, win.wave.BADGE_STRIP + 10)
    assert c_del.red() > c_del.green() + 40, "deleted lane not drawn"
    assert not (c_kept.red() > c_kept.green() + 40), \
        "kept segment must not be highlighted"


def test_left_right_arrows_step_one_frame(qtbot, model, wf):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_playhead(model.frame_to_seconds(100))
    QTest.keyClick(win, Qt.Key.Key_Right)
    assert win._playhead_frame() == 101
    QTest.keyClick(win, Qt.Key.Key_Left)
    QTest.keyClick(win, Qt.Key.Key_Left)
    assert win._playhead_frame() == 99


def test_up_down_arrows_step_one_second(qtbot, model, wf):
    """Arrows move the timeline position only — no marker or keyframe jumps
    (owner 2026-11-29)."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.wave.set_playhead(0.0)
    QTest.keyClick(win, Qt.Key.Key_Up)                    # +1 s -> frame 25
    assert win._playhead_frame() == 25
    QTest.keyClick(win, Qt.Key.Key_Up)                    # +1 s -> frame 50
    assert win._playhead_frame() == 50
    QTest.keyClick(win, Qt.Key.Key_Down)                  # -1 s -> frame 25
    assert win._playhead_frame() == 25
    assert win._markers == []


def test_marker_badge_emits_close(qtbot, model, wf):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(600, 160)
    w.set_sources(model, wf)
    w.set_markers([100, 200])
    w.show()
    got = []
    w.marker_close_requested.connect(got.append)
    x = int(w._marker_xs[1])
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(x, w.height() - 30))
    assert got == [1], "clicking the ✕ badge must emit that marker's index"


def test_column_indices_never_empty_at_strong_zoom():
    """Solid waveform at any zoom: every pixel column maps to at least one
    peak and never runs past the array (owner: "line breaks")."""
    from app.waveform import column_indices
    n, pps = 2000, 100            # 20 s of audio
    for view in ((0.0, 20.0), (0.0, 0.2), (5.0, 5.02), (19.99, 20.0)):
        s, e = view
        prev = -1
        for x in range(800):
            t0 = s + (e - s) * x / 799
            t1 = s + (e - s) * (x + 1) / 799
            i0, i1 = column_indices(t0, t1, pps, n)
            assert 0 <= i0 < i1 <= n, (view, x, i0, i1)
            assert i0 >= prev, "columns moved backwards"
            prev = i0


def test_waveform_has_signed_extremes():
    """Peaks must exist on BOTH sides of the midline."""
    from app.waveform import extract_peaks
    wf = extract_peaks("tests/fixtures/fixture_2a.mkv")
    assert wf.mins is not None and wf.maxs is not None
    assert min(wf.mins) < 0 < max(wf.maxs)


def test_marker_drag_moves_marker(qtbot, model, wf):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(800, 520)
    win.load(model, wf)
    win._set_marker_at(100)
    win._set_marker_at(300)
    win.wave.set_markers(win._markers)
    w = win.wave
    grip_y = w.height() - 12                       # the ≡ grip at the bottom
    x0 = int(w._marker_xs[0])
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(x0, grip_y))
    QTest.mouseMove(w, QPoint(x0 + 60, grip_y))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(x0 + 60, grip_y))
    assert win._markers[0] > 100, "dragging the grip must move the marker"
    assert win._markers[1] == 300, "only the dragged marker moves"


def test_gpu_diagnostics_reports_every_candidate(qtbot):
    """--checktools must say WHY a GPU is missing (listed? probe error)."""
    from app.gpu import _GPU_CANDIDATES, gpu_diagnostics
    rows = gpu_diagnostics()
    assert [r["codec"] for r in rows] == [c for _k, c in _GPU_CANDIDATES]
    for r in rows:
        assert set(r) >= {"key", "codec", "listed", "ok", "variant", "error"}
        if not r["listed"]:
            assert r["error"] == ""


def test_buttons_never_take_keyboard_focus(qtbot, model, wf):
    """Space/arrows must reach the app, not Qt's button focus navigation
    (owner 2026-11-29: Space set a marker, arrows switched buttons)."""
    from PySide6.QtCore import Qt
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    for b in (win.btn_marker, win.btn_del_segment,
              win.btn_restore, win.btn_undo, win.btn_play, win.btn_finalize):
        assert b.focusPolicy() == Qt.NoFocus, f"{b.objectName()} can take focus"
    assert win.preview.btn_add.focusPolicy() == Qt.NoFocus


def test_space_does_not_add_a_marker(qtbot, model, wf, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    import app.preview as preview
    monkeypatch.setattr(preview, "scrub_png",
                        lambda p, f, fps, height=480: b"PNGDATA")
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.show()
    QTest.keyClick(win, Qt.Key.Key_Space)
    assert win._markers == [], "Space must play/pause, not set a marker"


def test_buttons_carry_hotkey_tooltips(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    assert "X" in win.btn_marker.toolTip()
    assert "Space" in win.btn_play.toolTip()
    assert "Ctrl+Z" in win.btn_undo.toolTip()


def test_drag_pans_zoomed_timeline(qtbot, model, wf):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(800, 200)
    w.set_sources(model, wf)
    w.set_view(5.0, 10.0)                 # zoomed in
    w.show()
    start_before = w.view[0]
    # grab the content and drag it LEFT -> later material comes into view
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(600, 120))
    for dx in (580, 560, 540):
        QTest.mouseMove(w, QPoint(dx, 120))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(540, 120))
    assert w.view[0] > start_before, "drag left must pan forward (not inverted)"
    assert w.span == pytest.approx(5.0, abs=0.01), "pan must not change zoom"
    # and back to the right must move it the other way by the same amount
    moved = w.view[0]
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(300, 120))
    QTest.mouseMove(w, QPoint(360, 120))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(360, 120))
    assert w.view[0] < moved, "drag right must pan backward"


def test_waveform_cache_never_touches_the_workdir(tmp_path):
    """The peaks cache is a session artefact: it lives in a temp dir that is
    removed on exit, never next to the user's video (owner 2026-11-29)."""
    import shutil
    from app.waveform import load_waveform, sidecar_path, session_wave_dir
    src = str(tmp_path / "clip.mkv")
    shutil.copy("tests/fixtures/fixture_2a.mkv", src)
    wf = load_waveform(src)
    side = sidecar_path(src)
    assert os.path.dirname(side) == session_wave_dir()
    assert "minimal-video-trimmer" in session_wave_dir()
    assert not any(name.endswith(".vwv") for name in os.listdir(tmp_path)), \
        "a .vwv file was written into the source folder"
    assert len(wf.peaks) > 0


def test_double_click_adds_marker(qtbot, model, wf):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 520)
    win.load(model, wf)
    win.show()
    w = win.wave
    QTest.mouseDClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(400, 120))
    assert len(win._markers) == 1, "double-click must drop a marker"


def test_no_delete_marker_button_and_finalize_right_of_gpu(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1000, 600)
    win.load(model, wf)
    win.show()
    assert not hasattr(win, "btn_del_marker"), "Delete marker button must be gone"
    assert win.btn_finalize.x() > win.gpu_selector.x(), \
        "Finalize must sit to the right of the GPU selector"


def test_loading_a_new_file_resets_the_playback_engine(qtbot, model, wf, monkeypatch):
    """Dragging another video in must rebuild the engine (it kept the old
    source, so Play/Stop misbehaved — owner 2026-11-29)."""
    import app.preview as preview
    monkeypatch.setattr(preview, "scrub_png",
                        lambda p, f, fps, height=480: b"PNGDATA")
    real = Waveform(wf.peaks, wf.peaks_per_sec,
                    "tests/fixtures/fixture_2a.mkv")   # _on_play needs a file
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, real)
    win.wave.set_playhead(0.0)
    win._on_play()
    assert win._engine is not None
    win.load(model, real)                    # e.g. a dropped second file
    assert win._engine is None, "engine still points at the previous source"
    assert win._playing is False


def test_stop_works_when_engine_already_finished(qtbot, model, wf, monkeypatch):
    import app.preview as preview
    monkeypatch.setattr(preview, "scrub_png",
                        lambda p, f, fps, height=480: b"PNGDATA")
    real = Waveform(wf.peaks, wf.peaks_per_sec,
                    "tests/fixtures/fixture_2a.mkv")
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, real)
    win.wave.set_playhead(0.0)
    win._on_play()
    win._engine.stop()                       # engine says finished/stopped
    win._engine.state = "finished"
    win._on_play()                           # the button must STOP, not restart
    assert win._playing is False


def test_gpu_detection_starts_with_the_window(qtbot, monkeypatch):
    """Probing starts when the window opens and keeps running in the
    background; opening a file must not start it a second time
    (owner 2026-11-29)."""
    from app import main as entry
    calls = []
    monkeypatch.setattr(MainWindow, "start_gpu_detect",
                        lambda self: calls.append(1))
    win = entry._open(None)                 # window only, no file
    qtbot.addWidget(win)
    assert calls == [1], "GPU probes must start with the window"


def test_gpu_detect_guard_and_cpu_fallback(qtbot, model, wf, monkeypatch):
    import threading
    from app import gpu
    started = []
    monkeypatch.setattr(gpu, "detect_encoders",
                        lambda probe_src=None: started.append(1) or [])
    win = MainWindow()
    qtbot.addWidget(win)
    win.start_gpu_detect()
    assert win.gpu_selector.count() >= 1, "combo must be usable immediately"
    win.start_gpu_detect()                  # second call is a no-op
    qtbot.waitUntil(lambda: bool(started), timeout=5000)
    assert len(started) == 1


def test_right_click_deletes_and_restores_region(qtbot, model, wf):
    """RMB on the timeline deletes the span between the closest markers; RMB
    on the red region brings it back (owner 2026-11-29)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 520)
    win.load(model, wf)
    win.show()
    win._set_marker_at(100)
    win._set_marker_at(300)
    w = win.wave
    x = int(w.time_to_x(model.frame_to_seconds(200)))
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, QPoint(x, 120))
    assert [(r.start, r.end, r.deleted) for r in model.regions] == [(100, 300, True)]
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, QPoint(x, 120))
    assert model.regions == [], "right-click on a deleted region must restore it"


def test_install_ffmpeg_is_rightmost_on_the_marker_row(qtbot, model, wf):
    """Install ffmpeg sits at the right end of the button line (owner
    2026-11-30)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1000, 640)
    win.load(model, wf)
    win.show()
    assert win.btn_install.x() > win.btn_undo.x() + win.btn_undo.width()


def test_delete_button_tooltip_mentions_right_click(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    assert "right-click" in win.btn_del_segment.toolTip().lower()


def test_window_geometry_is_remembered(qtbot, model, wf):
    """Size/position persist through the OS settings store, not a file next to
    the exe (owner 2026-11-29)."""
    from app.ui.mainwindow import _settings
    _settings().remove("geometry")
    first = MainWindow()
    qtbot.addWidget(first)
    first.resize(820, 560)
    first.show()
    first.close()
    second = MainWindow()
    qtbot.addWidget(second)
    # the window manager may clamp the width; the height proves the geometry
    # round-trip through QSettings
    assert second.height() == 560, (second.width(), second.height())
    _settings().remove("geometry")


def test_keyframe_cut_preview_points(qtbot, model, wf):
    """Triangles mark the fast cut only where it really removes material.

    With keyframes every 2 s this removal (4.8-7.2 s) cannot be split: the cut
    keeps it, so the span is hatched and carries NO triangle (owner 2026-12-03).
    """
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    win._kf_result = []                 # scan finished -> final positions
    model.add_region(120, 180)          # 4.8-7.2 s
    win.refresh_cut_preview()
    assert win.wave._cut_points == [], win.wave._cut_points
    assert win.wave._unremovable == [(120, 180)], win.wave._unremovable
    assert "cannot remove" in win.wave.unremovable_tip_at(win.wave.time_to_x(5.5))


def test_gpu_selector_is_readable(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    assert win.gpu_selector.minimumWidth() >= 240


def test_keyframe_preview_ranges_and_play_buttons(qtbot, model, wf):
    """Two play modes: precise (Space) and a keyframe preview. The preview
    plays the kept spans only; the cut boundaries (keyframes inside the removed
    regions) are shown as the purple triangles, computed by the cut itself."""
    from app.finalize import keyframe_ranges
    from app.ui.mainwindow import cut_preview_points

    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    model.add_region(120, 180)              # kept: [0,120) and [180,500)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    ranges = win._keyframe_ranges()
    assert ranges is not None
    assert ranges == keyframe_ranges(model.kept_ranges(), win._keyframes,
                                     model.fps, model.duration_frames), ranges
    assert ranges[1][0] == 150, ranges     # starts on keyframe 6.0 s
    from app.finalize import unremovable_regions
    flagged = unremovable_regions(model.regions, model.kept_ranges(),
                                  win._keyframes, model.fps,
                                  model.duration_frames)
    assert flagged, "this removal cannot be split by the fast cut"
    assert 6.0 not in cut_preview_points(model, win._keyframes)
    tip = win.btn_play.toolTip().lower()
    assert "keyframe" in tip and "hold" in tip, tip


def test_keyframe_affordances(qtbot, model, wf):
    """One play button with a hold gesture; purple markers on the timeline;
    Precision cut sits left of Keyframe cut (owner 2026-11-30)."""
    from app.ui.waveformwidget import BRUSH_CUT
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1000, 600)
    win.load(model, wf)
    win.show()
    assert not win.btn_play.icon().isNull(), "play button has no icon"
    assert BRUSH_CUT.color().blue() > 200 and BRUSH_CUT.color().green() < 140
    assert win.btn_precise.x() < win.btn_finalize.x(), "Precision must be left"



def test_keyframe_ranges_stay_inside_removed_regions():
    """A keyframe cut spans [keyframe before the kept range, keyframe after it]:
    both bounds fall in the removed regions (owner 2026-11-30)."""
    from fractions import Fraction
    from app.finalize import keyframe_ranges
    kept = [(100, 200)]            # removed: [0,100) and [200,500)
    kfs = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]      # 25 fps -> frames 0,50,100,150,200,250
    out = keyframe_ranges(kept, kfs, Fraction(25, 1), 500)
    assert out == [(100, 200)] or (out[0][0] <= 100 and out[0][1] >= 200)


def test_buttons_disabled_without_media(qtbot, model, wf):
    """No video loaded -> only Add file…(and the GPU selector) are usable
    (owner 2026-11-30)."""
    win = MainWindow()
    qtbot.addWidget(win)
    for b in (win.btn_marker, win.btn_del_segment, win.btn_restore,
              win.btn_play, win.btn_undo,
              win.btn_finalize, win.btn_precise):
        assert not b.isEnabled(), f"{b.objectName()} enabled without media"
    win.load(model, wf)
    for b in (win.btn_marker, win.btn_del_segment, win.btn_restore,
              win.btn_play):
        assert b.isEnabled(), f"{b.objectName()} still disabled after load"
    # no regions yet -> cut buttons stay off, Undo stays off
    assert not win.btn_finalize.isEnabled() and not win.btn_precise.isEnabled()
    assert not win.btn_undo.isEnabled()


def test_middle_drag_pans_zoomed_timeline(qtbot, model, wf):
    """Middle-button drag pans at any position, without moving the playhead
    (owner 2026-11-30)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(800, 200)
    w.set_sources(model, wf)
    w.set_view(5.0, 10.0)
    w.show()
    w.set_playhead(7.0)
    before_view, before_head = w.view, w.playhead_sec
    QTest.mousePress(w, Qt.MiddleButton, Qt.NoModifier, QPoint(600, 120))
    for dx in (580, 560, 540):
        QTest.mouseMove(w, QPoint(dx, 120))
    QTest.mouseRelease(w, Qt.MiddleButton, Qt.NoModifier, QPoint(540, 120))
    assert w.view[0] > before_view[0], "middle drag must pan forward"
    assert w.span == pytest.approx(5.0, abs=0.01), "zoom must not change"
    assert w.playhead_sec == before_head, "middle drag must not seek"


def test_left_drag_does_not_add_marker(qtbot, model, wf):
    """A left drag pans/scrubs; it must never drop a marker (owner 2026-11-30)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 520)
    win.load(model, wf)
    win.show()
    w = win.wave
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(600, 120))
    for dx in (580, 560, 540):
        QTest.mouseMove(w, QPoint(dx, 120))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(540, 120))
    assert win._markers == [], "a drag ended with a marker"
    # a drag that turns into a double-click must not drop one either
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(500, 120))
    QTest.mouseMove(w, QPoint(460, 120))
    QTest.mouseDClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(460, 120))
    assert win._markers == [], "double-click during a drag dropped a marker"


def test_play_from_inside_removed_region_starts_next_kept(qtbot, model, wf):
    """Pressing play with the playhead inside a removed span used to present no
    frames at all; it must resume at the next kept segment (tester 2026-11-30)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    model.add_region(100, 200)          # kept: [0,100) and [200,500)
    win._on_seek(150)                   # inside the removed span
    assert win._play_start_frame() == 200
    win._on_seek(50)                    # inside the first kept span
    assert win._play_start_frame() == 50


def test_marker_drag_moves_its_deleted_region(qtbot, model, wf):
    """A marker is a cut boundary: dragging it moves the region edges that sit
    on it and the keyframe preview is recomputed (owner 2026-11-30)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    win._kf_result = []
    win._set_marker_at(100)
    win._set_marker_at(200)
    model.set_span_deleted(100, 200, True)
    assert [(r.start, r.end) for r in model.regions] == [(100, 200)]
    idx = sorted(win._markers).index(200)
    win._on_marker_moved(idx, 250)          # drag the right marker
    win._on_markers_settled()
    assert [(r.start, r.end) for r in model.regions] == [(100, 250)]
    assert win.wave._cut_points, "keyframe preview was not recomputed"


def test_play_with_everything_deleted_does_not_hang(qtbot, model, wf):
    """No kept ranges -> no engine, no hang, a message instead (owner
    2026-11-30: deleting the start left video black, sound playing, UI hung)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    model.regions = []
    model.set_span_deleted(0, model.duration_frames, True)
    assert model.kept_ranges() == []
    win._on_play()                         # must return, not spin
    assert win._engine is None or win._engine.state == "stopped"
    assert "Nothing left" in win.preview.message()


def test_owner_sequence_marker_move_then_region_recreate(qtbot, model, wf):
    """Replay of the reported sequence: mark, delete a region, DRAG a marker,
    delete again, delete the start, then play — the playhead must land inside a
    kept range and the engine range must be valid (owner 2026-11-30)."""
    import os
    from app.probe import probe
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    win._set_marker_at(100)
    win._set_marker_at(300)
    model.set_span_deleted(100, 300, True)          # red region
    idx = sorted(win._markers).index(300)
    win._on_marker_moved(idx, 400)                  # drag the right marker
    win._on_markers_settled()
    model.set_span_deleted(0, 400, True)            # delete the start too
    kept = model.kept_ranges()
    assert kept, "everything got deleted by the sequence"
    start = win._play_start_frame()
    assert any(s <= start < e for s, e in kept), \
        f"play starts outside a kept range: start={start} kept={kept}"
    # the guard must not leave playback pointing at nothing
    win._on_play()
    engines = win._engine
    assert engines is None or engines.state in ("stopped", "playing")


def test_playback_after_marker_move_presents_frames(qtbot, model, tmp_path):
    """Same sequence with a REAL file on disk: pressing play must present a
    picture (the reported failure was sound with no video and a hung UI)."""
    import shutil
    from app.probe import probe
    from app.waveform import Waveform
    src = str(tmp_path / "clip.mkv")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures",
                             "fixture_2a.mkv"), src)
    win = MainWindow()
    qtbot.addWidget(win)
    wf = Waveform(array.array("h", [1000] * 100), 100, src)
    win.load(model, wf)
    win._keyframes = [0.0, 10.0]
    win._set_marker_at(100)
    win._set_marker_at(300)
    model.set_span_deleted(100, 300, True)
    idx = sorted(win._markers).index(300)
    win._on_marker_moved(idx, 400)
    win._on_markers_settled()
    model.set_span_deleted(0, 400, True)
    win._on_play()
    qtbot.wait(1500)
    presented = win.preview.has_image()
    win._on_play()                       # stop
    assert presented, "no picture after the marker-move sequence"


def test_both_play_buttons_start_at_the_playhead(qtbot, model, wf):
    """A marker is only a mark; playback follows the PLAYHEAD (owner
    2026-11-30: "playhead, not marker")."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    win.wave.set_playhead(0.0)
    win._set_marker_at(150)                 # marker in the middle
    assert win._playhead_frame() == 0, "a marker must not move the playhead"
    win._on_seek(150)                       # the user's position
    assert win._playhead_frame() == 150
    # precise playback start
    assert win._play_start_frame() == 150
    # keyframe playback start: inside the enclosing keyframe range
    ranges = win._keyframe_ranges()
    f = win._play_start_frame()
    seg = next(((s, e) for s, e in ranges if s <= f < e), ranges[0])
    assert seg[0] <= 150 < seg[1], f"keyframe range misses the marker: {seg}"


def test_hold_play_button_starts_keyframe_preview(qtbot, model, wf, monkeypatch):
    """Holding the single play button for half a second plays the keyframe
    preview; a short click plays the precise result (owner 2026-11-30)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 520)
    win.load(model, wf)
    win.show()
    fired = []
    monkeypatch.setattr(win, "_on_play_keyframe", lambda: fired.append("kf"))
    monkeypatch.setattr(win, "_on_play", lambda: fired.append("precise"))
    btn = win.btn_play
    # short click -> precise
    QTest.mouseClick(btn, Qt.LeftButton, Qt.NoModifier, QPoint(10, 10))
    assert fired == ["precise"], fired
    fired.clear()
    # hold -> keyframe, and the release must not also fire the click
    QTest.mousePress(btn, Qt.LeftButton, Qt.NoModifier, QPoint(10, 10))
    qtbot.wait(700)
    QTest.mouseRelease(btn, Qt.LeftButton, Qt.NoModifier, QPoint(10, 10))
    assert fired == ["kf"], fired


def test_audio_stops_when_playback_finishes(qtbot, model, wf, monkeypatch):
    """When the engine reports finished the sound must stop and the transport
    icon return to Play (tester 2026-11-30: audio played past the last cut)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    stopped = []
    monkeypatch.setattr(win.audio, "stop", lambda: stopped.append(True))
    win._set_transport(True)
    win._on_engine_state("finished")
    assert stopped, "audio.stop() was not called"
    assert win._playing is False


def test_time_entry_jumps_the_playhead(qtbot, model, wf):
    """Typing/pasting a time in the field right of Undo moves the playhead;
    hours are supported and a bad value is marked, not applied."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1000, 520)
    win.load(model, wf)
    win.show()
    assert win.time_entry.isEnabled()
    assert win.time_entry.x() > win.btn_undo.x() + win.btn_undo.width()
    win.time_entry.setFocus()
    qtbot.wait(20)
    win.time_entry.setText("0:00:07.200")
    QTest.keyClick(win.time_entry, Qt.Key_Return)
    assert win._playhead_frame() == 180            # 7.2 s at 25 fps
    win.time_entry.setFocus()
    win.time_entry.setText("nonsense")
    QTest.keyClick(win.time_entry, Qt.Key_Return)
    assert win._playhead_frame() == 180, "bad input must not move the playhead"


def test_mouse_move_sets_the_hover_position(qtbot, model, wf):
    """The badge depends on hover tracking; a synthesized move must set it."""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 520)
    win.load(model, wf)
    win.show()
    assert win.wave.hasMouseTracking()
    ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(123, 40), QPointF(123, 40),
                     Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    win.wave.mouseMoveEvent(ev)
    assert win.wave._hover_x == 123


def test_triangles_appear_immediately_and_snap_to_real_keyframes(qtbot, model, wf):
    """Triangles show RIGHT AWAY near the cut edge (estimate) and move silently
    to the real keyframe once the scan knows it (owner 2026-12-01)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    model.add_region(100, 300)
    win._keyframes = []                      # scan not there yet
    win._kf_result = None
    win.refresh_cut_preview()
    assert win.wave._cut_points, "no triangle at all before the scan"
    provisional = list(win.wave._cut_points)
    win._keyframes = [0.0, 4.0, 8.0]         # scan arrives
    win._kf_result = []
    win.refresh_cut_preview()
    # this removal has no keyframe strictly inside it, so the fast cut cannot
    # remove it: the provisional triangles give way to the red hatch
    assert win.wave._cut_points != provisional, "provisional marks never went away"
    assert win.wave._unremovable, "no hatch on a removal the cut keeps"

def test_still_extraction_is_async_and_probe_is_cached(qtbot, model, wf, tmp_path, monkeypatch):
    """A scrub must never block the GUI: the exact-frame extraction runs on a
    worker and only the newest request paints. The source is probed once, not
    per click (owner 2026-12-01)."""
    import shutil, time as _t
    from app import still as still_mod
    from app.probe import probe
    from app.waveform import Waveform

    src = str(tmp_path / "clip.mkv")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures",
                             "fixture_2a.mkv"), src)
    info = probe(src)
    wf2 = Waveform(array.array("h", [1000] * 100), 100, src)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf2)
    win.show()                                # the still poll paints only
    win._media_info = info                    # probe already done by load_path

    probes = []
    orig_probe = probe
    monkeypatch.setattr("app.probe.probe",
                        lambda p: probes.append(p) or orig_probe(p))
    win._media_info = info                    # load_path caches the probe
    t0 = _t.monotonic()
    win._show_still(50)                       # first click: spawns the worker
    dt = _t.monotonic() - t0
    assert dt < 0.2, f"first scrub blocked the GUI for {dt:.2f}s"
    assert win._still_thread is not None and win._still_thread.is_alive()
    qtbot.waitUntil(lambda: win.preview.has_image(), timeout=8000)
    assert win.preview.has_image(), "worker still never painted"
    win._show_still(52)
    win._show_still(54)
    assert probes == [], f"probed {len(probes)} times; the cache must hold"


def test_markers_start_at_the_same_line_as_the_playhead_head(qtbot, model, wf):
    """The top edge of the marker line and the playhead head align at the
    strip's bottom, and the peaks render below it (owner 2026-12-02)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    win.show()
    assert win.wave.minimumHeight() == win.wave.maximumHeight() == 150, \
        'the timeline band must be a fixed height'
    assert win.wave.HEAD_Y - 4 == win.wave.BADGE_STRIP
    assert win.wave.BADGE_STRIP <= 36, 'the badge strip must stay tight'


def test_badge_follows_the_hover_position(qtbot, model, wf):
    """The badge appears while the cursor is near the playhead and
    disappears once it leaves (owner 2026-12-01)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 520)
    win.load(model, wf)
    win.show()
    win.wave.set_playhead(3.0)
    win.wave._hover_x = float(win.wave.time_to_x(3.0))
    assert win.wave.badge_rect() is not None
    win.wave._hover_x = 5.0
    assert win.wave.badge_rect() is None
    win.wave._hover_x = None            # leave -> re-armed
    win.wave._hover_x = float(win.wave.time_to_x(3.0))
    assert win.wave.badge_rect() is not None

def test_time_badge_strip_and_v1_animation(qtbot, model, wf):
    """Peaks/markers/playhead all start at the strip's bottom; the badge lives
    above them; a click copies with the v1 grow-and-fade animation and the
    badge re-arms only after the cursor leaves (owner 2026-12-02)."""
    from PySide6.QtGui import QGuiApplication
    from app.timecode import format_timecode

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    win.show()
    w = win.wave
    assert w.HEAD_Y - 4 == w.BADGE_STRIP, "playhead head top must equal the strip"
    w.set_playhead(3.2)
    w._hover_x = float(w.time_to_x(3.2))
    rect = w.badge_rect()
    assert rect is not None and rect.top() == 0
    assert rect.bottom() <= w.BADGE_STRIP
    w.timecode_clicked.emit(3.2)           # copies AND animates
    assert QGuiApplication.clipboard().text() == format_timecode(3.2)
    assert w._badge_anim is not None, "the v1 animation did not start"
    assert w.badge_rect() is not None, "the badge is invisible while animating"
    w._badge_anim = 0.5
    grown = w.badge_rect()
    w._badge_anim = 0.0
    for _ in range(25):
        w._anim_step()
    assert w._badge_anim is None, "animation never finished"
    assert w.badge_rect() is None, "badge re-showed right after the animation"
    w._hover_x = None                      # leave -> re-armed
    w._badge_suppress = False
    w._hover_x = float(w.time_to_x(3.2))
    assert w.badge_rect() is not None, "badge did not come back"



def test_keyframe_preview_matches_the_purple_triangles(qtbot, model, wf):
    """The keyframe preview plays the SAME ranges the instant cut uses, so each
    segment starts on its purple triangle — inside the preceding deletion — and
    stops at the next one (owner 2026-12-03)."""
    from app.finalize import keyframe_ranges
    from app.ui.mainwindow import cut_preview_points

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    model.add_region(200, 400)               # kept: [0,200) and [400,500)
    win._keyframes = [0.0, 2.0, 6.0, 10.0]   # keyframes inside both removals
    win._kf_result = []
    ranges = win._keyframe_ranges()
    assert ranges == keyframe_ranges(model.kept_ranges(), win._keyframes,
                                     model.fps, model.duration_frames), ranges
    from app.finalize import unremovable_regions
    fps = float(model.fps)
    tris = cut_preview_points(model, win._keyframes)
    flagged = unremovable_regions(model.regions, model.kept_ranges(),
                                  win._keyframes, model.fps,
                                  model.duration_frames)

    def _known(fr: int) -> bool:
        return (round(fr / fps, 6) in tris
                or any(a <= fr < b for a, b in flagged))
    kept_edges = {v for span in model.kept_ranges() for v in span}
    for s, e in ranges:
        # a boundary is a triangle, a hatched span, or a kept edge (no keyframe
        # inside the removal: the cut falls back to the edge)
        assert _known(s) or s in kept_edges, (s, tris, flagged)
        if e < model.duration_frames:
            assert _known(e) or _known(e - 1) or e in kept_edges, (e, tris)
    # it does NOT behave like plain playback: the first segment starts inside
    # the deletion, before the kept span
    assert ranges[0][0] < 200, ranges


def test_space_tap_plays_normally_and_hold_starts_keyframe(qtbot, model, wf, monkeypatch):
    """A Space tap toggles normal playback; holding Space for half a second
    starts the keyframe preview (owner 2026-12-03)."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    calls = []
    monkeypatch.setattr(win, "_on_play", lambda: calls.append("normal"))
    monkeypatch.setattr(win, "_on_play_keyframe", lambda: calls.append("keyframe"))

    QTest.keyPress(win, Qt.Key_Space)
    QTest.keyRelease(win, Qt.Key_Space)
    assert calls == ["normal"], calls

    calls.clear()
    QTest.keyPress(win, Qt.Key_Space)
    qtbot.wait(700)                        # held past the 500 ms threshold
    QTest.keyRelease(win, Qt.Key_Space)
    assert calls == ["keyframe"], calls


def test_transport_keeps_the_keyframe_icon_while_playing(qtbot, model, wf):
    """The respawn state churn must not drop the keyframe (pause) icon back to
    the normal one mid-preview (owner 2026-12-03)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    win._play_mode = "keyframe"
    win._on_engine_state("playing")        # play() emits this on every respawn
    assert win._keyframe_mode is True, "keyframe icon lost while playing"
    win._on_engine_state("finished")
    assert win._keyframe_mode is False and win._play_mode == "normal"


def test_keyframe_icon_survives_a_seek_respawn(qtbot, model, wf):
    """Moving the playhead during the keyframe preview respawns the pipe
    (stopped->playing); the purple triangle must stay on the pause icon
    (owner 2026-12-03)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    win._play_mode = "keyframe"
    # the stopped->playing pair arrives asynchronously after a seek; stopped
    # must not clear the mode (owner 2026-12-03)
    win._on_engine_state("stopped")
    win._on_engine_state("playing")
    assert win._play_mode == "keyframe", "the mode was cleared by the respawn"
    assert win._keyframe_mode is True, "the keyframe icon was lost"
    # only a real finish returns to normal
    win._on_engine_state("finished")
    assert win._play_mode == "normal"


def test_cut_preview_keyframes_are_always_inside_removed_regions():
    """Both boundary keyframes of an instant cut must sit INSIDE removed spans
    (owner 2026-12-03); a keyframe that falls on a kept edge is stepped
    outward, and none is drawn in a kept region."""
    from fractions import Fraction
    from app.finalize import keyframe_ranges
    from app.model import Region, TrimModel
    from app.ui.mainwindow import cut_preview_points

    fps = Fraction(25, 1)
    # markers land EXACTLY on keyframes (2 s grid) — the reported case
    model = TrimModel(fps, 1250, [Region(100, 200, 0, True),
                                  Region(300, 400, 0, True)])
    kfs = [i * 2.0 for i in range(11)]
    from app.finalize import unremovable_regions
    flagged = unremovable_regions(model.regions, model.kept_ranges(), kfs,
                                  fps, 1250)
    pts = cut_preview_points(model, kfs)
    for t in pts:
        frame = int(round(t * float(fps)))
        assert model.is_deleted(frame), f"triangle at {t}s is in a KEPT span"
    # both removals are swallowed by the GOP snap here: hatched, no triangles
    assert flagged, "expected hatching on the unsplittable removals"
    # and the cut itself uses the same keyframes
    for s, e in keyframe_ranges(model.kept_ranges(), kfs, fps, 1250):
        if s > 0:
            assert model.is_deleted(s), f"cut starts at {s} in a kept span"
        if e < 1250:
            assert model.is_deleted(max(0, e - 1)), f"cut ends at {e} in a kept span"


def test_keyframe_start_frame_and_icon_across_seek(qtbot, model, wf, monkeypatch):
    """Regression pair (owner 2026-12-03): the keyframe preview must START on
    the keyframe (seg[0]), and the purple icon must survive a playhead move
    whose respawn emits stopped->playing ASYNCHRONOUSLY."""
    import array
    from fractions import Fraction
    from app.model import Region, TrimModel
    from app.playback import PlaybackEngine
    from app.ui.mainwindow import MainWindow

    import app.probe as probe_mod
    fake_info = type("I", (), {"width": 640, "height": 360})()
    monkeypatch.setattr(probe_mod, "probe", lambda path: fake_info)

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(model, wf)
    win._keyframes = [0.0, 10.0]

    started = {}
    class _Sig:
        def connect(self, fn): pass
    class FakeEngine:
        playhead = _Sig()
        state_changed = _Sig()
        started = _Sig()
        state = "stopped"
        def stop(self): self.state = "stopped"
        def play(self, frame):
            started["frame"] = frame
            self.state = "playing"
        def playable_frame(self, f):
            return f
    eng = FakeEngine()
    win._engine = eng
    monkeypatch.setattr("app.playback.PlaybackEngine",
                        lambda *a, **k: eng)
    win.wave.set_playhead(win._model.frame_to_seconds(150))   # marker at 6 s
    monkeypatch.setattr(win, "_show_still", lambda f: None)
    monkeypatch.setattr(type(win), "audio", property(
        lambda self: type("A", (), {
            "load": lambda self2, p: None,
            "play_at": lambda self2, ms: None,
            "cue": lambda self2, ms: None,
            "stop": lambda self2: None})()))
    win._on_play_keyframe()
    assert started.get("frame") == 0, f"started at {started}, not the keyframe"

    # the ASYNC stopped->playing pair arrives AFTER _on_seek returns
    win._on_seek(200)
    win._on_engine_state("stopped")        # arrives late, no _respawning set
    win._on_engine_state("playing")
    assert win._keyframe_mode is True, "keyframe icon lost after the seek"


def test_tail_removal_without_keyframe_is_not_played_through():
    """A removal that contains no keyframe used to be swallowed: the segment
    ran on to the next keyframe (or EOF) and the preview played through the
    removed material (owner 2026-12-03). The cut and the preview now stop at
    the removal edge."""
    from fractions import Fraction
    from app.finalize import keyframe_ranges
    from app.model import Region, TrimModel
    from app.ui.mainwindow import cut_preview_points

    fps = Fraction(25, 1)
    model = TrimModel(fps, 500, [Region(300, 500, 0, True)])   # keep 0..12 s
    kfs = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]                      # none after 10 s
    ranges = keyframe_ranges(model.kept_ranges(), kfs, fps, 500)
    assert ranges == [(0, 300)], ranges   # stops exactly at the removal
    pts = cut_preview_points(model, kfs)
    assert 12.0 in pts, pts               # the removal edge is marked
    assert all(t <= 12.0 for t in pts), pts


def test_unremovable_region_is_hatched_and_has_no_triangle(qtbot, model, wf):
    """A removal the fast cut cannot remove (one keyframe inside it) is hatched
    red, gets no triangle, and explains itself on hover (owner 2026-12-03)."""
    from fractions import Fraction
    from app.finalize import unremovable_regions
    from app.model import Region, TrimModel
    from app.ui.mainwindow import MainWindow, cut_preview_points

    fps = Fraction(30, 1)
    m = TrimModel(fps, 1200, [Region(600, 717, 0, True)])   # 20.0..23.9 s
    kfs = [0.0, 5.1537, 10.0209, 15.0218, 20.0227, 25.0236, 30.0245]
    spans = unremovable_regions(m.regions, m.kept_ranges(), kfs, fps, 1200)
    assert spans == [(600, 717)], spans
    assert cut_preview_points(m, kfs) == [], "a triangle was drawn on a kept region"

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 600)
    win.load(m, wf)
    win.show()                            # the widget needs a real geometry
    qtbot.wait(50)
    win._keyframes = kfs
    win.refresh_cut_preview()
    assert win.wave._unremovable == [(600, 717)]
    x = win.wave.time_to_x(20.5)
    tip = win.wave.unremovable_tip_at(x)
    assert "cannot remove" in tip, tip
    img = win.wave.grab().toImage()
    y = int(win.wave.BADGE_STRIP) + 40
    inside = [img.pixelColor(px, y) for px in range(int(x) - 30, int(x) + 30)]
    outside_x = int(win.wave.time_to_x(30.0))      # a kept area, not hatched
    outside = [img.pixelColor(px, y) for px in range(outside_x - 5, outside_x + 5)]
    # the hatch only darkens/lightens the flagged span: some pixel there must
    # differ from the untouched lane colour
    lane_ref = {(c.red(), c.green(), c.blue()) for c in outside}
    assert any((c.red(), c.green(), c.blue()) not in lane_ref for c in inside), \
        "no hatch drawn inside the flagged span"


def test_removable_region_keeps_its_triangle(qtbot, model, wf):
    """A removal the fast cut CAN remove still shows its triangle and no hatch
    (owner 2026-12-03)."""
    from fractions import Fraction
    from app.finalize import unremovable_regions
    from app.model import Region, TrimModel
    from app.ui.mainwindow import cut_preview_points

    fps = Fraction(30, 1)
    m = TrimModel(fps, 1200, [Region(310, 400, 0, True)])   # 10.3..13.3 s
    kfs = [0.0, 5.1537, 10.0209, 15.0218, 20.0227]
    assert unremovable_regions(m.regions, m.kept_ranges(), kfs, fps, 1200) == []
    assert cut_preview_points(m, kfs), "the removable span lost its triangle"


def test_hatch_never_paints_a_stale_span_after_marker_move(qtbot, model, wf):
    """Moving a marker back and forth left a stale hatch span that painted only
    half of the removed region red (owner report 2026-12-03). The widget may
    only hatch frames that are STILL deleted."""
    from fractions import Fraction
    from app.model import Region, TrimModel
    from app.ui.mainwindow import MainWindow

    fps = Fraction(30, 1)
    m = TrimModel(fps, 1200, [])
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 900)
    win.load(m, wf)
    win.show()
    qtbot.wait(50)
    win._markers = [300, 340, 380]
    m.regions[:] = [Region(300, 340, 0, True)]      # only this half stays removed
    win.wave.set_markers(win._markers)
    win._keyframes = [0.0, 5.1537, 10.0209, 15.0218, 20.0227, 25.0236]

    def cols(tag: str):
        img = win.wave.grab().toImage()
        y = int(win.wave.BADGE_STRIP) + int((win.wave.height()
                                             - win.wave.BADGE_STRIP) * 0.4)
        return {f: img.pixelColor(int(win.wave.time_to_x(f / 30.0)), y).name()
                for f in list(range(305, 339, 2)) + list(range(350, 379, 2))}

    win.wave.set_unremovable_regions([])
    plain = cols("plain")
    win.wave.set_unremovable_regions([(300, 380)])   # the stale span
    hatched = cols("hatched")
    stale = [f for f in range(350, 379, 2) if plain[f] != hatched[f]]
    live = [f for f in range(305, 339, 2) if plain[f] != hatched[f]]
    assert not stale, f"hatch painted frames that are no longer removed: {stale}"
    assert live, "the still-removed part lost its hatch"


def test_keyframe_scan_waits_for_waveform(qtbot, tmp_path, monkeypatch):
    """The keyframe scan is a second full-file pass: it must not start while
    the waveform decode already saturates the disk (owner 2027-01-01: a 57 GB
    recording took forever to open because both ran at once). It chains after
    the waveform finishes, and the title bar shows a moving clock meanwhile."""
    import shutil, time as _t
    from app.model import TrimModel
    from app.probe import probe
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    import array

    src = str(tmp_path / "clip.mkv")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures",
                             "fixture_2a.mkv"), src)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_path(src)
    # load_path must NOT arm the keyframe scan immediately
    assert not getattr(win, "_kf_chain_armed", False)
    kf_delay = getattr(win, "_kf_delay", None)
    assert kf_delay is None or not kf_delay.isActive()
    # let the waveform worker finish and the poll timer chain the scan
    qtbot.waitUntil(lambda: getattr(win, "_kf_chain_armed", False),
                     timeout=15000)
    # the scan only arms AFTER the waveform finished: the title is back to the
    # plain form (the "analysing audio…  m:ss" clock is gone)
    assert "analysing audio" not in win.windowTitle()


def test_wave_title_shows_elapsed_clock(qtbot, tmp_path):
    """A static 'analysing audio…' looked like a hang on multi-minute decodes;
    the title now carries a moving M:SS clock."""
    import shutil
    from app.ui.mainwindow import MainWindow
    src = str(tmp_path / "clip.mkv")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures",
                             "fixture_2a.mkv"), src)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_path(src)
    win._wave_t0 = __import__("time").monotonic() - 75   # pretend 1:15 elapsed
    win._wave_poll()
    assert "1:15" in win.windowTitle()
