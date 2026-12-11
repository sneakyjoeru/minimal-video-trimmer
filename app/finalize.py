"""Finalize: trim + concat into <name>.trim.<ext> with ALL streams (PLAN §5).

Default pass is a **stream copy**: every kept range is cut with `-c copy`
(no re-encode at all — codec, resolution, fps, bitrate and every audio track
stay exactly as in the source), the parts are joined with the concat demuxer
`-c copy`, and the result is moved into place atomically. A whole-file trim is
a plain file copy.

Trade-off of `-c copy`: cuts land on the nearest preceding keyframe (video can
only start decoding there), and the last partial GOP of a range is dropped —
the output is keyframe-accurate, never re-encoded (owner requirement
2026-11-29: "ensure no reencoding is done, final video must match originals
parameters").

The filter/encoder path (`build_filter_graph` + `build_command`) remains as the
fallback for sources ffmpeg refuses to stream-copy, and is what the GPU
selector feeds.
"""
from __future__ import annotations

import os
import subprocess

from . import subproc
import threading
import time
from fractions import Fraction

from .gpu import bitrate_args, encoder_args, encoder_for_source
from .probe import MediaInfo, _resolve

AUDIO_BITRATE = "256k"


def _src_audio_kbps(track: dict) -> int:
    k = _kbps(track, 192)
    return max(96, min(256, k))


def audio_plan(track: dict) -> tuple[str, list[str]]:
    """How to re-encode ONE audio track in the precision pass: keep the source
    codec and channel layout whenever possible.

    The README's unimplemented exception is now implemented (owner 2026-11-30):
    * FLAC (and PCM) sources stay lossless FLAC — up to 6 channels is the
      normal case, but FLAC also carries 7.1, so nothing is downmixed;
    * AAC/AC-3/E-AC-3 stay their codec at the source bitrate;
    * MP3/Opus/Vorbis keep their codec; anything exotic falls back to AAC.
    """
    codec = (track.get("codec_name") or "").lower()
    kbps = str(_src_audio_kbps(track)) + "k"
    table = {
        "flac": ("flac", []),
        "pcm_s16le": ("flac", []),
        "pcm_s24le": ("flac", []),
        "pcm_s32le": ("flac", []),
        "pcm_f32le": ("flac", []),
        "aac": ("aac", ["-b:a", kbps]),
        "ac3": ("ac3", ["-b:a", kbps]),
        "eac3": ("eac3", ["-b:a", kbps]),
        "mp3": ("libmp3lame", ["-q:a", "2"]),
        "opus": ("libopus", ["-b:a", kbps]),
        "vorbis": ("libvorbis", ["-q:a", "4"]),
    }
    return table.get(codec, ("aac", ["-b:a", AUDIO_BITRATE]))


def _stamp(seconds: float) -> str:
    """HH.MM.SS.mmm — dots instead of colons: `:` is illegal on Windows."""
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s0, ms = divmod(ms, 1000)
    return f"{h:02d}.{m:02d}.{s0:02d}.{ms:03d}"


def trim_output_path(src: str, kept: list[tuple[int, int]] | None = None,
                     fps: Fraction | None = None) -> str:
    """`<dir>/<name>.trim start …--end …<ext>` next to the source.

    The kept span is written into the name (owner 2026-11-30) so several cuts
    of the same video do not overwrite each other and the times are visible in
    the file list.
    """
    d, base = os.path.split(src)
    stem, ext = (base, "")
    if "." in base:
        stem, _, ext = base.rpartition(".")
        ext = "." + ext
    suffix = ""
    if kept and fps:
        first, last = kept[0][0], kept[-1][1]
        suffix = (f" start {_stamp(float(first) / float(fps))}"
                  f"--end {_stamp(float(last) / float(fps))}")
    return os.path.join(d, f"{stem}.trim{suffix}{ext or '.mkv'}")


def audio_samples(frame: int, sample_rate: int, fps: Fraction) -> int:
    return round(Fraction(frame) * Fraction(sample_rate, 1) / fps)


