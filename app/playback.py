"""Gap-skipping playback engine (PLAN §2, step 6).

One long-lived ffmpeg process per KEPT segment (never more than one alive):
`ffmpeg -ss <in_sec> -to <out_sec> -i SRC -an -vf scale=-2:480 -f rawvideo
-pix_fmt rgb24 -`. A reader thread pulls w*h*3-byte frames into a small
buffer; a QTimer presents them at source fps. At segment EOF the process is
reaped, the playhead jumps to the next kept segment and a new process spawns
— deleted regions are skipped by construction.
"""
from __future__ import annotations

import os

import subprocess

from . import subproc
import threading
import time
from collections import deque

from PySide6.QtCore import Qt, QObject, QTimer, Signal

from .model import TrimModel
from .probe import _HW_CACHE, _resolve, hwaccel_args

FRAME_BUF = 64            # reader runs ahead of the presenter (bounded)


class _SegmentPipe(QObject):
    """One ffmpeg child streaming rawvideo frames of one kept segment."""

    frame = Signal(bytes, int)      # rgb24 bytes, source frame number
    finished = Signal(int)          # source frame it ended at (exclusive end)

    def __init__(self, src: str, start_frame: int, end_frame: int,
                 fps, height: int = 480, width: int = 854, parent=None,
                 gpu: bool = False):
        super().__init__(parent)
        self._gpu = gpu
        self.start_frame, self.end_frame = start_frame, end_frame
        self._fps = fps
        self._height = height
        self._width = width
        self._size = width * height * 3      # rgb24 frame size (known geometry)
        self._lock = threading.Lock()
        self.buffer: deque = deque(maxlen=FRAME_BUF)
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._src = src
        self._aborted = threading.Event()
        self.eof = False            # decode finished (buffer may still hold frames)

    def start(self):
        ff = _resolve("ffmpeg")
        t0 = float(self.start_frame) / float(self._fps)
        t1 = float(self.end_frame) / float(self._fps)
        hw = hwaccel_args(self._src) if self._gpu else []
        self._proc = subproc.popen(
            # PLAN §2 input-side seek: -ss/-to BEFORE -i (review #9: output-
            # side -ss decodes from file start on every deep seek/respawn;
            # preview.py documents output-side -ss failing frame-exactness)
            [ff, "-nostdin", "-v", "error"] + hw +
            ["-ss", f"{t0:.9f}", "-to", f"{t1:.9f}", "-i", self._src,
             "-map", "0:v", "-an",
             # explicit W:H (not -2:H): the reader slices exactly W*H*3 bytes,
             # so any ffmpeg rounding difference shows up as drift instead of
             # sheared rows (owner 2026-12-12)
             "-vf", f"scale={self._width}:{self._height}",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _read_loop(self):
        assert self._proc and self._proc.stdout
        size = self._size
        frame = self.start_frame
        out = self._proc.stdout
        # ffmpeg -to bounds the OUTPUT TIME, which can let a few frames past
        # the exact frame boundary through; the segment contract is enforced
        # here instead: this pipe yields exactly [start_frame, end_frame).
        while not self._aborted.is_set() and frame < self.end_frame:
            # one whole frame per read, no copies: reassembling 8 MB frames in
            # a bytearray cost 40 % of the frame rate (70 against 117 fps)
            try:
                data = out.read(size)
            except (OSError, ValueError):   # _reap closed the pipe on stop()
                break
            if len(data) < size:
                break
            # BACKPRESSURE: block while the presenter is behind. Dropping the
            # oldest frame made a whole 2-min clip decode ahead, leaving only
            # the tail to play — "Play skips through the whole video"
            # (owner report 2026-11-28).
            while len(self.buffer) >= FRAME_BUF and not self._aborted.is_set():
                time.sleep(0.002)
            if self._aborted.is_set():
                break
            with self._lock:
                self.buffer.append((frame, data))
            self.frame.emit(data, frame)
            frame += 1
        self._reap()
        self.eof = True
        self.finished.emit(frame)

    def _reap(self):
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            # poll briefly instead of wait(2): this runs on the GUI thread on
            # every seek-while-playing, and a 2 s wait froze the window
            # ("stuck playback", tester 2026-11-30)
            for _ in range(20):
                if self._proc.poll() is not None:
                    break
                time.sleep(0.01)
            else:
                self._proc.kill()
        if self._proc and self._proc.stdout:
            try:
                self._proc.stdout.close()     # unblock the reader's stdin read
            except OSError:
                pass

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self):
        self._aborted.set()
        self._reap()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)


