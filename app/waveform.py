"""Waveform peaks: ffmpeg PCM extract -> 10 ms max-abs peaks -> `.vwv` sidecar.

PLAN §3: extract once per source, cache peaks in a sidecar next to the source
(fallback ~/.cache), invalidate on source size/mtime change. Zoom/pan redraws
from the same peak array (no re-extract). Peaks are int16 max-abs per 10 ms.
"""
from __future__ import annotations

import array
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time

from . import subproc
from dataclasses import dataclass, field

from .probe import _resolve

MAGIC = b"VWV1"
HEADER_FMT = "<4sIIIIqq"          # 24 bytes: magic,ver,srate,peaks_sec,count,size,mtime
HEADER_SIZE = struct.calcsize(HEADER_FMT)
SAMPLE_RATE = 8000                # PLAN §3: -ar 8000
PEAKS_PER_SEC = 100               # one peak per 10 ms (800 samples)
WINDOW = SAMPLE_RATE // PEAKS_PER_SEC
MAX_MIX_TRACKS = 6                # peaks consider at most six tracks (owner
                                  # 2026-12-11: "peaks rendered to up to 6")


# Set while the preview plays: decoding the waveform at full speed takes the
# disk and the interpreter away from the picture (33 instead of 58 pictures/s
# on a 57 GB recording). The peaks then arrive slower, but keep arriving.
PLAYING = threading.Event()
PLAYING_PAUSE_S = 0.1              # per 2 s of audio and track, while playing


def _peak_mag(a: int, b: int) -> int:
    """max(|a|, |b|) clamped to int16.

    abs(-32768) == 32768 does NOT fit in array 'h' (max 32767): one
    full-scale negative sample killed the decode worker mid-stream and froze
    the waveform at whatever had streamed so far (owner report 2026-12-12:
    real 4-track OBS replay on macOS, flat tail after ~40%)."""
    v = abs(a)
    w = abs(b)
    if v < w:
        v = w
    return 32767 if v > 32767 else v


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
class TrackWave:
    """One audio track's peaks: the timeline draws up to six of these at once
    (owner 2026-12-11: "forms for up to 6 track simultaneously")."""
    name: str
    peaks: array.array            # int16 max-abs per 10 ms
    mins: array.array             # signed low extreme per window
    maxs: array.array             # signed high extreme per window


@dataclass(frozen=True)
class Waveform:
    peaks: array.array            # int16 max-abs per 10 ms (compat/zoom math)
    peaks_per_sec: int = PEAKS_PER_SEC
    path: str = ""                # source file (UI/playback/finalize need it)
    # signed extremes per window: the paint needs BOTH sides of the midline
    # (owner 2026-11-29: "show peaks above and below, not just above")
    mins: array.array | None = None
    maxs: array.array | None = None
    # per-track envelopes, loudest track first in file order (empty for
    # single-track sources: the widget then draws one lane, as before)
    tracks: tuple[TrackWave, ...] = ()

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


_CACHE_DIR: str | None = None
WAVE_CACHE_MAX_MB = 256         # total size kept on disk for saved peaks


def session_wave_dir() -> str:
    """Folder for the saved peaks: a per-user CACHE that survives restarts.

    Nothing is ever written next to the user's videos (owner 2026-11-29: "it
    trash[es] the workdir"). Saving it in the user's cache means a huge
    recording is analysed ONCE: the second launch reads the peaks instead of
    reading the whole file again (two minutes for a 57 GB recording). The
    cache is capped at WAVE_CACHE_MAX_MB and the oldest files go first.
    """
    global _CACHE_DIR
    if _CACHE_DIR is None:
        if sys.platform == "win32":
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            d = os.path.join(base, "minimal-video-trimmer", "waves")
        elif sys.platform == "darwin":
            d = os.path.expanduser("~/Library/Caches/minimal-video-trimmer/waves")
        else:
            base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
            d = os.path.join(base, "minimal-video-trimmer", "waves")
        os.makedirs(d, exist_ok=True)
        _CACHE_DIR = d
    return _CACHE_DIR


