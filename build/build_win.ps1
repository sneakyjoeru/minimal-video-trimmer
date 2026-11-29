# Windows packaging (PLAN §7): run from the repo root in PowerShell.
python -m PyInstaller --noconfirm --workpath .pyi-work --distpath dist video-trimmer.spec
