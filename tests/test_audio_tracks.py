"""Multi-audio-track behaviour (owner report 2026-12-11 on a 4-track OBS replay:
Desktop/Game/Mic/Discord).

Covers: track names from the container tags, the waveform mixing every track
(capped at six), the container-duration lie that left 58 % of the timeline flat,
and the precision-cut track selection with merge into one track.
"""
import os
import subprocess

import pytest

from app import waveform
from app.finalize import build_command, finalize
from app.probe import _resolve, probe


def _make(path, ntracks, titles=None, volumes=None, duration=4):
    """One video + `ntracks` sine audio tracks with per-track volume."""
    cmd = [_resolve("ffmpeg"), "-v", "error", "-y",
           "-f", "lavfi", "-i",
           f"testsrc=size=320x240:rate=25:duration={duration}"]
    for k in range(ntracks):
        cmd += ["-f", "lavfi", "-i",
                f"sine=frequency={440 * (k + 1)}:duration={duration}"]
    parts = []
    for k in range(ntracks):
        vol = (volumes or {}).get(k, 0.5)
        parts.append(f"[{k + 1}:a]volume={vol}[a{k}]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "0:v"]
    for k in range(ntracks):
        cmd += ["-map", f"[a{k}]"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    for k, title in (titles or {}).items():
        cmd += [f"-metadata:s:a:{k}", f"title={title}"]
    cmd += [path]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


@pytest.fixture(scope="module")
def four(tmp_path_factory):
    d = str(tmp_path_factory.mktemp("fourtrack"))
    return _make(os.path.join(d, "four.mkv"), 4,
                 titles={0: "Desktop", 1: "Game", 2: "Mic", 3: "Discord"},
                 volumes={0: 0.8, 1: 0.3, 2: 0.15, 3: 0.08})


@pytest.fixture(scope="module")
def seven(tmp_path_factory):
    d = str(tmp_path_factory.mktemp("seventrack"))
    return _make(os.path.join(d, "seven.mkv"), 7)


def test_track_names_come_from_the_tags(four):
    info = probe(four)
    assert [t["name"] for t in info.audio_tracks] == \
        ["Desktop", "Game", "Mic", "Discord"]


def test_track_names_fall_back_to_position(tmp_path):
    """A stream without a title tag still gets a usable label."""
    bare = _make(str(tmp_path / "bare.mkv"), 2)
    assert [t["name"] for t in probe(bare).audio_tracks] == ["Track 1",
                                                             "Track 2"]


def test_waveform_covers_every_track(four):
    """The old single-map waveform drew track 0 alone; now every track keeps
    its own envelope, quiet ones included (owner 2026-12-11)."""
    wf = waveform.extract_peaks(four)
    assert len(wf.tracks) == 4
    p0 = max(wf.tracks[0].maxs)
    p1 = max(wf.tracks[1].maxs)
    assert p0 > 0 and p1 > 0
    assert p0 > p1 * 1.8          # 0.8 vs 0.3 source volumes stay visible
    assert abs(wf.duration_sec - 4.0) < 0.3


def test_mix_caps_at_six_tracks(seven, monkeypatch):
    """Seven audio tracks: six lanes are decoded in parallel, the seventh is
    dropped (owner: peaks rendered to up to 6 tracks)."""
    captured = []
    orig = waveform.subproc.popen

    def fake_popen(argv, **kw):
        captured.append(argv)
        return orig(argv, **kw)

    monkeypatch.setattr(waveform.subproc, "popen", fake_popen)
    wf = waveform.extract_peaks(seven)
    maps = sorted(a[a.index("-map") + 1] for a in captured)
    assert maps == [f"0:a:{k}" for k in range(6)]
    assert len(wf.tracks) == 6
    assert abs(wf.duration_sec - 4.0) < 0.3


def test_duration_follows_the_packets_not_the_header(four, tmp_path):
    """The owner's replay claimed 359.7 s in the container header while every
    stream ended at 149.2 s. Cut a file's clusters short (header keeps the old,
    longer duration) and the timeline must follow the packets."""
    import shutil
    src = str(tmp_path / "trunc.mkv")
    data = open(four, "rb").read()
    open(src, "wb").write(data[:int(len(data) * 0.7)])
    info = probe(src)
    assert 2.0 < info.duration_sec < 3.6, info.duration_sec
    assert info.duration_frames > 0
    # a healthy file keeps its header duration untouched
    ok = probe(four)
    assert abs(ok.duration_sec - 4.0) < 0.3


def _cut(src, info, settings):
    kept = [(0, 50), (60, info.duration_frames)]
    out = finalize(src, info, kept, encoder="libx264", gpu_index=None,
                   precise=True, settings=settings)
    return probe(out)


def test_merge_selected_tracks_into_one(four):
    info = probe(four)
    out = _cut(four, info, {"audio_tracks": [0, 1, 2, 3], "audio_merge": True})
    assert out.audio_count == 1


def test_unchecked_tracks_are_dropped(four):
    info = probe(four)
    out = _cut(four, info, {"audio_tracks": [1, 2]})
    assert out.audio_count == 2
    out = _cut(four, info, {"audio_tracks": [0, 1, 2, 3], "audio_merge": False})
    assert out.audio_count == 4


def test_merge_graph_sums_and_limits(four):
    info = probe(four)
    argv = build_command(four, info, [(0, 50), (60, 100)], "/tmp/o.mkv",
                         "libx264", None,
                         {"audio_tracks": [0, 1, 2, 3], "audio_merge": True})
    graph = argv[argv.index("-filter_complex") + 1]
    assert "amix=inputs=4:duration=longest:normalize=0" in graph
    assert "alimiter=limit=0.98[mixout]" in graph
    assert argv.count("[mixout]") == 1
    assert "-c:a:0" in argv and "-c:a:1" not in argv


def test_waveform_has_one_lane_per_track(four, tmp_path):
    """The timeline draws up to six tracks at once (owner 2026-12-11): every
    audio track gets its own peaks, name and lane."""
    import shutil
    from app.waveform import load_waveform
    wf = waveform.extract_peaks(four)
    assert len(wf.tracks) == 4
    assert [t.name for t in wf.tracks] == ["Desktop", "Game", "Mic", "Discord"]
    assert all(len(t.mins) == len(t.maxs) > 0 for t in wf.tracks)
    # the sidecar keeps the lanes: a second open must not lose them
    src = str(tmp_path / "four2.mkv")
    shutil.copy(four, src)
    again = load_waveform(src)
    assert len(again.tracks) == 4
    assert [t.name for t in again.tracks] == ["Desktop", "Game", "Mic",
                                              "Discord"]


def test_widget_overlays_tracks_as_coloured_lines(qtbot, four):
    """First track fills, the rest overlay as coloured contour lines (owner
    2026-12-12): green (Game) and amber (Mic) contours must be visible over
    the blue base fill."""
    from PySide6.QtGui import QColor
    from app.model import TrimModel
    from app.ui.waveformwidget import WaveformWidget
    info = probe(four)
    wf = waveform.extract_peaks(four)
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(978, 150)
    w.set_sources(TrimModel(info.fps, info.duration_frames, []), wf)
    w.show()
    qtbot.waitExposed(w)
    w.update()
    qtbot.wait(120)
    img = w.grab().toImage()
    green = amber = blue = 0
    for x in range(w.width() // 2 - 60, w.width() // 2 + 60, 2):
        for y in range(w.BADGE_STRIP, w.height()):
            c = QColor(img.pixelColor(x, y))
            if c.blue() > 150 and c.blue() > c.red() + 40:
                blue += 1
            if c.green() > 150 and c.green() > c.red() + 30 \
                    and c.green() > c.blue() + 30:
                green += 1
            if c.red() > 200 and c.green() > 150 and c.blue() < 120:
                amber += 1
    assert blue > 500, "base fill missing"
    assert green > 50, "Game contour line missing"
    assert amber > 50, "Mic contour line missing"


class _EmptyStream:
    def read(self, n):
        return b""

    def close(self):
        pass


class _EmptyProc:
    stdout = _EmptyStream()

    def wait(self):
        return 1

    def poll(self):
        return 1

    def kill(self):
        pass


def test_fallback_recovers_when_track_threads_stay_empty(four, monkeypatch):
    """All parallel children empty -> the single-process retry still draws a
    waveform (owner report 2026-12-12: mac run showed nothing at all)."""
    def fake_track(ffmpeg, src, idx, mins, maxs, lock, done):
        done.set()

    monkeypatch.setattr(waveform, "_read_track", fake_track)
    wf = waveform.extract_peaks(four)
    assert len(wf.tracks) == 1
    assert len(wf.tracks[0].mins) > 0


def test_fallback_raises_with_stderr_tail(four, monkeypatch):
    import pytest

    def fake_track(ffmpeg, src, idx, mins, maxs, lock, done):
        done.set()

    monkeypatch.setattr(waveform, "_read_track", fake_track)
    monkeypatch.setattr(waveform.subproc, "popen",
                        lambda argv, **kw: _EmptyProc())
    with pytest.raises(RuntimeError) as ei:
        waveform.extract_peaks(four)
    assert "no audio" in str(ei.value)


def test_dialog_lists_track_names(qtbot, four):
    from app.ui.precise_dialog import PreciseCutDialog, qsettings
    # a remembered selection from another video must not leak into this one's
    # defaults: start from a clean slate like a fresh install would
    s = qsettings()
    for k in ("height", "fps", "video_kbps", "audio_kbps", "keyframe_sec",
              "audio_tracks", "audio_merge"):
        s.remove(f"precise/{k}")
    info = probe(four)
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    assert [cb.text() for cb in dlg.track_boxes] == \
        ["Desktop", "Game", "Mic", "Discord"]
    assert dlg.values()["audio_tracks"] == [0, 1, 2, 3]
    assert dlg.values()["audio_merge"] is False
    dlg.chk_merge.setChecked(True)
    assert dlg.values()["audio_merge"] is True
    dlg.track_boxes[1].setChecked(False)
    assert dlg.values()["audio_tracks"] == [0, 2, 3]

def test_full_scale_sample_survives_extraction(four, monkeypatch):
    """abs(-32768) == 32768 overflows array 'h': one full-scale negative
    sample used to kill the decode worker and freeze the waveform mid-stream
    (owner report 2026-12-12, real 4-track OBS replay on macOS)."""
    def fake_track(ffmpeg, src, idx, mins, maxs, lock, done):
        with lock:
            mins.extend([-32768] * 3)
            maxs.extend([0] * 3)
        done.set()

    monkeypatch.setattr(waveform, "_read_track", fake_track)
    wf = waveform.extract_peaks(four)
    assert wf.tracks and wf.tracks[0].peaks[0] == 32767
    assert wf.mins[0] == -32768
    assert len(wf.tracks) == 4


def test_zoomed_view_fades_waveform_edges(qtbot, four):
    """Zoomed in, the waveform melts into the backdrop over 20 px at the view
    edges; the video's own start/end keep their hard edge (owner 2026-12-12)."""
    from PySide6.QtGui import QColor
    from app.model import TrimModel
    from app.ui.waveformwidget import BG, WaveformWidget

    info = probe(four)
    wf = waveform.extract_peaks(four)
    w = WaveformWidget()
    qtbot.addWidget(w)
    w.resize(400, 120)
    w.set_sources(TrimModel(info.fps, info.duration_frames, []), wf)
    w.show()
    qtbot.waitExposed(w)
    w.update()
    qtbot.wait(120)
    content = w.height() - w.BADGE_STRIP
    y = int(w.BADGE_STRIP + content / 2)   # the zero-amplitude row
    bg = BG                                 # widget backdrop constant

    def dist(img, x):
        c = QColor(img.pixelColor(x, y))
        return (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                + abs(c.blue() - bg.blue()))

    w._view = (0.0, wf.duration_sec)        # not zoomed: hard edges
    w.update()
    qtbot.wait(120)
    img0 = w.grab().toImage()
    d_full = dist(img0, 0)
    assert d_full > 6, "unzoomed left edge should show waveform"
    w._view = (1.0, wf.duration_sec - 1.0)  # zoomed: 20 px fades
    w.update()
    qtbot.wait(120)
    img1 = w.grab().toImage()
    d_edge = dist(img1, 0)
    d_past = dist(img1, 30)
    assert d_edge < d_full, "zoomed left edge must fade toward backdrop"
    assert d_edge <= 12, f"left edge not faded enough: {d_edge}"
    assert d_past > d_edge, "fade must recede into the waveform"
    d_redge = dist(img1, w.width() - 1)
    assert d_redge <= 12 and dist(img1, w.width() - 30) > d_redge, \
        "right edge must fade and recede"


def test_open_reads_only_the_tail_of_a_long_recording(tmp_path, monkeypatch):
    """probe() runs on the UI thread: demuxing a whole 57 GB recording froze
    the window for 120 s. The packet scan must start near the end and still
    find the same last packet as the full scan."""
    from app import probe as probe_mod
    src = _make(str(tmp_path / "long.mkv"), 2, duration=90)
    full = probe_mod._max_packet_pts(src, [])
    cmds = []
    real = probe_mod.subproc.run
    monkeypatch.setattr(probe_mod.subproc, "run",
                        lambda a, **k: (cmds.append(a), real(a, **k))[1])
    info = probe(src)
    scans = [c for c in cmds if any("packet=" in str(x) for x in c)]
    assert scans and all("-read_intervals" in c for c in scans), scans
    assert abs(probe_mod._last_packet_end(src, info.duration_sec) - full) < 1e-6


def test_tail_read_falls_back_to_the_full_scan(four, monkeypatch):
    """A seek that yields no packets must not lose the real end."""
    from app import probe as probe_mod
    real = probe_mod._max_packet_pts
    monkeypatch.setattr(probe_mod, "_max_packet_pts",
                        lambda p, iv: 0.0 if iv else real(p, iv))
    assert probe_mod._last_packet_end(four, 3600.0) > 3.5


def test_incremental_snapshots_equal_a_full_rebuild(four):
    wf = waveform.extract_peaks(four)
    mn, mx = waveform._mix(list(wf.tracks))
    assert wf.mins == mn and wf.maxs == mx
    assert list(wf.peaks) == [waveform._peak_mag(a, b) for a, b in zip(mn, mx)]
    for t in wf.tracks:
        assert list(t.peaks) == [waveform._peak_mag(a, b)
                                 for a, b in zip(t.mins, t.maxs)]
