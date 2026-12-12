# -*- mode: python ; coding: utf-8 -*-
# macOS spec (PLAN §7): ONEDIR app bundle (COLLECT inside BUNDLE).
#
# Why onedir and not onefile (owner 2026-12-12: SideBar shows no tile for the
# running app): a onefile .app has TWO LaunchServices entries for the same
# bundle id — the bootloader (inside the bundle, type=BackgroundOnly) and the
# extracted child (real window, executable under /var/folders, no bundle).
# Dock replacements that key on bundle id or on the executable's bundle see
# the BackgroundOnly entry and skip the app. Onedir runs ONE process whose
# executable IS the bundle executable, i.e. a textbook regular app.
#
# Linux/Windows use video-trimmer.spec.
a = Analysis(
    ['app/main.py'],
    pathex=[],
    binaries=[],
    datas=[('build/icons/app.png', 'app/assets')],
    hiddenimports=['PySide6.QtMultimedia'],   # sound during playback
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='minimal-video-trimmer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='minimal-video-trimmer',
)

app = BUNDLE(
    coll,
    name='minimal-video-trimmer.app',
    bundle_identifier='live.sneakyjoe.videotrimmer',
    icon='build/icons/app.icns',
    info_plist={
        # a regular foreground app, stated explicitly: no background/agent
        # flags may sneak in (LSUIElement/LSBackgroundOnly absence is what
        # the Dock and every Dock replacement expects)
        'CFBundleDisplayName': 'Minimal Video Trimmer',
        'NSHighResolutionCapable': True,
        'LSUIElement': False,
        'LSBackgroundOnly': False,
        'LSMinimumSystemVersion': '11.0',
    },
)
