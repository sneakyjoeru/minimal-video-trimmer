"""Time codes for the playhead badge and the jump field (owner 2026-12-01).

One format everywhere, so copying from the badge pastes straight into the
field: ``H:MM:SS.mmm`` (hours are always allowed). Parsing is tolerant — it
also accepts ``MM:SS``, plain seconds and a comma as the decimal separator.
"""
from __future__ import annotations


def format_timecode(seconds: float) -> str:
    ms = int(round(max(0.0, float(seconds)) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}"


def parse_timecode(text: str) -> float | None:
    """``1:02:03.500`` / ``02:03.5`` / ``83.25`` -> seconds, else None."""
    if not text:
        return None
    t = text.strip().replace(",", ".").replace(" ", "")
    if not t:
        return None
    parts = t.split(":")
    if len(parts) > 3:
        return None
    try:
        values = [float(p) for p in parts]
    except ValueError:
        return None
    if any(v < 0 for v in values):
        return None
    total = 0.0
    for v in values:                     # hours:minutes:seconds -> seconds
        total = total * 60 + v
    if len(values) > 1 and any(v >= 60 for v in values[1:]):
        return None                      # 1:75 is a typo, not a time code
    return total
