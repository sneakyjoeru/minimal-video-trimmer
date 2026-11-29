"""Crash reporting for a windowed build (no console to read tracebacks from).

Two field reports in a row ended with "it crashed" and no text to work from
(2026-11-28). Everything that can raise in a Qt slot now lands in
`video-trimmer-error.log` next to the app, and an unhandled exception in a
slot no longer takes the process down.
"""
from __future__ import annotations

import os
import sys
import time
import traceback

_LOG_NAME = "video-trimmer-error.log"


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def log_path() -> str:
    return os.path.join(app_dir(), _LOG_NAME)


def record(message: str) -> None:
    """Append a timestamped block to the log; never raise."""
    try:
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(f"\n----- {time.strftime('%Y-%m-%d %H:%M:%S')} -----\n")
            f.write(message.rstrip() + "\n")
    except OSError:
        pass


def record_exception(where: str, exc: BaseException) -> str:
    text = (f"{where}: {type(exc).__name__}: {exc}\n"
            + "".join(traceback.format_exception(type(exc), exc,
                                                exc.__traceback__)))
    record(text)
    print(text, file=sys.stderr)
    return text


def install_excepthook() -> None:
    """Unhandled exceptions (Qt slots included) go to the log instead of a
    silent abort; the original hook still runs."""
    previous = sys.excepthook

    def hook(exc_type, exc, tb):
        try:
            record("".join(traceback.format_exception(exc_type, exc, tb)))
        except Exception:            # noqa: BLE001 - never fail while failing
            pass
        try:
            previous(exc_type, exc, tb)
        except Exception:            # noqa: BLE001
            pass

    sys.excepthook = hook
