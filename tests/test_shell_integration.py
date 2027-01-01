"""'Open with' registration (owner 2026-12-01): per-user, no admin rights."""
import os
import sys

import pytest

from app import shell_integration as si


def test_linux_desktop_entry_carries_exec_and_video_mimes(tmp_path):
    exe = "/opt/mvt/minimal-video-trimmer"
    assert si.register_linux(exe=exe, home=str(tmp_path))
    path = tmp_path / ".local/share/applications/minimal-video-trimmer.desktop"
    text = path.read_text()
    assert f'Exec="{exe}" %f' in text, "the file argument placeholder is missing"
    assert "video/mp4" in text and "video/x-matroska" in text
    assert os.access(path, os.X_OK)


@pytest.mark.skipif(sys.platform.startswith("win"),
                    reason="registration state lives in HKCU on Windows")
def test_registration_state_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(si.os.path, "expanduser", lambda p: str(tmp_path))
    assert not si.is_registered()
    si.register_linux(exe="/x/y/minimal-video-trimmer", home=str(tmp_path))
    assert si.is_registered()
