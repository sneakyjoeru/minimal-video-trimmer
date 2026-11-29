# macOS packaging (PLAN §7): run from the repo root on the mac box.
python3 -m PyInstaller --noconfirm --workpath .pyi-work --distpath dist \
    video-trimmer_mac.spec
ditto -c -k --keepParent dist/video-trimmer.app video-trimmer-mac.zip
