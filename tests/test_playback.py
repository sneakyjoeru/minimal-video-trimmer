"""Step 6 test (PLAN §7.6): playback engine gap skip — playing across a 3 s
deleted region never presents a frame inside it, and only ONE ffmpeg child
is ever alive."""
import time

from app.model import Region, TrimModel
from app.playback import PlaybackEngine
from app.probe import probe

FIXTURE = "tests/fixtures/fixture_2a.mkv"


def test_gap_skip_playback(qapp):
    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(150, 225, 0, True)])   # 3 s deleted at 25 fps
    assert model.kept_ranges() == [(0, 150), (225, info.duration_frames)]
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1)

    emitted, alives = [], []
    eng.playhead.connect(lambda f: emitted.append(f))

    eng.play(100)                     # start before the gap
    t0 = time.time()
    while time.time() - t0 < 30:
        qapp.processEvents()
        alives.append(eng.alive_children())
        # success = frames PRESENTED past the gap, not merely the jump
        if any(f >= 225 for f in emitted):
            break
        if eng.state == "finished":
            break
        time.sleep(0.002)
    past_gap = [f for f in emitted if f >= 225]
    eng.stop()

    assert past_gap, "playback never presented a frame past the deleted region"
    # 1) the playhead never sits inside the deleted range
    assert not any(150 <= f < 225 for f in emitted), "presented a deleted frame"
    # 2) exactly one ffmpeg child while playing
    assert max(alives) == 1, f"children alive: {set(alives)}"
    # 3) gap really skipped: presented stream is continuous in KEPT time
    assert past_gap[0] < 240, f"jumped too far: {past_gap[:3]}"


def test_seek_during_play_respawn(qapp):
    """Review #8 (PLAN §2 'seek while playing = kill + respawn'): engine.play
    while playing must KILL the old segment pipe and respawn at the mapped
    frame — never two ffmpeg children, never playback from the old position."""
    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(150, 225, 0, True)])
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1)
    eng.play(10)
    assert eng.state == "playing"
    eng.play(300)                       # the seek-during-play path MainWindow uses
    assert eng.state == "playing"
    assert eng._current >= 300, "engine kept playing from the old position"
    qapp.processEvents()
    assert eng.alive_children() <= 1, "respawn left a second ffmpeg child"
    eng.stop()
    assert eng.alive_children() == 0


def test_timer_connects_once(qapp):
    """Each _spawn used to add another timeout connection, so after a fast
    scrub the presenter ran N times per tick (owner crash report 2026-11-28)."""
    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames, [])

    class CountingEngine(PlaybackEngine):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.shots = 0

        def _present(self):
            self.shots += 1
            super()._present()

    eng = CountingEngine(FIXTURE, model, present_interval_ms=1)
    eng.play(0)
    eng.play(30)
    eng.play(60)                      # three spawns
    eng.shots = 0
    eng._timer.timeout.emit()         # one tick
    assert eng.shots == 1, f"presenter ran {eng.shots}x per tick"
    eng.stop()


def test_stale_segment_finished_is_ignored(qapp):
    """A pipe killed by a seek still emits finished; it must not restart
    playback or walk off the range list."""
    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames, [])
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1)
    eng.play(0)
    eng.stop()
    eng._segment_done(0)              # stale signal after stop
    assert eng.state == "stopped"
    eng._idx = len(eng._ranges)       # out-of-range index must not raise
    eng._segment_done(0)


def test_seek_storm_then_play(qapp):
    """Replay of the owner's sequence: skip through the whole clip in a second,
    then press Play — exactly one child, no exception, playback alive."""
    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(150, 225, 0, True)])
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1)
    n = 25
    for i in range(n):
        eng.play(int(info.duration_frames * i / n))   # seek-while-playing
        qapp.processEvents()
    eng.play(0)
    t0 = time.time()
    while time.time() - t0 < 5 and eng.state == "playing":
        qapp.processEvents()
        assert eng.alive_children() <= 1
        time.sleep(0.002)
    eng.stop()
    assert eng.alive_children() == 0


def test_no_frames_dropped_under_fast_decode(qapp):
    """Owner 2026-11-28: Play raced through the whole clip because the reader
    decoded ahead and dropped frames. Every frame must be presented, in order."""
    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames, [])
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1)
    seen = []
    eng.playhead.connect(seen.append)
    eng.play(0)
    t0 = time.time()
    while time.time() - t0 < 60 and eng.state == "playing":
        qapp.processEvents()
        time.sleep(0.001)
    eng.stop()
    # the video stream is shorter than the container (audio runs longer), so
    # the count is the pipe's, not duration_frames — the bug was SKIPPING
    assert len(seen) > 120, f"playback stopped after {len(seen)} frames"
    assert seen == list(range(len(seen))), (
        "frames were dropped: first gap at "
        f"{next((i for i, f in enumerate(seen) if f != i), None)}")
