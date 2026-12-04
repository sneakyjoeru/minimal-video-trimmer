# video-trimmer — implementation plan (deepseek flash 4.1, 2026-11-27)

Assumptions: output container = source container (`<name>.trim.<ext>`), video re-encoded to H.264 (required for frame-exact concat), every audio track re-encoded to AAC 256k, subtitles / chapters / attachments dropped in v1 (README limitation), preview plays picture only (timeline is the audio view; audible playback is out of scope for v1).

## 1. GUI stack — PySide6 + PyInstaller

Candidates: (a) Python 3.11 + PySide6 + PyInstaller `--onefile --windowed`; (b) Electron + JS.
Pick (a): QPainter work (waveform, six segment lanes, playhead drag) plus a QTimer frame display — no web bridge needed; Electron would still shell out to ffmpeg and ship 120–180 MB vs 45–70 MB, and HTML `<video>` cannot do frame-exact seeks or gap-skipping. PyInstaller runs once per OS from the same tree, which is exactly "portable app per OS". Widgets + `QPainter` only (no QtMultimedia) = no system codec surprises. Test headless with `QT_QPA_PLATFORM=offscreen`.

## 2. Preview and gap-skipping playback

Candidates: (a) build a proxy file with deleted regions removed; (b) timer-driven frame pipe from the source, one ffmpeg per kept segment.
Pick (b). (a) needs a full pre-pass after every marker edit; (b) needs none, and gap-skipping falls out for free.

- Scrub: `ffmpeg -nostdin -ss <t-0.5> -i SRC -frames:v 1 -vf scale=-2:360 -f image2pipe -vcodec png -`. Debounce with a 60 ms `QTimer`, drop stale requests, keep one reused subprocess. ~90–200 ms per scrub at 1080p.
- Play: one long-lived process per kept segment — `ffmpeg -nostdin -ss <in> -to <out> -i SRC -an -vf scale=-2:480 -f rawvideo -pix_fmt rgb24 -`. A reader thread pulls `w*h*3`-byte frames; a QTimer presents them at source fps. At segment end: kill, jump playhead to next kept segment start, respawn (100–250 ms visible skip = required behaviour; one process only).
- Seek while playing = kill + respawn at mapped time. Seek while paused = one scrub.

## 3. Waveform — ffmpeg PCM + peaks + `.vwv` sidecar

Extract once: `ffmpeg -nostdin -i SRC -map 0:a:0 -ac 1 -ar 8000 -f s16le -`, reduce to one `int16` max-abs peak per 10 ms (800 samples) in a worker thread. Sidecar: `<srcdir>/.<name>.vwv`; if that dir is not writable use `~/.cache/video-trimmer/<sha1(path|mtime|size)>.vwv`. Layout: 24-byte header (magic `VWV1`, version, sample rate, peaks/sec, peak count, source size, mtime) then the peak array. Invalidate on size/mtime mismatch. Zoom/pan needs no re-extract: the widget keeps `view_start/view_end` (seconds) and draws one vertical line per pixel column from min/max of the covered peaks. Wheel zoom keeps the time under the cursor fixed, clamps span to [20 ms, duration]; drag pans; playhead click/drag maps px→time→frame. Six delete lanes: each new marked region takes the next free colour (red, green, blue, orange, violet, pink), `QColor.setAlpha(88)`; the playhead is a 2 px white line with a matching colored head.

## 4. Time→frame accuracy

Store everything in frames, never float seconds: fps as `Fraction` from `ffprobe -show_streams` `r_frame_rate` (fallback `avg_frame_rate`); `frame = round(sec * fps)`, `sec = frame / fps`. Cuts use `trim=start_frame/end_frame` and `atrim=start_sample/end_sample` with `start_sample = round(frame * sample_rate / fps)` (drift < 1 sample per segment, no PTS accumulation). `PTS-STARTPTS` on every branch before `concat`.

## 5. Finalize

Preferred pass (N kept segments, K audio tracks, all mapped explicitly):

```
ffmpeg -hide_banner -nostdin -y -i SRC -filter_complex \
"[0:v]trim=start_frame=S0:end_frame=E0,setpts=PTS-STARTPTS[v0];\
 [0:v]trim=start_frame=S1:end_frame=E1,setpts=PTS-STARTPTS[v1];\
 [v0][v1]concat=n=2:v=1:a=0[vout];\
 [0:a:0]atrim=start_sample=A0s:end_sample=A0e,asetpts=PTS-STARTPTS[k0_0];\
 [0:a:0]atrim=start_sample=A1s:end_sample=A1e,asetpts=PTS-STARTPTS[k0_1];\
 [k0_0][k0_1]concat=n=2:v=0:a=1[aout0];\
 ...same for 0:a:1 -> [aout1]" \
-map "[vout]" -map "[aout0]" -map "[aout1]" -map 0:a? -map 0:s? -map 0:d? \
-c:v h264_nvenc -preset p5 -rc vbr -cq 20 -pix_fmt yuv420p -c:a aac -b:a 256k \
"SRC.trim.mkv"
```

Rules: one `atrim`+`concat` chain per `0:a:i`, found via `ffprobe` (never assume 1 track; `-c:a copy` is impossible after filtering, hence AAC 256k, or `-c:a flac` when the container is mkv and a track is >6ch). `-map 0:s?`/`-map 0:d?` pass through only on the stream-copy path. Progress parsed from `-progress pipe:1`; cancel = kill process, delete partial output.

