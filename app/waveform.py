"""Waveform peaks: ffmpeg PCM extract -> 10 ms max-abs peaks -> `.vwv` sidecar.

PLAN §3: extract once per source, cache peaks in a sidecar next to the source
(fallback ~/.cache), invalidate on source size/mtime change. Zoom/pan redraws
from the same peak array (no re-extract). Peaks are int16 max-abs per 10 ms.
"""
from __future__ import annotations

import array
import os
import struct
import subprocess
import tempfile

from . import subproc
from dataclasses import dataclass

from .probe import _resolve

MAGIC = b"VWV1"
HEADER_FMT = "<4sIIIIqq"          # 24 bytes: magic,ver,srate,peaks_sec,count,size,mtime
HEADER_SIZE = struct.calcsize(HEADER_FMT)
SAMPLE_RATE = 8000                # PLAN §3: -ar 8000
PEAKS_PER_SEC = 100               # one peak per 10 ms (800 samples)
WINDOW = SAMPLE_RATE // PEAKS_PER_SEC
MAX_MIX_TRACKS = 6                # peaks consider at most six tracks (owner
                                  # 2026-12-11: "peaks rendered to up to 6")


def normalise_gain(peak_abs: int, max_gain: float = 8.0) -> float:
    """Visual auto-gain for the peaks: the loudest visible peak fills the
    height, capped so silence is not amplified into noise (owner 2026-11-30)."""
    if peak_abs <= 0:
        return 1.0
    return min(max_gain, 32768.0 / float(peak_abs))


def column_indices(t0: float, t1: float, pps: int, n: int) -> tuple[int, int]:
    """Peak-index range for one pixel column, always non-empty and in range.

    The old paint skipped columns ("continue") whenever the zoomed span mapped
    past the last peak or collapsed to zero width — that is what made the
    waveform break into dashes at strong zoom (owner 2026-11-29)."""
    if n <= 0:
        return 0, 0
    i0 = max(0, min(n - 1, int(t0 * pps)))
    i1 = max(i0 + 1, min(n, int(t1 * pps) + 1))
    return i0, i1


@dataclass(frozen=True)
class Waveform:
    peaks: array.array            # int16 max-abs per 10 ms (compat/zoom math)
    peaks_per_sec: int = PEAKS_PER_SEC
    path: str = ""                # source file (UI/playback/finalize need it)
    # signed extremes per window: the paint needs BOTH sides of the midline
    # (owner 2026-11-29: "show peaks above and below, not just above")
    mins: array.array | None = None
    maxs: array.array | None = None

    @property
    def duration_sec(self) -> float:
        return len(self.peaks) / self.peaks_per_sec

    def window(self, t0: float, t1: float) -> tuple[int, int]:
        """(min, max) peak magnitude over the time span, for drawing a column."""
        i0 = max(0, int(t0 * self.peaks_per_sec))
        i1 = min(len(self.peaks), int(t1 * self.peaks_per_sec) + 1)
        chunk = self.peaks[i0:i1]
        if not chunk:
            return 0, 0
        return min(chunk), max(chunk)


_SESSION_DIR: str | None = None


def session_wave_dir() -> str:
    """Per-run temp dir for the peaks cache.

    Nothing is ever written next to the user's videos (owner 2026-11-29: "it
    trash[es] the workdir") and the whole directory is removed when the app
    exits — the waveform cache is a session artefact, not a file the owner has
    to clean up.
    """
    global _SESSION_DIR
    if _SESSION_DIR is None:
        _SESSION_DIR = tempfile.mkdtemp(prefix="video-trimmer-waves-")
        import atexit
        import shutil as _shutil
        atexit.register(_shutil.rmtree, _SESSION_DIR, True)
    return _SESSION_DIR


def sidecar_path(src_path: str) -> str:
    import hashlib
    st = os.stat(src_path)
    key = f"{os.path.abspath(src_path)}|{st.st_mtime_ns}|{st.st_size}".encode()
    return os.path.join(session_wave_dir(),
                        hashlib.sha1(key).hexdigest()[:16] + ".vwv")


