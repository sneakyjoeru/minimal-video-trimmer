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


def test_play_starts_at_the_requested_frame_not_segment_start(qtbot):
    """Pressing play mid-file must seek the pipe there instead of decoding
    from the segment start (tester 2026-11-30: playhead in the middle, video
    appeared to start from the beginning)."""
    import os
    from fractions import Fraction
    from app.model import TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    fixture = os.path.join(os.path.dirname(__file__), "fixtures",
                           "fixture_2a.mkv")
    info = probe(fixture)
    model = TrimModel(info.fps, info.duration_frames, [])
    engine = PlaybackEngine(fixture, model, fps=Fraction(25, 1),
                            width=160, height=120)
    seen = []
    engine.playhead.connect(seen.append)
    engine.play(400)                     # 16 s into the 20 s fixture
    # the pipe must be SEEKED to 16 s, not started at the segment start (0)
    args = list(engine._pipe._proc.args)
    ss = args[args.index("-ss") + 1] if "-ss" in args else "0"
    assert float(ss) >= 15.5, f"pipe spawned at {ss}s instead of the playhead"
    qtbot.wait(2500)
    engine.stop()
    assert seen, "no frames presented"
    assert seen[0] >= 380, f"first frame {seen[0]} is not near 400"


def test_seek_while_playing_does_not_freeze(qtbot):
    """Seeking during playback must not block the GUI (the old code waited up
    to 2 s in _reap + 3 s joining the reader on every seek)."""
    import os, time as _t
    from fractions import Fraction
    from app.model import TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    fixture = os.path.join(os.path.dirname(__file__), "fixtures",
                           "fixture_2a.mkv")
    info = probe(fixture)
    model = TrimModel(info.fps, info.duration_frames, [])
    engine = PlaybackEngine(fixture, model, fps=Fraction(25, 1),
                            width=160, height=120)
    engine.play(0)
    qtbot.wait(300)
    t0 = _t.monotonic()
    engine.play(400)                # seek while playing
    elapsed = _t.monotonic() - t0
    assert elapsed < 1.0, f"seek froze the caller for {elapsed:.2f}s"
    assert engine.state == "playing"
    assert engine.alive_children() <= 1, "more than one ffmpeg child"
    engine.stop()


def test_finished_when_last_kept_range_ends_before_the_source(qtbot):
    """A removed region at the END of the file leaves the last kept range short;
    playback must still reach "finished" (it used to stay "playing" with no
    pipe, so the audio ran on past the cut — tester 2026-11-30)."""
    import os
    from fractions import Fraction
    from app.model import Region, TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    fixture = os.path.join(os.path.dirname(__file__), "fixtures",
                           "fixture_2a.mkv")
    info = probe(fixture)
    # delete the tail: kept range is [0, 100) of a 500-frame source
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(100, info.duration_frames, 0, True)])
    engine = PlaybackEngine(fixture, model, fps=Fraction(25, 1),
                            width=96, height=72)
    engine.play(90)
    qtbot.wait(3000)
    assert engine.state == "finished", engine.state
    engine.stop()


def test_next_segment_is_prebuffered(qtbot, tmp_path):
    """The next kept segment is decoded while the current one still plays, so
    the jump has frames ready (owner 2026-12-01)."""
    import os, shutil
    from fractions import Fraction
    from app.model import Region, TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    src = str(tmp_path / "clip.mkv")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures",
                             "fixture_2a.mkv"), src)
    info = probe(src)
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(120, 300, 0, True)])      # kept [0,120) + [300,500)
    engine = PlaybackEngine(src, model, fps=Fraction(25, 1), width=96, height=72)
    seen = []
    engine.playhead.connect(seen.append)
    engine.play(60)                      # 60 frames + PREBUFFER (30) < 120
    qtbot.wait(6000)                     # the segment is 2.4 s long from frame 60
    assert engine.state == "playing", engine.state
    warm = engine._next_pipe is not None or any(f >= 300 for f in seen)
    engine.stop()
    assert warm, "the next segment was never warmed up"


