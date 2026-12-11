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
                 volumes={0: 0.5, 1: 0.25, 2: 0.25, 3: 0.25})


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


def test_waveform_mixes_every_track(four, monkeypatch):
    """One loud track plus three quieter ones must sum in the peaks: the old
    single-track map drew only the loudest source."""
    mixed = waveform.extract_peaks(four)
    # single-track pass: pretend the file has one audio stream
    monkeypatch.setattr(waveform, "_audio_count", lambda p: 1)
    single = waveform.extract_peaks(four)
    assert max(mixed.maxs) > max(single.maxs) * 1.2
    assert abs(mixed.duration_sec - 4.0) < 0.3


def test_mix_caps_at_six_tracks(seven, monkeypatch):
    captured = {}
    orig = waveform.subproc.popen

    def fake_popen(argv, **kw):
        captured["argv"] = argv
        return orig(argv, **kw)

    monkeypatch.setattr(waveform.subproc, "popen", fake_popen)
    wf = waveform.extract_peaks(seven)
    fc = captured["argv"][captured["argv"].index("-filter_complex") + 1]
    assert "amix=inputs=6" in fc          # 7 streams -> six mixed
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