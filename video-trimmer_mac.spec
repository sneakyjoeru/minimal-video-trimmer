# -*- mode: python ; coding: utf-8 -*-
# macOS spec (PLAN §7): --onefile EXE wrapped in a .app BUNDLE so the
# bundle_identifier applies (plain onefile yields a bare binary, no .app —
# measured on the mac box 2026-11-27). Linux/Windows use video-trimmer.spec.
a = Analysis(
    ['app/main.py'],
    pathex=[],
    binaries=[],
    datas=[],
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
    a.binaries,
    a.datas,
    [],
    name='minimal-video-trimmer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

app = BUNDLE(
    exe,
    name='minimal-video-trimmer.app',
    bundle_identifier='live.sneakyjoe.videotrimmer',
    appinfo=True,
)
