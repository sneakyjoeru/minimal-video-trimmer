#!/bin/bash
set -e
cd "$HOME/vtbuild"
APP="vtmac/dist/minimal-video-trimmer.app/Contents/MacOS/minimal-video-trimmer"
need=0
if [ ! -x "$APP" ]; then
  need=1
elif [ -n "$(find vtmac/app -name '*.py' -newer "$APP" | head -1)" ]; then
  need=1
fi
echo "REBUILD_NEEDED=$need"
if [ "$need" = 1 ]; then bash build.sh; fi
"$APP" --selftest
# bundle metadata (owner 2026-12-12: SideBar showed no icon/label for the
# running app): real version, friendly display name, and no background flags
PL="vtmac/dist/minimal-video-trimmer.app/Contents/Info.plist"
VER=$(grep -m1 VERSION vtmac/app/version.py | sed 's/.*"\(.*\)".*/\1/')
plutil -remove LSUIElement "$PL" 2>/dev/null || true
plutil -remove LSBackgroundOnly "$PL" 2>/dev/null || true
plutil -replace CFBundleShortVersionString -string "$VER" "$PL"
plutil -replace CFBundleDisplayName -string "Minimal Video Trimmer" "$PL"
# the plist edits above invalidate PyInstaller's embedded ad-hoc signature
# ("invalid Info.plist" -> Gatekeeper: "the app is damaged", owner
# 2026-12-12): re-sign the whole bundle ad-hoc AFTER the plist postproc
codesign --force --deep --sign - --timestamp=none "vtmac/dist/minimal-video-trimmer.app" || true
codesign --verify --deep --strict "vtmac/dist/minimal-video-trimmer.app" && echo CODESIGN_OK
rm -f minimal-video-trimmer-macos.zip
ditto -c -k --keepParent vtmac/dist/minimal-video-trimmer.app minimal-video-trimmer-macos.zip
ls -la minimal-video-trimmer-macos.zip
# autocleanup (owner 2026-12-12: the disk runs low): the zip is the artefact,
# everything else here is rebuildable intermediates. The pip user cache is
# usually the single biggest block (466 M measured).
rm -rf "$HOME/vtbuild/pyi-work" "$HOME/vtbuild/vtmac/dist"
python3 -m pip cache purge >/dev/null 2>&1 || true
# bundle sanity: a plain onedir app is a few hundred MB; a Finder merge once
# left a copy of the macOS System tree inside Contents/MacOS (79 GB in Trash)
APP_MB=$(du -sm vtmac/dist/minimal-video-trimmer.app 2>/dev/null | cut -f1)
[ "${APP_MB:-0}" -lt 500 ] || echo "WARN: app bundle unexpectedly large: ${APP_MB}M"
# build trash must not persist (owner 2026-12-12): old copies of the app that
# ended up in the Trash go with every build, read-only dirs included
shopt -s nullglob
for t in "$HOME/.Trash/"minimal-video-trimmer*; do
  chmod -R u+w "$t" 2>/dev/null || true
  rm -rf "$t"
done
du -sh "$HOME/vtbuild" 2>/dev/null || true
echo MAC_BUILD_OK
