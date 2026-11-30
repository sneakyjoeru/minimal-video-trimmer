# Minimal Video Trimmer

<p align="center"><img src="docs/screenshot.webp" alt="Minimal Video Trimmer" width="900"></p>


A simple GUI video trimmer: preview the current frame, scrub on the audio
waveform, mark regions to delete, finalize into `<name>.trim.<ext>` next to
the source with **all audio tracks preserved**. Built on ffmpeg-in-PATH with
GPU-accelerated encode (Intel/AMD/NVIDIA auto-detected, main GPU default,
secondary selectable). One source tree, portable app per OS (Windows/macOS/Linux).

## Usage

1. **Open a video.** The window starts with an empty preview area: press
   **Add file…** or drop a video onto it. A path on the command line opens
   directly. The waveform streams in while ffmpeg decodes (background), the
   GPU/encoder list fills itself in a moment later, and nothing blocks the
   window — on Windows every ffmpeg/ffprobe child runs hidden (no console
   windows, ever).

2. **Look around.**
   - Click/drag the playhead to scrub; the picture is fitted to the preview
     area over a diagonal-stripe backdrop and updates from the playback pipe.
   - Mouse wheel zooms (stops at "whole file fits the window"); **drag left or
     right** on the timeline pans the zoomed view.
   - `Space` play/pause (frame-accurate preview). The **purple play button**
     previews the *keyframe cut* instead — each kept segment starts at the
     keyframe before the cut, exactly like the instant cut will keep. Both
     play from the current position.
   - `←` / `→` step one frame, `↑` / `↓` step one second.
   - Sound plays via QtMultimedia, kept within ~400 ms of the frame.

3. **Mark what to cut.**
   - **X / S / I** or a **double-click** drops a marker (up to 256). Markers
     are marks only — nothing is highlighted or deleted between them.
   - Each marker has a **✕** badge (delete it) and a **≡** grip (drag it).
   - **Delete region** marks the span between the closest left and right
     markers as skipped (red); **Restore region** brings it back. Start and end
     of the video count as markers. **Right-clicking the timeline** does the
     same: on a red segment it restores it, anywhere else it deletes the span.
   - `Ctrl+Z` / Undo steps back through region and marker changes.

4. **Cut it.**
   - **Precision cut** — frame-accurate: re-encodes the video with the
     selected encoder (same codec family as the source when the GPU supports
     it, bitrate capped below the source) and keeps each audio track's codec
     and channel layout (FLAC/PCM stays lossless FLAC, AAC/AC-3/E-AC-3/MP3/
     Opus/Vorbis keep theirs), plus subtitles and metadata. Always smaller
     than the source for a shorter clip.
   - **Keyframe cut** — instant stream copy, no re-encoding at all: every
     stream is copied untouched and cuts snap to keyframes (the purple
     triangles on the timeline show exactly where). The button shows an
     hourglass while it works, then a green tick.
   Both write `<name>.trim.<ext>` next to the source, atomically.

5. **Pick the encoder.** One entry per GPU with the real device name (main
   first), plus `CPU (libx264)`. `--checktools` prints every encoder probe
   and every directory searched for ffmpeg.

### How long a cut takes

- **Keyframe cut** touches only the kept spans: ffmpeg seeks to each inpoint and
  copies, so the cost scales with the KEPT duration, not the source length (a
  2-hour AV1 file trimmed to a few minutes finishes in seconds).
- **Precision cut** must decode and re-encode exactly the kept spans, plus one
  audio encoder per audio track — that is where the CPU goes on long or
  multi-audio sources, and the GPU only handles the video encode step.
  There is no hardware *decode* path, so AV1/HEVC sources pay CPU for decoding
  regardless of the cut mode.

## Limitations (v1)

- **Keyframe cut is keyframe-accurate, not frame-accurate.** A stream copy can
  only start decoding on a keyframe, so each kept span begins at the keyframe
  at/just before it (the purple triangles on the timeline show where) and ends
  at the next keyframe — a fraction of a second around a cut can shift. Use the
  precision cut when the exact frame matters.
