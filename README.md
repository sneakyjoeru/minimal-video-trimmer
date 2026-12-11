# Minimal Video Trimmer

**When ffmpeg or HandBrake are too much to learn.**

<p align="center"><img src="docs/screenshot.webp" alt="Minimal Video Trimmer" width="900"></p>

A simple GUI video trimmer: preview the current frame, scrub on the audio
waveform, mark regions to delete, write `<name>.trim.<ext>` next to the source
with **all audio tracks preserved**. Built on ffmpeg-in-PATH with GPU-accelerated
encoding (Intel/AMD/NVIDIA auto-detected, main GPU by default, the others
selectable). One source tree, a portable app for Windows, macOS and Linux.

## Features

- **Frame timeline** — click or drag to scrub, wheel to zoom, drag left/right to
  pan. The picture sits over a diagonal-stripe backdrop while a short prefetched
  window keeps scrubbing instant.
- **Markers** — up to 256, each with a **✕** badge (delete it) and a **≡** grip
  (drag it). A marker dragged onto its neighbour **merges** with it, so they can
  never overlap or cross. Markers are marks only: nothing is removed between
  them until you say so.
- **Regions** — the span between the closest markers on each side can be marked
  skipped (red) and restored again. Undo covers every region and marker change.
- **Two cut modes**:
  - *Keyframe cut* — instant stream copy, no re-encode: every stream keeps its
    source parameters. Cuts snap to the nearest keyframe (the previous I-frame).
  - *Precision cut* — frame-accurate: re-encodes the video with the selected
    encoder and keeps the source's codec family, pixel format, resolution, fps
    and container, capping the video bitrate below the source; each audio track
    keeps its codec where possible (FLAC/PCM stays lossless FLAC,
    AAC/AC-3/E-AC-3/MP3/Opus/Vorbis keep theirs, exotic ones fall back to AAC
    256k); subtitles and metadata are copied.
- **Audio tracks are first-class** — the waveform mixes every audio track (up
  to six), and the timeline length follows the last packet timestamp, so a
  recording whose data stops before the container header claims (an interrupted
  OBS replay) no longer draws a long flat tail. The Precision cut dialog lists
  every track by name (an OBS replay records Desktop / Game / Mic / Discord…):
  check the ones to keep, and with two or more checked *Merge selected into one
  track* sums them into a single audio track (a limiter keeps loud combinations
  from clipping). The keyframe cut keeps every track as in the source.
- **Honest warnings** — with a keyframe cut, a *removal that contains no
  keyframe at all* cannot be cut out (see below): it is hatched red instead of
  getting a triangle, and hovering it says so.
- **Keyframe preview** — the purple play button previews the segments the
  instant cut would produce, starting on each segment's first keyframe.
- **No console windows**, a remembered window geometry, and a self-updater that
  applies a new release after the app closes.

## Keys and mouse

| input | action |
|---|---|
| click / drag on the timeline | move the playhead (drag = scrub) |
| mouse wheel | zoom in/out, stops when the whole file fits |
| drag left/right | pan the zoomed view |
| middle-drag | pan from anywhere |
| double-click | drop a marker at that frame |
| `X` / `S` / `I` | marker at the playhead |
| `Space` (tap) | play / pause, frame-accurate preview |
| `Space` (hold ½ s) | play / pause the **keyframe-cut** preview |
| `←` / `→` | step one frame |
| `↑` / `↓` | step one second |
| `Ctrl+Z` | undo the last timeline change |
| `Del` | remove the region under the playhead |
| click the ✕ badge | delete that marker |
| drag the ≡ grip | move that marker (onto a neighbour = merge) |

**Playhead time badge** — hovering near the playhead shows the current time
(`h:mm:ss.mmm`); clicking the badge copies it to the clipboard
(*"Click to copy this time"*) and stays hidden until the pointer leaves.

**Jump field** — the `h:mm:ss.mmm` box next to Undo takes a pasted time (hours
supported) and jumps there on Enter, so a copied time can be reused.

## Usage

1. **Open a video** — *Add file…*, drag-and-drop, a path on the command line, or
   the OS "Open with" menu. The waveform streams in while ffmpeg decodes and the
   GPU/encoder list fills a moment later; nothing blocks the window.

2. **Mark what to cut** — *Delete region* skips the span between the closest
   left and right markers (start and end of the video count as markers);
   *Restore region* brings it back. Right-clicking the timeline does the same: on
   a red segment it restores it, anywhere else it deletes that span. If the
   playhead is not between two markers the status line says *"need a marker on
   both sides"*; past 256 markers it says *"marker limit reached (256)"*.

3. **Cut it** — *Precision cut* or *Keyframe cut*. While a cut runs the button
   doubles as **Cancel** and shows the percentage; afterwards a **green tick**
   appears for a few seconds and clicking it opens the folder with the finished
   file. Both modes write `<name>.trim.<ext>` next to the source, atomically —
   an existing file of that name is replaced, the source is never touched.

4. **Pick the encoder** — one entry per GPU with the device name where the OS
   reports it, plus `CPU (libx264)`. The choice is remembered across restarts.