class PlaybackEngine(QObject):
    """Plays the kept ranges in order; emits playhead(source_frame) as it goes."""

    playhead = Signal(int)          # source frame presented
    started = Signal(int)           # first picture after play/seek/segment jump
    state_changed = Signal(str)     # "playing" | "stopped" | "finished"

    def __init__(self, src: str, model: TrimModel, fps=None, height: int = 480,
                 width: int = 854, present_interval_ms: int | None = None,
                 parent=None, ranges: list[tuple[int, int]] | None = None,
                 keyframe_mode: bool = False, aspect: float | None = None):
        super().__init__(parent)
        self._src = src
        self._model = model
        self._fps = fps or model.fps
        self._height = height
        self._width = width
        # aspect lets retarget_height() keep the QImage stride in sync with
        # the pipe's scale=-2:H width (owner 2026-12-12: 1440p maximised
        # playback crawled because the pipe stayed at 480p)
        self.aspect = float(aspect) if aspect else None
        if aspect:
            self._width = max(2, round(height * float(aspect) / 2) * 2)
        self._present_ms = present_interval_ms   # None -> 1000/fps (real time)
        # ranges override lets the UI preview a KEYFRAME cut (segments start at
        # the keyframe before the cut) instead of the frame-accurate ones
        self._ranges = list(ranges) if ranges else model.kept_ranges()
        self._keyframe_mode = keyframe_mode
        # keyframe ranges legitimately start inside removed spans: the
        # deleted-region skip below must not apply to them (owner 2026-12-03)
        self._next_pipe = None          # warm buffer for the next segment
        self._idx = 0
        self._pipe: _SegmentPipe | None = None
        self._timer = QTimer(self)          # presenter: paced frame delivery
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        # connect ONCE: re-connecting inside _spawn stacked one extra slot per
        # seek, so after a fast scrub the presenter ran N times per tick
        # (owner crash report 2026-11-28)
        self._timer.timeout.connect(self._present)
        self._current = 0
        self.last_frame_bytes: bytes | None = None   # preview feed (no re-scrub)
        self.state = "stopped"
        self.frame_size_seen = None
        # picture clock: frame `_base` is due at wall time `_t0`. It starts with
        # the first picture, not with the button press, and follows the sound
        # (align()), which is never moved to follow the picture.
        self._t0 = time.monotonic()
        self._base = 0.0
        self._announce = True
        self._spawned_at = 0.0
        self._late_since: float | None = None
        self._gpu = False                # only after the CPU fell behind

    # --- control ---------------------------------------------------------------
    def play(self, from_frame: int = 0):
        self.stop()
        self._announce = True
        self.state = "playing"
        self.state_changed.emit(self.state)
        self._present_from(from_frame)

    def _present_from(self, frame: int):
        idx = self._range_index(frame)
        if idx is None:                      # past the end
            self._set_state("finished")
            return
        self._idx = idx
        s, e = self._ranges[idx]
        # seek the pipe to the REQUESTED frame, not to the segment start:
        # spawning at the segment start made ffmpeg decode everything in
        # between, so pressing play mid-file looked like it jumped to the
        # beginning while the audio (QtMultimedia, seeked properly) was right
        # (tester 2026-11-30)
        self._current = max(frame, s)
        self._spawn(self._current, e)

    def _spawn(self, start_frame: int, end_frame: int):
        self._kill_pipe()
        self._next_pipe = None
        # single chokepoint for every pipe geometry (play, seek, segment
        # advance, retarget): width always matches the height ffmpeg scales to
        if self.aspect:
            self._width = max(2, round(self._height * self.aspect / 2) * 2)
        self._spawned_at = time.monotonic()
        self._pipe = _SegmentPipe(self._src, start_frame, end_frame, self._fps,
                                  self._height, self._width, parent=self,
                                  gpu=self._gpu)
        # NOTE: no finished->advance connection. Decode EOF is not playback
        # EOF: the buffer still holds frames, so the presenter advances the
        # segment once it has drained it (see _present).
        self._pipe.start()
        interval = self._present_ms or max(1, int(1000 / float(self._fps)))
        self._timer.setInterval(interval)
        if not self._timer.isActive():
            self._timer.start()

    def _clock_frame(self) -> float:
        """The frame that should be on screen now."""
        return self._base + (time.monotonic() - self._t0) * float(self._fps)

    def align(self, audio_ms: float) -> bool:
        """Move the picture clock to the sound position. False = the sound is
        hopelessly behind (stalled for seconds) and has to jump forward."""
        if self._announce or self.state != "playing" or self._present_ms:
            return True
        err = audio_ms / 1000.0 - self._clock_frame() / float(self._fps)
        if err < -3.0:
            return False
        if 0.06 < abs(err) <= 3.0:           # below: player position jitter
            gain = 1.0 if abs(err) > 0.3 else 0.3
            self._base += err * gain * float(self._fps)
        return True

    def _present(self):
        """Presenter tick: show the frame that is due.

        A late picture SKIPS frames and an early one waits, so it stays with
        the sound; rewinding the sound instead repeated it audibly every few
        seconds (2027-01-02). `present_interval_ms` (tests) turns the clock
        off: one frame per tick, none skipped."""
        if self._pipe is None:
            return
        due = None
        if self._present_ms is None and not self._announce:
            due = self._clock_frame()
        with self._pipe._lock:
            buf = self._pipe.buffer
            while buf and buf[0][0] < self._current:
                buf.popleft()                # skip already-passed frames
            if due is not None:
                while len(buf) > 1 and buf[1][0] <= due:
                    buf.popleft()            # a newer frame is due already
                if buf and buf[0][0] > due + 0.5:
                    return                   # not its turn yet
            drained = not buf and self._pipe.eof
            frame, data = buf.popleft() if buf else (None, None)
        if drained:
            self._segment_done(self._current)
            return
        if frame is None:
            if due is not None:
                self._check_lag(due)
            return
        limit = self._ranges[self._idx][1] if 0 <= self._idx < len(self._ranges) else 0
        if self.PREBUFFER_ON and limit - self._current <= self.PREBUFFER_FRAMES:
            self._prefetch_next()
        self.last_frame_bytes = data
        self._current = frame + 1
        if due is not None and due - frame < self.MAX_LAG_S * float(self._fps):
            self._late_since = None
        if self._announce:
            self._announce = False
            self.started.emit(frame)         # starting the sound can block:
            self._base = float(frame)        # the clock starts after it
            self._t0 = time.monotonic()
        self.playhead.emit(frame)

    MAX_LAG_S = 0.4             # decoder this far behind the clock ...
    LAG_GRACE_S = 2.0           # ... for this long -> lighten it. A short hiccup
                                # recovers by skipping; a new pipe costs ~1 s

    def _check_lag(self, due: float) -> None:
        """The decoder itself cannot keep up: continue at the due frame with a
        smaller picture, decoded on the GPU where there is one."""
        now = time.monotonic()
        if due - self._current < self.MAX_LAG_S * float(self._fps):
            self._late_since = None
            return
        if self._late_since is None:
            self._late_since = now
        if now - max(self._late_since, self._spawned_at) < self.LAG_GRACE_S:
            return
        self._late_since = None
        end = self._ranges[self._idx][1]
        target = int(due)
        if target >= end - float(self._fps):
            return                           # nearly done: let it run out
        if _HW_CACHE:
            self._gpu = True
        else:                                # test the decoder off the UI thread
            threading.Thread(target=hwaccel_args, args=(self._src,),
                             daemon=True).start()
        if self._height > 480:
            h = max(480, self._height * 2 // 3)
            self._height = h - h % 2
        self._current = target
        self._spawn(target, end)

    PREBUFFER_FRAMES = 30       # start decoding the next segment this early
    PREBUFFER_ON = os.environ.get("MVT_PREBUF", "1") != "0"

    def _prefetch_next(self) -> None:
        """Warm the NEXT kept segment while the current one still plays, so the
        jump has video ready instead of a seek stall (owner 2026-12-01)."""
        if self._next_pipe is not None or self._pipe is None:
            return
        if not (0 <= self._idx + 1 < len(self._ranges)):
            return
        s, e = self._ranges[self._idx + 1]
        self._next_pipe = _SegmentPipe(self._src, s, e, self._fps, self._height,
                                       self._width, parent=self, gpu=self._gpu)
        self._next_pipe.start()

    def _segment_done(self, ended_at: int):
        # a pipe killed by a seek still emits finished; without these guards a
        # stale signal walked off the range list (IndexError inside a Qt slot)
        # or resurrected playback after a stop (owner crash report 2026-11-28)
        if self.state != "playing" or self._pipe is None:
            return
        if not 0 <= self._idx < len(self._ranges):
            return
        # last kept range -> FINISHED, even when it ends before the source does
        # (a removed region at the end used to leave the state "playing" with
        # no pipe: the audio kept running past the cut, tester 2026-11-30)
        if self._idx + 1 >= len(self._ranges):
            self._set_state("finished")
            return
        self._idx += 1
        if self._idx < len(self._ranges):
            s, e = self._ranges[self._idx]
            self._current = s
            self._announce = True                # the sound jumps with us
            if self._next_pipe is not None:      # adopt the warm buffer
                self._spawned_at = time.monotonic()
                warm = self._next_pipe
                self._next_pipe = None           # clear BEFORE _kill_pipe,
                self._kill_pipe()                # which would stop it
                self._pipe = warm
                interval = self._present_ms or max(1, int(1000 / float(self._fps)))
                self._timer.setInterval(interval)
                if not self._timer.isActive():
                    self._timer.start()
            else:
                self._spawn(s, e)

    def playable_frame(self, frame: int) -> int | None:
        """Nearest frame INSIDE this engine's ranges (None = nothing ahead).

        Seeking while playing must land on something the engine can play: a
        raw seek into a removed span left the pipe empty — video stuck, sound
        still running (owner 2026-12-03)."""
        idx = self._range_index(frame)
        if idx is None:
            return None
        s0, e0 = self._ranges[idx]
        if self._keyframe_mode:
            # keyframe segments START on their keyframe: a seek during the
            # preview resumes at the segment's first keyframe, never at the
            # marker position (owner 2026-12-03)
            return s0
        return max(s0, min(frame, e0 - 2))

    def _range_index(self, frame: int) -> int | None:
        if self._keyframe_mode:
            # explicit ranges are authoritative: never reinterpret them through
            # the model's deleted regions (that killed the keyframe preview —
            # no video, audio wandering, owner 2026-12-03)
            for i, (s, e) in enumerate(self._ranges):
                if frame < e:
                    return i
            return None
        if self._model.is_deleted(frame):
            # inside a deleted gap -> resume at the next kept segment
            for i, (s, e) in enumerate(self._ranges):
                if s > frame:
                    return i
            return None
        for i, (s, e) in enumerate(self._ranges):
            if frame < e:
                return i if frame >= s else i   # inside or before -> this seg
        return None

    def _kill_pipe(self):
        if self._next_pipe is not None:
            self._next_pipe.stop()
            self._next_pipe = None
        if self._pipe:
            # (no finished->advance connection to undo: the presenter owns
            # segment advance, see _present)
            self._pipe.stop()
            self._pipe = None

    def stop(self):
        self._timer.stop()
        self._kill_pipe()
        self._set_state("stopped")

    def _set_state(self, s: str):
        self.state = s
        self.state_changed.emit(s)

    @property
    def height(self) -> int:
        return self._height

    def retarget_height(self, height: int) -> None:
        """Adopt a new pipe geometry (window maximised etc.) without losing
        the playhead: respawn the current segment from the current frame."""
        height = max(240, min(1440, int(height) - int(height) % 2))
        if height == self._height:
            return
        self._height = height
        # width follows height FIRST: a resize while STOPPED used to leave the
        # engine holding (new height, old width), and the next play() spawned
        # a pipe ffmpeg filled at one width and the reader sliced at another —
        # the grey streak bands (owner 2026-12-12, smaller-window playback)
        if self.aspect:
            self._width = max(2, round(height * self.aspect / 2) * 2)
        if self.state != "playing" or self._pipe is None:
            return
        self._spawn(self._current, self._ranges[self._idx][1])

    # --- introspection for tests -----------------------------------------------
    def alive_children(self) -> int:
        """ffmpeg children alive right now (PLAN §7.6: must be exactly one)."""
        return 1 if (self._pipe and self._pipe.alive()) else 0

    def current_frame(self) -> int:
        return self._current
