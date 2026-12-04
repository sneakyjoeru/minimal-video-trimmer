# Minimal Video Trimmer

**When ffmpeg or HandBrake are too much to learn.**

<p align="center"><img src="docs/screenshot.webp" alt="Minimal Video Trimmer" width="900"></p>

A simple GUI video trimmer: preview the current frame, scrub on the audio
waveform, mark regions to delete, write `<name>.trim.<ext>` next to the source
with **all audio tracks preserved**. It is built on ffmpeg-in-PATH with
GPU-accelerated encoding (Intel/AMD/NVIDIA auto-detected, main GPU by default,
the others selectable). One source tree, a portable app for Windows, macOS and
Linux.

## Features

- **Timeline on integer frames** — click/drag to scrub, wheel to zoom, drag to
  pan; the picture is fitted over a diagonal-stripe backdrop.
- **Markers** (up to 256) with a **✕** badge to delete and a **≡** grip to drag.
  A marker dragged onto its neighbour merges with it; markers never overlap.
- **Regions** — the span between the closest markers on each side can be marked
  as skipped (red) and restored again. Undo covers every region and marker
  change.
- **Two cut modes**:
  - *Keyframe cut* — instant stream copy, no re-encoding at all; cuts snap to
    keyframes and the purple triangles show exactly where.
  - *Precision cut* — frame-accurate re-encode that keeps the source's codec
    family, pixel format, resolution, fps, container, per-track audio codecs and
    subtitles; the video bitrate is capped below the source.
- **Honest warnings** — a removal that a fast cut cannot remove (no keyframe
  inside it) is hatched red and explains itself on hover, instead of silently
  staying in the output.
- **Keyframe preview** — hold the play button or Space for half a second to
  play the segments the instant cut would produce.
- **No console windows** on any platform, a remembered window geometry, and a
  self-updater that applies a new release after the app closes.

## Usage

1. **Open a video** — *Add file…*, drag-and-drop, a path on the command line, or
   the OS "Open with" menu. The waveform streams in while ffmpeg decodes, and
   the GPU/encoder list fills in a moment later; nothing blocks the window.

2. **Look around** — `Space` play/pause, `←`/`→` step one frame, `↑`/`↓` step
   one second, `X` / `S` / `I` or a double-click drops a marker. Sound runs
   through the system audio device, kept within ~400 ms of the picture.

3. **Mark what to cut** — *Delete region* / *Restore region* act on the span
   between the closest markers; right-clicking the timeline does the same.
   `Ctrl+Z` steps back.

4. **Cut it** — *Precision cut* or *Keyframe cut*. Both write
   `<name>.trim.<ext>` next to the source, atomically; an existing file of that
   name is replaced, the source is never modified. While a cut runs the button
   doubles as Cancel, and a click on the green tick afterwards opens the folder
   with the finished file.

5. **Pick the encoder** — one entry per GPU with the device name where the OS
   reports it, plus `CPU (libx264)`. The choice is remembered. `--checktools`
   prints every encoder probe and every directory searched for ffmpeg.

## How long a cut takes

- **Keyframe cut** touches only the kept spans: ffmpeg seeks to each inpoint and
  copies, so the cost scales with the KEPT duration, not the source length (a
  2-hour AV1 file trimmed to a few minutes finishes in seconds).
- **Precision cut** must decode and re-encode exactly the kept spans, plus one
  audio encoder per audio track — that is where the CPU goes on long or
  multi-audio sources, and the GPU only handles the video encode step. There is
  no hardware *decode* path, so AV1/HEVC sources pay CPU for decoding regardless
  of the cut mode.

## Limitations

- **Keyframe cut is keyframe-accurate, not frame-accurate.** A stream copy can
  only start decoding on a keyframe, so a kept span begins at the keyframe
  at/just before it and ends at the next one — a fraction of a second around a
  cut can shift. When a removal contains no keyframe at all the fast cut cannot
  remove it; those spans are hatched in the timeline. Use the precision cut when
  the exact frame matters.