def build_filter_graph(info: MediaInfo, kept: list[tuple[int, int]],
                       height: int | None = None,
                       fps: float | None = None,
                       tracks: list[int] | None = None,
                       merge: bool = False) -> str:
    """filter_complex string: video chain + one atrim chain per audio track.

    `tracks` restricts the audio chains to the selected source tracks; with
    `merge` and 2+ selected tracks their concat chains are summed into ONE
    mixed output (`[mixout]`, owner 2026-12-11: "let merge selected tracks").
    """
    parts: list[str] = []
    # video
    vlabels = []
    for i, (s, e) in enumerate(kept):
        lbl = f"v{i}"
        post = ""
        if height:
            post += f",scale=-2:{int(height)},setsar=1"
        if fps:
            post += f",fps={float(fps):.6g}"
        parts.append(f"[0:v]trim=start_frame={s}:end_frame={e},"
                     f"setpts=PTS-STARTPTS{post}[{lbl}]")
        vlabels.append(lbl)
    parts.append("".join(f"[{l}]" for l in vlabels) +
                 f"concat=n={len(kept)}:v=1:a=0[vout]")
    # audio: one chain per track, sample-exact cuts
    fps = info.fps
    idxs = [a for a in (tracks if tracks is not None
                        else range(len(info.audio_tracks)))]
    for a in idxs:
        sr = info.audio_tracks[a]["sample_rate"] or 44100
        alabels = []
        for i, (s, e) in enumerate(kept):
            smp = audio_samples(s, sr, fps)
            smp_e = audio_samples(e, sr, fps)
            lbl = f"a{a}_{i}"
            parts.append(f"[0:a:{a}]atrim=start_sample={smp}:end_sample={smp_e},"
                         f"asetpts=PTS-STARTPTS[{lbl}]")
            alabels.append(lbl)
        parts.append("".join(f"[{l}]" for l in alabels) +
                     f"concat=n={len(kept)}:v=0:a=1[aout{a}]")
    if merge and len(idxs) > 1:
        # normalize=0 sums the levels (no averaging dip); the limiter keeps a
        # couple of loud tracks from clipping the mix
        parts.append("".join(f"[aout{a}]" for a in idxs) +
                     f"amix=inputs={len(idxs)}:duration=longest:normalize=0,"
                     f"alimiter=limit=0.98[mixout]")
    return ";".join(parts)


def cut_coverage(cuts: list[tuple[int, int]], start: int, end: int) -> float:
    """Fraction of [start, end) covered by the cut ranges (interval math)."""
    if end <= start:
        return 0.0
    total = 0
    for s, e in cuts:
        lo, hi = max(s, start), min(e, end)
        if hi > lo:
            total += hi - lo
    return total / float(end - start)


def unremovable_regions(regions, kept: list[tuple[int, int]],
                        keyframes: list[float], fps: Fraction,
                        duration_frames: int) -> list[tuple[int, int]]:
    """Deleted spans the KEYFRAME cut cannot remove.

    A fast cut can only split on keyframes: when a removal holds a single
    keyframe the segment bounds cover the whole removal, so the instant cut
    keeps it. Those spans are hatched in the UI and get no triangle (owner
    2026-12-03).
    """
    if not keyframes:
        return []
    cuts = keyframe_ranges(kept, keyframes, fps, duration_frames)
    out = []
    for r in regions:
        if not getattr(r, "deleted", False):
            continue
        a = max(0, int(r.start))
        b = min(int(r.end), int(duration_frames))
        if b - a < 2:
            continue
        if cut_coverage(cuts, a, b) >= 0.99:
            out.append((a, b))
    return out


