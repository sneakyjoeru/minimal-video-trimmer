"""Child processes without console windows on Windows.

The packaged build is `console=False` (a windowed app), so every ffmpeg /
ffprobe child that Windows starts gets a fresh console window that flashes
black — the owner saw five before the file dialog (GPU detection) and more on
every scrub. `CREATE_NO_WINDOW` suppresses the console while keeping the pipes
working. On POSIX this module is a thin pass-through.

Rule: app code spawns children through here, never `subprocess` directly
(enforced by tests/test_subproc.py).
"""
from __future__ import annotations

import os
import subprocess

# 0x08000000, defined in subprocess since 3.7 for Windows only
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _flags() -> int:
    """creationflags for a child that must never show a console window."""
    return _CREATE_NO_WINDOW if os.name == "nt" else 0


def _with_flags(kw: dict) -> dict:
    flags = kw.pop("creationflags", 0) | _flags()
    if flags:
        kw["creationflags"] = flags
    return kw


def run(args, **kw):
    """subprocess.run with no console window on Windows."""
    return subprocess.run(args, **_with_flags(kw))


def popen(args, **kw):
    """subprocess.Popen with no console window on Windows."""
    return subprocess.Popen(args, **_with_flags(kw))
