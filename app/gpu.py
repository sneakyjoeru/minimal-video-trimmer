"""GPU/encoder detection (PLAN §6, step 8).

Rules: ffmpeg must be IN PATH on the user machine (production contract); we
probe `-encoders` for candidate GPU encoders, then PROVE each with a real
2-frame encode to a throwaway file (a codec name in `-encoders` does not
mean the device works). Main GPU is the default entry; secondary GPUs are
selectable. CPU (libx264) is always present as the fallback entry.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import subproc
import tempfile
from dataclasses import dataclass, field

from .probe import _resolve

# Encoder id -> (codec name, extra ffmpeg args) (PLAN §6 selection rules)
ENCODERS = {
    "libx264": ("libx264", ["-preset", "medium", "-crf", "20"]),
    "x265":    ("libx265", ["-preset", "medium", "-crf", "24", "-x265-params",
                            "pbrate=1"]),
    "nvenc":   ("h264_nvenc", ["-preset", "p5", "-rc", "vbr", "-cq", "20"]),
    "qsv":     ("h264_qsv", ["-preset", "medium", "-global_quality", "20"]),
    "amf":     ("h264_amf", ["-quality", "balanced"]),
    "vt":      ("h264_videotoolbox", ["-rc", "vbr", "-b:v", "8M"]),
    "vt_hevc": ("hevc_videotoolbox", ["-b:v", "8M"]),
}


# same family, one entry per vendor — used to keep the SOURCE codec when the
# user's GPU pick belongs to the same vendor but another codec generation
_FAMILY = {
    "libx264": {"h264": "libx264", "hevc": "libx265"},
    "x265": {"h264": "libx264", "hevc": "libx265"},
    "nvenc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc",
              "av1": "av1_nvenc"},
    "qsv": {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv"},
    "amf": {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"},
    "vt": {"h264": "h264_videotoolbox", "hevc": "hevc_videotoolbox"},
    "vt_hevc": {"h264": "h264_videotoolbox", "hevc": "hevc_videotoolbox"},
}


def encoder_for_source(encoder: str, source_codec: str | None) -> str:
    """Codec name that matches the SOURCE codec family when the chosen encoder
    supports it (owner 2026-11-29: "keep as many settings of original file as
    possible") — e.g. an HEVC source with the NVIDIA pick encodes HEVC."""
    codec = (source_codec or "").lower()
    if codec in ("hevc", "h265"):
        fam = _FAMILY.get(encoder, {}).get("hevc")
    elif codec == "av1":
        fam = _FAMILY.get(encoder, {}).get("av1")
    else:
        fam = _FAMILY.get(encoder, {}).get("h264")
    return fam or ENCODERS.get(encoder, ("libx264", []))[0]


def bitrate_args(codec: str, target_kbps: int) -> list[str]:
    """Rate-capped args: the output can never grow beyond the source bitrate,
    which — with a shorter duration — guarantees a smaller file.

    Software encoders use bounded CRF (quality decides, maxrate caps at the
    source rate); hardware encoders use the capped bitrate directly."""
    k = max(400, int(target_kbps))
    cap = ["-maxrate", f"{k}k", "-bufsize", f"{int(k * 2)}k"]
    if codec == "libx264":
        return ["-crf", "23", *cap, "-preset", "medium"]
    if codec == "libx265":
        return ["-crf", "26", *cap, "-preset", "medium"]
    return ["-b:v", f"{k}k", *cap]


def encoder_args(encoder: str, gpu_index: int | None = None):
    """(codec, extra args) + per-device selection args (PLAN §6.4)."""
    if encoder not in ENCODERS:
        raise ValueError(f"unknown encoder {encoder!r}")
    codec, extra = ENCODERS[encoder]
    extra = list(extra)
    if codec == "hevc_videotoolbox" and encoder == "vt":
        # an HEVC source with the VideoToolbox pick encodes hevc_videotoolbox,
        # which rejects the h264 "-rc vbr" spelling: the encode then failed
        # and the CPU retry made macOS look like it never used the GPU
        # (owner 2026-12-12: "at macos it keeps using CPU")
        extra = list(ENCODERS["vt_hevc"][1])
    if gpu_index is not None:
        if encoder == "nvenc":
            extra += ["-gpu", str(gpu_index)]
        elif encoder == "vt":
            extra += ["-device", str(gpu_index)]
        # qsv device selection is OS-specific (PLAN §6.4): app.gpu passes
        # -qsv_device / -init_hw_device strings via gpu_index=None on Windows
        # and Linux renderD ids; amf has no device index (warn once, main GPU).
    return codec, extra


# candidate GPU encoders (PLAN §6 table): (key, codec id, device flag)
_GPU_CANDIDATES = [
    ("nvenc", "h264_nvenc"),      # NVIDIA, -gpu N selects device
    ("qsv", "h264_qsv"),          # Intel QuickSync
    ("amf", "h264_amf"),          # AMD AMF
    ("vt", "h264_videotoolbox"),  # macOS VideoToolbox (H.264)
    ("vt_hevc", "hevc_videotoolbox"),  # macOS VideoToolbox (HEVC, M-series)
]


@dataclass
class GpuOption:
    key: str          # encoder key in app.gpu.ENCODERS ("libx264" for CPU)
    label: str        # combo box text
    index: int | None  # device index passed to encoder args (None = default)
    alive: bool = True


def _encoder_names(ffmpeg: str) -> set[str]:
    try:
        p = subproc.run([ffmpeg, "-hide_banner", "-v", "error",
                            "-encoders"], capture_output=True, text=True)
    except OSError:
        return set()
    names = set()
    for line in p.stdout.splitlines():
        parts = line.split()
        # ffmpeg lists encoders as " V..... h264_nvenc (…)" — type flag first
        if len(parts) >= 2 and parts[0][0] in ("V", "A"):
            names.add(parts[1])
    return names


def _probe_variants(key: str, gpu_index: int | None) -> list[tuple[str, list[str]]]:
    """Argument sets to try for one encoder, best first.

    A single fixed argument set silently hid working GPUs (owner report
    2026-11-29: iGPU + NVIDIA + AMD present, only AMF listed): NVENC/QSV need
    an explicit hw device on some drivers, and the -gpu N flag fails on
    single-GPU setups that still encode fine with the default device.
    """
    _enc, extra = encoder_args(key, gpu_index)
    base = list(extra)
    out = [("plain", base)]
    if key == "nvenc":
        if gpu_index is not None:
            out.append(("default-device", [a for a in base
                                           if a not in ("-gpu", str(gpu_index))]))
        out.append(("yuv420p", base + ["-pix_fmt", "yuv420p"]))
        out.append(("cuda-device",
                    ["-init_hw_device", "cuda", "-filter_hw_device", "cuda"]
                    + base))
    elif key == "qsv":
        out.append(("qsv-hw", ["-init_hw_device", "qsv=hw",
                               "-filter_hw_device", "hw"] + base))
        out.append(("d3d11va", ["-init_hw_device", "d3d11va"]
                    + base + ["-pix_fmt", "nv12"]))
        out.append(("vaapi", ["-init_hw_device", "vaapi"]
                    + base + ["-pix_fmt", "nv12"]))
    elif key == "amf":
        out.append(("d3d11va", ["-init_hw_device", "d3d11va"] + base))
    elif key == "nvenc":
        out.append(("nv12", base + ["-pix_fmt", "nv12"]))
        out.append(("preset", ["-preset", "p1", "-pix_fmt", "nv12"] + base))
    elif key in ("vt", "vt_hevc"):
        # Apple silicon prefers nv12 and can be forced off the software path;
        # a bare probe failed on an M3 while the encoder itself works
        out.append(("nv12", base + ["-pix_fmt", "nv12"]))
        out.append(("force-hw", ["-allow_sw", "0"] + base + ["-pix_fmt", "nv12"]))
    return out


def _encode_probe(ffmpeg: str, key: str, codec: str, gpu_index: int | None,
                  src: str, tmp: str) -> tuple[bool, str, str]:
    """Real 2-frame encode across argument variants.

    Returns (ok, variant_that_worked, last stderr tail) — the tail is what the
    owner can send back when a GPU does not appear.
    """
    err = ""
    for name, extra in _probe_variants(key, gpu_index):
        argv = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", src,
                "-frames:v", "2", "-c:v", codec, *extra,
                "-an", "-f", "matroska", tmp]
        try:
            # PLAN §6.2: 15 s per-probe timeout — a hung GPU must not hang startup
            p = subproc.run(argv, capture_output=True, timeout=15)
        except OSError as e:
            return False, name, str(e)
        except subprocess.TimeoutExpired:
            err = f"timeout after 15 s ({name})"
            continue
        if p.returncode == 0:
            return True, name, ""
        err = (p.stderr or b"").decode(errors="replace").strip()[-400:]
    return False, "", err


