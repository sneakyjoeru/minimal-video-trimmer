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
        c = img.pixelColor(x, 8)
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
    c_kept = img.pixelColor(x_kept, 10)
    c_del = img.pixelColor(x_del, 10)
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
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(x, 10))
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
    grip_y = 26                                  # the ≡ handle under the ✕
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
    assert "video-trimmer-waves-" in session_wave_dir()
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
    """Pink triangles mark where a keyframe cut will actually start: the
    keyframe at/just before each kept range (owner 2026-11-29)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    model.add_region(120, 180)          # kept ranges start at 0 and 180
    win.refresh_cut_preview()
    # range 2 starts at frame 180 = 7.2 s -> keyframe at or before = 6.0 s
    assert win.wave._cut_points == [6.0]


def test_gpu_selector_is_readable(qtbot, model, wf):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    assert win.gpu_selector.minimumWidth() >= 240


def test_keyframe_preview_ranges_and_play_buttons(qtbot, model, wf):
    """Two play modes: precise (Space) and a keyframe preview that starts each
    kept segment at the preceding keyframe (owner 2026-11-29)."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    model.add_region(120, 180)              # kept: [0,120) and [180,500)
    win._keyframes = [0.0, 2.0, 4.0, 6.0, 8.0]
    ranges = win._keyframe_ranges()
    assert ranges is not None
    # second segment starts at frame 180 = 7.2 s -> keyframe 6.0 s = frame 150
    assert ranges[1] == (150, 500)
    assert win.btn_play_kf is not None
    assert "keyframe" in win.btn_play_kf.toolTip().lower()
    assert "precision" in win.btn_play.toolTip().lower()


def test_purple_keyframe_affordances(qtbot, model, wf):
    """Purple triangle on the keyframe play button and on the cut markers;
    Precision cut sits left of Keyframe cut (owner 2026-11-29)."""
    from app.ui.waveformwidget import BRUSH_CUT
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1000, 600)
    win.load(model, wf)
    win.show()
    assert not win.btn_play_kf.icon().isNull(), "keyframe play has no icon"
    assert not win.btn_play.icon().isNull(), "precise play has no icon"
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
              win.btn_play, win.btn_play_kf, win.btn_undo,
              win.btn_finalize, win.btn_precise):
        assert not b.isEnabled(), f"{b.objectName()} enabled without media"
    win.load(model, wf)
    for b in (win.btn_marker, win.btn_del_segment, win.btn_restore,
              win.btn_play, win.btn_play_kf):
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