5. **Precision-cut settings** — vertical resolution, frame rate, video and audio
   bitrate and the **keyframe interval** (0 = the encoder's own default; shorter
   intervals make later keyframe cuts land closer to the wanted frame). They are
   remembered, and *Match the source* fills in the source's own values.

## Keyframe cut on small regions

A stream copy can only start decoding on a keyframe. The cut boundaries are
therefore confined to the **removed** regions around each kept span:

- start = the last keyframe strictly inside the removal *before* the span,
- end = the first keyframe strictly inside the removal *after* it,
- when a removal holds **no keyframe at all**, no boundary exists there: the
  fast cut cannot remove that span. It is painted with a red diagonal hatch, gets
  **no** purple triangle, and hovering it explains: *“This region is too short
  for the keyframe grid — the fast (keyframe) cut cannot remove it. Use the
  Precision cut to cut it out.”*
- a keyframe sitting exactly on a removal's far edge is ignored — using it would
  keep the whole removal.

The purple triangles mark the keyframes the instant cut really uses, and the
keyframe preview plays exactly those segments. When a removal CAN be split the
fast cut removes it and leaves a triangle at each boundary.

## How long a cut takes

- **Keyframe cut** touches only the kept spans: ffmpeg seeks to each inpoint and
  copies, so the cost scales with the KEPT duration, not the source length (a
  2-hour AV1 file trimmed to a few minutes finishes in seconds).
- **Precision cut** must decode and re-encode exactly the kept spans, plus one
  audio encoder per audio track — that is where the CPU goes on long or
  multi-audio sources; the GPU only handles the video encode step. There is no
  hardware *decode* path, so AV1/HEVC sources pay CPU for decoding regardless of
  the cut mode.

## Limitations

- **Keyframe cut is keyframe-accurate, not frame-accurate** — see the section
  above. Use the precision cut when the exact frame matters.
- **Precision cut re-encodes** (a filtered concat cannot stream-copy). Subtitles
  are copied as-is, so one can run slightly past its cut.
- **Encoders**: AMD AMF has no device index (encodes on the main GPU) and Intel
  QSV secondary devices are OS-specific.
- A source whose extension has no matching ffmpeg container is written with a
  matroska container inside the `.trim.<ext>` name.
- The GPU list is built when the window opens and runs in the background; until
  it finishes the selector offers `CPU (libx264)`.
- macOS: the bundle is unsigned, so the first launch needs right-click → Open.
  Windows: keep `_internal/` beside the exe.
- Very large sources are limited by disk/IO rather than by the app: the waveform
  is decoded once and cached in a temp dir that is removed on exit.

## Install ffmpeg, update, "Open with"

- **Install ffmpeg** downloads the newest portable `ffmpeg`/`ffprobe` into the
  app's own folder — no administrator rights, the system `PATH` is not modified.
  The app always prefers a tool it finds in `PATH`, then its own folder.
- **Updates** are downloaded after you confirm, then applied when the app closes:
  the new build is unpacked over the app folder and started again. The status
  line confirms *“Update to vX will be applied when the app closes.”*
- **Open with** — the app takes a video path as its argument:
  - Windows: `minimal-video-trimmer.exe "C:\path\to\clip.mp4"`;
    `--register-openwith` writes the per-user
    `HKCU\Software\Classes\Applications\minimal-video-trimmer.exe` entry and
    `OpenWithProgids` for mp4/mkv/webm/mov/avi/m4v/ts/mts/flv/wmv (no admin,
    nothing system-wide).
  - Linux: `--register-openwith` writes
    `~/.local/share/applications/minimal-video-trimmer.desktop` and calls
    `xdg-mime default`.
  - macOS: handled by the bundle; the app also listens for `QFileOpenEvent`.
- **Command-line helpers**: `--checktools` prints every encoder probe and every
  directory searched for ffmpeg, `--selftest` proves the ffmpeg pipe works and
  `--startup-check` builds the window headlessly (prints `startup ok`).

## Packaging

Ship every build as an **onedir** folder: keep `_internal/` beside the exe and a
`VERSION.txt` with the release tag and the archive's sha256. Do not use a
single-file exe for a build that runs from a network share — a onefile build
reads its own embedded archive at startup and intermittently fails over SMB
("Could not load PyInstaller's embedded PKG archive"). Package with
`tar.exe -a -c -f out.zip -C dist minimal-video-trimmer`; `Compress-Archive`
writes backslashes and breaks extraction.

## Build per OS (from this source tree)

The runtime contract: the app requires **ffmpeg and ffprobe in PATH** (or
installed into its own folder).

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
  pipe); deleted regions are skipped by construction and the playhead never
  enters a gap. Seeking while playing re-spawns the pipe at a frame the current
  mode can actually play.
- Scrub previews come from a short window cache (measured 28 ms per still in a
  2 s window at 10 fps versus 337 ms for one process per still).
- Every deleted region spans exactly one interval between consecutive markers;
  the region list is rebuilt from the surviving markers after every marker move,
  merge, delete, restore and undo.
