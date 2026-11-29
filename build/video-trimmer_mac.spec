# -*- mode: python ; coding: utf-8 -*-
# macOS spec (PLAN §7): --onefile EXE wrapped in a .app BUNDLE so the
# bundle_identifier applies (plain onefile yields a bare binary, no .app —
# measured on the mac box 2026-11-27). Linux/Windows use video-trimmer.spec.
import os

a = Analysis(
    [os.path.join('..', 'app', 'main.py')],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6.QtMultimedia'],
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
    name='video-trimmer',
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
    name='video-trimmer.app',
    bundle_identifier='live.sneakyjoe.videotrimmer',
    appinfo=True,
)
