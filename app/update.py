"""Self-update from the GitHub releases (owner 2026-12-01).

The window checks the latest release in the background; when it is newer than
`app.version.VERSION` the Install-ffmpeg button becomes a yellow
"Update to vX" button. Pressing it downloads the asset for this OS, writes a
small hand-off script that waits for the app to exit, replaces the files and
starts the app again, then quits.
"""
from __future__ import annotations

import json
import os
import shutil
from . import subproc
import sys
import tempfile
import urllib.request
import zipfile

from .probe import _app_dir
from .version import VERSION

API = "https://api.github.com/repos/sneakyjoeru/minimal-video-trimmer/releases/latest"
UA = {"User-Agent": "minimal-video-trimmer"}


def _parts(tag: str) -> tuple[int, ...]:
    out = []
    for p in (tag or "").lstrip("v").split("."):
        try:
            out.append(int("".join(c for c in p if c.isdigit()) or 0))
        except ValueError:
            out.append(0)
    return tuple(out)


def is_newer(remote: str, current: str = VERSION) -> bool:
    return _parts(remote) > _parts(current)


def asset_name(platform: str = None) -> str:
    platform = platform or sys.platform
    if platform.startswith("win"):
        return "minimal-video-trimmer-windows-x64.zip"
    if platform == "darwin":
        return "minimal-video-trimmer-macos.zip"
    return "minimal-video-trimmer-linux-x64.tar.gz"


