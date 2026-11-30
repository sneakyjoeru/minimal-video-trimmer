# Minimal Video Trimmer

<p align="center"><img src="docs/screenshot.webp" alt="Minimal Video Trimmer" width="900"></p>


A simple GUI video trimmer: preview the current frame, scrub on the audio
waveform, mark regions to delete, finalize into `<name>.trim.<ext>` next to
the source with **all audio tracks preserved**. Built on ffmpeg-in-PATH with
GPU-accelerated encode (Intel/AMD/NVIDIA auto-detected, main GPU default,
secondary selectable). One source tree, portable app per OS (Windows/macOS/Linux).

## Usage

1. `video-trimmer` — the window opens with an empty preview area: press
   **Add file…** inside it or drop a video onto it (no startup dialog). A path
   on the command line is opened directly.
2. The window opens immediately; encoder detection and the audio analysis run
   in the background. The waveform streams in while ffmpeg decodes, so a long
   file on a network share starts drawing at once instead of showing nothing.
   On Windows every ffmpeg/ffprobe child runs with `CREATE_NO_WINDOW` — no
   console windows flash at startup or while scrubbing (2026-11-28).
   Playback has sound (QtMultimedia, kept within 400 ms of the presented
   frame; silent-and-working when the platform has no audio backend) and the
   picture is fitted to the preview area, which sits on a diagonal 3 px stripe
   backdrop.
3. Scrub: click/drag the colored playhead line on the waveform; mouse wheel
   zooms the waveform around the cursor; a click jumps to frame.
3. `Set marker` (**X** / **S** / **I**) drops marks; up to 256. Markers are
   marks only: segments between them are NEVER highlighted or deleted. Each
   marker carries a ✕ badge on top that deletes exactly that marker
   (`Delete marker` removes the one nearest the playhead). `Delete region` /
   `Restore region` act ONLY on the span between the closest left and right
   markers — that span becomes a red skipped segment, or returns to playback
   and the final cut. `Ctrl+Z` / `Undo` steps back through region+marker
   changes. `Space` plays/pauses; `←`/`→` step 1 frame; `↑`/`↓` step by
   keyframe.
4. `Delete segment` marks the region under the playhead as removed (skipped
   during playback, excluded from the output); `Restore region` puts it back —
   it plays and is included in the final cut again. The timeline axis is the
   source length and never shrinks; only the mouse wheel zooms, and zooming
   out stops at "whole file fits the window".
5. Pick the encoder from the GPU dropdown (main GPU first, `CPU (libx264)`
   last). `Finalize` writes `<dir>/<name>.trim.<ext>` atomically (via
   `.part`), re-encoding video with the selected GPU encoder and every audio
   track to AAC 256k.

Requirements: **ffmpeg and ffprobe must be findable** on your machine — the
app looks in process PATH first, then the CURRENT PATH from the Windows
registry (a PATH edited after Explorer started is invisible to double-clicks),
then its own folder (dropping `ffmpeg.exe`/`ffprobe.exe` next to
`video-trimmer.exe` is a valid install), then the standard install dirs
(winget, chocolatey, scoop, `C:\ffmpeg`). Missing tools produce a blocking
dialog with the install hint and the path of a diagnostics file, never a
crash. `video-trimmer --checktools` prints what resolved and every directory
searched (added 2026-11-27 after the first SneakyPC run reported ffmpeg
missing although it is in PATH).

## Limitations (v1)

- Audio is re-encoded to AAC 256k (a filtered concat cannot stream-copy);
  the FLAC-for->6ch mkv exception is not implemented in v1 (always AAC).
- The startup GPU probe runs on the GUI thread (up to ~2 min on a hung GPU:
  8 candidate probes x 15 s timeout, main GPU first).
- Subtitles and chapter markers are dropped in v1 (stream-copy fast path
  passes them through when cuts land on keyframes).
- Video is re-encoded (H.264) on the keyframe fast path too; the stream-copy
  fast path activates only when every cut lands on a keyframe.
- A source whose extension has no matching ffmpeg container writes the
  `.trim.<ext>` file with a matroska container inside (name kept, container
  adapted — review #11).
- Multi-GPU selection: NVIDIA `-gpu N` and macOS device index; AMD AMF has no
  device index (a secondary AMD is warned once and encodes on the main GPU);
  Intel QSV secondary devices are OS-specific.
- The app writes only next to the source file it opened (no in-place replace).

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