def keyframe_ranges(kept: list[tuple[int, int]], keyframes: list[float],
                    fps: Fraction, duration_frames: int
                    ) -> list[tuple[int, int]]:
    """A keyframe cut can only start on a keyframe: each kept range becomes
    [keyframe at/before start, keyframe at/after end] — the extra material lies
    inside the REMOVED regions around it (owner 2026-11-30)."""
    if not keyframes:
        return list(kept)
    f = float(fps)
    out = []
    for i, (s, e) in enumerate(kept):
        t_s, t_e = s / f, e / f
        # the removed regions around this kept range — a cut may never reach
        # past them (that is how the preview used to run through a removal,
        # owner 2026-12-03)
        lo = kept[i - 1][1] if i > 0 else 0
        hi = kept[i + 1][0] if i + 1 < len(kept) else duration_frames
        # start: the LAST keyframe strictly inside the removal before it
        inside_s = [k for k in keyframes if lo / f - 1e-6 <= k < t_s - 1e-6]
        start = int(round(inside_s[-1] * f)) if inside_s else lo
        # end: the FIRST keyframe STRICTLY inside the removal after it. The
        # removal's far edge is the kept start and must never be used — a
        # keyframe sitting exactly there would keep the whole removal
        # (owner report 2026-12-03: region played back with one triangle).
        inside_e = [k for k in keyframes
                    if t_e + 1e-6 < k < hi / f - 1e-6]
        end = int(round(inside_e[0] * f)) if inside_e else e
        if not inside_s and not inside_e:
            start = s
        out.append((max(0, start), min(max(end, e), duration_frames)))
    return out


def build_copy_list(src: str, kept: list[tuple[int, int]], fps: Fraction,
                    path: str) -> str:
    """ffmpeg concat list with inpoint/outpoint per kept range.

    This is the lossless-cut recipe: one ffmpeg run, `-c copy`, cut points
    snapped to the nearest preceding keyframe, no encoder involved at all
    (owner requirement 2026-11-29).
    """
    escaped = src.replace("'", "'\\''")
    with open(path, "w", encoding="utf-8") as f:
        for s, e in kept:
            f.write(f"file '{escaped}'\n")
            f.write(f"inpoint {float(Fraction(s) / fps):.6f}\n")
            f.write(f"outpoint {float(Fraction(e) / fps):.6f}\n")
    return path


def build_part_command(src: str, start: int, end: int, fps: Fraction,
                       out: str) -> list[str]:
    """One kept range, extracted with an INPUT seek (instant on any container).

    The concat demuxer's inpoint/outpoint made ffmpeg walk the file from the
    start for every range — minutes on a 2 h AV1 recording, while LosslessCut
    does the same cut in seconds (tester report 2026-11-30). `-ss` before `-i`
    seeks the index instead, and `-copyts -start_at_zero` keeps the part's
    timestamps starting at zero so the concat stays sane.
    """
    t0 = float(Fraction(start) / fps)
    dur = float(Fraction(end - start) / fps)
    return [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y",
            "-ss", f"{t0:.6f}", "-i", src, "-t", f"{dur:.6f}",
            "-map", "0", "-c", "copy", "-copyts", "-start_at_zero",
            "-avoid_negative_ts", "make_zero",
            "-f", _muxer_format(out), out]


def build_concat_files_command(parts: list[str], list_file: str,
                               out: str) -> list[str]:
    return [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", list_file,
            "-map", "0", "-c", "copy", "-map_metadata", "0",
            "-f", _muxer_format(out), out]


def build_copy_command(list_file: str, out: str) -> list[str]:
    """Stream-copy concat: every stream, no re-encode, parameters untouched."""
    return [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", list_file,
            "-map", "0", "-c", "copy",
            "-progress", "pipe:1", "-nostats",
            "-f", _muxer_format(out), out]


# what each container can actually carry (a webm holds VP8/VP9/AV1 + Opus/
# Vorbis only: writing H.264/AAC into it fails with "Invalid argument" and an
# empty file — owner report 2026-11-30 on macOS)
_CONTAINER_VIDEO = {
    "webm": {"vp8", "vp9", "av1"},
    "mp4": {"h264", "hevc", "av1", "mpeg4"},
    "mov": {"h264", "hevc", "av1", "mpeg4", "prores"},
    "matroska": None,            # anything
}
_CONTAINER_AUDIO = {
    "webm": {"opus", "vorbis"},
    "mp4": {"aac", "ac3", "eac3", "mp3", "alac", "opus", "flac"},
    "mov": {"aac", "ac3", "eac3", "mp3", "alac", "pcm_s16le", "pcm_s24le"},
    "matroska": None,
}


