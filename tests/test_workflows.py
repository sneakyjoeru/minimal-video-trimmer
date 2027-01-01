"""End-to-end UI workflows on the real MainWindow: place, move and remove
markers, delete and restore regions, delete several regions in a row and then
remove the markers in the middle. Each step asserts the derived state (triangles,
hatched spans, model regions) stays consistent — the owner asked for this sweep
before a release (2026-12-03)."""
from fractions import Fraction

import pytest

from app.model import Region, TrimModel
from app.ui.mainwindow import MainWindow
from app.waveform import Waveform

FPS = Fraction(30, 1)
DUR = 1200                                   # 40 s
KFS = [0.0, 5.1537, 10.0209, 15.0218, 20.0227, 25.0236, 30.0245, 35.0254]


@pytest.fixture
def wf():
    import array
    return Waveform(array.array("h", [1000] * 2000), 100, "/x.mkv")


def _win(qtbot, wf):
    model = TrimModel(FPS, DUR, [])
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 900)
    win.load(model, wf)
    win.show()
    qtbot.wait(50)
    win._keyframes = list(KFS)
    win._kf_result = []
    return win, model


def _assert_consistent(win, model):
    """Invariants that must hold after EVERY mutation."""
    fps = float(model.fps)
    moved = [r for r in model.regions if r.deleted]
    for a, b in win.wave._unremovable:
        assert a < b, (a, b)
        assert any(r.start <= a and b <= r.end for r in moved), \
            f"hatched span {(a, b)} is not inside a removed region"
    for t in win.wave._cut_points:
        f = int(round(t * fps)) - 1
        assert model.is_deleted(f) or model.is_deleted(f + 1), \
            f"triangle at {t}s sits in kept material"
        for a, b in win.wave._unremovable:
            assert not (a <= f < b), f"triangle inside a hatched span at {t}s"
    for r in model.regions:
        assert r.start < r.end, r


def test_place_move_and_remove_markers(qtbot, wf):
    win, model = _win(qtbot, wf)
    for f in (300, 400, 500):
        win._set_marker_at(f)
    assert win._markers == [300, 400, 500]
    # move the middle marker (drag path: settle handler)
    win._marker_drag_from = 400
    win._marker_dragging = True
    win._markers = [300, 450, 500]
    win._on_markers_settled()
    assert 400 not in win._markers and 450 in win._markers
    _assert_consistent(win, model)
    # remove the middle marker through its ✕
    win._on_marker_close(1)
    assert win._markers == [300, 500], win._markers
    _assert_consistent(win, model)


def test_delete_restore_region_with_keyframes(qtbot, wf):
    win, model = _win(qtbot, wf)
    for f in (200, 340):
        win._set_marker_at(f)
    win._on_seek(270)                        # playhead between the markers
    win._on_delete_segment()
    assert any(r.deleted and r.start == 200 and r.end == 340
               for r in model.regions), model.regions
    _assert_consistent(win, model)
    win._on_restore_region()
    assert not any(r.deleted for r in model.regions), model.regions
    _assert_consistent(win, model)
    win.undo()
    assert any(r.deleted for r in model.regions), "undo did not bring it back"
    _assert_consistent(win, model)


def test_several_regions_in_a_row_then_remove_middle_markers(qtbot, wf):
    win, model = _win(qtbot, wf)
    marks = [120, 240, 360, 480, 600, 720]
    for f in marks:
        win._set_marker_at(f)
    # delete three regions in a row
    for i in (0, 2, 4):
        win._on_seek(marks[i] + 30)
        win._on_delete_segment()
    moved = [r for r in model.regions if r.deleted]
    assert len(moved) == 3, model.regions
    _assert_consistent(win, model)
    # remove the markers in the middle of the deletions
    for idx in (3, 2):
        win._on_marker_close(idx)
    assert win._markers == [120, 240, 600, 720], win._markers
    _assert_consistent(win, model)
    # the deletions survive, and the preview still agrees with them
    assert sum(1 for r in model.regions if r.deleted) == 3
    win.refresh_cut_preview()
    _assert_consistent(win, model)


