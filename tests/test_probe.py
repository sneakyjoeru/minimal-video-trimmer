"""Step 2 test (PLAN §7.2): probe asserts fps fraction, 2 audio streams, duration."""
import os
from fractions import Fraction

import pytest

from app.probe import MediaInfo, probe

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fixture_2a.mkv")


def test_probe_fixture():
    info = probe(FIXTURE)
    assert isinstance(info, MediaInfo)
    # fps as an exact Fraction from r_frame_rate (testsrc2 default)
    assert info.fps == Fraction(25, 1)
    # 2 audio tracks (sine 440 + sine 880, both aac)
    assert info.audio_count == 2
    assert [t["codec"] for t in info.audio_tracks] == ["aac", "aac"]
    assert all(t["sample_rate"] == 44100 for t in info.audio_tracks)
    # duration: 20 s at 25 fps -> 500 frames (±1 for container rounding)
    assert abs(info.duration_sec - 20.0) < 0.1
    assert abs(info.duration_frames - 500) <= 1
    assert info.nb_frames == info.duration_frames or info.nb_frames > 0


def test_probe_missing_file_raises():
    with pytest.raises((RuntimeError, FileNotFoundError)):
        probe(FIXTURE + ".nonexistent")


def test_absurd_frame_rate_is_ignored():
    """A 30 fps HEVC recording that reports r_frame_rate=100000/1 must not
    balloon duration_frames (tester crash 2026-12-01)."""
    from fractions import Fraction
    from app.probe import _sane_fps
    hevc = {"r_frame_rate": "100000/1", "avg_frame_rate": "41450000/1382141",
            "nb_frames": "1658", "duration": "55.285640"}
    fps = _sane_fps(hevc)
    assert fps == Fraction(30, 1), fps
    # untrustworthy rates everywhere -> nb_frames / duration
    bare = {"r_frame_rate": "100000/1", "avg_frame_rate": "0/0",
            "nb_frames": "1000", "duration": "40.0"}
    assert _sane_fps(bare) == Fraction(25, 1)
    # a normal file keeps its rate
    assert _sane_fps({"r_frame_rate": "25/1"}) == Fraction(25, 1)
    assert _sane_fps({"r_frame_rate": "30000/1001"}) is not None
