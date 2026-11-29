"""Review #3 fixes (2026-11-27): CLI contract + finalize cancel."""
import pytest

import app.finalize as finalize
import app.main as main


def test_cli_first_arg_is_the_path(monkeypatch):
    """`video-trimmer movie.mkv` must open the file, not the file dialog."""
    import os
    import sys
    import shutil
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:      # Windows box has no pytest-qt app
        QApplication(sys.argv[:1])
    # main() checks the production PATH contract; where the harness lacks
    # ffmpeg in PATH, point the probe's declared dev fallback at the tools
    # dir (VT_TOOLS_BIN is read by app/probe.py) so the test never reaches
    # the modal QMessageBox (a modal without an event loop blocks forever).
    if shutil.which("ffmpeg") is None and not os.environ.get("VT_TOOLS_BIN"):
        import app.probe as probe
        for base in probe._DEV_TOOLS_DIRS:
            if base and os.path.isfile(os.path.join(base, "ffmpeg")) or \
                    (base and os.path.isfile(os.path.join(base, "ffmpeg-static"))):
                monkeypatch.setenv("VT_TOOLS_BIN", base)
                break
    opened = []

    class FakeWin:
        def show(self): pass

    monkeypatch.setattr(main, "_open",
                        lambda p: opened.append(p) or FakeWin())

    class FakeApp:
        def exec(self):
            return 0

        def processEvents(self, *a):   # pytest-qt teardown compatibility
            pass

    class FakeFactory:                  # callable + .instance(), like QApplication
        def __call__(self, *a, **k):
            return FakeApp()

        @staticmethod
        def instance():
            return FakeApp()

    monkeypatch.setattr("PySide6.QtWidgets.QApplication", FakeFactory)
    rc = main.main(["movie.mkv"])
    assert rc == 0
    assert opened == ["movie.mkv"]
    opened.clear()
    assert main.main([]) == 0
    assert opened == [None]              # no arg -> the file dialog path


def test_finalize_cancel_kills_running_encode(monkeypatch, tmp_path):
    from fractions import Fraction

    class FakeInfo:
        fps = Fraction(25, 1)
        duration_frames = 500
        audio_tracks = [{"sample_rate": 44100}]
    src = str(tmp_path / "clip.mkv")
    open(src, "w").write("x")
    state = {"polls": 0, "cancels": 0}

    class FakePopen:
        stdout = None          # -progress pipe is optional for the fake

        def __init__(self, argv, **kw):
            self.argv = argv
            errf = kw.get("stderr")
            if errf not in (None, -1, -2, -3):
                try:
                    errf.close()            # finalize hands us the errf file
                except Exception:           # noqa: BLE001
                    pass
            self.returncode = 0

        def poll(self):
            state["polls"] += 1
            return None if state["polls"] < 3 else 0   # still encoding

        def terminate(self):
            state["terminated"] = True

        def wait(self, timeout=None):
            pass

    monkeypatch.setattr(finalize.subprocess, "Popen",
                        lambda argv, **kw: FakePopen(argv))
    monkeypatch.setattr(finalize.time, "sleep", lambda s: None)

    def cancel():
        state["cancels"] += 1
        return state["polls"] >= 2      # user hit cancel mid-encode

    with pytest.raises(finalize.FinalizeError, match="cancelled"):
        finalize.finalize(src, FakeInfo(), [(0, 1)], cancel=cancel)
    assert state.get("terminated")      # the ffmpeg child was killed
    assert not (tmp_path / "clip.trim.mkv.part").exists()