def test_unsplittable_region_hatch_appears_and_clears(qtbot, wf):
    from app.finalize import unremovable_regions
    win, model = _win(qtbot, wf)
    for f in (600, 717):                     # 20.0-23.9 s: one keyframe inside
        win._set_marker_at(f)
    win._on_seek(650)
    win._on_delete_segment()
    win.refresh_cut_preview()
    spans = unremovable_regions(model.regions, model.kept_ranges(),
                                win._keyframes, FPS, DUR)
    assert spans == [(600, 717)], spans
    assert win.wave._unremovable == [(600, 717)]
    assert win.wave._cut_points == []
    _assert_consistent(win, model)
    win._on_restore_region()
    win.refresh_cut_preview()
    assert win.wave._unremovable == []
    _assert_consistent(win, model)


def test_marker_move_updates_hatch_without_stale_spans(qtbot, wf):
    win, model = _win(qtbot, wf)
    for f in (600, 700, 800):
        win._set_marker_at(f)
    win._on_seek(650)
    win._on_delete_segment()
    win.refresh_cut_preview()
    first = list(win.wave._unremovable)
    # drag the right marker inward: the removal shrinks and the hatch follows
    win._on_marker_moved(1, 660)
    win._on_markers_settled()
    _assert_consistent(win, model)
    assert win.wave._unremovable != first or not first
    for a, b in win.wave._unremovable:
        assert all(model.is_deleted(f) for f in range(a, b)), (a, b)