def test_playable_frame_lands_inside_the_ranges():
    """A seek during playback resolves into a playable frame of this engine's
    ranges (keyframe mode has its own), never into a removed gap."""
    from fractions import Fraction
    from app.model import Region, TrimModel
    from app.playback import PlaybackEngine

    model = TrimModel(Fraction(25, 1), 500, [Region(100, 200, 0, True)])
    eng = PlaybackEngine("unused", model, fps=Fraction(25, 1), width=96, height=72)
    eng._ranges = [(0, 100), (200, 500)]
    assert eng.playable_frame(50) == 50
    assert eng.playable_frame(150) == 200      # inside the removed gap
    assert eng.playable_frame(499) == 498      # never the exclusive end
    assert eng.playable_frame(600) is None     # nothing ahead
    eng._keyframe_mode = True
    assert eng.playable_frame(50) == 0         # segments start on the keyframe
    assert eng.playable_frame(450) == 200      # mid-segment seek -> its keyframe


def test_keyframe_engine_plays_ranges_that_start_inside_removed_spans(qtbot, tmp_path):
    """Keyframe preview ranges begin INSIDE removed regions by design; the
    engine must play them, not skip them via is_deleted (owner 2026-12-03:
    no video, audio wandering when the playhead sat between keyframe and
    marker)."""
    import os, shutil
    from fractions import Fraction
    from app.model import Region, TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    src = str(tmp_path / "clip.mkv")
    shutil.copy(os.path.join(os.path.dirname(__file__), "fixtures",
                             "fixture_2a.mkv"), src)
    info = probe(src)
    # kept span [300,500); the keyframe range pretends to start at 0 (inside
    # what the model considers a removed region)
    model = TrimModel(info.fps, info.duration_frames, [Region(0, 300, 0, True)])
    engine = PlaybackEngine(src, model, fps=Fraction(25, 1), width=96, height=72,
                            ranges=[(0, 500)], keyframe_mode=True)
    seen = []
    engine.playhead.connect(seen.append)
    engine.play(0)
    qtbot.wait(1500)
    assert engine.state == "playing", engine.state
    assert seen, "no video frames at all"
    engine.stop()


def test_retarget_height_respawns_pipe_at_new_geometry(qapp):
    """Maximising the window on a 1440p monitor used to leave the pipe at
    480p and upscale twice in Qt (owner 2026-12-12: playback crawled, frames
    individually visible). Retarget adopts the new geometry mid-play without
    losing the playhead."""
    import time
    from app.model import TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames, [])
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1, height=480,
                         aspect=info.width / max(1, info.height))
    eng.play(0)
    qapp.processEvents()
    eng.retarget_height(720)
    assert eng.height == 720
    assert eng._width == max(2, round(720 * (info.width / info.height) / 2) * 2)
    assert eng.alive_children() <= 1
    seen = []
    eng.playhead.connect(seen.append)
    t0 = time.time()
    while time.time() - t0 < 10 and eng.state == "playing":
        qapp.processEvents()
        time.sleep(0.002)
    eng.stop()
    assert seen and seen == sorted(seen)


def test_retarget_while_stopped_keeps_width_consistent(qapp):
    """A resize while STOPPED used to leave the engine holding (new height,
    old width); the next play() then spawned a pipe ffmpeg filled at one
    width and the reader sliced at another — grey streak bands (owner
    2026-12-12: playback broken in the smaller window)."""
    from app.model import TrimModel
    from app.playback import PlaybackEngine
    from app.probe import probe

    info = probe(FIXTURE)
    model = TrimModel(info.fps, info.duration_frames, [])
    eng = PlaybackEngine(FIXTURE, model, present_interval_ms=1, height=480,
                         aspect=info.width / max(1, info.height))
    eng.retarget_height(720)
    assert eng._width == max(2, round(720 * (info.width / info.height) / 2) * 2)
    eng.play(0)
    qapp.processEvents()
    assert eng._pipe._width == eng._width
    assert eng._pipe._size == eng._width * eng._height * 3
    eng.stop()
