import pytest

from app.timecode import format_timecode, parse_timecode


def test_format_uses_hours_minutes_seconds_millis():
    assert format_timecode(0) == "0:00:00.000"
    assert format_timecode(83.25) == "0:01:23.250"
    assert format_timecode(3725.5) == "1:02:05.500"      # hours supported


def test_parse_accepts_pasted_and_short_forms():
    assert parse_timecode("0:01:23.250") == pytest.approx(83.25)
    assert parse_timecode("1:02:05.5") == pytest.approx(3725.5)
    assert parse_timecode("01:23") == pytest.approx(83.0)         # mm:ss
    assert parse_timecode("83.25") == pytest.approx(83.25)        # seconds
    assert parse_timecode("0:01:23,250") == pytest.approx(83.25)  # comma
    assert parse_timecode("") is None
    assert parse_timecode("abc") is None
    assert parse_timecode("1:75") is None


def test_round_trip():
    for t in (0.0, 12.345, 59.999, 3600.001, 7384.567):
        assert parse_timecode(format_timecode(t)) == pytest.approx(t, abs=0.002)