def codec_family(encoder_name: str) -> str:
    """Encoder id -> stream codec family (libx264/h264_nvenc -> h264), so the
    container compatibility check compares families, not encoder names."""
    n = (encoder_name or "").lower()
    if "265" in n or "hevc" in n:
        return "hevc"
    if "264" in n:
        return "h264"
    if "av1" in n:
        return "av1"
    if "vp9" in n:
        return "vp9"
    if "vp8" in n:
        return "vp8"
    if "prores" in n:
        return "prores"
    if "mpeg4" in n:
        return "mpeg4"
    return n


def container_accepts(muxer: str, vcodec: str, acodecs: list[str]) -> bool:
    v = _CONTAINER_VIDEO.get(muxer)
    a = _CONTAINER_AUDIO.get(muxer)
    if v is not None and vcodec not in v:
        return False
    if a is not None and any(c not in a for c in acodecs):
        return False
    return True


def container_plan(info: MediaInfo, out: str, encoder: str) -> tuple[str, dict]:
    """(output path, forced codecs) that keep the SOURCE's format when possible.

    Owner rule 2026-11-30: "ideally same format as originally must be used, use
    mkv as fallback". A .webm re-encode therefore becomes VP9 + Opus inside
    webm; only when that encoder is missing does the result move to matroska.
    """
    muxer = _muxer_format(out)
    plan = precision_plan(info, encoder)
    acodecs = [audio_plan(t)[0] for t in info.audio_tracks] or ["aac"]
    if container_accepts(muxer, codec_family(plan["codec"]),
                         [codec_family(c) for c in acodecs]):
        return out, {}
    names = _available_encoders()
    if muxer == "webm" and "libvpx-vp9" in names and "libopus" in names:
        return out, {"codec": "libvpx-vp9", "audio_codec": "libopus"}
    # fallback: matroska takes every codec
    return os.path.splitext(out)[0] + ".mkv", {}


def _muxer_format(out_path: str) -> str:
    """ffmpeg muxer format from the target extension (.part must not rely on
    extension probing — ffmpeg cannot sniff a non-standard suffix)."""
    base = out_path[:-5] if out_path.endswith(".part") else out_path
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return {"mkv": "matroska", "mp4": "mp4", "mov": "mov", "webm": "webm",
            "m4v": "mp4", "m4a": "mp4"}.get(ext, "matroska")


def source_video(info: MediaInfo) -> dict:
    return next((s for s in info.streams if s.get("codec_type") == "video"), {})


def _kbps(stream: dict, default: int) -> int:
    """Stream bitrate in kbit/s; ffprobe writes 0 for VBR mkv streams, so a
    non-usable value falls back to `default`."""
    try:
        k = int(stream.get("bit_rate") or 0) // 1000
    except (TypeError, ValueError):
        return default
    return k if k >= 8 else default


def _available_encoders() -> set[str]:
    from .gpu import _encoder_names
    try:
        return _encoder_names(_resolve("ffmpeg"))
    except Exception:                          # noqa: BLE001
        return set()


