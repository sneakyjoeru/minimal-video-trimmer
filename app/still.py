"""One-frame preview still (owner/tester 2026-11-30: audio started playing but
the preview stayed blank until the playback pipe delivered its first frame).

`extract_still()` decodes exactly one frame at a timestamp with an input seek,
so the picture appears immediately even when the seek lands deep in a large
file. It is deliberately independent of the playback pipe.
"""
from __future__ import annotations

import subprocess

from . import subproc
from .probe import _resolve, hwaccel_args


def extract_still(src: str, seconds: float, height: int = 480,
                  src_width: int = 0, src_height: int = 0) -> tuple[bytes, int, int]:
    """Return (rgb24 bytes, width, height) for the frame at `seconds`."""
    seconds = max(0.0, float(seconds))
    if src_width > 0 and src_height > 0:
        w = max(2, round(height * src_width / src_height / 2) * 2)
        size = ["-s", f"{w}x{height}"]
        ow, oh = w, height
    else:                                  # unknown aspect: let ffmpeg scale
        size = ["-vf", f"scale=-2:{height}"]
        ow, oh = 0, height
    argv = [_resolve("ffmpeg"), "-nostdin", "-v", "error"] + \
        hwaccel_args(src) + [
            "-ss", f"{seconds:.6f}", "-i", src,
            "-map", "0:v:0", "-frames:v", "1",
            *size, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subproc.run(argv, capture_output=True, timeout=30)
    if ow == 0:                            # derive the width from the frame size
        if oh <= 0 or not p.stdout:
            return b"", 0, 0
        ow = max(2, len(p.stdout) // (oh * 3))
    return p.stdout, ow, oh