def _prune_cache(keep: str, max_mb: float = WAVE_CACHE_MAX_MB) -> None:
    """Remove the oldest saved peaks when the cache is over its size cap."""
    d = _CACHE_DIR
    if not d:
        return
    try:
        files, total = [], 0
        for name in os.listdir(d):
            if not name.endswith(".vwv"):
                continue
            path = os.path.join(d, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, path))
            total += st.st_size
        limit = max_mb * 1e6
        if total <= limit:
            return
        for _mtime, size, path in sorted(files):
            if total <= limit:
                break
            if os.path.normcase(path) == os.path.normcase(keep):
                continue
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass
    except OSError:
        pass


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
                if (magic == MAGIC and ver in (1, 2, 3, 4) and srate == SAMPLE_RATE
                        and pps == PEAKS_PER_SEC and size == st.st_size
                        and int(mtime) == int(st.st_mtime)):
                    if ver == 4:
                        (tcount,) = struct.unpack("<I", f.read(4))
                        tracks = []
                        for _ in range(tcount):
                            (cnt,) = struct.unpack("<q", f.read(8))
                            mn = array.array("h"); mn.frombytes(f.read(cnt * 2))
                            mx = array.array("h"); mx.frombytes(f.read(cnt * 2))
                            pk = array.array("h"); pk.frombytes(f.read(cnt * 2))
                            tracks.append(TrackWave("", pk, mn, mx))
                        (nlen,) = struct.unpack("<I", f.read(4))
                        names = json.loads(f.read(nlen) or b"[]")
                        for i, nm in enumerate(names):
                            if i < len(tracks):
                                t = tracks[i]
                                tracks[i] = TrackWave(nm, t.peaks, t.mins, t.maxs)
                        mn = array.array("h"); mn.frombytes(f.read(count * 2))
                        mx = array.array("h"); mx.frombytes(f.read(count * 2))
                        pk = array.array("h"); pk.frombytes(f.read(count * 2))
                        if (len(mn) != count or len(mx) != count
                                or len(pk) != count
                                or any(len(t.mins) != count for t in tracks)):
                            return None      # truncated file: decode again
                        return Waveform(pk, pps, "", mn, mx, tuple(tracks))
                    if ver == 3:
                        (tcount,) = struct.unpack("<I", f.read(4))
                        tracks = []
                        for _ in range(tcount):
                            (cnt,) = struct.unpack("<q", f.read(8))
                            mn = array.array("h")
                            mn.frombytes(f.read(cnt * 2))
                            mx = array.array("h")
                            mx.frombytes(f.read(cnt * 2))
                            pk = array.array("h", (_peak_mag(a, b)
                                                   for a, b in zip(mn, mx)))
                            tracks.append(TrackWave("", pk, mn, mx))
                        (nlen,) = struct.unpack("<I", f.read(4))
                        names = json.loads(f.read(nlen) or b"[]")
                        for i, nm in enumerate(names):
                            if i < len(tracks):
                                t = tracks[i]
                                tracks[i] = TrackWave(nm, t.peaks, t.mins, t.maxs)
                        mn, mx = _mix(tracks)
                        pk = array.array("h", (_peak_mag(a, b)
                                               for a, b in zip(mn, mx)))
                        return Waveform(pk, pps, "", mn, mx, tuple(tracks))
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
                        cached.mins, cached.maxs, cached.tracks)
    wf = extract_peaks(src_path)
    _write_sidecar(side, wf, st)
    _prune_cache(side)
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





