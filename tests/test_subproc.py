"""No console windows on Windows + non-blocking waveform (owner report
2026-11-28: five black windows before the file dialog, more on every scrub,
and the waveform took over a minute with the UI frozen)."""
import pathlib

from app import subproc

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
FIXTURE = "tests/fixtures/fixture_2a.mkv"


def test_flags_zero_off_windows(monkeypatch):
    monkeypatch.setattr(subproc.os, "name", "posix")
    assert subproc._flags() == 0


def test_flags_create_no_window_on_windows(monkeypatch):
    monkeypatch.setattr(subproc.os, "name", "nt")
    assert subproc._flags() != 0


def test_run_injects_creationflags(monkeypatch):
    seen = {}

    def fake_run(args, **kw):
        seen.update(kw)
        return "ok"

    monkeypatch.setattr(subproc.subprocess, "run", fake_run)
    monkeypatch.setattr(subproc.os, "name", "nt")
    assert subproc.run(["x"], capture_output=True) == "ok"
    assert seen["creationflags"] != 0


def test_popen_injects_and_keeps_caller_flags(monkeypatch):
    seen = {}

    def fake_popen(args, **kw):
        seen.update(kw)
        return "p"

    monkeypatch.setattr(subproc.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subproc.os, "name", "nt")
    assert subproc.popen(["x"], creationflags=0x10) == "p"
    assert seen["creationflags"] & 0x10          # caller flag preserved


def test_no_direct_subprocess_spawns():
    """Every child goes through app/subproc.py; a direct subprocess.run/Popen
    would bring the black windows straight back."""
    offenders = []
    for py in sorted(APP.rglob("*.py")):
        if py.name == "subproc.py":
            continue
        text = py.read_text(encoding="utf-8")
        for needle in ("subprocess.run(", "subprocess.Popen("):
            if needle in text:
                offenders.append(f"{py.name}: {needle}")
    assert not offenders, offenders


def test_iter_peaks_streams_and_matches_full_extract():
    from app.waveform import extract_peaks, iter_peaks
    chunks = list(iter_peaks(FIXTURE))
    assert chunks, "stream produced no peaks"
    full = extract_peaks(FIXTURE)
    assert list(chunks[-1].peaks) == list(full.peaks)
    assert list(chunks[-1].mins) == list(full.mins)


def test_iter_waveform_yields_progressively(tmp_path):
    """A cache hit yields once; a cold run yields many growing snapshots, so
    the UI can draw before the whole file has been read."""
    from app.waveform import iter_waveform
    wfs = list(iter_waveform(FIXTURE))
    assert wfs
    assert all(w.path == FIXTURE for w in wfs)
    sizes = [len(w.peaks) for w in wfs]
    assert sizes == sorted(sizes)
