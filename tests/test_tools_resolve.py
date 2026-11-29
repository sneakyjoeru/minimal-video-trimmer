"""ffmpeg/ffprobe discovery — regression tests for the 2026-11-27 field bug:
on SneakyPC ffmpeg IS in PATH, yet the double-clicked app reported it missing
(stale-Explorer PATH). The resolver now also looks in the app's own folder and
the standard install dirs, and `--checktools` reports what it sees."""
import os
import stat

import pytest

from app import main as entry
from app import probe


def _fake_tool(directory, name):
    p = os.path.join(str(directory), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    return p


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """No PATH entries, no dev dirs, no well-known dirs — only tmp_path."""
    empty = tmp_path / "path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(probe, "_DEV_TOOLS_DIRS", [])
    monkeypatch.setattr(probe, "_well_known_dirs", lambda: [])
    monkeypatch.setattr(probe, "_app_dir", lambda: str(empty))
    return empty


def test_resolve_prefers_path(monkeypatch, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    ff = _fake_tool(bindir, "ffmpeg")
    monkeypatch.setenv("PATH", str(bindir))
    assert probe._resolve("ffmpeg") == ff


def test_resolve_finds_tool_next_to_the_app(isolated):
    """A binary dropped beside video-trimmer.exe must be found even when PATH
    does not contain it (the field bug: stale Explorer PATH)."""
    ff = _fake_tool(isolated, "ffmpeg")
    _fake_tool(isolated, "ffprobe")
    assert probe._resolve("ffmpeg") == ff
    assert probe._resolve("ffprobe").endswith("ffprobe")


def test_resolve_uses_dev_tools_dir(monkeypatch, tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    _fake_tool(tools, "ffmpeg-static")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(probe, "_DEV_TOOLS_DIRS", [str(tools)])
    monkeypatch.setattr(probe, "_well_known_dirs", lambda: [])
    assert probe._resolve("ffmpeg") == os.path.join(str(tools), "ffmpeg-static")


def test_resolve_raises_with_diagnostics(isolated):
    with pytest.raises(FileNotFoundError) as exc:
        probe._resolve("ffmpeg")
    assert "--checktools" in str(exc.value)


def test_tool_dirs_starts_with_path_and_dedupes(monkeypatch, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join([str(a), str(b), str(a)]))
    monkeypatch.setattr(probe, "_DEV_TOOLS_DIRS", [str(a), str(b)])
    monkeypatch.setattr(probe, "_well_known_dirs", lambda: [])
    monkeypatch.setattr(probe, "_app_dir", lambda: str(a))
    dirs = probe._tool_dirs()
    assert dirs[0] == str(a) and dirs[1] == str(b)
    assert len({os.path.normcase(os.path.abspath(d)) for d in dirs}) == len(dirs)


def test_registry_path_dirs_windows(monkeypatch, tmp_path):
    """The registry entry is what a stale Explorer PATH never shows — the
    Windows branch must add those dirs even when os.environ['PATH'] lacks them."""
    import sys as _sys
    import types

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    fake = types.SimpleNamespace(
        HKEY_LOCAL_MACHINE="HKLM",
        HKEY_CURRENT_USER="HKCU",
        OpenKey=lambda root, sub: _Key(),
        QueryValueEx=lambda key, name: (str(tmp_path), 2),
    )
    monkeypatch.setitem(_sys.modules, "winreg", fake)
    monkeypatch.setattr(probe.os, "name", "nt")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(probe, "_well_known_dirs", lambda: [])
    monkeypatch.setattr(probe, "_DEV_TOOLS_DIRS", [])
    monkeypatch.setattr(probe, "_app_dir", lambda: str(tmp_path / "app"))
    dirs = probe._tool_dirs()
    assert str(tmp_path) in dirs
    assert probe._registry_path_dirs() == [str(tmp_path), str(tmp_path)]


def test_checktools_exit_codes(isolated, capsys):
    assert entry.main(["--checktools"]) == 4          # nothing found
    out = capsys.readouterr().out
    assert "MISSING" in out and "searched" in out
    _fake_tool(isolated, "ffmpeg")
    _fake_tool(isolated, "ffprobe")
    assert entry.main(["--checktools"]) == 0
    assert os.path.isfile(os.path.join(str(isolated), "video-trimmer-tools.txt"))


def test_well_known_dirs_cover_finder_launch(monkeypatch):
    """A Finder-launched .app inherits a minimal PATH: Homebrew's
    /opt/homebrew/bin must be searched explicitly (mac field case)."""
    monkeypatch.setattr(probe.os, "name", "posix")
    dirs = probe._well_known_dirs()
    assert "/opt/homebrew/bin" in dirs
    assert "/usr/local/bin" in dirs
