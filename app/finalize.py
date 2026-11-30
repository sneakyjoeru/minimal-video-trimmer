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
                       fps: float | None = None) -> str:
    """filter_complex string: video chain + one atrim chain per audio track."""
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
    for a, track in enumerate(info.audio_tracks):
        sr = track["sample_rate"] or 44100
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
    return ";".join(parts)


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
    for s, e in kept:
        t_s = s / f
        prev = [k for k in keyframes if k <= t_s + 1e-6]
        start = int(round(prev[-1] * f)) if prev else s
        nxt = [k for k in keyframes if k >= e / f - 1e-6]
        end = int(round(nxt[0] * f)) if nxt else e
        end = min(max(end, e), duration_frames)
        out.append((max(0, start), end))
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
    enc = plan["codec"]
    _enc, _extra = encoder_args(encoder, gpu_index)
    argv = [_resolve("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", src,
            "-filter_complex", build_filter_graph(
                info, kept, settings.get("height"), settings.get("fps")),
            "-map", "[vout]"]
    for a in range(len(info.audio_tracks)):
        argv += ["-map", f"[aout{a}]"]
    argv += ["-c:v", enc, *bitrate_args(enc, plan["target_kbps"]),
             "-pix_fmt", plan["pix_fmt"]]
    # per-track audio: same codec & bitrate as the source where possible
    for a, track in enumerate(info.audio_tracks):
        codec, args = audio_plan(track)
        if settings.get("audio_kbps") and codec not in ("flac",):
            args = ["-b:a", f"{int(settings['audio_kbps'])}k"]
        argv += [f"-c:a:{a}", codec]
        for flag, val in zip(args[::2], args[1::2]):
            argv += [f"{flag}:{a}", val]
    argv += ["-map", "0:s?", "-c:s", "copy",     # subtitles ride along
             "-map_metadata", "0",
             "-progress", "pipe:1", "-nostats",
             "-f", _muxer_format(out), out]   # -f binds the OUTPUT file (.part)
    return argv


class FinalizeError(RuntimeError):
    pass


def _run_child(argv: list[str], err_path: str,
               cancel: callable | None = None,
               on_ms: callable | None = None) -> int:
    """Run one ffmpeg child; stderr -> file (an undrained PIPE deadlocks ffmpeg,
    learned on n150w 2026-11-27), stdout carries -progress (parsed on a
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
    try:
        with open(err_path, "rb") as f:
            return f.read()[-400:].decode(errors="replace")
    except OSError:
        return ""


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
    tmp = out + ".part"
    total_frames = sum(e - s for s, e in kept) or 1
    total_ms = int(total_frames * 1000 / float(info.fps)) or 1

    # 1) nothing cut away -> byte-identical copy (identical parameters)
    if kept == [(0, info.duration_frames)]:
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
    rc = _run_child(argv, err_log, cancel)
    if rc != 0:
        why = _err_text(err_log)
        os.path.exists(tmp) and os.unlink(tmp)
        os.path.exists(err_log) and os.unlink(err_log)
        raise FinalizeError(f"ffmpeg finalize failed: {why}")
    os.path.exists(err_log) and os.unlink(err_log)
    if progress:
        progress(total_frames, total_frames)
    os.replace(tmp, out)
    return out