Fast path (stream copy, chosen automatically when `ffprobe -select_streams v:0 -show_frames -show_entries frame=key_frame,pts_time -of csv` shows every cut frame is a keyframe): per segment `ffmpeg -ss t0 -to t1 -i SRC -map 0 -c copy seg_i.mkv`, then `ffmpeg -f concat -safe 0 -i list.txt -c copy -map 0 OUT`. Verify stream count and duration with `ffprobe`; on mismatch (typical with DTS in concat) delete the output and run the preferred pass. Both paths write to `OUT.part`, then `os.replace`.

## 6. GPU detection

1. Static probe: `ffmpeg -hide_banner -encoders` grep for `h264_nvenc|h264_qsv|h264_amf|h264_videotoolbox`.
2. Real probe, 2 s per encoder, 15 s timeout, `-f lavfi -i testsrc2=s=1280x720:r=30:d=2 -c:v <enc> -f null -` (presence in `-encoders` is not proof).
3. Names: Windows `nvidia-smi --query-gpu=name --format=csv,noheader` and `powershell -NoProfile -Command "Get-CimInstance Win32_VideoController|%{$_.Name}"`; macOS `system_profiler SPDisplaysDataType`; Linux `lspci -nn | grep -Ei 'vga|3d|display'`.
4. Selection: nvenc `-gpu N`; qsv Linux `-qsv_device /dev/dri/renderD12N`, Windows `-init_hw_device qsv=hw,child_device=N -filter_hw_device qsv`; Apple `h264_videotoolbox` (only GPU on macOS); amf has no device index → if a secondary AMD is chosen, warn once and encode on the main one. Default: main GPU if its real probe passed, else libx264 `-preset medium -crf 20`. Missing ffmpeg/ffprobe at startup = blocking dialog with the exact install hint, never a crash.

## 7. Layout and build order

```
app/main.py  app/model.py  app/probe.py  app/preview.py  app/waveform.py
app/finalize.py  app/gpu.py  app/ui/mainwindow.py  app/ui/waveformwidget.py
tests/  build/{video-trimmer.spec,build_linux.sh,build_win.ps1,build_mac.sh}  README.md
```

1. Scaffold + `app/model.py` (markers, segments, kept-ranges, frame snapping, gap mapping) → `pytest -q` green.
2. `app/probe.py`; fixture video made with `ffmpeg -f lavfi -i testsrc2=d=20 -f lavfi -i sine=f=440:d=20 -f lavfi -i sine=f=880:d=20 -map 0 -map 1 -map 2 -c:a aac fixture_2a.mkv` → test asserts fps fraction, 2 audio streams, duration.
3. `app/waveform.py` + cache → second open of the same file < 50 ms, peak count == `round(dur*100) ± 1`.
4. UI shell (preview label, waveform widget, buttons, 6 lanes) → offscreen test: `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_ui.py -q`, grabs a `grab()` PNG, asserts non-empty.
5. Frame accuracy test: request frame N, cross-check `ffmpeg -i F -vf select=eq(n\,N),showinfo -frames:v 1 -f null -` pts.
6. Playback engine + gap skip → test: play across a 3 s deleted region, assert playhead never reports a time inside it and only one ffmpeg child exists.
7. Finalize: pytest on generated command strings, then real run on `fixture_2a.mkv` → `ffprobe` shows 2 audio streams and duration == sum of kept segments ±1 frame; `ffmpeg -v error -i OUT -f null -` prints nothing.
8. `app/gpu.py` + selector combo in the UI → run on a Windows test machine, print detected list.
9. Packaging, per OS from the same tree: PyInstaller `--onefile --windowed --name video-trimmer --exclude-module PySide6.QtMultimedia app/main.py`. Linux: build in Debian 12 container/shell, check `./dist/video-trimmer --selftest` and the ffmpeg-missing dialog. Windows: build on `a Windows test machine`, run from `%TEMP%` with ffmpeg on PATH, trim a sample. macOS: build on the macOS machine, `--windowed --osx-bundle-identifier live.the maintainer.videotrimmer`, `ditto -c -k --keepParent dist/video-trimmer.app video-trimmer-mac.zip`, note the `xattr -dr com.apple.quarantine` first-run step (unsigned).
10. README (usage, limitations, per-OS build) + commit.

## 8. Prior art worth copying

- LosslessCut — the keyframe stream-copy fast path (`-ss/-to -c copy` per segment + concat demuxer) and its "cuts snap to keyframes" warning; we keep it as the automatic fast path with filter fallback.
- Avidemux — mark-A/mark-B then delete-selection workflow and its keyboard-only cutting; borrow hotkeys (I/O markers, Del removes region, Space plays).
- StaxRip — per-OS encoder capability probing before offering a GPU encoder; borrow the probe-then-populate-combo pattern instead of trusting `-encoders`.

Executor gotchas (measured in this container): ffmpeg, PySide6, docker, jq, rsync are NOT installed here — do the ffmpeg-dependent tests on a Windows test machine (Windows, `ssh a Windows test machine`) or install ffmpeg/python3-pyside6 in the Debian 12 dev container; a pip install of PySide6 (~100 MB wheel) is needed for step 4. Local static ffmpeg (no GPU encoders) is installed at (tools directory)/ffmpeg-static for command-logic tests; GPU paths are proven on a Windows test machine/macOS builds.
