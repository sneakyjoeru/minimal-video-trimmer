"""The shipped version must match the changelog headline (1.0.35 claimed to be
1.0.34 and offered an upgrade to itself — owner report 2026-12-01)."""
import pathlib
import re

from app.version import VERSION


def test_version_matches_the_newest_changelog_entry():
    text = pathlib.Path("CHANGELOG.md").read_text(encoding="utf-8")
    newest = re.search(r"## v(\d+\.\d+\.\d+)", text).group(1)
    assert VERSION == newest, f"VERSION={VERSION} but changelog says {newest}"
