"""video-trimmer entry point (PLAN step 9 packaging target).

Production contract (PLAN §6): ffmpeg/ffprobe must be IN PATH. Missing tool
= blocking dialog with the exact per-OS install hint, never a crash.
`--selftest` verifies the packaged bundle (probe/waveform/UI importable) and
exits 0 — used by the build scripts. `--checktools` prints where ffmpeg and
ffprobe resolve, which dirs were searched, and writes that report next to the
app (a windowed build has no console) — added after a first run on Windows
reported ffmpeg missing while it sits in PATH.
"""
from __future__ import annotations

import os
import sys

INSTALL_HINT = {
    "Windows": "Install ffmpeg and add it to PATH (e.g. winget install Gyan.FFmpeg), "
               "then relaunch.",
    "Darwin": "Install ffmpeg with Homebrew (brew install ffmpeg), then relaunch.",
    "Linux": "Install with your package manager (apt install ffmpeg / "
             "pacman -S ffmpeg), then relaunch.",
}


def _hint() -> str:
    import platform
    return INSTALL_HINT.get(platform.system(), INSTALL_HINT["Linux"])


def _probe_tools() -> tuple[list[str], str]:
    """Resolve ffmpeg/ffprobe and build the diagnostics report text."""
    from app import probe
    missing, lines = [], ["video-trimmer tool check", ""]
    for tool in ("ffmpeg", "ffprobe"):
        try:
            lines.append(f"{tool}: {probe._resolve(tool)}")
        except FileNotFoundError:
            lines.append(f"{tool}: MISSING")
            missing.append(tool)
    dirs = probe._tool_dirs()
    lines += ["", f"searched {len(dirs)} dirs (PATH first, then this app's own "
                  "folder, then the standard ffmpeg install dirs):"]
    lines += [f"  {d}" for d in dirs]
    if not missing:
        # GPU report (owner 2026-11-29: iGPU/NVIDIA missing from the selector)
        try:
            from app.gpu import gpu_diagnostics
            lines += ["", "encoder probes (real 2-frame encodes):"]
            for row in gpu_diagnostics():
                state = ("ok via " + row["variant"]) if row["ok"] else (
                    "FAILED: " + (row["error"] or "-") if row["listed"]
                    else "not in this ffmpeg build")
                lines.append(f"  {row['codec']}: {state}")
        except Exception as e:                       # noqa: BLE001
            lines.append(f"  (gpu probe failed: {e})")
    return missing, "\n".join(lines)


def _write_report(text: str) -> str | None:
    """Windowed builds have no console: the report goes next to the app."""
    from app import probe
    path = os.path.join(probe._app_dir(), "video-trimmer-tools.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        return path
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    from app.diag import install_excepthook
    install_excepthook()          # crash text -> video-trimmer-error.log
    # `--version`: answer "which copy am I running" without opening a window;
    # the self-update scripts log this after the swap (owner 2026-12-12: a
    # download of v1.0.78 ran as v1.0.77 and nothing proved which was which)
    if "--version" in argv:
        from app.version import VERSION
        text = VERSION + "\n"
        if sys.stdout is not None:
            sys.stdout.write(text)
        else:
            os.write(1, text.encode())
        return 0
    # `--checktools`: console-friendly diagnostics, no GUI needed (2026-11-27:
    # a Windows double-click reported ffmpeg missing although it is in PATH)
    if "--checktools" in argv:
        missing, report = _probe_tools()
        print(report)
        where = _write_report(report)
        if where:
            print(f"\nreport written to {where}")
        return 4 if missing else 0

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication(sys.argv[:1])

    if "--register-openwith" in argv:
        from .shell_integration import register_open_with
        print("open-with registered" if register_open_with() else "open-with: n/a")
        return 0

    if "--startup-check" in argv:
        from app.ui.mainwindow import MainWindow
        w = MainWindow()
        w.show()
        app.processEvents()
        w.close()
        print("startup ok")
        return 0

    if "--selftest" in argv:
        missing = []            # selftest is not a user session
        try:
            from app import model, probe, waveform, preview, playback, gpu, finalize  # noqa
            from app.ui import mainwindow  # noqa
            from app.audio import AudioTrack
            audio = "yes" if AudioTrack().available else "no"
            print(f"selftest ok audio={audio}")
            return 0
        except Exception as e:
            print(f"selftest FAILED: {e}")
            return 2

    # first positional arg is the video path (argv here is sys.argv[1:],
    # review #3 off-by-one fix 2026-11-27: `video-trimmer file.mkv` must open)
    path = argv[0] if argv and not argv[0].startswith("--") else None
    win = _open(path)
    win.show()
    # ffmpeg check runs AFTER the window is on screen, in a thread: the
    # startup path must not wait on PATH scans (owner 2026-11-29: "I'd like it
    # instantly as it's not a large thing to load initially")
    _check_tools_async(win)
    return app.exec()


def _check_tools_async(win) -> None:
    """Resolve ffmpeg/ffprobe off the start-up path; complain if missing."""
    import threading

    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QMessageBox

    class _Boot(QObject):
        missing = Signal(str)

    boot = _Boot()

    def show_missing(report: str) -> None:
        missing, _rep = _probe_tools()      # cheap: already resolved/cached dirs
        where = _write_report(report)
        detail = f"\n\nDiagnostics: {where}" if where else ""
        QMessageBox.critical(
            win, "Minimal Video Trimmer",
            f"{'/'.join(missing) or 'ffmpeg/ffprobe'} not found.\n\n"
            + _hint() + "\n\nSearched PATH, this app's own folder and the "
            "usual ffmpeg install dirs. Fastest fix: put ffmpeg.exe and "
            "ffprobe.exe next to minimal-video-trimmer.exe." + detail,
        )

    boot.missing.connect(show_missing)

    def work():
        missing, report = _probe_tools()
        if missing:
            boot.missing.emit(report)

    win._tools_boot = boot                    # keep the signal object alive
    threading.Thread(target=work, daemon=True).start()


def _open(path: str | None):
    """UI first, everything slow behind it (owner report 2026-11-28: five
    console windows and a frozen window before the file dialog).

    No startup file dialog (owner 2026-11-28): the preview area offers an
    "Add file…" button and accepts dropped videos; a path passed on the
    command line is opened directly.
    """
    from app.ui.mainwindow import MainWindow

    win = MainWindow()
    win.show()                       # UI first: no modal dialog
    # GPU probing starts with the window and keeps running in the background —
    # the UI never waits for it and the selector offers CPU meanwhile
    # (owner 2026-11-29)
    win.start_gpu_detect()
    if path:                         # argv path (or file association) only
        win.load_path(path)
    # macOS delivers "Open with" through a QFileOpenEvent, not argv. This is
    # optional polish: a missing class or plugin must never stop the window
    # from starting (owner report 2026-12-01: the mac build would not launch).
    if sys.platform == "darwin":
        try:
            from PySide6.QtCore import QObject
            from PySide6.QtGui import QFileOpenEvent

            class _OpenHandler(QObject):
                def event(self, ev):
                    try:
                        if isinstance(ev, QFileOpenEvent):
                            win.load_path(ev.file())
                            return True
                    except Exception:              # noqa: BLE001
                        pass
                    return False
            win._open_handler = _OpenHandler(app)
            app.installEventFilter(win._open_handler)
        except Exception:                          # noqa: BLE001
            pass
    return win


if __name__ == "__main__":
    raise SystemExit(main())
