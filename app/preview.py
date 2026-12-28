"""Frame preview: scrub one frame, playback frame pipe (PLAN §2).

Scrub seek — MEASURED frame-exact recipe (2026-11-27, proved against the
trim-filter reference on the live ffmpeg): input-side `-ss <frame_time>`
BEFORE `-i` + `trim=start_frame=0:end_frame=1` after it, with `-map 0:v`.
ffmpeg rewrites timestamps after an input seek, so the first frame after the
seek IS frame N exactly (input seek lands at the frame whose pts is the
requested time, not a keyframe guess). Output-side -ss and the framemd5
muxer both failed this proof (framemd5 hashes PRE-filter frames; output -ss
interacts with -copyts unpredictably) — the pixel md5 of the rawvideo output
vs the trim reference is the contract.

Play: one long-lived process per kept segment streaming rawvideo rgb24.
Time->frame is exact (PLAN §4): the scrub time is frame N's own timestamp.
"""
from __future__ import annotations

import hashlib
import subprocess

from . import subproc
from fractions import Fraction

from .probe import _resolve, hwaccel_args


def frame_seconds(frame: int, fps: Fraction) -> Fraction:
    return Fraction(frame) / fps


def _raw_frame(src_path: str, pre_input: list[str], filters: list[str],
               post: list[str], height: int) -> bytes:
    ffmpeg = _resolve("ffmpeg")
    p = subproc.run(
        [ffmpeg, "-nostdin", "-v", "error"] + pre_input + ["-i", src_path]
        + ["-map", "0:v"] + post
        + ["-vf", ",".join(filters + [f"scale=-2:{height}"]),
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg preview failed: {p.stderr[-300:].decode()}")
    return p.stdout


def scrub_png(src_path: str, frame: int, fps: Fraction, height: int = 360) -> bytes:
    """One frame of the source as PNG bytes (UI path)."""
    t = frame_seconds(frame, fps)
    ffmpeg = _resolve("ffmpeg")
    p = subproc.run(
        [ffmpeg, "-nostdin", "-v", "error"] + hwaccel_args(src_path) +
        ["-ss", str(float(t)), "-i", src_path,
         "-map", "0:v", "-vf", f"trim=start_frame=0:end_frame=1,scale=-2:{height}",
         "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg scrub failed: {p.stderr[-300:].decode()}")
    return p.stdout


def scrub_frame(src_path: str, frame: int, fps: Fraction,
                height: int = 480) -> str:
    """md5 of frame N's pixels via the fast input-seek path (test contract)."""
    t = frame_seconds(frame, fps)
    raw = _raw_frame(src_path, ["-ss", str(float(t))],
                     ["trim=start_frame=0:end_frame=1"], ["-frames:v", "1"], height)
    return hashlib.md5(raw).hexdigest()


def reference_frame(src_path: str, frame: int, fps: Fraction,
                    height: int = 480) -> str:
    """md5 of exactly frame N via the trim filter (decode-from-start reference)."""
    raw = _raw_frame(src_path, [],
                     [f"trim=start_frame={frame}:end_frame={frame + 1}"],
                     ["-frames:v", "1"], height)
    return hashlib.md5(raw).hexdigest()
