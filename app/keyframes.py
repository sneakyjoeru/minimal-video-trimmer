"""Keyframe times for Up/Down arrow stepping (owner 2026-11-29).

One ffprobe pass per file lists the video keyframe timestamps; the caller
keeps the list and steps through it. Errors/absent ffprobe -> empty list
(arrows then do nothing instead of killing the app).
"""
from __future__ import annotations

import subprocess

from . import subproc
from .probe import _resolve


def iter_keyframe_seconds(path: str):
    """Yield keyframe timestamps AS ffprobe finds them.

    The old version waited for the whole file to be scanned before any marker
    appeared (owner 2026-11-30: "takes quite a while before they're rendered").
    Streaming lets the purple cut markers fill in progressively.
    """
    ffprobe = _resolve("ffprobe")
    try:
        p = subproc.popen(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-skip_frame", "nokey", "-show_entries", "frame=pts_time",
             "-of", "csv=p=0", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            low_priority=True)
    except OSError:
        return
    try:
        for raw in p.stdout:
            text = raw.decode(errors="replace").strip()
            if not text:
                continue
            try:
                yield float(text.split(",")[0])
            except ValueError:
                continue
    finally:
        try:
            p.stdout.close()
            p.wait(timeout=5)
        except Exception:                      # noqa: BLE001
            pass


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
