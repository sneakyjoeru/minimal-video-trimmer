"""Step 8 test (PLAN §7.8): app.gpu detection logic (unit) + selector combo.

The live GPU list on each OS box is verified by running detect_encoders()
there (Linux here, Windows on n150w, macOS on mac) — see commit notes.
"""
import subprocess

import pytest

import app.gpu as gpu


def test_encoder_args_known_and_unknown():
    codec, extra = gpu.encoder_args("nvenc", 1)
    assert codec == "h264_nvenc" and "-gpu" in extra and "1" in extra
    assert gpu.encoder_args("libx264", None)[0] == "libx264"
    with pytest.raises(ValueError):
        gpu.encoder_args("x264_nvidia", None)


def test_detect_filters_missing_and_unproven(monkeypatch):
    """Only encoders present in -encoders AND proven by a real encode ship."""
    calls = {"enc": 0, "probe": 0}

    def fake_run(argv, **kw):
        if "-encoders" in argv:
            calls["enc"] += 1
            out = ("encoders --\n"
                   "  V..... h264_nvenc   NVIDIA\n"
                   "  V..... h264_qsv     Intel\n"
                   "  V..... libx264      x264\n"
                   "Encoder: no such thing\n")
            return subprocess.CompletedProcess(argv, 0, out, "")
        calls["probe"] += 1
        ok = argv[argv.index("-c:v") + 1] == "h264_qsv"   # only qsv works
        return subprocess.CompletedProcess(argv, 0 if ok else 1, "", "")
    monkeypatch.setattr(gpu.subproc, "run", fake_run)
    monkeypatch.setattr(gpu, "gpu_device_names", lambda: [])
    monkeypatch.setattr(gpu, "_resolve", lambda t: "/usr/bin/" + t)
    monkeypatch.setattr(gpu, "_tiny_clip", lambda d: "/tmp/clip.mkv")
    opts = gpu.detect_encoders()
    keys = [(o.key, o.index) for o in opts]
    assert ("qsv", None) in keys
    assert not any(k == "nvenc" for k, _ in keys), "unproven encoder shipped"
    assert "h264_nvenc" not in [o.label for o in opts]
    assert keys[-1] == ("libx264", None), "CPU fallback must be last"
    assert calls["probe"] >= 1


def test_selector_combo_lists_detected(monkeypatch, qapp):
    from PySide6.QtWidgets import QComboBox
    monkeypatch.setattr(gpu, "detect_encoders", lambda probe_src=None: [
        gpu.GpuOption("qsv", "h264_qsv (GPU)", None),
        gpu.GpuOption("libx264", "CPU (libx264)", None)])
    combo = QComboBox()
    for opt in gpu.detect_encoders():
        combo.addItem(opt.label, opt)
    assert combo.count() == 2
    assert combo.itemData(0).key == "qsv"


def test_one_entry_per_encoder_with_device_name(monkeypatch):
    """Duplicates merged (owner 2026-11-29: 3 GPUs must not list 5 options) and
    the entry carries the real device name when it can be queried."""
    def fake_run(argv, **kw):
        if "-encoders" in argv:
            out = ("encoders --\n  V..... h264_nvenc   NVIDIA\n"
                   "  V..... h264_amf     AMD\n")
            return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 0, "", "")   # encodes work
    monkeypatch.setattr(gpu.subproc, "run", fake_run)
    monkeypatch.setattr(gpu, "_resolve", lambda t: "/usr/bin/" + t)
    monkeypatch.setattr(gpu, "_tiny_clip", lambda d: "/tmp/clip.mkv")
    monkeypatch.setattr(gpu, "gpu_device_names",
                        lambda: ["NVIDIA GeForce RTX 4070",
                                 "AMD Radeon(TM) Graphics"])
    opts = gpu.detect_encoders()
    keys = [o.key for o in opts]
    assert keys.count("nvenc") == 1 and keys.count("amf") == 1
    labels = {o.key: o.label for o in opts}
    assert "RTX 4070" in labels["nvenc"] and "Radeon" in labels["amf"]


def test_mainwindow_selector_wired(monkeypatch, qapp):
    from PySide6.QtWidgets import QApplication
    from app.ui.mainwindow import MainWindow
    monkeypatch.setattr(gpu, "detect_encoders", lambda probe_src=None: [
        gpu.GpuOption("qsv", "h264_qsv (GPU)", None),
        gpu.GpuOption("nvenc", "h264_nvenc (GPU 1)", 1),
        gpu.GpuOption("libx264", "CPU (libx264)", None)])
    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    assert win.load_gpu_options() == 3
    assert win.selected_encoder() == ("qsv", None)
    win.gpu_selector.setCurrentIndex(1)
    assert win.selected_encoder() == ("nvenc", 1)
