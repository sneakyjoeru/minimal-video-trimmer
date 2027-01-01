"""Sound and picture stay together WITHOUT moving the sound (2027-01-02: on a
long 3440x1440@60 recording the sound was rewound every few seconds because the
picture was late, so parts of it were heard twice)."""
import threading
import time
from collections import deque
from fractions import Fraction

import pytest

from app.audio import AudioTrack
from app.model import Region, TrimModel
from app.playback import PlaybackEngine


class Pipe:
    """Decoded frames without an ffmpeg process."""

    def __init__(self, frames, eof=False):
        self.buffer = deque((f, b"x") for f in frames)
        self._lock = threading.Lock()
        self.eof = eof

    def stop(self):
        pass


@pytest.fixture
def engine(qapp):
    eng = PlaybackEngine("unused", TrimModel(Fraction(60), 100_000, []),
                         height=1080, aspect=16 / 9)
    eng.PREBUFFER_ON = False
    eng.state = "playing"
    eng.seen, eng.begun = [], []
    eng.playhead.connect(eng.seen.append)
    eng.started.connect(eng.begun.append)
    return eng


def test_clock_starts_with_the_first_picture(engine):
    engine._pipe = Pipe([])
    engine._t0 = time.monotonic() - 5            # the decoder needed 5 s
    engine._present()
    assert engine.seen == [] and engine.begun == []
    engine._pipe = Pipe(range(0, 30))
    engine._present()
    assert engine.begun == [0] and engine.seen == [0]
    assert engine._clock_frame() < 5, "start-up time counted as lag"


def test_late_picture_skips_and_early_picture_waits(engine):
    engine._pipe = Pipe(range(0, 200))
    engine._present()
    engine._t0 -= 1.0                            # picture is one second late
    engine._present()
    assert 59 <= engine.seen[-1] <= 64, engine.seen
    n = len(engine.seen)
    engine._base -= 30                           # now half a second early
    engine._present()
    assert len(engine.seen) == n


def test_picture_clock_follows_the_sound(engine):
    engine._pipe = Pipe(range(0, 200))
    engine._present()
    assert engine.align(900)
    assert abs(engine._clock_frame() - 54) < 4
    assert engine.align(engine._clock_frame() / 60 * 1000 + 30)   # jitter
    engine._base += 60 * 10
    assert engine.align(1000) is False           # sound stalled for seconds


def test_every_segment_announces_its_start(engine):
    engine._ranges = [(0, 10), (500, 600)]
    engine._pipe = Pipe([0])
    engine._present()
    engine._pipe = Pipe([], eof=True)
    engine._next_pipe = Pipe([500, 501])
    engine._present()                            # drained -> next segment
    engine._present()
    assert engine.begun == [0, 500]


def test_overloaded_decoder_gets_a_smaller_picture(engine, monkeypatch):
    spawned = []
    monkeypatch.setattr(engine, "_spawn", lambda s, e: spawned.append(s))
    monkeypatch.setattr("app.playback.hwaccel_args", lambda src: [])
    engine._pipe = Pipe([0])
    engine._present()
    engine._t0 -= 1.0
    engine._spawned_at = time.monotonic()
    engine._present()
    assert spawned == [], "must not judge a pipe that is still starting"
    engine._spawned_at -= 10
    engine._present()
    assert spawned == [], "a short hiccup must not restart the decoder"
    engine._late_since -= 2.5
    engine._present()
    assert engine.height == 720 and 59 <= spawned[0] <= 64
    assert engine.begun == [0], "the sound must play on undisturbed"


class Player:
    def __init__(self):
        self.pos, self.seeks = 0, []

    def position(self): return self.pos
    def duration(self): return 10_000_000
    def play(self): pass
    def pause(self): pass
    def stop(self): pass

    def setPosition(self, ms):
        self.seeks.append(ms)
        self.pos = ms


def test_sound_position_is_only_a_clock_while_it_moves():
    a = AudioTrack()
    a._tried, a._player = True, Player()
    a.cue(5000)
    a.play_at(5000)
    assert a._player.seeks == [5000], "a cued start must not seek again"

    def read():
        a._last_check = 0.0
        return a.clock_ms()

    assert read() is None                        # still loading
    a._player.pos = 5200
    assert read() == 5200
    assert a.clock_ms() is None                  # throttled
    assert read() is None                        # stalled or ended
    assert a._player.seeks == [5000]


def test_waveform_yields_to_playback(qtbot):
    from app import waveform
    from app.ui.mainwindow import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    win._on_engine_state("playing")
    assert waveform.PLAYING.is_set()
    win._on_engine_state("stopped")
    assert not waveform.PLAYING.is_set()


def test_timeline_does_not_repaint_itself(qtbot):
    from app.ui.waveformwidget import WaveformWidget
    count = []

    class W(WaveformWidget):
        def paintEvent(self, ev):
            count.append(1)
            super().paintEvent(ev)

    w = W()
    qtbot.addWidget(w)
    w.resize(600, 150)
    w.show()
    qtbot.wait(300)
    count.clear()
    qtbot.wait(300)
    assert len(count) <= 2, f"{len(count)} repaints while nothing changed"