def precision_plan(info: MediaInfo, encoder: str,
                   available: set[str] | None = None) -> dict:
    """What the re-encode should keep from the source (owner 2026-11-29).

    - same codec family (H.264 stays H.264, HEVC stays HEVC) via the selected
      vendor encoder,
    - same pixel format when the encoder can take it,
    - video bitrate capped at 90 % of the source videobitrate, audio at most
      the source's per-track rate: a shorter clip is then ALWAYS smaller,
    - source container/muxer and metadata.
    """
    v = source_video(info)
    src_kbps = _kbps(v, 0)
    if src_kbps < 100:                     # missing/VBR -> derive from the file
        src_kbps = max(400, int(_file_kbps(info, 1000)))
    target = int(src_kbps * 0.9)
    audio_kbps = min(256, max(96, _kbps(info.audio_tracks[0], 128)
                              if info.audio_tracks else 128))
    pix = v.get("pix_fmt") or "yuv420p"
    codec = encoder_for_source(encoder, v.get("codec_name"))
    # the ffmpeg build may not carry the matching generation (an AV1 source on
    # a build without av1_nvenc): fall back to the vendor's H.264, never to a
    # codec that does not exist (tester report 2026-11-30)
    names = available if available is not None else _available_encoders()
    if names and codec not in names:
        from .gpu import _FAMILY
        vendor_h264 = _FAMILY.get(encoder, {}).get("h264")
        codec = vendor_h264 if vendor_h264 in names else "libx264"
    # hardware H.264 encoders (amf/qsv/nvenc) only take 8-bit 4:2:0 — passing
    # a 10-bit source format made AMF fail with "Conversion failed!"
    # (tester report 2026-11-30)
    if "hevc" not in codec and "265" not in codec:
        pix = "nv12" if codec.endswith("_amf") or codec.endswith("_qsv") else "yuv420p"
    elif pix not in ("yuv420p10le", "p010le", "yuv420p", "nv12"):
        pix = "yuv420p"
    return {"codec": codec,
            "target_kbps": target, "pix_fmt": pix, "audio_kbps": audio_kbps,
            "src_codec": v.get("codec_name")}


def _file_kbps(info: MediaInfo, default: int) -> int:
    """Overall source bitrate from the file size (ffprobe often omits bit_rate
    on mkv streams)."""
    try:
        size = os.path.getsize(info.path)
        dur = float(info.duration_sec or 0)
        return int(size * 8 / dur / 1000) if dur > 0 else default
    except (OSError, TypeError, ValueError, AttributeError):
        return default


def build_command(src: str, info: MediaInfo, kept: list[tuple[int, int]],
                  out: str, encoder: str = "libx264",
                  gpu_index: int | None = None,
                  settings: dict | None = None) -> list[str]:
    """Frame-accurate pass that keeps the source's parameters and cannot grow.

    Codec family, pixel format and container come from the source, the video
    bitrate is capped below the source's, audio never exceeds the source rate.
    """
    plan = precision_plan(info, encoder)
    settings = settings or {}
    if settings.get("video_kbps"):
        plan["target_kbps"] = int(settings["video_kbps"])
    if settings.get("codec"):              # container-driven override (webm)
        plan["codec"] = settings["codec"]
    enc = plan["codec"]
    _enc, _extra = encoder_args(encoder, gpu_index)
    # audio track selection (owner 2026-12-11): the precision dialog lists the
    # source tracks by name; unchecked tracks are dropped, and 2+ checked with
    # Merge on become ONE mixed output track
    sel = settings.get("audio_tracks")
    idxs = [a for a in (sel if sel is not None
                        else range(len(info.audio_tracks)))
            if 0 <= a < len(info.audio_tracks)]
    merge = bool(settings.get("audio_merge")) and len(idxs) > 1
    argv = [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", src,
            "-filter_complex", build_filter_graph(
                info, kept, settings.get("height"), settings.get("fps"),
                tracks=idxs, merge=merge),
            "-map", "[vout]"]
    outs = [f"aout{a}" for a in idxs]
    srcs = list(idxs)
    if merge:
        outs = ["mixout"]
        srcs = [idxs[0]]
    for lbl in outs:
        argv += ["-map", f"[{lbl}]"]
    argv += ["-c:v", enc, *bitrate_args(enc, plan["target_kbps"]),
             "-pix_fmt", plan["pix_fmt"]]
    gop_sec = float(settings.get("keyframe_sec") or 0.0)
    if gop_sec > 0:                          # keyframe interval (seconds)
        argv += ["-g", str(max(1, int(round(gop_sec * float(info.fps)))))]
    # per output audio stream: same codec & bitrate as its source track
    for o, a in enumerate(srcs):
        codec, args = audio_plan(info.audio_tracks[a])
        if settings.get("audio_codec"):     # container-driven override (webm)
            codec = settings["audio_codec"]
            args = []
        if settings.get("audio_kbps") and codec not in ("flac",):
            args = ["-b:a", f"{int(settings['audio_kbps'])}k"]
        argv += [f"-c:a:{o}", codec]
        for flag, val in zip(args[::2], args[1::2]):
            argv += [f"{flag}:{o}", val]
    # subtitles ride along only in containers that can carry them: copying an
    # ASS/PGS stream into mp4 is an "Invalid argument" mux failure (tester
    # report 2026-12-01)
    if _muxer_format(out) == "matroska":
        argv += ["-map", "0:s?", "-c:s", "copy"]
    else:
        argv += ["-sn"]
    argv += ["-map_metadata", "0",
             "-progress", "pipe:1", "-nostats",
             "-f", _muxer_format(out), out]   # -f binds the OUTPUT file (.part)
    return argv