def test_real_drag_of_middle_marker_keeps_regions_and_hatch_whole(qtbot, wf):
    """The owner's exact gesture: 3 markers, both spans deleted, then drag the
    middle marker far right and back. Regions must follow the marker and the
    hatch must cover its removal completely (no half-filled region)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    win, model = _win(qtbot, wf)
    for f in (600, 700, 800):
        win._set_marker_at(f)
    win._on_seek(650)
    win._on_delete_segment()
    win._on_seek(750)
    win._on_delete_segment()
    assert [r.deleted for r in model.regions] == [True, True], model.regions
    win.refresh_cut_preview()

    w = win.wave
    grip_y = w.height() - 12
    x_mid = int(w.time_to_x(700 / float(model.fps)))
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(x_mid, grip_y))
    for dx in (60, 120, 180):                 # drag far right
        QTest.mouseMove(w, QPoint(x_mid + dx, grip_y))
        qtbot.wait(10)
    for dx in (120, 60, 0):                   # and back
        QTest.mouseMove(w, QPoint(x_mid + dx, grip_y))
        qtbot.wait(10)
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(x_mid, grip_y))
    qtbot.wait(30)
    _assert_consistent(win, model)
    deleted = sorted((r.start, r.end) for r in model.regions if r.deleted)
    assert deleted, "the deletions vanished"
    # every deleted frame must be hatched or carry a triangle — never a
    # half-painted region
    img = w.grab().toImage()
    y = int(w.BADGE_STRIP) + int((w.height() - w.BADGE_STRIP) * 0.35)
    for a, b in deleted:
        hatched = any(
            img.pixelColor(int(w.time_to_x(f / float(model.fps))), y).name()
            != img.pixelColor(int(w.time_to_x(900 / float(model.fps))), y).name()
            for f in range(a + 2, b - 2, max(1, (b - a) // 12)))
        tri = any(a <= int(round(t * float(model.fps))) < b
                  for t in w._cut_points)
        assert hatched or tri, f"region {(a, b)} is neither hatched nor marked"


def test_region_warning_tooltip_beats_the_generic_hint(qtbot, wf):
    """Hovering a region the fast cut cannot remove must show ITS warning, not
    the generic click/drag hint, and revert when the cursor leaves (owner
    2026-12-03: the two tooltips fought)."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, Qt

    win, model = _win(qtbot, wf)
    for f in (600, 717):
        win._set_marker_at(f)
    win._on_seek(650)
    win._on_delete_segment()
    win.refresh_cut_preview()
    base = win.wave._base_tooltip
    assert "Click/drag" in base, base

    w = win.wave
    x_in = int(w.time_to_x(20.5))
    ev = QMouseEvent(QEvent.Type.MouseMove,
                     QPoint(x_in, int(w.height()) // 2).toPointF(),
                     QPoint(x_in, int(w.height()) // 2).toPointF(),
                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier)
    w.mouseMoveEvent(ev)
    assert "cannot remove" in w.toolTip(), w.toolTip()

    x_out = int(w.time_to_x(30.0))
    ev2 = QMouseEvent(QEvent.Type.MouseMove,
                      QPoint(x_out, int(w.height()) // 2).toPointF(),
                      QPoint(x_out, int(w.height()) // 2).toPointF(),
                      Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                      Qt.KeyboardModifier.NoModifier)
    w.mouseMoveEvent(ev2)
    assert w.toolTip() == base, w.toolTip()


def test_markers_dragged_into_each_other_merge(qtbot, wf):
    """Dragging a marker onto its neighbour merges them: one marker disappears,
    the deletions are rebuilt from the survivors and nothing floats (owner
    2026-12-03)."""
    win, model = _win(qtbot, wf)
    for f in (300, 400, 500):
        win._set_marker_at(f)
    win._on_seek(350)
    win._on_delete_segment()
    win._on_seek(450)
    win._on_delete_segment()
    assert [(r.start, r.end) for r in model.regions] == [(300, 400), (400, 500)]

    # drag marker 400 onto 300
    win._on_marker_moved(1, 300)
    win._on_markers_settled()
    assert win._markers == [300, 500], win._markers
    assert [(r.start, r.end) for r in model.regions] == [(300, 500)], model.regions
    _assert_consistent(win, model)
    # dragging it back the other way must not resurrect a stale boundary
    win._on_marker_moved(0, 250)
    win._on_markers_settled()
    assert win._markers == [250, 500], win._markers
    assert [(r.start, r.end) for r in model.regions] == [(250, 500)], model.regions
    _assert_consistent(win, model)


@pytest.mark.parametrize("seed", [20261203, 20261204, 20261205, 7])
def test_random_marker_sweep_keeps_state_consistent(qtbot, wf, tmp_path, seed):
    """Randomised sweeps (4 seeds x 200 ops): place (incl. on an existing
    marker), drag, micro-drag, merge, remove markers, delete/restore and undo —
    after EVERY step the state must be sane and the timeline must render
    (screenshots kept for inspection, deleted after)."""
    import random
    from app.model import Region

    rng = random.Random(seed)
    win, model = _win(qtbot, wf)
    shots = []
    for step in range(200):
        op = rng.choice(["add", "add_dup", "drag", "micro", "merge", "close",
                         "delete", "restore", "undo"])
        ms = sorted(win._markers)
        try:
            if op == "add" or not ms:
                win._set_marker_at(rng.randrange(60, DUR - 60))
            elif op == "add_dup":
                win._set_marker_at(rng.choice(ms))     # must be a no-op
            elif op == "drag":
                i = rng.randrange(len(ms))
                lo = ms[i - 1] if i > 0 else 5
                hi = ms[i + 1] if i + 1 < len(ms) else DUR - 5
                new = rng.randrange(lo, hi + 1)
                win._on_marker_moved(i, new)
                win._on_markers_settled()
            elif op == "micro":
                i = rng.randrange(len(ms))
                win._on_marker_moved(i, ms[i])
                win._on_markers_settled()
            elif op == "merge":
                i = rng.randrange(len(ms))
                nb = ms[i - 1] if i > 0 and rng.random() < 0.5 \
                    else (ms[i + 1] if i + 1 < len(ms) else ms[i])
                win._on_marker_moved(i, nb)
                win._on_markers_settled()
            elif op == "close" and ms:
                win._on_marker_close(rng.randrange(len(ms)))
            elif op == "delete" and len(ms) >= 2:
                win._on_seek(rng.choice([(a + b) // 2 for a, b in
                                         zip(ms, ms[1:])]))
                win._on_delete_segment()
            elif op == "restore" and len(ms) >= 2:
                win._on_seek(rng.choice([(a + b) // 2 for a, b in
                                         zip(ms, ms[1:])]))
                win._on_restore_region()
            elif op == "undo":
                win.undo()
        except Exception as exc:                       # noqa: BLE001
            raise AssertionError(f"step {step} op {op} raised {exc!r}") from exc

        # ---- invariants after every single step ----
        assert win._markers == sorted(set(win._markers)), win._markers
        for r in model.regions:
            assert r.start < r.end, r
            assert r.start in win._markers and r.end in win._markers, \
                f"region {(r.start, r.end)} has an edge that is not a marker"
        prev_end = -1
        for r in sorted(model.regions, key=lambda r: r.start):
            assert r.start >= prev_end, "overlapping regions"
            prev_end = r.end
        _assert_consistent(win, model)

        # ---- display must agree with the model ----
        img = win.wave.grab().toImage()
        y = int(win.wave.BADGE_STRIP) + int((win.wave.height()
                                             - win.wave.BADGE_STRIP) * 0.12)
        bg = img.pixelColor(5, y).name()
        fps_v = float(model.fps)
        avoid = [int(win.wave.time_to_x(win.wave._playhead_sec))]
        avoid += [int(win.wave.time_to_x(m / fps_v)) for m in win._markers]
        for a, b in zip(sorted(win._markers), sorted(win._markers)[1:]):
            if b - a < 6:
                continue
            mid = (a + b) // 2
            marked = any(r.deleted and r.start <= mid < r.end
                         for r in model.regions)
            if marked:
                continue
            probes = [int(win.wave.time_to_x(f / fps_v))
                      for f in (a + (b - a) // 3, mid, b - (b - a) // 3)]
            probes = [x for x in probes
                      if all(abs(x - ax) > 4 for ax in avoid) and 2 <= x < 1000]
            for x in probes:
                painted = img.pixelColor(x, y).name()
                assert painted == bg, (
                    f"step {step} op {op}: span {(a, b)} is NOT deleted but "
                    f"paints {painted} at x={x} instead of the background {bg}")

        if step % 20 == 0:                              # periodic screenshots
            path = tmp_path / f"sweep_{step:03d}.png"
            win.wave.grab().save(str(path))
            shots.append(path)
            assert path.stat().st_size > 500, f"blank render at step {step}"
    assert len(shots) >= 5
    # cleanup: the screenshots were only there to prove the timeline rendered
    for p in shots:
        p.unlink()
    assert not list(tmp_path.glob("sweep_*.png"))


def test_micro_drag_changes_nothing(qtbot, wf):
    """Press the grip and release without moving: the marker and its regions
    must stay exactly as they were (owner 2026-12-03: a micro-drag deleted the
    marker or moved a neighbour's region)."""
    win, model = _win(qtbot, wf)
    for f in (300, 400, 500):
        win._set_marker_at(f)
    win._on_seek(350)
    win._on_delete_segment()
    before = [(r.start, r.end) for r in model.regions]
    win._on_marker_moved(1, 400)         # press and release at the same frame
    win._on_markers_settled()
    assert win._markers == [300, 400, 500], win._markers
    assert [(r.start, r.end) for r in model.regions] == before


def test_drop_next_to_neighbour_merges_into_one_marker(qtbot, wf):
    """Dropping a marker one frame away from its neighbour merges them: the
    dragged marker disappears at the neighbour's position and the removals are
    rebuilt (owner 2026-12-03: merging did not happen)."""
    win, model = _win(qtbot, wf)
    for f in (300, 400, 500):
        win._set_marker_at(f)
    win._on_seek(350)
    win._on_delete_segment()
    win._on_seek(450)
    win._on_delete_segment()
    win._on_marker_moved(1, 301)         # drag the middle marker near 300
    win._on_markers_settled()
    assert win._markers == [300, 500], win._markers
    assert [(r.start, r.end) for r in model.regions if r.deleted] == [(300, 500)], \
        model.regions
    _assert_consistent(win, model)


def test_marker_placed_inside_a_removal_slices_it(qtbot, wf):
    """A marker set inside an existing deleted region splits it into two marker
    intervals (owner 2026-12-03: regions must never cross a marker)."""
    win, model = _win(qtbot, wf)
    for f in (300, 500):
        win._set_marker_at(f)
    win._on_seek(400)
    win._on_delete_segment()
    win._set_marker_at(400)
    assert sorted((r.start, r.end) for r in model.regions if r.deleted) == \
        [(300, 400), (400, 500)], model.regions
    _assert_consistent(win, model)


def test_click_near_a_marker_seeks_and_never_deletes_it(qtbot, wf):
    """Only the drawn ✕ badge may delete a marker; a click in the lane next to
    a marker (the natural way to place the playhead) must seek instead
    (owner 2026-12-03: a deletion turned a whole marker group red)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    win, model = _win(qtbot, wf)
    for f in (240, 300, 360):
        win._set_marker_at(f)
    w = win.wave
    x = int(w.time_to_x(300 / float(model.fps)))
    # 1) click in the lane just above the badges -> seek, no deletion
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier,
                     QPoint(x, int(w.BADGE_STRIP) + 40))
    assert win._markers == [240, 300, 360], win._markers
    # 2) click 10 px to the side of the ✕ badge -> not a hit
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier,
                     QPoint(x + 10, w.height() - 28))
    assert win._markers == [240, 300, 360], win._markers
    # 3) click exactly on the ✕ badge -> the marker is deleted
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier,
                     QPoint(x, w.height() - 28))
    assert win._markers == [240, 360], win._markers
