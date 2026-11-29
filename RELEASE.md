# Minimal Video Trimmer v1.0.0

Ready-to-run packages for the three major OSes (assets below):

| OS | asset | run |
|---|---|---|
| Windows 10/11 x64 | `minimal-video-trimmer-windows-x64.zip` | unzip, keep the folder, `minimal-video-trimmer.exe` |
| macOS 11+ | `minimal-video-trimmer-macos.zip` | unzip, drag the `.app` out, first launch right-click → Open (unsigned) |
| Linux x64 | `minimal-video-trimmer-linux-x64.tar.gz` | `tar xzf …`, run `minimal-video-trimmer/minimal-video-trimmer` |

All packages need **ffmpeg + ffprobe** on the machine: `PATH`, the Windows registry
PATH, the app's own folder (drop the two binaries beside the exe), or the usual
install dirs (winget / chocolatey / scoop / `C:\ffmpeg`, `/opt/homebrew/bin`).
`minimal-video-trimmer --checktools` prints what resolved and every directory
searched; `--selftest` prints `selftest ok`.

Verify downloads with `SHA256SUMS`.
