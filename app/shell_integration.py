"""Register the app for "Open with" (owner 2026-12-01).

Per-user only, no admin rights: a HKCU `Applications\\…\\shell\\open\\command`
entry plus `OpenWithProgids` on Windows, a `~/.local/share/applications`
desktop entry + `xdg-mime default` on Linux. macOS gets this from the bundle's
CFBundleDocumentTypes (see video-trimmer_mac.spec).
"""
from __future__ import annotations

import os
import shutil
from . import subproc
import sys

EXE = "minimal-video-trimmer.exe" if os.name == "nt" else "minimal-video-trimmer"
VIDEO_EXT = ("mp4", "mkv", "webm", "mov", "avi", "m4v", "ts", "mts", "flv", "wmv")


def _app_exe() -> str:
    from .probe import _app_dir
    return os.path.join(_app_dir(), EXE)


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


# --- Windows ---------------------------------------------------------------
def register_windows(exe: str | None = None) -> bool:
    exe = exe or _app_exe()
    if not os.path.isfile(exe):
        return False
    import winreg
    classes = r"Software\Classes"
    app = f"Applications\\{EXE}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{classes}\{app}\shell\open\command") as k:
        winreg.SetValueEx(k, None, 0, winreg.REG_SZ, f'"{exe}" "%1"')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{classes}\{app}\DefaultIcon") as k:
        winreg.SetValueEx(k, None, 0, winreg.REG_SZ, f'"{exe}",0')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{classes}\{app}\SupportedTypes") as k:
        for ext in VIDEO_EXT:
            winreg.SetValueEx(k, "." + ext, 0, winreg.REG_SZ, "")
    for ext in VIDEO_EXT:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                                  rf"{classes}\.{ext}\OpenWithProgids") as k:
                winreg.SetValueEx(k, EXE, 0, winreg.REG_SZ, "")
        except OSError:
            continue
    return True


# --- Linux -----------------------------------------------------------------
def desktop_entry_text(exe: str) -> str:
    return ("[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Minimal Video Trimmer\n"
            "Comment=Trim video without re-encoding\n"
            f"Exec=\"{exe}\" %f\n"
            "Terminal=false\n"
            "MimeType=video/mp4;video/x-matroska;video/webm;video/quicktime;"
            "video/x-msvideo;\n"
            "Categories=AudioVideo;Video;\n")


def register_linux(exe: str | None = None, home: str | None = None) -> bool:
    exe = exe or _app_exe()
    home = home or os.path.expanduser("~")
    apps = os.path.join(home, ".local", "share", "applications")
    os.makedirs(apps, exist_ok=True)
    path = os.path.join(apps, "minimal-video-trimmer.desktop")
    with open(path, "w", encoding="utf-8") as f:
        f.write(desktop_entry_text(exe))
    os.chmod(path, 0o755)
    if shutil.which("xdg-mime"):
        subproc.run(["xdg-mime", "default", "minimal-video-trimmer.desktop",
                     "video/mp4"], capture_output=True)
    return True


def register_open_with() -> bool:
    """Make the app selectable in the OS 'Open with' menu (per user)."""
    if sys.platform.startswith("win"):
        return register_windows()
    if sys.platform == "darwin":
        return False            # handled by the bundle's CFBundleDocumentTypes
    return register_linux()


def is_registered() -> bool:
    if sys.platform.startswith("win"):
        import winreg
        try:
            winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           rf"Software\Classes\Applications\{EXE}\shell\open\command")
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        return True
    return os.path.isfile(os.path.join(
        os.path.expanduser("~"), ".local", "share", "applications",
        "minimal-video-trimmer.desktop"))
