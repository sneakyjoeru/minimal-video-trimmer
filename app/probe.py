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
import subprocess
import sys

_HW_CACHE: dict[str, bool] = {}


def hwaccel_args(src: str) -> list[str]:
    """GPU decode flags for one-frame decodes, probed once per platform.

    A timeline scrub decodes from the previous keyframe to the target: on a
    1440p60 HEVC recording that is up to ~120 CPU frames per still (tens of
    ms each). The platform decoder cuts that to ~1-2 ms per frame; the probe
    costs one extra ffmpeg run per app launch, cached per kind (owner
    2026-12-28: timeline navigation "wasn't snappy" on the big recording)."""
    kind = {"win32": "d3d11va", "darwin": "videotoolbox"}.get(sys.platform)
    if not kind:
        return []
    if kind not in _HW_CACHE:
        try:
            ff = _resolve("ffmpeg")
        except FileNotFoundError:
            ff = None
        if ff is None:
            _HW_CACHE[kind] = False
        else:
            try:
                from . import subproc
                p = subproc.run(
                    [ff, "-v", "error", "-hwaccel", kind, "-ss", "1",
                     "-i", src, "-frames:v", "1", "-f", "null", "-"],
                    capture_output=True, timeout=15)
                _HW_CACHE[kind] = p.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                _HW_CACHE[kind] = False
    return ["-hwaccel", kind] if _HW_CACHE[kind] else []
from dataclasses import dataclass
from fractions import Fraction

from . import subproc

# Dev-container fallback: the app REQUIRES ffmpeg in PATH (owner requirement);
# these bundled binaries only exist so tests can run where PATH lacks ffmpeg.
_DEV_TOOLS_DIRS = [
    os.environ.get("VT_TOOLS_BIN", ""),  # tests/CI can point at a tools dir
    os.environ.get("MVT_TOOL_DIR", ""),  # optional extra tools dir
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
    * Windows (2026-11-27: "ffmpeg is in PATH" but a double-clicked
      app reported it missing) — a PATH edited after Explorer started is
      invisible to the processes it spawns, while a Start-menu shell sees it.
    * macOS — a Finder-launched .app gets a minimal PATH that lacks
      /opt/homebrew/bin, so a Homebrew ffmpeg is invisible even though Terminal
      finds it. A macOS build host may have no ffmpeg in PATH at all.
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
    field bug (2026-11-27: ffmpeg in PATH, double-click said missing).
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
    fps = _sane_fps(v, duration_hint=float(fmt.get("duration", 0.0) or 0.0))
    if not fps or fps <= 0:
        raise ValueError(f"{path}: unusable frame rate")

    duration_sec = float(fmt.get("duration", 0.0))
    # The container can advertise a duration the data never reaches: an OBS
    # replay whose clusters stop early still carries the planned Duration
    # element (owner file 2026-12-11: 359.7 s claimed, every stream ended at
    # 149.2 s — 58 % of the timeline drew as flat silence). Packet timestamps
    # are the truth; the header only wins when it agrees with them.
    end_pts = _last_packet_end(path)
    if end_pts > 0 and (duration_sec <= 0 or duration_sec > end_pts + 0.5):
        duration_sec = end_pts
    duration_frames = round(duration_sec * fps)
    nb_frames = int(v.get("nb_frames") or 0) or duration_frames

    audio = []
    for n, s in enumerate(s for s in streams
                          if s.get("codec_type") == "audio"):
        title = str((s.get("tags") or {}).get("title") or "").strip()
        audio.append({"index": s.get("index"),
                      "codec": s.get("codec_name"),
                      "sample_rate": int(s.get("sample_rate") or 0),
                      "channels": int(s.get("channels") or 0),
                      "name": title or f"Track {n + 1}"})
    return MediaInfo(path=path, fps=Fraction(fps), duration_frames=duration_frames,
                     duration_sec=duration_sec, nb_frames=nb_frames,
                     audio_tracks=audio, streams=streams,
                     width=int(v.get("width") or 854),
                     height=int(v.get("height") or 480))


def _last_packet_end(path: str) -> float:
    """Seconds of the last packet across the video+audio streams (0 = unknown).

    A demux-only ffprobe pass (no decoding): ~1-2 s on a multi-minute
    recording, once per open. Returns the raw latest pts; probe() adds the
    trailing frame so the timeline ends WITH the last picture.
    """
    # NOTE: no -select_streams here: ffprobe N-129308 prints NOTHING for
    # `-select_streams v:a -show_entries packet=...` (measured 2026-12-11),
    # so every stream is dumped and filtered below instead
    cmd = [_resolve("ffprobe"), "-v", "error",
           "-show_entries", "packet=stream_index,pts_time", "-of", "csv=p=0",
           "-i", path]
    try:
        p = subproc.run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0
    if p.returncode != 0:
        return 0.0
    last: dict[int, float] = {}
    for line in p.stdout.splitlines():
        idx, _, pts = line.strip().partition(",")
        try:
            t = float(pts)
        except ValueError:
            continue
        try:
            i = int(idx)
        except ValueError:
            continue
        if t > last.get(i, -1.0):
            last[i] = t
    best = max(last.values()) if last else 0.0
    if best > 0:
        return best
    # retry without the stream index: some ffprobe builds emit the packet
    # rows in another shape (one field per line), which parsed to nothing and
    # left the container's over-claimed duration uncorrected — the timeline
    # then ran past the audio with a flat tail (owner report 2026-12-12)
    cmd2 = [_resolve("ffprobe"), "-v", "error",
            "-show_entries", "packet=pts_time", "-of", "csv=p=0",
            "-i", path]
    try:
        p2 = subproc.run(cmd2, capture_output=True, text=True, timeout=300)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0
    if p2.returncode != 0:
        return 0.0
    for line in p2.stdout.splitlines():
        try:
            t = float(line.strip())
        except ValueError:
            continue
        best = max(best, t)
    return best


def _rate(text: str | None) -> Fraction | None:
    if not text or text in ("0/0", "0", "N/A", ""):
        return None
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None


def _sane_fps(stream: dict, duration_hint: float = 0.0) -> Fraction | None:
    """Believable frame rate for a real file.

    HEVC/OBS files often report an absurd `r_frame_rate` (seen: `100000/1` on a
    30 fps recording) which ballooned duration_frames to 5.5 million and hung
    the timeline (tester crash 2026-12-01). Only 1..240 fps is accepted, the
    average rate wins, and `nb_frames / duration` is the last resort.
    """
    def usable(r) -> Fraction | None:
        if not r or r <= 0:
            return None
        f = float(r)
        if not 1.0 <= f <= 240.0:
            return None
        for whole in (round(f),):            # 29.9999 -> 30
            if abs(f - whole) < 0.02:
                return Fraction(whole, 1)
        return r

    for key in ("avg_frame_rate", "r_frame_rate"):
        r = usable(_rate(stream.get(key)))
        if r is not None:
            return r
    nb = int(stream.get("nb_frames") or 0)
    dur = float(stream.get("duration") or duration_hint or 0.0)
    if nb > 0 and dur > 0:
        f = nb / dur
        if 1.0 <= f <= 240.0:
            return Fraction(round(f))
    return None


def _run_json(args: list[str], path: str) -> dict:
    cmd = [_resolve("ffprobe"), "-v", "error", "-show_entries",
           "stream:format", "-of", "json"] + args + ["-i", path]
    p = subproc.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {p.stderr[-400:]}")
    return json.loads(p.stdout)
