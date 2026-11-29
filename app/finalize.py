"""Finalize: trim + concat into <name>.trim.<ext> with ALL audio tracks (PLAN §5).

Preferred pass (always frame-exact): one filter_complex with per-kept-segment
`trim=start_frame:end_frame` on video and per-audio-track
`atrim=start_sample:end_sample`, each branch reset with PTS-STARTPTS before
concat, every output stream mapped explicitly. GPU encoder args come from
app.gpu (PLAN §6); audio is re-encoded AAC 256k (a copy through a filtered
concat is impossible).

Sample math (PLAN §4): start_sample = round(frame * sample_rate / fps)
(exact for integer fps/sample_rate pairs used by real media; drift < 1 sample).
"""
from __future__ import annotations

import os
import subprocess

from . import subproc
import threading
import time
from fractions import Fraction

from .gpu import encoder_args
from .probe import MediaInfo, _resolve

AUDIO_BITRATE = "256k"


def trim_output_path(src: str) -> str:
    """`<dir>/<name>.trim.<ext>` next to the source (owner requirement)."""
    d, base = os.path.split(src)
    stem, ext = (base, "")
    if "." in base:
        stem, _, ext = base.rpartition(".")
        ext = "." + ext
    return os.path.join(d, f"{stem}.trim{ext or '.mkv'}")


def audio_samples(frame: int, sample_rate: int, fps: Fraction) -> int:
    return round(Fraction(frame) * Fraction(sample_rate, 1) / fps)


def build_filter_graph(info: MediaInfo, kept: list[tuple[int, int]]) -> str:
    """filter_complex string: video chain + one atrim chain per audio track."""
    parts: list[str] = []
    # video
    vlabels = []
    for i, (s, e) in enumerate(kept):
        lbl = f"v{i}"
        parts.append(f"[0:v]trim=start_frame={s}:end_frame={e},"
                     f"setpts=PTS-STARTPTS[{lbl}]")
        vlabels.append(lbl)
    parts.append("".join(f"[{l}]" for l in vlabels) +
                 f"concat=n={len(kept)}:v=1:a=0[vout]")
    # audio: one chain per track, sample-exact cuts
    fps = info.fps
    for a, track in enumerate(info.audio_tracks):
        sr = track["sample_rate"] or 44100
        alabels = []
        for i, (s, e) in enumerate(kept):
            smp = audio_samples(s, sr, fps)
            smp_e = audio_samples(e, sr, fps)
            lbl = f"a{a}_{i}"
            parts.append(f"[0:a:{a}]atrim=start_sample={smp}:end_sample={smp_e},"
                         f"asetpts=PTS-STARTPTS[{lbl}]")
            alabels.append(lbl)
        parts.append("".join(f"[{l}]" for l in alabels) +
                     f"concat=n={len(kept)}:v=0:a=1[aout{a}]")
    return ";".join(parts)


def _muxer_format(out_path: str) -> str:
    """ffmpeg muxer format from the target extension (.part must not rely on
    extension probing — ffmpeg cannot sniff a non-standard suffix)."""
    base = out_path[:-5] if out_path.endswith(".part") else out_path
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return {"mkv": "matroska", "mp4": "mp4", "mov": "mov", "webm": "webm",
            "m4v": "mp4", "m4a": "mp4"}.get(ext, "matroska")


def build_command(src: str, info: MediaInfo, kept: list[tuple[int, int]],
                  out: str, encoder: str = "libx264",
                  gpu_index: int | None = None) -> list[str]:
    """Full ffmpeg argv for the preferred pass (progress-safe, -y, -nostdin)."""
    enc, enc_extra = encoder_args(encoder, gpu_index)
    argv = [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", src,
            "-filter_complex", build_filter_graph(info, kept),
            "-map", "[vout]"]
    for a in range(len(info.audio_tracks)):
        argv += ["-map", f"[aout{a}]"]
    argv += ["-c:v", enc, *enc_extra,
             "-c:a", "aac", "-b:a", AUDIO_BITRATE,
             "-progress", "pipe:1", "-nostats",
             "-f", _muxer_format(out), out]   # -f binds the OUTPUT file (.part)
    return argv


class FinalizeError(RuntimeError):
    pass


def finalize(src: str, info: MediaInfo, kept: list[tuple[int, int]],
             encoder: str = "libx264", gpu_index: int | None = None,
             cancel: callable | None = None,
             progress: callable | None = None) -> str:
    """Run the preferred pass to OUT.part then atomically replace the target."""
    if not kept:
        raise FinalizeError("nothing to keep — all regions deleted")
    out = trim_output_path(src)
    tmp = out + ".part"
    argv = build_command(src, info, kept, tmp, encoder, gpu_index)
    # PLAN §5: progress on pipe:1 (consumed), cancel KILLS the running encode
    # — poll the cancel callback while the process is alive, not after it.
    # stderr goes to a LOG FILE, not PIPE: nobody drains the pipe while we
    # poll, and a full OS pipe buffer deadlocks ffmpeg (hung n150w, 2026-11-27).
    err_log = tmp + ".stderr"
    errf = open(err_log, "w+b")
    total_kept = sum(e - s for s, e in kept)
    p = subproc.popen(argv, stdout=subprocess.PIPE, stderr=errf)

    # PLAN §5 "-progress pipe:1 progress parsed": a daemon reader thread
    # consumes the pipe (reading it from the poll loop would block; leaving
    # it unread re-creates the stderr pipe deadlock). Progress = source
    # frames ffmpeg has encoded, against the total kept frame count.
    last_frame = {"n": 0}

    def _pump():
        try:
            for line in p.stdout:
                s = line.decode(errors="replace").strip()
                if s.startswith("frame="):
                    last_frame["n"] = int(s.split("=")[1])
                    if progress:
                        progress(min(last_frame["n"], total_kept), total_kept)
        except (OSError, ValueError):
            pass
    if progress is not None:
        t = threading.Thread(target=_pump, daemon=True)
        t.start()
    while p.poll() is None:
        if cancel and cancel():
            p.terminate()
            p.wait(timeout=5)
            errf.close()
            os.path.exists(tmp) and os.unlink(tmp)
            os.path.exists(err_log) and os.unlink(err_log)
            raise FinalizeError("cancelled")
        # pump the CALLER'S Qt event loop while polling (review #11): a bare
        # sleep starves it — the GUI freezes and the progress QTimer never
        # fires. Offscreen/tests without a QApplication are unaffected.
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()
        time.sleep(0.1)
    errf.close()
    if cancel and cancel():
        os.path.exists(tmp) and os.unlink(tmp)
        raise FinalizeError("cancelled")
    if p.returncode != 0:
        why = open(err_log, "rb").read()[-400:].decode(errors="replace") \
            if os.path.exists(err_log) else ""
        os.path.exists(tmp) and os.unlink(tmp)
        os.path.exists(err_log) and os.unlink(err_log)
        raise FinalizeError(f"ffmpeg finalize failed: {why}")
    os.path.exists(err_log) and os.unlink(err_log)
    os.replace(tmp, out)
    return out