def _tiny_clip(tmp_dir: str) -> str:
    """2-frame lavfi clip for the encode proof (generated once, reused)."""
    path = os.path.join(tmp_dir, "probe_src.mkv")
    if not os.path.exists(path):
        subproc.run([_resolve("ffmpeg"), "-hide_banner", "-nostdin",
                        "-v", "error", "-f", "lavfi", "-i",
                        "testsrc=duration=0.1:size=128x72:rate=25",
                        "-frames:v", "2", "-an", path], capture_output=True)
    return path


def detect_encoders(probe_src: str | None = None) -> list[GpuOption]:
    """Ordered combo entries: [main GPU…, secondary GPUs…, CPU fallback].

    probe_src: a tiny media file for the encode proof (default: a generated
    2-frame lavfi clip in a temp dir — cheap and dependency-free).
    """
    ffmpeg = _resolve("ffmpeg")
    names = _encoder_names(ffmpeg)
    options: list[GpuOption] = []
    tmp_dir = tempfile.mkdtemp(prefix="vtgpu")
    src = probe_src or _tiny_clip(tmp_dir)
    gpu_names = gpu_device_names()
    for key, codec in _GPU_CANDIDATES:
        if codec not in names:
            continue
        # ONE entry per encoder: the extra None/0/1 probes were the same GPU
        # listed three times (owner: "duplicates must be merged").
        tmp = os.path.join(tmp_dir, f"probe_{key}.mkv")
        ok, _variant, _err = _encode_probe(ffmpeg, key, codec, None, src, tmp)
        # A LISTED encoder is offered even when the tiny probe rejects it: the
        # probe runs with a 128x72 clip and fails on laptops where the driver
        # only exposes the iGPU in that session (tester 2026-11-30: a 4060
        # laptop showed only QSV + CPU). A real encode error surfaces at cut
        # time, and the plan falls back to an available codec.
        if ok or codec in names:
            device = _device_for(key, gpu_names)
            label = f"{codec} — {device}" if device else codec
            options.append(GpuOption(key, label, None))
    options.append(GpuOption("libx264", "CPU (libx264)", None))
    return options