def latest_release(timeout: float = 6.0) -> dict | None:
    """{'tag': 'v1.0.33', 'url': '<asset download url>'} or None."""
    try:
        with urllib.request.urlopen(urllib.request.Request(API, headers=UA),
                                    timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except Exception:                          # noqa: BLE001
        return None
    want = asset_name()
    for a in data.get("assets", []):
        if a.get("name") == want:
            return {"tag": data.get("tag_name", ""), "url": a["browser_download_url"]}
    return None


def download_and_stage(url: str, progress: callable | None = None) -> str:
    """Download the release into the app folder as `update.zip`/`.tar.gz`,
    reporting bytes so the button can show a percentage (owner 2026-12-01:
    the app closed with no visible download progress)."""
    ext = ".zip" if url.endswith(".zip") else ".tar.gz"
    path = os.path.join(_app_dir(), "update" + ext)
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA),
                                timeout=120) as r:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        with open(path, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    return path


_SCRIPT_POSIX = """#!/bin/sh
# Minimal Video Trimmer self-update: downloads NOW, waits for the app to exit,
# swaps the files and starts the new build. The app keeps running until the
# user closes it (owner 2026-12-01).
set -e
# a log next to the home dir: a silent failure once looked like "closed and
# did nothing" (owner 2026-12-12)
exec >>"$HOME/mvt-update.log" 2>&1
echo "== update run $(date) app={app}"
APP="{app}"
EXE="{exe}"
PKG="$APP/update.pkg"
curl -fL -o "$PKG" "{url}" || exit 1
while pgrep -f "$EXE" >/dev/null 2>&1; do sleep 1; done
TMP=$(mktemp -d)
cd "$TMP"
if [ "$(uname)" = "Darwin" ]; then
  ditto -x -k "$PKG" "$TMP"        # BSD tar cannot read zip; ditto always can
else
  tar xzf "$PKG" 2>/dev/null || unzip -q "$PKG"
fi
SRC=$(find . -maxdepth 3 -name minimal-video-trimmer -type d | head -1)
[ -n "$SRC" ] || SRC=$(find . -maxdepth 2 -name 'minimal-video-trimmer.app' -type d | head -1)
[ -n "$SRC" ] || {{ echo "update package has no payload" >&2; exit 1; }}
if [ "$(uname)" = "Darwin" ]; then
  # the macOS zip carries the .app BUNDLE: swap its Contents folder, not the
  # MacOS folder inside it (the old flat-dir copy landed Contents under
  # Contents/MacOS and left the old version running — owner 2026-12-12)
  CONT=$(dirname "$APP")
  rm -rf "$CONT"
  cp -r "$SRC/Contents" "$CONT"
  BUNDLE=$(dirname "$CONT")
  rm -f "$PKG"
  # the swapped-in Contents carry a signature made against the OLD plist
  # edits: re-sign ad-hoc so Gatekeeper does not call the bundle damaged
  codesign --force --deep --sign - --timestamp=none "$BUNDLE" || true
  open "$BUNDLE"            # LaunchServices launch: the Dock/SideBar sees it
  "$APP/$EXE" --version || true
else
  rm -rf "$APP"/*
  cp -r "$SRC"/* "$APP"/
  rm -f "$PKG"
  ( cd "$APP" && nohup ./$EXE >/dev/null 2>&1 & )
  sleep 2
  "$APP/$EXE" --version || true
fi
echo "== done $(date)"
"""

_SCRIPT_WIN = """@echo off
rem Minimal Video Trimmer self-update: downloads NOW, waits for the app to
rem exit, swaps the files and starts the new build.
set "APP={app}"
set "EXE={exe}"
set "PKG=%APP%\\update.pkg"
set "LOG=%TEMP%\\mvt-update.log"
echo == update run %DATE% %TIME% app=%APP% >>"%LOG%"
powershell -NoProfile -Command "Invoke-WebRequest -Uri '{url}' -OutFile '%PKG%'" >>"%LOG%" 2>&1 || exit /b 1
:wait
tasklist /FI "IMAGENAME eq %EXE%" 2>nul | find /I "%EXE%" >nul
if not errorlevel 1 ( timeout /t 1 >nul & goto wait )
set "TMP=%TEMP%\\mvt-update"
rmdir /s /q "%TMP%" 2>nul
mkdir "%TMP%"
tar -xf "%PKG%" -C "%TMP%" >>"%LOG%" 2>&1
echo == extracted %ERRORLEVEL% >>"%LOG%"
rem robocopy (not xcopy): survives UNC destinations, long paths and locked
rem files, and its exit codes say what happened (owner 2026-12-12: an update
rem that "did nothing" left no trace)
robocopy "%TMP%\\minimal-video-trimmer" "%APP%" /E /Y /NJH /NJS >>"%LOG%" 2>&1
echo == copied %ERRORLEVEL% >>"%LOG%"
del "%PKG%"
start "" /D "%APP%" "%APP%\\%EXE%"
"%APP%\\%EXE%" --version >>"%LOG%" 2>&1
echo == done %DATE% %TIME% >>"%LOG%"
"""


def queue_update(url: str) -> bool:
    """Hand the update to a detached script and return immediately.

    The script downloads the release right away, then WAITS for the app to
    exit before swapping files and starting the new build — the app never
    closes itself (owner 2026-12-01).
    """
    import shlex
    app = _app_dir()
    exe = "minimal-video-trimmer.exe" if os.name == "nt" else "minimal-video-trimmer"
    if os.name == "nt":
        script = os.path.join(tempfile.gettempdir(), "mvt-update.cmd")
        open(script, "w", newline="\r\n").write(
            _SCRIPT_WIN.format(app=app, exe=exe, url=url))
        subproc.popen(["cmd", "/c", "start", "", "cmd", "/c", script])
    else:
        script = os.path.join(tempfile.gettempdir(), "mvt-update.sh")
        open(script, "w").write(_SCRIPT_POSIX.format(app=app, exe=exe, url=url))
        os.chmod(script, 0o755)
        subproc.popen(["setsid", "/bin/sh", script] if shutil.which("setsid")
                      else ["nohup", "/bin/sh", script])
    return True


def launch_replacement(pkg: str) -> None:
    """Write and start the hand-off script; the caller then quits the app."""
    app = _app_dir()
    exe = "minimal-video-trimmer.exe" if os.name == "nt" else "minimal-video-trimmer"
    if os.name == "nt":
        script = os.path.join(tempfile.gettempdir(), "mvt-update.cmd")
        open(script, "w", newline="\r\n").write(
            _SCRIPT_WIN.format(app=app, pkg=pkg, exe=exe))
        subproc.popen(["cmd", "/c", "start", "", script])
    else:
        script = os.path.join(tempfile.gettempdir(), "mvt-update.sh")
        open(script, "w").write(_SCRIPT_POSIX.format(app=app, pkg=pkg, exe=exe))
        os.chmod(script, 0o755)
        subproc.popen(["/bin/sh", script])
