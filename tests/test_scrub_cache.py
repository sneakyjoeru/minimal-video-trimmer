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


def test_extract_still_uses_hwaccel_when_available(monkeypatch):
    """One-frame decodes go through the platform GPU decoder when the probe
    says it works (owner 2026-12-28: 1440p60 scrub latency)."""
    import app.probe as probe_mod
    import app.still as still_mod
    monkeypatch.setitem(probe_mod._HW_CACHE, "d3d11va", True)
    monkeypatch.setitem(probe_mod._HW_CACHE, "videotoolbox", True)
    argv = []
    real_run = still_mod.subproc.run

    def capture(args, **kw):
        argv.extend(args)
        return real_run(args, **kw)

    monkeypatch.setattr(still_mod.subproc, "run", capture)
    import sys as _sys
    kind = {"win32": "d3d11va", "darwin": "videotoolbox"}.get(_sys.platform)
    still_mod.extract_still(FIXTURE, 1.0, height=120)
    if kind:
        assert "-hwaccel" in argv and kind in argv, argv


def test_scrub_cache_window_uses_hwaccel(monkeypatch):
    import app.probe as probe_mod
    import app.scrub_cache as sc
    monkeypatch.setitem(probe_mod._HW_CACHE, "d3d11va", True)
    monkeypatch.setitem(probe_mod._HW_CACHE, "videotoolbox", True)
    argv = []
    real_popen = sc.subproc.popen

    def capture(args, **kw):
        argv.extend(args)
        return real_popen(args, **kw)

    monkeypatch.setattr(sc.subproc, "popen", capture)
    cache = sc.ScrubCache(FIXTURE, 320, 180, 25.0)
    cache.prime(1.0)
    if cache._thread is not None:
        cache._thread.join(timeout=30)
    import sys as _sys
    kind = {"win32": "d3d11va", "darwin": "videotoolbox"}.get(_sys.platform)
    if kind:
        assert "-hwaccel" in argv and kind in argv, argv