class FinalizeError(RuntimeError):
    pass


def _run_child(argv: list[str], err_path: str,
               cancel: callable | None = None,
               on_ms: callable | None = None) -> int:
    """Run one ffmpeg child; stderr -> file (an undrained PIPE deadlocks ffmpeg,
    learned the hard way, 2026-11-27), stdout carries -progress (parsed on a
    reader thread), and the caller's Qt event loop keeps running."""
    errf = open(err_path, "w+b")
    p = subproc.popen(argv, stdout=subprocess.PIPE, stderr=errf)
    last = {"ms": 0}

    def _pump():
        try:
            for line in p.stdout:
                s = line.decode(errors="replace").strip()
                if s.startswith("out_time_ms="):
                    try:
                        last["ms"] = max(last["ms"], int(s.split("=")[1]) // 1000)
                    except ValueError:
                        pass
        except (OSError, ValueError):
            pass

    if p.stdout is not None:
        threading.Thread(target=_pump, daemon=True).start()
    try:
        while p.poll() is None:
            if cancel and cancel():
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                raise FinalizeError("cancelled")
            if on_ms:
                on_ms(last["ms"])
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
            time.sleep(0.05)
    finally:
        errf.close()
        if p.stdout is not None:
            try:
                p.stdout.close()
            except OSError:
                pass
    return p.returncode


def _err_text(err_path: str) -> str:
    """The REASON, not just ffmpeg's tail ("Conversion failed!" alone says
    nothing — tester report 2026-11-30: a hardware encoder wrote no packets)."""
    try:
        with open(err_path, "rb") as f:
            text = f.read().decode(errors="replace")
    except OSError:
        return ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    important = [ln for ln in lines
                 if any(k in ln.lower() for k in
                        ("error", "invalid", "no such", "unable", "not supported",
                         "failed", "could not", "no packets", "nothing was written"))]
    picked = important[-3:] if important else lines[-3:]
    return " | ".join(picked)[:500]


def _audio_selection_changes(info: MediaInfo, settings: dict | None) -> bool:
    """True when the precision settings ask for a different AUDIO stream set.

    The no-cut shortcut copies the source byte-for-byte; that copy is right
    for a plain trim, but in the precision pass it silently ignored the
    dialog's track selection and merge — an uncut file "rendered" identical
    to the source (owner report 2026-12-11: track checks arrived, the render
    looked the same as before).
    """
    if not settings:
        return False
    sel = settings.get("audio_tracks")
    tracks = list(range(len(info.audio_tracks)))
    if sel is not None:
        valid = [a for a in sel if 0 <= a < len(tracks)]
        if len(valid) != len(tracks):
            return True
        tracks = valid
    if settings.get("audio_merge") and len(tracks) > 1:
        return True
    return False


def finalize(src: str, info: MediaInfo, kept: list[tuple[int, int]],
             encoder: str = "libx264", gpu_index: int | None = None,
             cancel: callable | None = None,
             progress: callable | None = None,
             precise: bool = False,
             keyframes: list[float] | None = None,
             settings: dict | None = None) -> str:
    """Trim + concatenate WITHOUT re-encoding, atomically.

    Default: one stream-copy ffmpeg run over a concat list (inpoint/outpoint
    per kept range). A whole-file trim is a plain file copy. The filtered
    encoder pass is only a fallback for sources ffmpeg refuses to copy.
    """
    import shutil
    import tempfile

    if not kept:
        raise FinalizeError("nothing to keep — all regions deleted")
    out = trim_output_path(src, kept, info.fps)
    forced: dict = {}
    if precise:                            # keep the source's format if it fits
        out, forced = container_plan(info, out, encoder)
        settings = {**(settings or {}), **forced}
    tmp = out + ".part"
    total_frames = sum(e - s for s, e in kept) or 1
    total_ms = int(total_frames * 1000 / float(info.fps)) or 1

    # 1) nothing cut away -> byte-identical copy (identical parameters).
    # The precision pass must NOT take this shortcut when it asks for a
    # different audio stream set: the copy would ignore tracks/merge.
    if kept == [(0, info.duration_frames)] and not (precise and _audio_selection_changes(info, settings)):
        if progress:
            progress(total_frames, total_frames)
        shutil.copyfile(src, tmp)
        os.replace(tmp, out)
        return out

    def _on_ms(ms: int):
        if progress:
            done = min(total_frames, int(ms * float(info.fps) / 1000))
            progress(done, total_frames)

    if precise:
        return _finalize_precise(src, info, kept, out, tmp, encoder, gpu_index,
                                 cancel, progress, total_frames, settings)

    # 2) lossless cut: concat list + `-c copy` (ranges snapped to keyframes so
    # the copy always starts on a decodable frame, owner 2026-11-30)
    if keyframes and not precise:
        kept = keyframe_ranges(kept, keyframes, info.fps, info.duration_frames)
    tmp_dir = tempfile.mkdtemp(prefix="vt-finalize-")
    err_log = os.path.join(tmp_dir, "copy.stderr")
    copy_ok = False
    try:
        lst = build_copy_list(src, kept, info.fps,
                              os.path.join(tmp_dir, "list.txt"))
        rc = _run_child(build_copy_command(lst, tmp), err_log, cancel, _on_ms)
        if rc == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, out)
            if progress:
                progress(total_frames, total_frames)
            copy_ok = True
            return out
        copy_err = _err_text(err_log)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if copy_ok:
        return out

    # 3) fallback: filtered re-encode (only when the source cannot be copied)
    return _finalize_precise(src, info, kept, out, tmp, encoder, gpu_index,
                             cancel, progress, total_frames, settings)


