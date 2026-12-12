"""Step 3 test (PLAN §7.3): waveform peaks + sidecar cache."""
import os
import time

import pytest

from app.waveform import (MAGIC, PEAKS_PER_SEC, HEADER_SIZE, HEADER_FMT,
                          extract_peaks, load_waveform, sidecar_path)
from app.probe import probe

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fixture_2a.mkv")


@pytest.fixture(scope="module")
def fixture_path():
    return FIXTURE


def test_extract_peak_count(fixture_path):
    # Ground truth: the fixture is built from lavfi sources of exactly d=20,
    # so the decoded waveform is exactly 20.0 s. The CONTAINER duration
    # (20.02 s) carries AAC encoder padding and is NOT the waveform length.
    LAVFI_DUR = 20.0
    wf = extract_peaks(fixture_path)
    # peak count == round(dur * 100) ± 1 (PLAN §7.3 check)
    assert abs(len(wf.peaks) - round(LAVFI_DUR * PEAKS_PER_SEC)) <= 1
    assert wf.duration_sec == pytest.approx(LAVFI_DUR, abs=0.05)
    # sine sources are loud: peaks must be non-zero across the timeline
    mid = wf.window(LAVFI_DUR / 2 - 0.5, LAVFI_DUR / 2)
    assert mid[1] > 0


def test_sidecar_roundtrip_and_fast_second_open(fixture_path, tmp_path):
    src = os.path.join(str(tmp_path), "fixture_2a.mkv")
    import shutil
    shutil.copy(FIXTURE, src)
    t0 = time.perf_counter()
    wf1 = load_waveform(src)
    first = time.perf_counter() - t0
    assert first > 0  # first open extracts (ffmpeg ran)
    t1 = time.perf_counter()
    wf2 = load_waveform(src)
    second = time.perf_counter() - t1
    # cached open must be a fraction of the first (ffmpeg) open; the old
    # flat 50 ms bound went red under a loaded CI box (full suite + a
    # concurrent PyInstaller run), which says nothing about the cache
    assert second < first / 4.0 and second < 0.25, (
        f"cached open took {second*1000:.0f} ms vs first {first*1000:.0f} ms")
    assert wf2.peaks == wf1.peaks
    side = sidecar_path(src)
    assert os.path.isfile(side) and side.endswith(".vwv")
    with open(side, "rb") as f:
        head = f.read(HEADER_SIZE)
    magic, ver, srate, pps, count, size, mtime = __import__("struct").unpack(
        HEADER_FMT, head)
    # the fixture has two audio tracks -> v3 stores one lane per track
    assert magic == MAGIC and ver in (2, 3) and count == len(wf1.peaks)


def test_sidecar_invalidates_on_mtime(fixture_path, tmp_path):
    src = os.path.join(str(tmp_path), "fixture_2a.mkv")
    import shutil
    shutil.copy(FIXTURE, src)
    load_waveform(src)
    side = sidecar_path(src)
    # touch the source: size same, mtime newer -> cache must rebuild
    future = os.stat(src).st_mtime + 10
    os.utime(src, (future, future))
    t0 = time.perf_counter()
    wf = load_waveform(src)
    assert time.perf_counter() - t0 > 0.01  # re-extracted, not a cached read
    assert len(wf.peaks) > 0
