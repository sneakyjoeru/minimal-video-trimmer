"""Keyframe times for Up/Down arrow stepping (owner 2026-11-29).

One ffprobe pass per file lists the video keyframe timestamps; the caller
keeps the list and steps through it. Errors/absent ffprobe -> empty list
(arrows then do nothing instead of killing the app).
"""
from __future__ import annotations

from . import subproc
from .probe import _resolve


def load_keyframe_seconds(path: str) -> list[float]:
    ffprobe = _resolve("ffprobe")
    try:
        p = subproc.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-skip_frame", "nokey", "-show_entries", "frame=pts_time",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=300)
    except (OSError, RuntimeError, TimeoutError):
        return []
    if p.returncode != 0:
        return []
    out: list[float] = []
    for line in p.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(float(line))
        except ValueError:
            continue
    return sorted(set(out))
