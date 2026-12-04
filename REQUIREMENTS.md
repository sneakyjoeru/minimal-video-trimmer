# Video Trimmer — owner requirements (verbatim, 2026-11-27)

Simple video trimmer with GUI, based on ffmpeg that's in PATH. Built for Windows, macOS and Linux
at the same time. Portable app for each system that works well just for trimming video and
combining segments into 1 video file, preserving audio tracks for each segment.

## UI (must be simple)

- Preview of current frame on top.
- Sound wave at bottom as timeline.
- Buttons: set marker, delete marker, delete segment.
- Playback line goes through the sound wave; moved by mouse drag or click.
- Zoom audio in/out with mouse wheel to improve precision.
- Playback line has multiple tracks visualized as different colors: red, green, blue, orange,
  violet, pink. All are half-transparent on background.
- When multiple markers are set, regions can be marked to be deleted.
- When played back in the editor, deleted regions are skipped.
- Finalize button: creates a new file next to the original with `.trim` inserted before the
  extension. All audio tracks must be preserved.

## GPU

- Trim/encode can use GPU to speed up compilation.
- Auto-detect GPUs in the system, use the main one by default, allow selecting a secondary GPU.
- Implement for Intel, AMD and NVIDIA GPUs.

## Process constraints (owner)

- Plan with deepseek 4 pro API; if questions arise after planning, ask the owner before proceeding.
- Every hour of work: spawn a deepseek flash 4.1 subagent to inspect the job and alignment to
  goals, and correct the main flow.
- Tests can be done on a Windows test machine (Windows box, (internal address), ssh alias `a Windows test machine`).
- Inspect similar solutions before creating one from scratch.

## Environment facts (measured 2026-11-27)

- Dev repo: `the source tree` (the source tree host, git; canonical source tree).
- Dev container (the source tree host dsh-web): Debian 12, Python 3.11.2 + pip, Node 24, git; NO ffmpeg, NO display,
  NO PySide6 yet. Headless Qt testing via `QT_QPA_PLATFORM=offscreen` is the plan for GUI logic.
- a Windows test machine: Windows test box, ffmpeg expected in PATH (verify).
- Mac reachable via ssh alias `mac` (for the macOS build later).
- ffmpeg GPU encoders: NVIDIA `h264_nvenc`/`h265_nvenc`, Intel `h264_qsv`, AMD `h264_amf`
  (and `-hwaccel` decoders); availability depends on the ffmpeg build in PATH on each OS.
