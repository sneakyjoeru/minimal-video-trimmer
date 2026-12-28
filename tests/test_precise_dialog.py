"""Precision-cut settings window (owner 2026-11-30).

Defaults come from the SOURCE, edits are remembered across videos and app
restarts, "Original" restores the source values, and the window opens with its
Render button right above the Precision cut button.
"""
import os
from fractions import Fraction

import pytest

from app.model import Region, TrimModel
from app.probe import probe
from app.ui import precise_dialog
from app.ui.mainwindow import MainWindow
from app.ui.precise_dialog import (PreciseCutDialog, qsettings, saved_values,
                                   source_values, store_values)
from app.waveform import Waveform
import array

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fixture_2a.mkv")


@pytest.fixture
def info():
    return probe(FIXTURE)


@pytest.fixture(autouse=True)
def clean_settings():
    s = qsettings()
    keys = ("precise/height", "precise/fps", "precise/video_kbps",
            "precise/audio_kbps", "precise/keyframe_sec",
            "precise/audio_tracks", "precise/audio_merge",
            "precise/target_mb")
    for k in keys:
        s.remove(k)
    yield
    for k in keys:
        s.remove(k)


def test_defaults_come_from_the_source(qtbot, info):
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    src = dict(source_values(info))
    src["keyframe_sec"] = 0.0
    src["audio_tracks"] = list(range(info.audio_count))
    src["audio_merge"] = False
    assert dlg.values() == src
    assert dlg.values()["height"] == info.height
    assert dlg.values()["fps"] == pytest.approx(float(info.fps), abs=0.01)


def test_target_size_derives_and_follows_bitrates(qtbot, info):
    """Target MB derives the video bitrate (audio share subtracted, audio
    trimmed below 51 MB); editing a bitrate moves the target back (owner
    2026-12-12)."""
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    dur = info.duration_sec
    n_out = 1 if dlg.chk_merge.isChecked() else max(1, len(dlg.track_boxes))
    a0 = dlg.spin_a.value()
    dlg.spin_t.setValue(50.0)
    exp_a = max(96, int(a0 * 0.75))
    assert dlg.spin_a.value() == exp_a
    exp_v = max(50, round((50.0 * 8000.0 - exp_a * n_out) / dur))
    assert dlg.spin_v.value() == exp_v
    dlg.spin_v.setValue(exp_v + 1000)
    exp_t = round((exp_v + 1000 + exp_a * n_out) * dur / 8000.0, 1)
    assert dlg.spin_t.value() == pytest.approx(exp_t, abs=0.05)


def test_edits_survive_restart_and_new_videos(qtbot, info):
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    dlg.spin_h.setValue(1080)
    dlg.spin_fps.setValue(30.0)
    dlg.spin_v.setValue(6000)
    dlg.spin_a.setValue(192)
    store_values(dlg.values())
    assert saved_values() == {"height": 1080, "fps": 30.0,
                              "video_kbps": 6000, "audio_kbps": 192,
                              "keyframe_sec": 0.0, "target_mb": 0.0,
                              "audio_tracks": [0, 1], "audio_merge": False}
    # a fresh window (app restart, another video) starts from the preset
    again = PreciseCutDialog(info)
    qtbot.addWidget(again)
    assert again.values() == {"height": 1080, "fps": 30.0,
                              "video_kbps": 6000, "audio_kbps": 192,
                              "keyframe_sec": 0.0, "target_mb": 0.0,
                              "audio_tracks": [0, 1], "audio_merge": False}


def test_original_button_restores_source(qtbot, info):
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    dlg.spin_h.setValue(1080)
    dlg.btn_original.click()
    expected = dict(source_values(info))
    expected["keyframe_sec"] = 0.0
    expected["audio_tracks"] = list(range(info.audio_count))
    expected["audio_merge"] = False
    assert dlg.values() == expected


