"""Step 1 tests: markers/regions/kept ranges/frame snapping/gap mapping (PLAN §7.1)."""
from fractions import Fraction

import pytest

from app.model import (MAX_TRACKS, Region, TrimModel, TRACK_COLORS,
                       frame_to_seconds, snap_to_frame)

FPS = Fraction(30, 1)


def m(duration=300, regions=()):
    return TrimModel(FPS, duration, list(regions))


# --- frame snapping ----------------------------------------------------------
def test_snap_roundtrip():
    assert snap_to_frame(1.0, FPS) == 30
    assert snap_to_frame(10.5, FPS) == 315
    assert frame_to_seconds(15, FPS) == 0.5
    # 29.97 fps: 100 frames must not drift through float seconds
    fps = Fraction(30000, 1001)
    assert snap_to_frame(frame_to_seconds(100, fps), fps) == 100


# --- regions ------------------------------------------------------------------
def test_add_region_auto_track_and_color_cycle():
    mod = m()
    r0 = mod.add_region(0, 30)
    r1 = mod.add_region(30, 60)
    # adjacent (non-overlapping) marks share the first lane — a lane is only
    # taken when regions actually overlap (collision model, like LosslessCut)
    assert (r0.track, r1.track) == (0, 0)
    r2 = mod.add_region(10, 20)   # overlaps both -> pushed to the next lane
    assert r2.track == 1
    assert TRACK_COLORS[r0.track] == "red" and len(TRACK_COLORS) == MAX_TRACKS == 6


def test_add_region_replaces_overlapping():
    mod = m(regions=[Region(0, 100, 0, True)])
    r = mod.add_region(50, 60, track=0)  # same lane, overlapping -> replaces
    assert mod.regions == [r]


def test_all_tracks_occupied_raises():
    mod = m(duration=600, regions=[Region(0, 600, t, True) for t in range(6)])
    with pytest.raises(ValueError):
        mod.add_region(10, 20)  # overlaps every track


def test_region_validation():
    with pytest.raises(ValueError):
        Region(10, 10, 0)
    with pytest.raises(ValueError):
        Region(10, 5, 0)
    with pytest.raises(ValueError):
        Region(0, 10, 6)


# --- delete / remove marker buttons ------------------------------------------
def test_delete_region_exact_match_sets_flag():
    mod = m(regions=[Region(60, 90, 2, False)])
    assert mod.delete_region(60, 90)
    assert mod.regions == [Region(60, 90, 2, True)]
    assert not mod.delete_region(200, 300)  # no hit


def test_delete_region_splits_partial_overlap():
    mod = m(regions=[Region(0, 100, 0, False)])
    assert mod.delete_region(20, 40)
    assert sorted(mod.regions, key=lambda r: r.start) == [
        Region(0, 20, 0, False), Region(20, 40, 0, True), Region(40, 100, 0, False)]


def test_remove_region_splits_restores_coverage():
    mod = m(duration=300, regions=[Region(0, 100, 0, True), Region(200, 300, 1, True)])
    assert mod.remove_region(20, 40)
    assert sorted(mod.regions, key=lambda r: r.start) == [
        Region(0, 20, 0, True), Region(40, 100, 0, True), Region(200, 300, 1, True)]
    assert mod.kept_ranges() == [(20, 40), (100, 200)]  # 20..40 coverage restored


def test_add_region_replaces_same_track_only():
    mod = m(regions=[Region(0, 100, 0, True), Region(200, 300, 1, True)])
    r = mod.add_region(50, 60, track=0)
    assert r in mod.regions and Region(200, 300, 1, True) in mod.regions
    assert Region(0, 100, 0, True) not in mod.regions


# --- derived ranges -----------------------------------------------------------
def test_deleted_ranges_merge_overlap():
    mod = m(duration=300, regions=[Region(100, 150, 0, True), Region(140, 200, 1, True)])
    assert mod.deleted_ranges() == [(100, 200)]


def test_kept_ranges_complement():
    mod = m(duration=300, regions=[Region(100, 150, 0, True), Region(140, 200, 1, True)])
    assert mod.kept_ranges() == [(0, 100), (200, 300)]
    assert mod.kept_frames() == 100 + 100


def test_kept_ranges_empty_when_all_deleted():
    mod = m(duration=100, regions=[Region(0, 100, 0, True)])
    assert mod.kept_ranges() == []
    mod2 = m()  # no regions -> everything kept
    assert mod2.kept_ranges() == [(0, 300)]


# --- gap mapping ---------------------------------------------------------------
def test_gap_mapping_skips_deleted():
    mod = m(duration=300, regions=[Region(100, 200, 0, True)])
    assert mod.source_to_output(50) == Fraction(50)
    assert mod.source_to_output(150) is None      # inside deleted -> skipped
    assert mod.source_to_output(250) == Fraction(150)
    assert mod.is_deleted(100) and not mod.is_deleted(200)
    # round trip on kept frames
    for src in (0, 99, 200, 299):
        assert mod.output_to_source(mod.source_to_output(src)) == src


def test_gap_mapping_multi_gap():
    mod = m(duration=100, regions=[Region(10, 20, 0, True), Region(50, 60, 1, True)])
    assert mod.source_to_output(30) == Fraction(20)   # 10 + (30-20)
    assert mod.source_to_output(70) == Fraction(50)   # 10 + 30 + (70-60)
    assert mod.source_to_output(99) == Fraction(79)   # last kept frame (kept_frames=80)
    assert mod.output_to_source(Fraction(79)) == 99   # round trip at the end
    assert mod.output_to_source(Fraction(80)) == 99   # out-of-range pos clamps to last kept frame
    assert mod.source_to_output(100) is None  # past duration


# --- serialization -------------------------------------------------------------
def test_serialization_roundtrip():
    mod = m(duration=300, regions=[Region(10, 20, 3, True)])
    back = TrimModel.from_dict(mod.to_dict())
    assert back.fps == FPS and back.duration_frames == 300
    assert back.regions == mod.regions
