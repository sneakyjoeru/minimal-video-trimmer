"""Window prefetch for timeline scrubbing.

Measured on a 1080p H.264 file (2026-12-01):
  * one still per scrub (current path) ............ 337 ms per still
  * 2 s window decoded in one process @10 fps ..... 28 ms per still (12x)
  * hardware decode per still ..................... 633–1093 ms (worse: device
    init costs more than the decode of a single frame)

So the smoothing comes from decoding a WINDOW of frames in one ffmpeg process
and serving scrub positions from memory, not from the GPU.
"""
from __future__ import annotations

import collections
import subprocess
import threading

from . import subproc
from .probe import _resolve, hwaccel_args

WINDOW_SEC = 2.0        # frames decoded per spawn
WINDOW_FPS = 10.0       # sampled frame rate inside the window


class ScrubCache:
    """LRU of small RGB frames around the playhead, filled by one ffmpeg."""

    def __init__(self, src: str, width: int, height: int, fps: float):
        self.src = src
        self.width = max(2, width)
        self.height = max(2, height)
        self.fps = fps or 25.0
        self._frames: collections.OrderedDict[int, bytes] = collections.OrderedDict()
        self._lock = threading.Lock()
        self._generation = 0
        self._thread: threading.Thread | None = None
        self._size = self.width * self.height * 3
        self.max_frames = 80

    # --- public -------------------------------------------------------------
    def frame_at(self, seconds: float) -> bytes | None:
        key = int(round(seconds * WINDOW_FPS))
        with self._lock:
            return self._frames.get(key)

    def needs(self, seconds: float) -> bool:
        key = int(round(seconds * WINDOW_FPS))
        with self._lock:
            return key not in self._frames

    def prime(self, seconds: float) -> None:
        """Start (or keep) a window load around `seconds` in the background."""
        start = max(0.0, seconds - WINDOW_SEC / 2)
        key = int(round(start * WINDOW_FPS))
        with self._lock:
            covered = any(abs(k - int(round(seconds * WINDOW_FPS))) < WINDOW_FPS
                          for k in self._frames)
            if covered:
                return
            self._generation += 1
            gen = self._generation
        if self._thread is not None and self._thread.is_alive():
            return                                  # one loader at a time
        self._thread = threading.Thread(target=self._load, args=(start, key, gen),
                                        daemon=True)
        self._thread.start()

    # --- worker -------------------------------------------------------------
    def _load(self, start: float, key0: int, gen: int) -> None:
        argv = [_resolve("ffmpeg"), "-nostdin", "-v", "error"] + \
            hwaccel_args(self.src) + [
                "-ss", f"{start:.3f}", "-t", f"{WINDOW_SEC:.3f}", "-i", self.src,
                "-an", "-sn", "-dn",
                "-vf", f"fps={WINDOW_FPS},scale={self.width}:{self.height}",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            p = subproc.popen(argv, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, low_priority=True)
        except OSError:
            return
        i = 0
        try:
            while True:
                buf = p.stdout.read(self._size)
                if not buf or len(buf) < self._size:
                    break
                if gen != self._generation:          # a newer request won
                    break
                with self._lock:
                    self._frames[key0 + i] = buf
                    self._frames.move_to_end(key0 + i)
                    while len(self._frames) > self.max_frames:
                        self._frames.popitem(last=False)
                i += 1
        finally:
            try:
                p.stdout.close()
                p.kill()
            except OSError:
                pass