def test_dialog_opens_above_the_precision_button(qtbot, info):
    model = TrimModel(Fraction(25, 1), 500, [Region(100, 150, 0, True)])
    wf = Waveform(array.array("h", [1000] * 100), 100, FIXTURE)
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1000, 640)
    win.load(model, wf)
    win.show()
    dlg = PreciseCutDialog(info, win)
    qtbot.addWidget(dlg)
    dlg.place_above(win.btn_precise)
    btn = win.btn_precise
    btn_bottom = btn.mapToGlobal(btn.rect().bottomLeft()).y()
    dlg_bottom = dlg.mapToGlobal(dlg.rect().bottomLeft()).y()
    assert abs(btn_bottom - dlg_bottom) <= 40, "Render is not above the button"


def test_settings_reach_the_ffmpeg_command(info):
    from app.finalize import build_command
    kept = [(0, 100), (150, 300)]
    argv = build_command(FIXTURE, info, kept, "/tmp/out.mkv", "libx264", None,
                         {"height": 720, "fps": 30.0, "video_kbps": 2500,
                          "audio_kbps": 160})
    graph = argv[argv.index("-filter_complex") + 1]
    assert "scale=-2:720" in graph
    assert "fps=30" in graph
    assert "2500k" in argv
    assert "160k" in argv


def test_original_bitrate_matches_the_current_video(tmp_path):
    """The video bitrate the window shows must be the CURRENT source's real
    bitrate, not a guess (owner 2026-11-30: verify original == selected video).
    A test file encoded at a known video bitrate proves it."""
    import subprocess
    from app.probe import _resolve, probe

    out = str(tmp_path / "known.mp4")
    subprocess.run([_resolve("ffmpeg"), "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=duration=6:size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-c:v", "libx264", "-b:v", "900k", "-maxrate", "900k",
                    "-bufsize", "1800k", "-c:a", "aac", "-b:a", "96k", out],
                   check=True, capture_output=True)
    info = probe(out)
    vals = source_values(info)
    # compare against what ffprobe reports for THIS file
    import json
    d = json.loads(subprocess.run(
        [_resolve("ffprobe"), "-v", "error", "-show_entries",
         "stream=codec_type,bit_rate", "-of", "json", out],
        capture_output=True, text=True).stdout)
    v_kbps = int(d["streams"][0]["bit_rate"]) // 1000
    a_kbps = next(int(s["bit_rate"]) for s in d["streams"]
                  if s["codec_type"] == "audio") // 1000
    assert vals["video_kbps"] == pytest.approx(v_kbps, abs=2), (vals, v_kbps)
    assert vals["audio_kbps"] == pytest.approx(a_kbps, abs=2), (vals, a_kbps)
    assert vals["height"] == 360 and abs(vals["fps"] - 25) < 0.1


def test_scrub_hit_paints_without_ffmpeg(qtbot, tmp_path, monkeypatch):
    """A position inside a loaded window must paint from the cache: no ffmpeg
    spawn per scrub (measured 0 ms vs 245 ms per spawn, 2026-12-01)."""
    import shutil, array
    from app.ui.mainwindow import MainWindow
    from app.model import TrimModel
    from app.waveform import Waveform
    import app.still as still_mod

    src = str(tmp_path / "clip.mkv")
    shutil.copy(FIXTURE, src)
    info = probe(src)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(info.fps, info.duration_frames, []),
             Waveform(array.array("h", [1000] * 100), 100, src))
    win._show_still(50)                      # first paint + window prime
    win._scrub._thread.join(timeout=30)
    calls = []
    monkeypatch.setattr(still_mod, "extract_still",
                        lambda *a, **k: (calls.append(1), (b"", 0, 0))[1])
    win._show_still(52)                      # inside the window
    assert calls == [], "a cache hit still spawned ffmpeg"
    assert win.preview.has_image()


