"""Step 5 test (PLAN §7.5): frame accuracy — scrub frame N must equal the
trim-filter reference for frame N (decoded-pixel md5), proving the input-seek
scrub lands on the requested frame, not its neighbour."""
import pytest

from app.preview import reference_frame, scrub_frame

FIXTURE = "tests/fixtures/fixture_2a.mkv"
FPS = "25/1"


@pytest.fixture(scope="module")
def fps():
    from fractions import Fraction
    return Fraction(FPS)


@pytest.mark.parametrize("frame", [0, 100, 250, 499])
def test_scrub_is_frame_exact(fps, frame):
    got = scrub_frame(FIXTURE, frame, fps)
    ref = reference_frame(FIXTURE, frame, fps)
    assert got == ref, f"scrub frame {frame} is not frame-exact"


def test_adjacent_frames_differ(fps):
    # a comparison that always passes would also pass on the wrong frame
    assert scrub_frame(FIXTURE, 100, fps) != scrub_frame(FIXTURE, 101, fps)
    assert scrub_frame(FIXTURE, 100, fps) != scrub_frame(FIXTURE, 99, fps)
