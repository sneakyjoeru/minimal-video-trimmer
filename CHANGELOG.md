# Changelog

All notable changes to **Minimal Video Trimmer**. Newest first.

## v1.0.11 — 2026-11-30

### Fixed
- **AMF/hardware H.264 re-encode failed** (“Conversion failed!”) when the source
  was 10-bit or a non-8-bit format: hardware H.264 encoders now always get
  `nv12`/`yuv420p`, and 10-bit is only requested for HEVC encoders.
- **Keyframe cut ranges are keyframe-bounded.** Each kept span starts on the
  keyframe at/just before it and ends on the keyframe at/after it — that extra
  material falls inside the removed regions around the clip — and the same
  ranges drive the keyframe preview play button, so preview equals result.

## v1.0.10 — 2026-11-30

### Fixed
- **macOS hardware encoding on Apple silicon.** The encoder list now includes
  `hevc_videotoolbox` alongside `h264_videotoolbox` (M-series do both in
  hardware), the VideoToolbox probes try `-pix_fmt nv12` and `-allow_sw 0`,
  and the entries are offered whenever ffmpeg reports the encoder on macOS —
  a sandboxed probe failing no longer hides working hardware.

## v1.0.9 — 2026-11-29

### Fixed
- Keyframe playback starts at the current playhead position (and resumes at the
  next kept segment when the playhead sits inside a removed span), not from the
  beginning of the clip.

## v1.0.8 — 2026-11-29

### Changed
- Keyframe-cut affordances are **purple**: the second play button (keyframe
  preview) now has its own purple play/pause icon, and the cut markers on the
  timeline are purple triangles pointing up along the bottom edge — they sit
  where the instant cut will really start (inside the removed span).
- **Precision cut** sits to the left of **Keyframe cut**.

## v1.0.7 — 2026-11-29

### Added
- **Two play modes**: the normal play/`Space` previews the frame-accurate
  (precision) result, the second play button previews the KEYFRAME cut — each
  kept segment starts at the keyframe before the cut, so you see exactly what
  the instant cut keeps.
- **Cut status on the button**: an hourglass icon and “Working… (click to
  cancel)” while a cut runs, then a green tick with “Done” for three seconds.
  Clicking the running button cancels instead of starting a second cut.

## v1.0.6 — 2026-11-29

### Added
- **Keyframe-cut preview**: small pink triangles along the bottom of the
  timeline show where a keyframe cut will actually start (the keyframe at or
  just before each kept range), so the difference from a precision cut is
  visible before you press the button.

### Changed
- GPU selector is wider and taller — device names are readable instead of
  being clipped.

## v1.0.5 — 2026-11-29

### Added
- **Two finalize modes.**
  - **Keyframe cut** (instant): stream copy, no re-encode, every stream keeps
    the source parameters. Cuts snap to the nearest keyframe, so a fraction of
    a second can shift at each cut.
  - **Precision cut**: frame-accurate re-encode that keeps as much of the
    source as possible — same codec family (H.264 stays H.264, HEVC stays
    HEVC), same pixel format, resolution, fps and container, with the video
    bitrate capped at 90 % of the source's and audio never above its rate, so
    a shorter clip is always a smaller file. Slower than a keyframe cut.
  Both buttons explain this in their tooltips.

## v1.0.4 — 2026-11-29

### Added
- **Right-click on the timeline** deletes the segment between the closest
  markers; right-click on a red (skipped) segment restores it. The Delete-region
  button tooltip says so.
- **Window size and screen position are remembered** through the OS settings
  store (Windows registry / macOS plist / `~/.config` ini) — nothing is written
  next to the executable.

## v1.0.3 — 2026-11-29

