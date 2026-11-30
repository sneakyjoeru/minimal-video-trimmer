"""ffprobe wrapper: fps as Fraction, duration in frames, audio track inventory.

PLAN §4: everything downstream works in frames; fps comes from r_frame_rate
(fallback avg_frame_rate). PLAN step 2: probe asserts the fixture's fps
fraction, 2 audio streams, duration.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sys
from dataclasses import dataclass
from fractions import Fraction

from . import subproc

# Dev-container fallback: the app REQUIRES ffmpeg in PATH (owner requirement);
# these bundled binaries only exist so tests can run where PATH lacks ffmpeg.
_DEV_TOOLS_DIRS = [
    os.environ.get("VT_TOOLS_BIN", ""),  # tests/CI can point at a tools dir
    "/volume1/docker/dsh/home/tools/bin",
]
_DEV_TOOL_ALTS = ("-btbn", "-static", "", ".exe")


def _app_dir() -> str:
    """Folder of the running app: the frozen bundle's own dir, else app/."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _well_known_dirs() -> list[str]:
    """Install dirs that are NOT on the PATH the app actually inherits.

    Two field cases, same class of bug:
    * Windows (SneakyPC, 2026-11-27: "ffmpeg is in PATH" but the double-clicked
      app reported it missing) — a PATH edited after Explorer started is
      invisible to the processes it spawns, while a Start-menu shell sees it.
    * macOS — a Finder-launched .app gets a minimal PATH that lacks
      /opt/homebrew/bin, so a Homebrew ffmpeg is invisible even though Terminal
      finds it. The mac build box has no ffmpeg in PATH at all.
    """
    if os.name == "nt":
        env = os.environ.get
        la, pd = env("LOCALAPPDATA", ""), env("ProgramData", "")
        pf, pf86 = env("ProgramFiles", ""), env("ProgramFiles(x86)", "")
        up = env("USERPROFILE", "")
        dirs = [
            os.path.join(la, "Microsoft", "WinGet", "Links"),
            os.path.join(pd, "chocolatey", "bin"),
            os.path.join(up, "scoop", "shims"),
            os.path.join(pf, "ffmpeg", "bin"),
            os.path.join(pf86, "ffmpeg", "bin"),
            os.path.join(pd, "ffmpeg", "bin"),
            r"C:\ffmpeg\bin",
            r"C:\ffmpeg",
        ]
        # winget package tree: ...\Packages\<publisher>.<pkg>_...\<build>\bin
        pkg = os.path.join(la, "Microsoft", "WinGet", "Packages")
        try:
            for entry in os.scandir(pkg):
                if "ffmpeg" in entry.name.lower():
                    dirs += glob.glob(os.path.join(entry.path, "**", "bin"),
                                      recursive=True)
        except OSError:
            pass
        return [d for d in dirs if d]
    # POSIX: Homebrew (arm64 mac), Intel Homebrew/pkg-config, MacPorts, system
    return ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin",
            "/usr/bin", "/bin", "/snap/bin"]


def _registry_path_dirs() -> list[str]:
    """Windows: the CURRENT PATH from the registry (machine + user).

    A PATH edited after Explorer started is invisible to processes Explorer
    spawns, but the registry already holds the new value — this is the exact
    field bug (SneakyPC, 2026-11-27: ffmpeg in PATH, double-click said missing).
    """
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:          # pragma: no cover - windows only
        return []
    out: list[str] = []
    for root, sub in (
        (winreg.HKEY_LOCAL_MACHINE,
         r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ):
        try:
            with winreg.OpenKey(root, sub) as key:
                value, _kind = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        for d in str(value).split(os.pathsep):
            if d:
                out.append(os.path.expandvars(d))
    return out


def _tool_dirs() -> list[str]:
    """Every directory searched for ffmpeg/ffprobe, in order, deduped:
    PATH -> registry PATH (Windows, stale-Explorer-proof) -> the app folder
    (drop binaries next to the exe) -> VT_TOOLS_BIN/dev dirs -> well-known
    install dirs."""
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    dirs += _registry_path_dirs()
    app_dir = _app_dir()
    dirs.append(app_dir)
    # a portable ffmpeg installed by the app's own button
    dirs += [os.path.join(app_dir, "ffmpeg"), os.path.join(app_dir, "ffmpeg", "bin")]
    dirs += [b for b in _DEV_TOOLS_DIRS if b]
    dirs += _well_known_dirs()
    seen, out = set(), []
    for d in dirs:
        key = os.path.normcase(os.path.abspath(d))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def _resolve(tool: str) -> str:
    """Locate ffmpeg/ffprobe. PATH wins (production contract); then the app
    folder, then the standard install dirs (see _well_known_dirs)."""
    found = shutil.which(tool)
    if found:
        return found
    tried = _tool_dirs()
    for base in tried:
        for alt in _DEV_TOOL_ALTS:
            p = os.path.join(base, f"{tool}{alt}")
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    raise FileNotFoundError(
        f"{tool} not found in PATH or any ffmpeg install dir "
        f"({len(tried)} searched) — install ffmpeg, or drop {tool}.exe next to "
        f"the app (see --checktools for the full list)")


@dataclass(frozen=True)
class MediaInfo:
    path: str
    fps: Fraction                 # r_frame_rate, fallback avg_frame_rate
    duration_frames: int          # round(duration_sec * fps)
    duration_sec: float
    nb_frames: int                # stream nb_frames if known, else duration_frames
    audio_tracks: list[dict]      # [{index, codec, sample_rate, channels}]
    streams: list[dict]           # raw ffprobe stream entries (for finalize mapping)
    width: int = 854              # source video width/height (pipe stride,
    height: int = 480             # review #8 — defaults match the pipe defaults)

    @property
    def audio_count(self) -> int:
        return len(self.audio_tracks)


def probe(path: str) -> MediaInfo:
    """One `ffprobe -show_streams -show_format -of json` call -> MediaInfo."""
    out = _run_json(["-show_streams", "-show_format"], path)
    streams = out.get("streams", [])
    fmt = out.get("format", {})

    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        raise ValueError(f"{path}: no video stream")
    fps = _rate(v.get("r_frame_rate")) or _rate(v.get("avg_frame_rate"))
    if not fps or fps <= 0:
        raise ValueError(f"{path}: unusable frame rate")

    duration_sec = float(fmt.get("duration", 0.0))
    duration_frames = round(duration_sec * fps)
    nb_frames = int(v.get("nb_frames") or 0) or duration_frames

    audio = [
        {"index": s.get("index"),
         "codec": s.get("codec_name"),
         "sample_rate": int(s.get("sample_rate") or 0),
         "channels": int(s.get("channels") or 0)}
        for s in streams if s.get("codec_type") == "audio"
    ]
    return MediaInfo(path=path, fps=Fraction(fps), duration_frames=duration_frames,
                     duration_sec=duration_sec, nb_frames=nb_frames,
                     audio_tracks=audio, streams=streams,
                     width=int(v.get("width") or 854),
                     height=int(v.get("height") or 480))


def _rate(text: str | None) -> Fraction | None:
    if not text or text in ("0/0", "0", "N/A", ""):
        return None
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None


def _run_json(args: list[str], path: str) -> dict:
    cmd = [_resolve("ffprobe"), "-v", "error", "-show_entries",
           "stream:format", "-of", "json"] + args + ["-i", path]
    p = subproc.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {p.stderr[-400:]}")
    return json.loads(p.stdout)
