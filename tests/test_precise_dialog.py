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
    for k in ("precise/height", "precise/fps", "precise/video_kbps",
              "precise/audio_kbps"):
        s.remove(k)
    yield
    for k in ("precise/height", "precise/fps", "precise/video_kbps",
              "precise/audio_kbps"):
        s.remove(k)


def test_defaults_come_from_the_source(qtbot, info):
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    src = source_values(info)
    assert dlg.values() == src
    assert dlg.values()["height"] == info.height
    assert dlg.values()["fps"] == pytest.approx(float(info.fps), abs=0.01)


def test_edits_survive_restart_and_new_videos(qtbot, info):
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    dlg.spin_h.setValue(1080)
    dlg.spin_fps.setValue(30.0)
    dlg.spin_v.setValue(6000)
    dlg.spin_a.setValue(192)
    store_values(dlg.values())
    assert saved_values() == {"height": 1080, "fps": 30.0,
                              "video_kbps": 6000, "audio_kbps": 192}
    # a fresh window (app restart, another video) starts from the preset
    again = PreciseCutDialog(info)
    qtbot.addWidget(again)
    assert again.values() == {"height": 1080, "fps": 30.0,
                              "video_kbps": 6000, "audio_kbps": 192}


def test_original_button_restores_source(qtbot, info):
    dlg = PreciseCutDialog(info)
    qtbot.addWidget(dlg)
    dlg.spin_h.setValue(1080)
    dlg.btn_original.click()
    assert dlg.values() == source_values(info)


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
