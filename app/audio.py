"""Audio playback for the preview (owner request 2026-11-28: "when playing
back - sound must play").

QtMultimedia decodes the source in parallel with the video pipe; the video
stays paced by the engine's presenter, and this class keeps the audio within
~400 ms of the presented frame (seeking when it drifts or when playback jumps
over a deleted region). Everything degrades to silence when QtMultimedia, an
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

SYNC_TOLERANCE_MS = 800      # reseek only on real drift (was 400: too eager)
SYNC_MIN_INTERVAL_S = 1.5    # and at most once per 1.5 s
WARMUP_S = 0.5               # never fight the player while it is loading


class AudioTrack:
    def __init__(self):
        self._player = None
        self._out = None
        self._path = ""
        self._last_sync = 0.0
        self._started_at = 0.0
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

    def play_at(self, ms: float) -> None:
        self._ensure()
        if not self.available:
            return
        import time
        self._started_at = time.monotonic()
        pos = max(0, int(ms))
        try:
            dur = self._player.duration()          # ms, 0 while unknown
            if dur > 0:
                pos = min(pos, max(0, dur - 250))  # never seek past the end:
            self._player.setPosition(pos)          # that wrapped to 0
            self._player.play()
        except RuntimeError:
            pass

    def sync(self, ms: float) -> None:
        self._ensure()
        """Keep audio aligned with the presented frame — throttled.

        A QMediaPlayer.setPosition() on a freshly loaded (often network) file
        blocks while it demuxes; calling it from the per-frame slot froze
        playback (owner report 2026-11-29). At most one check per 1.5 s, none
        during the player's warm-up, and a seek only on >800 ms of drift.
        """
        if not self.available:
            return
        import time
        now = time.monotonic()
        if now - self._started_at < WARMUP_S:
            return
        if now - self._last_sync < SYNC_MIN_INTERVAL_S:
            return
        self._last_sync = now
        try:
            if abs(self._player.position() - int(ms)) > SYNC_TOLERANCE_MS:
                self._player.setPosition(max(0, int(ms)))
                if self._player.playbackState() != self._player.PlayingState:
                    self._player.play()
        except RuntimeError:
            pass

    def stop(self) -> None:
        if not self._tried or self._player is None:
            return
        try:
            self._player.stop()
        except RuntimeError:
            pass