def _finalize_precise(src: str, info: MediaInfo, kept: list[tuple[int, int]],
                      out: str, tmp: str, encoder: str,
                      gpu_index: int | None, cancel: callable | None,
                      progress: callable | None, total_frames: int,
                      settings: dict | None = None) -> str:
    """Frame-accurate pass: re-encodes the video (selected encoder) and every
    audio track (AAC 256k) through a filtered concat."""
    argv = build_command(src, info, kept, tmp, encoder, gpu_index, settings)
    err_log = tmp + ".stderr"
    # the encoder path must report progress too (it stayed at 0% — owner
    # report 2026-11-30): _run_child parses `-progress pipe:1` out_time_ms
    duration_ms = max(1, int(total_frames * 1000 / float(info.fps or 25)))

    def _on_ms(ms: int):
        if progress:
            done = min(total_frames, int(ms * float(info.fps or 25) / 1000))
            progress(done, total_frames)

    rc = _run_child(argv, err_log, cancel, _on_ms)
    if rc != 0:
        why = _err_text(err_log)
        os.path.exists(tmp) and os.unlink(tmp)
        os.path.exists(err_log) and os.unlink(err_log)
        # a hardware encoder can refuse this source (0 packets written, e.g.
        # NVENC on an unusual profile): retry once on the CPU encoder so the
        # user still gets the file instead of an error dialog
        if settings.get("codec") != "libx264":
            forced = {**(settings or {}), "codec": "libx264",
                      "audio_codec": "aac"}
            return _finalize_precise(src, info, kept, out, tmp, "libx264", None,
                                     cancel, progress, total_frames, forced)
        raise FinalizeError(f"ffmpeg finalize failed: {why}")
    os.path.exists(err_log) and os.unlink(err_log)
    if progress:
        progress(total_frames, total_frames)
    os.replace(tmp, out)
    return out