def _read_sidecar(side: str, st: os.stat_result) -> Waveform | None:
    """Peaks from a matching sidecar (source size+mtime), else None."""
    if not os.path.isfile(side):
        return None
    try:
        with open(side, "rb") as f:
            head = f.read(HEADER_SIZE)
            if len(head) == HEADER_SIZE:
                magic, ver, srate, pps, count, size, mtime = struct.unpack(
                    HEADER_FMT, head)
                if (magic == MAGIC and ver in (1, 2) and srate == SAMPLE_RATE
                        and pps == PEAKS_PER_SEC and size == st.st_size
                        and int(mtime) == int(st.st_mtime)):
                    if ver == 2:
                        mins = array.array("h")
                        mins.frombytes(f.read(count * 2))
                        maxs = array.array("h")
                        maxs.frombytes(f.read(count * 2))
                        if len(mins) == count and len(maxs) == count:
                            peaks = array.array("h", (
                                max(abs(lo), abs(hi))
                                for lo, hi in zip(mins, maxs)))
                            return Waveform(peaks, pps, "", mins, maxs)
                    else:
                        data = array.array("h")
                        data.frombytes(f.read(count * 2))
                        if len(data) == count:
                            # v1 has magnitudes only: caller mirrors them
                            return Waveform(data, pps, "")
    except OSError:
        pass
    return None


def load_waveform(src_path: str) -> Waveform:
    """Cached load: read the sidecar if it matches the source (size+mtime),
    otherwise extract with ffmpeg and write it. Second open must be <50 ms."""
    side = sidecar_path(src_path)
    st = os.stat(src_path)
    cached = _read_sidecar(side, st)
    if cached is not None:
        return Waveform(cached.peaks, cached.peaks_per_sec, src_path,
                        cached.mins, cached.maxs)
    wf = extract_peaks(src_path)
    _write_sidecar(side, wf, st)
    return wf


# --- progressive extraction (the waveform must not freeze the UI) ------------
EMIT_EVERY = 200               # peaks per yield = 2 s of audio


def _audio_count(src_path: str) -> int:
    """Audio stream count: one cheap ffprobe pass (no packets, no decode)."""
    try:
        p = subproc.run([_resolve("ffprobe"), "-v", "error", "-select_streams",
                         "a", "-show_entries", "stream=index",
                         "-of", "csv=p=0", "-i", src_path],
                        capture_output=True, text=True)
        return len([ln for ln in p.stdout.splitlines() if ln.strip()])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 1


def mix_args(idxs: list[int]) -> list[str]:
    """ffmpeg args mapping the given audio tracks into ONE mono 8 kHz stream.

    A 4-track OBS replay drew its waveform from track 0 alone ("Desktop"), so
    the picture missed Game/Mic/Discord entirely (owner 2026-12-11). One track
    keeps the old single-map path; the caller caps the list at
    MAX_MIX_TRACKS.
    """
    if not idxs:
        return ["-map", "0:a:0"]
    if len(idxs) == 1:
        return ["-map", f"0:a:{idxs[0]}"]
    parts = [f"[0:a:{k}]aresample={SAMPLE_RATE},"
             f"aformat=sample_fmts=s16:channel_layouts=mono[a{k}]"
             for k in idxs]
    parts.append("".join(f"[a{k}]" for k in idxs) +
                 f"amix=inputs={len(idxs)}:duration=longest:normalize=0[mix]")
    return ["-filter_complex", ";".join(parts), "-map", "[mix]"]


