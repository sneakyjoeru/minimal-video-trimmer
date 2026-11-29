"""Finalize: trim + concat into <name>.trim.<ext> with ALL streams (PLAN §5).

Default pass is a **stream copy**: every kept range is cut with `-c copy`
(no re-encode at all — codec, resolution, fps, bitrate and every audio track
stay exactly as in the source), the parts are joined with the concat demuxer
`-c copy`, and the result is moved into place atomically. A whole-file trim is
a plain file copy.

Trade-off of `-c copy`: cuts land on the nearest preceding keyframe (video can
only start decoding there), and the last partial GOP of a range is dropped —
the output is keyframe-accurate, never re-encoded (owner requirement
2026-11-29: "ensure no reencoding is done, final video must match originals
parameters").

The filter/encoder path (`build_filter_graph` + `build_command`) remains as the
fallback for sources ffmpeg refuses to stream-copy, and is what the GPU
selector feeds.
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


def build_copy_list(src: str, kept: list[tuple[int, int]], fps: Fraction,
                    path: str) -> str:
    """ffmpeg concat list with inpoint/outpoint per kept range.

    This is the lossless-cut recipe: one ffmpeg run, `-c copy`, cut points
    snapped to the nearest preceding keyframe, no encoder involved at all
    (owner requirement 2026-11-29).
    """
    escaped = src.replace("'", "'\\''")
    with open(path, "w", encoding="utf-8") as f:
        for s, e in kept:
            f.write(f"file '{escaped}'\n")
            f.write(f"inpoint {float(Fraction(s) / fps):.6f}\n")
            f.write(f"outpoint {float(Fraction(e) / fps):.6f}\n")
    return path


def build_copy_command(list_file: str, out: str) -> list[str]:
    """Stream-copy concat: every stream, no re-encode, parameters untouched."""
    return [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", list_file,
            "-map", "0", "-c", "copy",
            "-progress", "pipe:1", "-nostats",
            "-f", _muxer_format(out), out]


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


def _run_child(argv: list[str], err_path: str,
               cancel: callable | None = None,
               on_ms: callable | None = None) -> int:
    """Run one ffmpeg child; stderr -> file (an undrained PIPE deadlocks ffmpeg,
    learned on n150w 2026-11-27), stdout carries -progress (parsed on a
    reader thread), and the caller's Qt event loop keeps running."""
    errf = open(err_path, "w+b")
    p = subproc.popen(argv, stdout=subprocess.PIPE, stderr=errf)
    last = {"ms": 0}

    def _pump():
        try:
            for line in p.stdout:
                s = line.decode(errors="replace").strip()
                if s.startswith("out_time_ms="):
                    try:
                        last["ms"] = max(last["ms"], int(s.split("=")[1]) // 1000)
                    except ValueError:
                        pass
        except (OSError, ValueError):
            pass

    if p.stdout is not None:
        threading.Thread(target=_pump, daemon=True).start()
    try:
        while p.poll() is None:
            if cancel and cancel():
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                raise FinalizeError("cancelled")
            if on_ms:
                on_ms(last["ms"])
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
            time.sleep(0.05)
    finally:
        errf.close()
        if p.stdout is not None:
            try:
                p.stdout.close()
            except OSError:
                pass
    return p.returncode


def _err_text(err_path: str) -> str:
    try:
        with open(err_path, "rb") as f:
            return f.read()[-400:].decode(errors="replace")
    except OSError:
        return ""


def finalize(src: str, info: MediaInfo, kept: list[tuple[int, int]],
             encoder: str = "libx264", gpu_index: int | None = None,
             cancel: callable | None = None,
             progress: callable | None = None) -> str:
    """Trim + concatenate WITHOUT re-encoding, atomically.

    Default: one stream-copy ffmpeg run over a concat list (inpoint/outpoint
    per kept range). A whole-file trim is a plain file copy. The filtered
    encoder pass is only a fallback for sources ffmpeg refuses to copy.
    """
    import shutil
    import tempfile

    if not kept:
        raise FinalizeError("nothing to keep — all regions deleted")
    out = trim_output_path(src)
    tmp = out + ".part"
    total_frames = sum(e - s for s, e in kept) or 1
    total_ms = int(total_frames * 1000 / float(info.fps)) or 1

    # 1) nothing cut away -> byte-identical copy (identical parameters)
    if kept == [(0, info.duration_frames)]:
        if progress:
            progress(total_frames, total_frames)
        shutil.copyfile(src, tmp)
        os.replace(tmp, out)
        return out

    def _on_ms(ms: int):
        if progress:
            done = min(total_frames, int(ms * float(info.fps) / 1000))
            progress(done, total_frames)

    # 2) lossless cut: concat list + `-c copy`
    tmp_dir = tempfile.mkdtemp(prefix="vt-finalize-")
    err_log = os.path.join(tmp_dir, "copy.stderr")
    copy_ok = False
    try:
        lst = build_copy_list(src, kept, info.fps,
                              os.path.join(tmp_dir, "list.txt"))
        rc = _run_child(build_copy_command(lst, tmp), err_log, cancel, _on_ms)
        if rc == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, out)
            if progress:
                progress(total_frames, total_frames)
            copy_ok = True
            return out
        copy_err = _err_text(err_log)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if copy_ok:
        return out

    # 3) fallback: filtered re-encode (only when the source cannot be copied)
    argv = build_command(src, info, kept, tmp, encoder, gpu_index)
    err_log = tmp + ".stderr"
    rc = _run_child(argv, err_log, cancel)
    if rc != 0:
        why = _err_text(err_log)
        os.path.exists(tmp) and os.unlink(tmp)
        os.path.exists(err_log) and os.unlink(err_log)
        raise FinalizeError(
            f"stream copy failed ({copy_err[-200:]}); re-encode also failed: {why}")
    os.path.exists(err_log) and os.unlink(err_log)
    if progress:
        progress(total_frames, total_frames)
    os.replace(tmp, out)
    return out
