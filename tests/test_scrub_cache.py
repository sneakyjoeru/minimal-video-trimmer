"""Window prefetch for scrubbing (measured 12x cheaper than one spawn per
position; GPU decode was slower — see app/scrub_cache.py)."""
import os

import pytest

from app.scrub_cache import WINDOW_FPS, ScrubCache

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fixture_2a.mkv")


def test_window_loads_and_serves_frames():
    cache = ScrubCache(FIXTURE, 96, 72, 25.0)
    assert cache.needs(4.0)
    cache.prime(4.0)
    cache._thread.join(timeout=20)
    frame = cache.frame_at(4.0)
    assert frame is not None, "no frame served from the window"
    assert len(frame) == 96 * 72 * 3
    assert not cache.needs(4.2), "a position inside the window must be a hit"


def test_hit_does_not_spawn_again(monkeypatch):
    import app.scrub_cache as mod
    calls = []
    real_popen = mod.subproc.popen

    def counting(*a, **k):
        calls.append(1)
        return real_popen(*a, **k)
    monkeypatch.setattr(mod.subproc, "popen", counting)
    cache = ScrubCache(FIXTURE, 64, 48, 25.0)
    cache.prime(5.0)
    cache._thread.join(timeout=20)
    before = len(calls)
    cache.prime(5.1)                 # inside the loaded window
    assert len(calls) == before, "a hit must not start another ffmpeg"


def test_single_frames_are_decoded_on_the_cpu(monkeypatch):
    """Opening the GPU decoder costs more than one frame saves (measured twice
    on 3440x1440@60: 1.2-2.0 s against 0.7 s to the first picture)."""
    import app.probe as probe_mod
    import app.scrub_cache as sc
    import app.still as still_mod
    for kind in ("d3d11va", "videotoolbox"):
        monkeypatch.setitem(probe_mod._HW_CACHE, kind, True)
    argv = []
    run, popen = still_mod.subproc.run, sc.subproc.popen
    monkeypatch.setattr(still_mod.subproc, "run",
                        lambda a, **k: (argv.extend(a), run(a, **k))[1])
    monkeypatch.setattr(sc.subproc, "popen",
                        lambda a, **k: (argv.extend(a), popen(a, **k))[1])
    assert still_mod.extract_still(FIXTURE, 1.0, height=120)[0]
    cache = sc.ScrubCache(FIXTURE, 320, 180, 25.0)
    cache.prime(1.0)
    cache._thread.join(timeout=30)
    assert cache.frame_at(1.0)
    assert "-hwaccel" not in argv
