"""Audio playback for the preview (owner request 2026-11-28: "when playing
back - sound must play").

QtMultimedia decodes the source in parallel with the video pipe. The SOUND is
the master: it starts together with the first picture and is never moved while
a segment plays; the picture follows its position (`clock_ms()`, fed to
`PlaybackEngine.align`). Everything degrades to silence when QtMultimedia, an
audio backend or an output device is missing — the app must never die for it.
"""
from __future__ import annotations

from PySide6.QtCore import QUrl

_QT: tuple | None = None


def _qt():
    """Import QtMultimedia lazily: loading the multimedia backend at start-up
    cost ~1 s of window-show latency for a feature nobody uses until Play
    (owner 2026-11-29: "I'd like it instantly")."""
    global _QT
    if _QT is None:
        try:                           # pragma: no cover - platform dependent
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            _QT = (QMediaPlayer, QAudioOutput)
        except Exception:              # no backend: silence is fine
            _QT = (None, None)
    return _QT

CLOCK_INTERVAL_S = 0.25      # how often the picture checks the sound position


class AudioTrack:
    def __init__(self):
        self._player = None
        self._out = None
        self._path = ""
        self._last_check = 0.0
        self._last_pos = 0
        self._tried = False

    def _ensure(self):
        if self._tried:
            return
        self._tried = True
        QMediaPlayer, QAudioOutput = _qt()
        if QMediaPlayer is None or QAudioOutput is None:
            return
        try:
            self._out = QAudioOutput()
            self._out.setVolume(1.0)
            self._player = QMediaPlayer()
            self._player.setAudioOutput(self._out)
        except Exception:              # no audio device / backend
            self._player = None

    @property
    def available(self) -> bool:
        self._ensure()
        return self._player is not None

    def load(self, path: str) -> None:
        self._ensure()
        if not self.available or not path or path == self._path:
            return
        self._path = path
        self._player.setSource(QUrl.fromLocalFile(path))

    def cue(self, ms: float) -> None:
        """Load the sound at `ms` without playing it, so that play_at() for
        the same spot starts at once when the first picture is there."""
        if not self.available:
            return
        try:
            self._player.pause()
            self._player.setPosition(max(0, int(ms)))
        except RuntimeError:
            pass

    def play_at(self, ms: float) -> None:
        self._ensure()
        if not self.available:
            return
        pos = max(0, int(ms))
        try:
            dur = self._player.duration()          # ms, 0 while unknown
            if dur > 0:
                pos = min(pos, max(0, dur - 250))  # never seek past the end:
            if abs(self._player.position() - pos) > 20:   # not cued there
                self._player.setPosition(pos)      # that wrapped to 0
            self._last_pos = pos
            self._player.play()
        except RuntimeError:
            pass

    def clock_ms(self) -> int | None:
        """Position of the sound, or None when it is not a usable clock:
        asked again too early, paused, ended, or still loading."""
        if not self.available:
            return None
        import time
        now = time.monotonic()
        if now - self._last_check < CLOCK_INTERVAL_S:
            return None
        self._last_check = now
        try:
            pos = self._player.position()
        except RuntimeError:
            return None
        moving = pos > self._last_pos
        self._last_pos = pos
        return pos if moving else None

    def stop(self) -> None:
        if not self._tried or self._player is None:
            return
        try:
            self._player.stop()
        except RuntimeError:
            pass