def iter_peaks(src_path: str):
    """Stream peaks WHILE ffmpeg decodes: yields an `array('h')` that grows.

    A big source on a network share can take a minute to demux; streaming lets
    the UI draw the waveform from the first second instead of showing nothing
    until the file has been read end to end (owner report 2026-11-28).
    """
    ffmpeg = _resolve("ffmpeg")
    idxs = list(range(min(_audio_count(src_path), MAX_MIX_TRACKS)))
    # stderr to a FILE, never a pipe nobody drains (deadlock lesson from
    # finalize.py, 2026-11-27) — but keep the text for the no-audio case
    errf = tempfile.TemporaryFile()
    p = subproc.popen(
        [ffmpeg, "-nostdin", "-v", "error", "-i", src_path] + mix_args(idxs) +
        ["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=errf)
    peaks = array.array("h")
    mins = array.array("h")
    maxs = array.array("h")
    pending = b""
    err = b""
    try:
        while True:
            block = p.stdout.read(WINDOW * 2 * EMIT_EVERY)
            if not block:
                break
            pending += block
            whole = (len(pending) // (WINDOW * 2)) * WINDOW * 2
            if not whole:
                continue
            samples = array.array("h")
            samples.frombytes(pending[:whole])
            pending = pending[whole:]
            for i in range(len(samples) // WINDOW):
                chunk = samples[i * WINDOW:(i + 1) * WINDOW]
                if not chunk:
                    lo = hi = 0
                else:
                    lo, hi = min(chunk), max(chunk)
                mins.append(lo)
                maxs.append(hi)
                peaks.append(max(abs(lo), abs(hi)))
            yield _MinMax(peaks, mins, maxs)
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
        p.wait()
        errf.seek(0)
        err = errf.read()
        errf.close()
    if p.returncode not in (0, None) and not peaks:
        if b"does not contain any audio" in err or b"An audio" in err:
            return
        raise RuntimeError(
            f"ffmpeg waveform extract failed: {err[-300:].decode(errors='replace')}")


class _MinMax:
    """Streaming snapshot: max-abs plus the signed extremes of each window."""

    def __init__(self, peaks, mins, maxs):
        self.peaks, self.mins, self.maxs = peaks, mins, maxs


def iter_waveform(src_path: str):
    """Yield progressively complete Waveforms: a cache hit yields once, else
    streamed snapshots plus the sidecar write at the end."""
    side = sidecar_path(src_path)
    st = os.stat(src_path)
    cached = _read_sidecar(side, st)
    if cached is not None:
        # the sidecar has no path: attach it for the caller
        yield Waveform(cached.peaks, cached.peaks_per_sec, src_path,
                       cached.mins, cached.maxs)
        return
    last = None
    for chunk in iter_peaks(src_path):
        last = chunk
        yield Waveform(array.array("h", chunk.peaks), PEAKS_PER_SEC, src_path,
                       array.array("h", chunk.mins), array.array("h", chunk.maxs))
    if last is None:
        last = _MinMax(array.array("h"), array.array("h"), array.array("h"))
    wf = Waveform(array.array("h", last.peaks), PEAKS_PER_SEC, src_path,
                  array.array("h", last.mins), array.array("h", last.maxs))
    try:
        _write_sidecar(side, wf, st)
    except OSError:
        pass
    yield wf


def extract_peaks(src_path: str) -> Waveform:
    """`ffmpeg -map 0:a:0 -ac 1 -ar 8000 -f s16le -` -> int16 peaks per 10 ms."""
    last = Waveform(array.array("h"), PEAKS_PER_SEC, src_path)
    for chunk in iter_peaks(src_path):
        last = Waveform(array.array("h", chunk.peaks), PEAKS_PER_SEC, src_path,
                        array.array("h", chunk.mins),
                        array.array("h", chunk.maxs))
    return last


def _write_sidecar(side: str, wf: Waveform, st: os.stat_result) -> None:
    """v2 keeps signed extremes so the drawing can use both sides of the
    midline; v1 (magnitudes) is still readable."""
    ver = 2 if (wf.mins is not None and wf.maxs is not None) else 1
    head = struct.pack(HEADER_FMT, MAGIC, ver, SAMPLE_RATE, wf.peaks_per_sec,
                       len(wf.peaks), st.st_size, int(st.st_mtime))
    tmp = side + ".part"
    with open(tmp, "wb") as f:
        f.write(head)
        if ver == 2:
            f.write(wf.mins.tobytes())
            f.write(wf.maxs.tobytes())
        else:
            f.write(wf.peaks.tobytes())
    os.replace(tmp, side)