- **Precision cut re-encodes** (a filtered concat cannot stream-copy): it keeps
  the source codec family, pixel format, resolution, fps and container, caps
  the video bitrate below the source and keeps each audio track's codec/channel
  layout (FLAC/PCM stays lossless FLAC, up to 6 channels untouched, 7.1 fine;
  AAC/AC-3/E-AC-3/MP3/Opus/Vorbis keep theirs; exotic codecs fall back to AAC).
  Subtitles are copied as-is, so a subtitle can run a little past its cut.
- Encoder list is one entry per GPU with the device name where the OS reports
  it; AMD AMF has no device index (encodes on the main GPU) and Intel QSV
  secondary devices are OS-specific.
- A source whose extension has no matching ffmpeg container is written with a
  matroska container inside the `.trim.<ext>` name.
- Output always lands next to the source as `<name>.trim.<ext>`; an existing
  file of that name is replaced atomically (`.part` → rename), the source is
  never modified.
- The GPU probe list is built when the window opens and runs in the background;
  until it finishes the selector offers `CPU (libx264)`.
- macOS: the bundle is unsigned, so the first launch needs right-click → Open.
  Windows: the folder build must keep `_internal/` beside the exe.
- Very large sources are limited by disk/IO rather than by the app: the
  waveform is decoded once and cached in a temp dir that is removed on exit.

## Windows build — always from the NAS

The unpacked Windows build lives **only** on the NAS share:

```
D:\Programs\minimal-video-trimmer        (NAS: /volume1/Data/Programs/minimal-video-trimmer)
```

Every Windows release is unpacked there (owner rule 2026-11-30): copy the zip's
`minimal-video-trimmer/` contents into that folder, keep `_internal/` beside the
exe, and refresh `VERSION.txt` with the tag + zip sha256. Do not unpack it on a
local disk.

## Per-OS build (from this source tree)

Production contract: the app requires ffmpeg/ffprobe in PATH on the user
machine; builds below used dev-container fallbacks for tests only.

- **Linux** (Debian 12 container here):
  `python -m PyInstaller --onefile --windowed --name video-trimmer
  --exclude-module PySide6.QtMultimedia app/main.py`
  → `dist/video-trimmer --selftest` must print `selftest ok`.
- **Windows** (n150w): same PyInstaller line run from `%TEMP%\vtwin` with
  ffmpeg on PATH; `dist\video-trimmer.exe --selftest`. **Status: built and
  selftest-green on n150w; full test suite green; real h264_qsv (Intel main
  GPU) Finalize replayed on the box.** For a build that is launched straight
  from a network share, use `--onedir` instead of onefile: a single-file exe
  reads its own embedded archive at startup, which intermittently fails over
  SMB ("Could not load PyInstaller's embedded PKG archive"). The shipped
  Temp-Mirror folder build is onedir for that reason (2026-11-28).
- **macOS** (mac box): same line plus
  `--osx-bundle-identifier live.sneakyjoe.videotrimmer`, then
  `ditto -c -k --keepParent dist/video-trimmer.app video-trimmer-mac.zip`.
  Unsigned: first run needs `xattr -dr com.apple.quarantine video-trimmer.app`
  (or right-click → Open). **Status: built and selftest-green on the mac box
  (2026-11-27, Python 3.9 + pip-installed PyInstaller/PySide6); the shipped
  artifact is dist/video-trimmer-mac.zip.**

Tests: `QT_QPA_PLATFORM=offscreen python -m pytest -q` (dev container also
needs `LD_LIBRARY_PATH=/tmp/vtlibs`).

## Development notes

- Everything on the timeline is integer FRAMES; fps is a `Fraction` from
  ffprobe `r_frame_rate` (frame = round(sec·fps), sec = frame/fps).
- Waveform peaks are extracted once (ffmpeg → 8 kHz mono s16le, 10 ms peak
  windows) and cached in a `.vwv` sidecar beside the source.
- Frame-exact scrub recipe (proved against the trim-filter reference):
  input-side `-ss <frame_time>` before `-i` + `trim=start_frame=0:end_frame=1`
  after it with `-map 0:v`.
- Playback runs exactly one ffmpeg child per kept segment (rawvideo rgb24
  pipe); deleted regions are skipped by construction, the playhead never
  enters a gap.
