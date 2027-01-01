# macOS packaging (PLAN §7): run from the repo root on a macOS machine.
python3 -m PyInstaller --noconfirm --workpath .pyi-work --distpath dist \
    video-trimmer_mac.spec
ditto -c -k --keepParent dist/minimal-video-trimmer.app minimal-video-trimmer-macos.zip