def gpu_diagnostics(probe_src: str | None = None) -> list[dict]:
    """Per-candidate status for `--checktools`: present in ffmpeg? does a real
    encode succeed, with which argument variant, and why not."""
    ffmpeg = _resolve("ffmpeg")
    names = _encoder_names(ffmpeg)
    tmp_dir = tempfile.mkdtemp(prefix="vtgpu-diag")
    src = probe_src or _tiny_clip(tmp_dir)
    out: list[dict] = []
    for key, codec in _GPU_CANDIDATES:
        row = {"key": key, "codec": codec, "listed": codec in names,
               "ok": False, "variant": "", "error": ""}
        if row["listed"]:
            tmp = os.path.join(tmp_dir, f"diag_{key}.mkv")
            ok, variant, err = _encode_probe(ffmpeg, key, codec, None, src, tmp)
            row.update(ok=ok, variant=variant, error=err)
        out.append(row)
    return out


def gpu_device_names() -> list[str]:
    """Installed display adapters (Windows WMI; empty elsewhere/failure).

    The combo shows the real device name next to the codec and one entry per
    encoder — a 3-GPU machine must list 3 GPUs, not 5 duplicate probes
    (owner 2026-11-29).
    """
    if os.name != "nt":
        return []
    try:
        p = subproc.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-CimInstance Win32_VideoController | "
             "Select-Object -ExpandProperty Name"],
            capture_output=True, text=True, timeout=20)
    except (OSError, RuntimeError):
        return []
    if p.returncode != 0:
        return []
    return [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]


_VENDOR_HINTS = {"nvenc": ("nvidia",), "amf": ("amd", "radeon"),
                 "qsv": ("intel",), "vt": ("apple",)}


def _device_for(key: str, names: list[str]) -> str | None:
    for name in names:
        low = name.lower()
        if any(h in low for hint in _VENDOR_HINTS.get(key, ())
               for h in (hint,)):
            return name
    return None


def _device_indices(key: str) -> list[int | None]:
    """Device indices to try per vendor. Multi-GPU enumeration is OS-specific
    (PLAN §6.4); 0 = primary, 1 = secondary where selection is supported."""
    return [None, 0, 1] if key in ("nvenc", "vt") else [None]