- **Precision cut re-encodes** (a filtered concat cannot stream-copy). FLAC/PCM
  audio stays lossless FLAC, up to 6 channels are untouched, AAC/AC-3/E-AC-3/
  MP3/Opus/Vorbis keep their codecs, exotic ones fall back to AAC. Subtitles are
  copied as-is, so one can run slightly past its cut.
- **Encoders**: AMD AMF has no device index (encodes on the main GPU) and Intel
  QSV secondary devices are OS-specific.
- A source whose extension has no matching ffmpeg container is written with a
  matroska container inside the `.trim.<ext>` name.
- The GPU probe list is built when the window opens and runs in the background;
  until it finishes the selector offers `CPU (libx264)`.
- macOS: the bundle is unsigned, so the first launch needs right-click → Open.
  Windows: keep `_internal/` beside the exe.
- Very large sources are limited by disk/IO rather than by the app: the waveform
  is decoded once and cached in a temp dir that is removed on exit.

## "Open with"

The app takes a video path as its argument:

- **Windows:** `minimal-video-trimmer.exe "C:\path\to\clip.mp4"`.
  `--register-openwith` writes the per-user
  `HKCU\Software\Classes\Applications\minimal-video-trimmer.exe` entry and
  `OpenWithProgids` for mp4/mkv/webm/mov/avi/m4v/ts/mts/flv/wmv, so the file's
  *Open with* menu lists it. No admin rights, nothing system-wide.
- **Linux:** `--register-openwith` writes
  `~/.local/share/applications/minimal-video-trimmer.desktop` (`Exec="…" %f`,
  video MIME types) and calls `xdg-mime default`.
- **macOS:** handled by the bundle; the app also listens for the
  `QFileOpenEvent` the Finder sends.

## Packaging

Ship every build as an **onedir** folder: keep `_internal/` beside the exe and a
`VERSION.txt` with the release tag and the archive's sha256. Do not use a
single-file exe for a build that runs from a network share — a onefile build
reads its own embedded archive at startup and intermittently fails over SMB
("Could not load PyInstaller's embedded PKG archive"). Package with
`tar.exe -a -c -f out.zip -C dist minimal-video-trimmer`; `Compress-Archive`
writes backslashes and breaks extraction.

## Build per OS (from this source tree)

The runtime contract: the app requires **ffmpeg and ffprobe in PATH**; the
built-in installer (`Install ffmpeg`) can fetch a portable pair into the app
folder.

```sh
python -m PyInstaller --onedir --windowed --name minimal-video-trimmer \
    --hidden-import PySide6.QtMultimedia app/main.py
```

- **Linux** → `dist/minimal-video-trimmer/minimal-video-trimmer --selftest`
  must print `selftest ok`.
- **Windows** → `dist\minimal-video-trimmer.exe --selftest`.
- **macOS** → the same line plus
  `--osx-bundle-identifier <your.reverse.dns.id>`, then
  `ditto -c -k --keepParent dist/minimal-video-trimmer.app minimal-video-trimmer-macos.zip`.
  Unsigned: the first run needs `xattr -dr com.apple.quarantine` (or
  right-click → Open).

Tests run headless: `QT_QPA_PLATFORM=offscreen python -m pytest -q`.

## Development notes

- Everything on the timeline is integer FRAMES; fps is a `Fraction` from
  ffprobe `r_frame_rate` (frame = round(sec·fps), sec = frame/fps).
- Waveform peaks are extracted once (ffmpeg → 8 kHz mono s16le, 10 ms peak
  windows) and cached in a `.vwv` sidecar beside the source.
- Frame-exact scrub recipe (proved against the trim-filter reference):
  input-side `-ss <frame_time>` before `-i` + `trim=start_frame=0:end_frame=1`
  after it with `-map 0:v`.
- Playback runs exactly one ffmpeg child per kept segment (rawvideo rgb24
  pipe); deleted regions are skipped by construction, the playhead never enters
  a gap.
- Scrub previews come from a short window cache (measured 28 ms per still in a
  2 s window at 10 fps versus 337 ms for one process per still).
