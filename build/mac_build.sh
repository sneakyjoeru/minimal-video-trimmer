#!/bin/bash
# macOS PyInstaller build for the video-trimmer tree (repo: build/mac_build.sh,
# deployed as ~/vtbuild/build.sh on the build machine). Onedir spec wraps the
# bundle; dist lands in vtmac/dist.
set -e
cd "$HOME/vtbuild/vtmac"
PY=$(command -v python3)
rm -rf dist
"$PY" -m PyInstaller --noconfirm \
  --workpath "$HOME/vtbuild/pyi-work" \
  --distpath "$HOME/vtbuild/vtmac/dist" \
  video-trimmer_mac.spec > "$HOME/vtbuild/build.log" 2>&1 \
  || { tail -40 "$HOME/vtbuild/build.log"; exit 1; }