def _track_names(src_path: str) -> list[str]:
    """Stream titles from the container tags ("Desktop", "Game", … in an OBS
    replay); empty titles fall back to their position."""
    try:
        p = subproc.run([_resolve("ffprobe"), "-v", "error", "-select_streams",
                         "a", "-show_entries", "stream_tags=title",
                         "-of", "json", "-i", src_path],
                        capture_output=True, text=True)
        streams = json.loads(p.stdout).get("streams", [])
        out = []
        for n, s in enumerate(streams):
            t = str((s.get("tags") or {}).get("title") or "").strip()
            out.append(t or f"Track {n + 1}")
        return out
    except (OSError, ValueError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return []


def _read_track(ffmpeg: str, src: str, idx: int, mins: array.array,
                maxs: array.array, lock: threading.Lock,
                done: threading.Event) -> None:
    """One ffmpeg child decoding ONE audio track to mono 8 kHz int16."""
    p = subproc.popen(
        [ffmpeg, "-nostdin", "-v", "error", "-i", src,
         "-map", f"0:a:{idx}", "-ac", "1", "-ar", str(SAMPLE_RATE),
         "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    pending = b""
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
            loc, hix = [], []
            for i in range(len(samples) // WINDOW):
                chunk = samples[i * WINDOW:(i + 1) * WINDOW]
                if not chunk:
                    lo = hi = 0
                else:
                    lo, hi = min(chunk), max(chunk)
                loc.append(lo)
                hix.append(hi)
            with lock:
                mins.extend(loc)
                maxs.extend(hix)
            if PLAYING.is_set():
                time.sleep(PLAYING_PAUSE_S)
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
        p.wait()
        done.set()


def _mix(tracks: list[TrackWave]) -> tuple[array.array, array.array]:
    """Loudest-track envelope across all tracks (the compat single field)."""
    n = max((len(t.mins) for t in tracks), default=0)
    mins = array.array("h")
    maxs = array.array("h")
    for i in range(n):
        hi, lo = -32768, 32767
        for t in tracks:
            if i < len(t.maxs):
                if t.maxs[i] > hi:
                    hi = t.maxs[i]
                if t.mins[i] < lo:
                    lo = t.mins[i]
        if hi < lo:
            hi = lo = 0
        mins.append(lo)
        maxs.append(hi)
    return mins, maxs


class _MinMax:
    """Streaming snapshot: max-abs plus the signed extremes of each window,
    and the per-track envelopes decoded so far."""

    def __init__(self, peaks, mins, maxs, tracks=()):
        self.peaks, self.mins, self.maxs = peaks, mins, maxs
        self.tracks = list(tracks)


def iter_peaks(src_path: str):
    """Stream peaks WHILE ffmpeg decodes: yields growing snapshots.

    Every audio track gets its own ffmpeg child (up to MAX_MIX_TRACKS, run in
    parallel) so the timeline can draw one lane per track (owner 2026-12-11);
    the compat fields carry the loudest-track envelope. A big source on a
    network share can take a minute to demux; streaming lets the UI draw the
    waveform from the first second instead of showing nothing until the file
    has been read end to end (owner report 2026-11-28).
    """
    ffmpeg = _resolve("ffmpeg")
    count = min(_audio_count(src_path), MAX_MIX_TRACKS)
    if count <= 0:
        return
    names = _track_names(src_path)
    mins_l = [array.array("h") for _ in range(count)]
    maxs_l = [array.array("h") for _ in range(count)]
    locks = [threading.Lock() for _ in range(count)]
    dones = [threading.Event() for _ in range(count)]
    threads = []
    for k in range(count):
        t = threading.Thread(target=_read_track,
                             args=(ffmpeg, src_path, k, mins_l[k], maxs_l[k],
                                   locks[k], dones[k]), daemon=True)
        threads.append(t)
        t.start()

    # Snapshots are INCREMENTAL: only the windows decoded since the previous one
    # go through Python. Rebuilding everything each time made the cost grow
    # with the square of the length and starved the decoders of the GIL (327 s
    # instead of about one disk pass on a 3.5 h six-track recording).
    peaks_l = [array.array("h") for _ in range(count)]
    mix_mn, mix_mx, mix_pk = (array.array("h") for _ in range(3))

    def snapshot() -> _MinMax:
        tracks = []
        for k in range(count):
            with locks[k]:
                mn = array.array("h", mins_l[k])
                mx = array.array("h", maxs_l[k])
            start = len(peaks_l[k])
            for i in range(start, len(mn)):
                lo, hi = mn[i], mx[i]
                peaks_l[k].append(_peak_mag(lo, hi))
                if i < len(mix_mn):
                    if lo < mix_mn[i]:
                        mix_mn[i] = lo
                    if hi > mix_mx[i]:
                        mix_mx[i] = hi
                    mix_pk[i] = _peak_mag(mix_mn[i], mix_mx[i])
                else:
                    mix_mn.append(lo)
                    mix_mx.append(hi)
                    mix_pk.append(_peak_mag(lo, hi))
            tracks.append(TrackWave(
                names[k] if k < len(names) else f"Track {k + 1}",
                array.array("h", peaks_l[k]), mn, mx))
        return _MinMax(array.array("h", mix_pk), array.array("h", mix_mn),
                       array.array("h", mix_mx), tracks)

    while not all(d.is_set() for d in dones):
        yield snapshot()
        # every snapshot repaints the whole timeline: redraw less often as the
        # recording gets longer (50 ms at the start, 2 s from ~3 h on)
        # and every 5 s while the preview plays (each redraw holds up the
        # picture for 50-170 ms on a wide window)
        shown = time.monotonic()
        pause = min(2.0, 0.05 + len(mix_pk) / 600_000)
        while (time.monotonic() - shown < (5.0 if PLAYING.is_set() else pause)
               and not all(d.is_set() for d in dones)):
            time.sleep(0.05)
    snap = snapshot()
    if sum(len(t.mins) for t in snap.tracks) == 0:
        # every parallel child came back empty: one single-process retry with
        # the stderr kept, so a machine where the children fail silently still
        # shows a waveform (owner report 2026-12-12: mac run, no peaks at all)
        snap = _fallback_peaks(ffmpeg, src_path, names)
    yield snap


def _fallback_peaks(ffmpeg: str, src: str, names: list[str]) -> _MinMax:
    """Single-process retry decoding track 0 to mono 8 kHz int16."""
    errf = tempfile.TemporaryFile()
    p = subproc.popen([ffmpeg, "-nostdin", "-v", "error", "-i", src,
                       "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
                       "-f", "s16le", "-"],
                      stdout=subprocess.PIPE, stderr=errf)
    pending = b""
    mins, maxs = array.array("h"), array.array("h")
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
                lo, hi = (min(chunk), max(chunk)) if chunk else (0, 0)
                mins.append(lo)
                maxs.append(hi)
    finally:
        rc = p.wait()
        p.stdout.close()
        errf.seek(0)
        err = errf.read().decode(errors="replace").strip()[-400:]
        errf.close()
    if not mins:
        raise RuntimeError(
            f"waveform: ffmpeg decoded no audio from the source (rc={rc}): "
            f"{err or 'no stderr'}")
    tw = TrackWave(names[0] if names else "Track 1",
                   array.array("h", (_peak_mag(a, b)
                                     for a, b in zip(mins, maxs))), mins, maxs)
    mn, mx = _mix([tw])
    pk = array.array("h", (_peak_mag(a, b) for a, b in zip(mn, mx)))
    return _MinMax(pk, mn, mx, (tw,))


def extract_peaks(src_path: str) -> Waveform:
    """Per-track peaks in parallel ffmpeg children -> Waveform with lanes."""
    last = Waveform(array.array("h"), PEAKS_PER_SEC, src_path)
    for chunk in iter_peaks(src_path):
        last = Waveform(array.array("h", chunk.peaks), PEAKS_PER_SEC, src_path,
                        array.array("h", chunk.mins),
                        array.array("h", chunk.maxs),
                        tuple(chunk.tracks))
    return last


def iter_waveform(src_path: str):
    """Yield progressively complete Waveforms: a cache hit yields once, else
    streamed snapshots plus the sidecar write at the end."""
    side = sidecar_path(src_path)
    st = os.stat(src_path)
    cached = _read_sidecar(side, st)
    if cached is not None:
        # the sidecar has no path: attach it for the caller
        yield Waveform(cached.peaks, cached.peaks_per_sec, src_path,
                       cached.mins, cached.maxs, cached.tracks)
        return
    last = None
    for chunk in iter_peaks(src_path):
        last = chunk
        yield Waveform(array.array("h", chunk.peaks), PEAKS_PER_SEC, src_path,
                       array.array("h", chunk.mins), array.array("h", chunk.maxs),
                       tuple(chunk.tracks))
    if last is None:
        last = _MinMax(array.array("h"), array.array("h"), array.array("h"))
    wf = Waveform(array.array("h", last.peaks), PEAKS_PER_SEC, src_path,
                  array.array("h", last.mins), array.array("h", last.maxs),
                  tuple(last.tracks))
    try:
        _write_sidecar(side, wf, st)
        _prune_cache(side)
    except OSError:
        pass
    yield wf


def _write_sidecar(side: str, wf: Waveform, st: os.stat_result) -> None:
    """v4 stores every track's signed extremes AND peaks plus the mix, so a
    cached load is a few byte copies; v3 (extremes only, peaks recomputed),
    v2 (single mix) and v1 (magnitudes) are still readable."""
    tracks = list(wf.tracks)
    full = wf.mins is not None and wf.maxs is not None
    ver = 4 if tracks and full else (3 if tracks else (2 if full else 1))
    head = struct.pack(HEADER_FMT, MAGIC, ver, SAMPLE_RATE, wf.peaks_per_sec,
                       len(wf.peaks), st.st_size, int(st.st_mtime))
    tmp = side + ".part"
    with open(tmp, "wb") as f:
        f.write(head)
        if ver == 4:
            f.write(struct.pack("<I", len(tracks)))
            for t in tracks:
                f.write(struct.pack("<q", len(t.mins)))
                f.write(t.mins.tobytes())
                f.write(t.maxs.tobytes())
                f.write(t.peaks.tobytes())
            names = json.dumps([t.name for t in tracks]).encode("utf-8")
            f.write(struct.pack("<I", len(names)))
            f.write(names)
            f.write(wf.mins.tobytes())
            f.write(wf.maxs.tobytes())
            f.write(wf.peaks.tobytes())
        elif ver == 3:
            f.write(struct.pack("<I", len(tracks)))
            for t in tracks:
                f.write(struct.pack("<q", len(t.mins)))
                f.write(t.mins.tobytes())
                f.write(t.maxs.tobytes())
            names = json.dumps([t.name for t in tracks]).encode("utf-8")
            f.write(struct.pack("<I", len(names)))
            f.write(names)
        elif ver == 2:
            f.write(wf.mins.tobytes())
            f.write(wf.maxs.tobytes())
        else:
            f.write(wf.peaks.tobytes())
    os.replace(tmp, side)