### Changed
- **Finalize no longer re-encodes.** The trim + concatenation runs as a stream
  copy (concat list with `inpoint`/`outpoint`, `-c copy`): codec, resolution,
  fps, bitrate and every audio track come out exactly as they went in, and a
  10-second trim of a 20-second file is roughly half the size instead of
  near-original. A whole-file trim is a byte-identical copy. CPU stays near
  zero while finalizing.
  Trade-off of a lossless cut: cut points land on the nearest preceding
  keyframe, so a fraction of a second around a cut can shift; the filtered
  encoder path remains only as a fallback for sources ffmpeg cannot copy.
- **Play/pause button redrawn with QPainter** (a triangle / two bars) instead of
  font glyphs, which rendered inconsistently and looked broken.

## v1.0.2 — 2026-11-29

### Changed
- **GPU detection starts with the window** and keeps running in the background
  while you work; the encoder selector shows `CPU (libx264)` until the probes
  finish, and opening a file never starts a second round.
- **Faster start-up.** The window is built and shown before anything else: the
  QtMultimedia import and the audio player are created on first playback, and
  the ffmpeg/ffprobe check runs after the window is up (a dialog appears only
  if something is actually missing).

### Fixed
- Worker results (GPU list, streamed waveform) reach the GUI through timers
  instead of cross-thread signals — a queued slot on a window being closed
  could take the process down with an access violation.

## v1.0.1 — 2026-11-29

### Changed
- **GPU detection is lazy.** Nothing is probed while the window opens; detection
  starts once a file is loaded, runs once, and the encoder selector offers
  `CPU (libx264)` from the first moment, so editing is never blocked.
- macOS build script selftests the renamed bundle (`minimal-video-trimmer.app`).

## v1.0.0 — 2026-11-29

First public release: ready-to-run packages for Windows, macOS and Linux.

### Core editing
- Frame preview on top, waveform timeline below, three marker/segment buttons.
- Source-length timeline that never shrinks; only the mouse wheel zooms and
  zooming out stops at "whole file fits the window"; drag pans the zoomed view.
- Draggable/clickable playhead that takes the colour of the region under it.
- Markers: up to 256, hotkeys **X / S / I**, double-click adds one, each marker
  has a `✕` badge (delete) and a `≡` grip (drag it along the timeline).
- Regions: `Delete region` marks the span between the closest markers (clip
  start/end count as markers) as skipped; `Restore region` brings it back for
  playback *and* the final cut. Only skipped segments are coloured.
- `Ctrl+Z` / Undo over region and marker changes.

### Playback
- Gap-skipping playback with exactly one ffmpeg child; wall-clock catch-up
  pacing; `Space` play/pause; `←/→` one frame; `↑/↓` one second.
- Sound during playback via QtMultimedia, drift-corrected and throttled so it
  can never freeze the UI (silent-but-working without an audio backend).
- Preview drawn from the playback pipe (no re-scrub per frame), explicit
  `bytesPerLine` so rows are never sheared.
- Loading a new file resets the playback engine; drawing the timeline no longer
  blocks the UI.

### Finalize
- `<name>.trim.<ext>` written atomically via `.part`; every audio track mapped
  and re-encoded to AAC 256k; progress on the button from a main-thread timer;
  a second click cancels the encode instead of starting another one.
- Encoder selection lists one entry per GPU with the real device name (WMI on
  Windows), plus the CPU fallback; `--checktools` prints a per-encoder verdict
  and every directory searched for ffmpeg.

### Packaging & platform fixes
- Windows: folder (`--onedir`) build — a single-file exe cannot reliably read
  its own embedded archive from a network share; all ffmpeg/ffprobe children run
  with `CREATE_NO_WINDOW` (no console windows, ever).
- ffmpeg lookup beyond the process PATH: Windows registry PATH (stale Explorer
  sessions), the app's own folder, winget/chocolatey/scoop/`C:\ffmpeg`, and
  `/opt/homebrew/bin` + `/usr/local/bin` on macOS (Finder launches).
- Waveform cache lives in a temp dir removed on exit — nothing is written next
  to your videos.
- Crash hardening: unhandled exceptions and slot errors go to
  `video-trimmer-error.log` instead of dying silently.