def test_update_button_appears_for_a_newer_release(qtbot, monkeypatch):
    """A newer GitHub release turns the Install-ffmpeg button into a yellow
    update button; pressing it stages the download and quits (owner 2026-12-01)."""
    import array
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from app import update

    assert update.is_newer("v9.9.9") and not update.is_newer("v0.0.1")
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(__import__("fractions").Fraction(25, 1), 500, []),
             Waveform(array.array("h", [100] * 10), 100))
    win.show()
    qtbot.wait(50)
    win._update_info = {"tag": "v9.9.9", "url": "http://x/y.zip"}
    win._update_checked = True
    win._update_poll()
    assert "Update" in win.btn_install.text()
    assert "ffd23f" in win.btn_install.styleSheet(), "update text is not yellow"

    queued = []
    monkeypatch.setattr(update, "queue_update", lambda url: queued.append(url))
    win._on_install_clicked()
    assert queued == ["http://x/y.zip"], "update was not queued"
    assert win.btn_install.text() == "Install ffmpeg", "button did not revert"


def test_update_script_downloads_waits_and_restarts(monkeypatch, tmp_path):
    """The updater script downloads now, waits for the app to EXIT, swaps the
    files and starts the new build; the app itself never quits (owner 2026-12-01)."""
    from app import update

    win = update._SCRIPT_WIN.format(app="C:\app", exe="minimal-video-trimmer.exe",
                                    url="https://x/rel.zip")
    assert "Invoke-WebRequest" in win, "no download step"
    assert "tasklist" in win and "find /I" in win, "no wait-for-exit loop"
    assert "start \"\" /D" in win, "no restart step"
    posix = update._SCRIPT_POSIX.format(app="/app", exe="minimal-video-trimmer",
                                        url="https://x/rel.tar.gz")
    assert "curl -fL" in posix and "pgrep" in posix and "nohup" in posix


def test_update_click_reverts_to_ffmpeg_button_and_keeps_running(qtbot, monkeypatch, tmp_path):
    """Clicking Update queues the job and the button goes back to Install
    ffmpeg; the app does NOT quit (owner 2026-12-01)."""
    import array
    from app import update
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from fractions import Fraction

    queued = []
    monkeypatch.setattr(update, "queue_update", lambda url: queued.append(url))
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(Fraction(25, 1), 500, []),
             Waveform(array.array("h", [100] * 10), 100))
    win._pending_update = {"tag": "v9.9.9", "url": "http://x/y.zip"}
    win._start_self_update(win._pending_update)
    assert queued == ["http://x/y.zip"]
    assert win.btn_install.text() == "Install ffmpeg"
    assert "ffd23f" not in win.btn_install.styleSheet(), "button stayed yellow"
    assert "when the app closes" in win.preview.message()



def test_keyframe_interval_is_offered_and_reaches_ffmpeg(qtbot, info):
    """The dialog has a keyframe interval in seconds (default = the source's
    own GOP) and it becomes -g frames in the encode (owner 2026-12-03)."""
    from app.finalize import build_command

    dlg = PreciseCutDialog(info, source_keyframe_sec=2.0)
    qtbot.addWidget(dlg)
    assert dlg.values()["keyframe_sec"] == 2.0
    dlg.spin_gop.setValue(1.5)
    assert dlg.values()["keyframe_sec"] == 1.5
    store_values(dlg.values())
    assert saved_values()["keyframe_sec"] == 1.5
    dlg.btn_original.click()
    assert dlg.values()["keyframe_sec"] == 2.0     # back to the source GOP

    argv = build_command(FIXTURE, info, [(0, 100)], "/tmp/o.mkv", "libx264",
                         None, {"keyframe_sec": 1.5})
    assert "-g" in argv, argv
    g = int(argv[argv.index("-g") + 1])
    assert g == int(round(1.5 * float(info.fps))), g
    # 0 means "encoder default": no -g at all
    argv2 = build_command(FIXTURE, info, [(0, 100)], "/tmp/o.mkv", "libx264",
                          None, {"keyframe_sec": 0})
    assert "-g" not in argv2


