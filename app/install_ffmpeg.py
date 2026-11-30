"""Download a portable ffmpeg into the app folder and make it findable.

Owner request 2026-11-30: a button that installs the newest ffmpeg (the app's
only dependency) without admin rights and without touching the user's PATH
globally — the binaries land in `<app>/ffmpeg/bin`, which `probe._tool_dirs()`
searches, and the running process gets that dir prepended to its PATH.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile

UA = {"User-Agent": "minimal-video-trimmer"}
BtbN_LATEST = "https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest"
EVERMEET = "https://evermeet.cx/ffmpeg/getrelease/{tool}/zip"
TIMEOUT = 60


def managed_dir() -> str:
    """Where a downloaded ffmpeg lives: <app>/ffmpeg (binaries in .../bin)."""
    from .probe import _app_dir
    return os.path.join(_app_dir(), "ffmpeg")


def bin_dir() -> str:
    return os.path.join(managed_dir(), "bin")


def _asset_for(platform: str, assets: list[dict]) -> dict | None:
    """Pick the newest BtbN asset for this platform (win64 / linux64)."""
    want = "win64" if platform == "Windows" else "linux64"
    for a in assets:
        name = a.get("name", "")
        if want in name and name.endswith((".zip", ".tar.xz")) and "gpl" in name:
            return a
    return None


def download_urls(platform: str) -> list[tuple[str, str]]:
    """(url, filename) pairs to fetch for this OS — no network call yet."""
    if platform == "Darwin":
        return [(EVERMEET.format(tool="ffmpeg"), "ffmpeg.zip"),
                (EVERMEET.format(tool="ffprobe"), "ffprobe.zip")]
    with urllib.request.urlopen(urllib.request.Request(BtbN_LATEST, headers=UA),
                                timeout=TIMEOUT) as r:
        payload = json.loads(r.read().decode())
    asset = _asset_for(platform, payload.get("assets", []))
    if asset is None:
        raise RuntimeError("no ffmpeg build published for this OS")
    return [(asset["browser_download_url"], asset["name"])]


def _extract(archive: str, dest: str) -> None:
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
    else:
        with tarfile.open(archive, "r:xz") as t:
            t.extractall(dest)


def _collect_binaries(root: str, target: str) -> list[str]:
    """Copy ffmpeg/ffprobe from the unpacked tree into `target`."""
    os.makedirs(target, exist_ok=True)
    found = []
    for base, _dirs, files in os.walk(root):
        for f in files:
            if f.lower() in ("ffmpeg", "ffprobe", "ffmpeg.exe", "ffprobe.exe"):
                src = os.path.join(base, f)
                dst = os.path.join(target, f)
                shutil.copy2(src, dst)
                os.chmod(dst, 0o755)
                found.append(dst)
    return found


def install(progress: callable | None = None) -> str:
    """Download + unpack ffmpeg/ffprobe; returns the bin dir now usable."""
    from .probe import _app_dir
    platform = os.uname().sysname if hasattr(os, "uname") else "Windows"
    if os.name == "nt":
        platform = "Windows"
    urls = download_urls(platform)
    target = bin_dir()
    tmp = tempfile.mkdtemp(prefix="vt-ffmpeg-")
    try:
        for i, (url, name) in enumerate(urls):
            if progress:
                progress(i, len(urls), f"downloading {name}")
            path = os.path.join(tmp, name)
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA),
                                        timeout=TIMEOUT) as r, open(path, "wb") as f:
                shutil.copyfileobj(r, f)
            _extract(path, os.path.join(tmp, f"x{i}"))
            _collect_binaries(os.path.join(tmp, f"x{i}"), target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not os.path.isfile(os.path.join(target, "ffmpeg" + (".exe" if os.name == "nt" else ""))):
        raise RuntimeError("download finished but no ffmpeg binary was found")
    # make it work for THIS session too, without touching the system PATH
    os.environ["PATH"] = target + os.pathsep + os.environ.get("PATH", "")
    return target
