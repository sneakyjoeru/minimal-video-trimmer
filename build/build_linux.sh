# Linux packaging (PLAN §7): run from the repo root.
# ffmpeg/ffprobe must be in PATH at runtime; the bundle carries the app only.
python3 -m PyInstaller --noconfirm --workpath .pyi-work --distpath dist \
    video-trimmer.spec