def test_encoder_choice_is_remembered(qtbot, info):
    """The last chosen encoder survives a restart (owner 2026-12-03)."""
    from app import gpu as gpu_mod
    from app.ui.mainwindow import MainWindow, _settings
    from app.gpu import GpuOption

    _settings().remove("encoder/key")
    win = MainWindow()
    qtbot.addWidget(win)
    win._fill_gpu_options([GpuOption("libx264", "CPU (libx264)", None),
                           GpuOption("nvenc", "h264_nvenc — GPU", None)])
    win.gpu_selector.setCurrentIndex(1)             # the user picks NVENC
    assert _settings().value("encoder/key") == "nvenc"
    again = MainWindow()
    qtbot.addWidget(again)
    again._fill_gpu_options([GpuOption("libx264", "CPU (libx264)", None),
                             GpuOption("nvenc", "h264_nvenc — GPU", None)])
    assert again.selected_encoder()[0] == "nvenc", "the choice was not restored"
    _settings().remove("encoder/key")


def test_target_size_uses_kept_clip_duration(qtbot):
    """The target-size maths must use the KEPT clip length, not the whole
    source (owner 2026-12-12: trimmed clip, target 217.2 MB derived a bitrate
    for the full 360 s and the output came out half the size)."""
    from app.probe import probe
    from app.ui.precise_dialog import PreciseCutDialog

    info = probe(FIXTURE)
    kept = 174.233
    dlg = PreciseCutDialog(info, kept_sec=kept)
    dlg.spin_t.setValue(217.2)
    audio = dlg.spin_a.value()
    want_v = max(50, round((217.2 * 8000.0 - audio * dlg._n_out()) / kept))
    assert abs(dlg.spin_v.value() - want_v) <= 2
    dlg.spin_v.setValue(4447)
    want_mb = round((4447 + dlg.spin_a.value() * dlg._n_out())
                    * kept / 8000.0, 1)
    assert abs(dlg.spin_t.value() - want_mb) <= 0.2


def test_version_flag_answers_without_a_window(capsys):
    from app.main import main
    from app.version import VERSION
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == VERSION


def test_do_scrub_serves_from_cache_without_ffmpeg(qtbot, tmp_path, monkeypatch):
    """Timeline clicks route through the cache-first path: a position inside
    a loaded window paints with no ffmpeg spawn (owner 2026-12-28: navigation
    on a 1440p60 recording cost a full seek-to-keyframe decode per click)."""
    import shutil
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    import array
    import app.still as still_mod

    src = str(tmp_path / "clip.mkv")
    shutil.copy(FIXTURE, src)
    info = probe(src)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(info.fps, info.duration_frames, []),
             Waveform(array.array("h", [1000] * 100), 100, src))
    win._show_still(50)
    win._scrub._thread.join(timeout=30)
    calls = []
    monkeypatch.setattr(still_mod, "extract_still",
                        lambda *a, **k: (calls.append(1), (b"", 0, 0))[1])
    win._scrub_frame = 52
    win._do_scrub()                      # the debounced timer calls this
    assert calls == [], "a cache hit still spawned ffmpeg"
    assert win.preview.has_image()


def test_scrub_fallback_message_when_ffmpeg_missing(qtbot, tmp_path, monkeypatch):
    import shutil
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    import array
    import app.probe as probe_mod

    src = str(tmp_path / "clip.mkv")
    shutil.copy(FIXTURE, src)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(Fraction(25, 1), 100, []),
             Waveform(array.array("h", [1000] * 100), 100, src))
    monkeypatch.setattr(probe_mod, "probe",
                        lambda p: (_ for _ in ()).throw(FileNotFoundError()))
    win._scrub_frame = 7
    win._show_still(7)
    assert win.preview.message().startswith("frame 7")
