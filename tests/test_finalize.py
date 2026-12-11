"""Step 7 test (PLAN §7.7): finalize command strings + real run on
fixture_2a.mkv — 2 audio streams preserved, duration == kept ±1 frame,
no decode errors."""
import json
import os
import subprocess

import pytest

from app.finalize import audio_samples, build_command, build_filter_graph, finalize, trim_output_path
from app.model import Region, TrimModel
from app.probe import MediaInfo, probe

FIXTURE = "tests/fixtures/fixture_2a.mkv"


@pytest.fixture(scope="module")
def info():
    return probe(FIXTURE)


@pytest.fixture(scope="module")
def kept(info):
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(100, 150, 0, True), Region(250, 300, 1, True)])
    return model.kept_ranges()


# --- command strings ----------------------------------------------------------
def test_trim_output_path():
    # os.path-based assertions (os.path.split/rsplit are OS-neutral, the
    # separators are not — this suite also runs on Windows, 2026-11-27)
    import os
    assert trim_output_path(os.path.join("media", "Movie.mkv")) == \
        os.path.join("media", "Movie.trim.mkv")
    assert trim_output_path(os.path.join("media", "clip.mp4")) == \
        os.path.join("media", "clip.trim.mp4")
    assert trim_output_path("noext") == "noext.trim.mkv"


def test_audio_sample_math(info):
    # 25 fps, 44100 Hz: frame 100 -> sample 176400 exactly
    assert audio_samples(100, 44100, info.fps) == 176400
    assert audio_samples(0, 44100, info.fps) == 0


def test_filter_graph_shape(info, kept):
    graph = build_filter_graph(info, kept)
    for s, e in kept:
        assert f"trim=start_frame={s}:end_frame={e}" in graph
    n = len(kept)
    # asetpts=... contains the setpts=... substring; count video branches net
    assert graph.count("setpts=PTS-STARTPTS") - graph.count("asetpts=PTS-STARTPTS") \
        == n
    assert graph.count("asetpts=PTS-STARTPTS") == n * len(info.audio_tracks)
    for track in info.audio_tracks:
        sr = track["sample_rate"]
        # segment-start frames are 0, 150, 300 — every atrim chain starts there
        assert f"atrim=start_sample={audio_samples(150, sr, info.fps)}" in graph
        assert f"atrim=start_sample={audio_samples(300, sr, info.fps)}" in graph
    assert f"concat=n={n}:v=1:a=0[vout]" in graph
    assert "[aout0]" in graph and "[aout1]" in graph


def test_command_maps_every_stream(info, kept):
    argv = build_command(FIXTURE, info, kept, "/tmp/out.mkv")
    assert argv[1:5] == ["-hide_banner", "-nostdin", "-y", "-i"]
    assert "-map" in argv and argv[argv.index("-map") + 1] == "[vout]"
    assert "[aout0]" in argv and "[aout1]" in argv
    assert "-c:v" in argv and argv[argv.index("-c:v") + 1] == "libx264"
    assert "-c:a:0" in argv and "-c:a:1" in argv      # per-track codec
    assert "-map" in argv and "0:s?" in argv           # subtitles ride along


# --- real run ------------------------------------------------------------------
def test_finalize_real_run(info, kept, tmp_path):
    src = os.path.join(str(tmp_path), "fixture_2a.mkv")
    import shutil
    shutil.copy(FIXTURE, src)
    info2 = probe(src)
    kept2 = TrimModel(info2.fps, info2.duration_frames,
                      [Region(100, 150, 0, True), Region(250, 300, 1, True)]
                      ).kept_ranges()
    out = finalize(src, info2, kept2)   # keyframe cut (stream copy)
    # the kept span is part of the file name (owner 2026-11-30)
    assert out.startswith(os.path.join(str(tmp_path), "fixture_2a.trim start "))
    assert "--end " in os.path.basename(out) and out.endswith(".mkv")
    assert ":" not in os.path.basename(out), "colons are illegal on Windows"
    assert os.path.isfile(out) and not os.path.exists(out + ".part")

    # ffprobe: 1 video + 2 audio streams, duration == kept ±1 frame
    p = subprocess.run(
        [_ff("ffprobe"), "-v", "error", "-show_entries",
         "stream:format", "-of", "json", out],
        capture_output=True, text=True)
    d = json.loads(p.stdout)
    kinds = [s["codec_type"] for s in d["streams"]]
    assert kinds.count("video") == 1
    assert kinds.count("audio") == 2, "audio tracks not preserved"
    dur = float(d["format"]["duration"])
    kept_frames = sum(e - s for s, e in kept2)
    expected = kept_frames / float(info2.fps)      # 400/25 = 16.0 s
    # stream copy is KEYFRAME-accurate: each kept range may start at the
    # preceding keyframe, so allow up to one GOP per range (never re-encoded)
    assert expected - 0.05 <= dur <= expected + 2.5

    # the whole point of the copy path: source parameters are untouched
    src_streams = json.loads(subprocess.run(
        [_ff("ffprobe"), "-v", "error", "-show_entries", "stream", "-of", "json", src],
        capture_output=True, text=True).stdout)["streams"]
    src_v = next(x for x in src_streams if x["codec_type"] == "video")
    out_v = next(x for x in d["streams"] if x["codec_type"] == "video")
    for key in ("codec_name", "width", "height", "r_frame_rate", "pix_fmt"):
        assert out_v.get(key) == src_v.get(key), f"{key} changed: no re-encode!"
    src_a = [x for x in src_streams if x["codec_type"] == "audio"]
    out_a = [x for x in d["streams"] if x["codec_type"] == "audio"]
    assert [x.get("codec_name") for x in out_a] == [x.get("codec_name") for x in src_a]

    # decode check: ffmpeg -v error -i OUT -f null - prints nothing
    q = subprocess.run(
        [_ff("ffmpeg"), "-nostdin", "-v", "error", "-i", out, "-f", "null", "-"],
        capture_output=True, text=True)
    assert q.returncode == 0, f"output does not decode: {q.stderr[-300:]}"
    # stream-copy joins log a harmless "non monotonically increasing dts" note
    # at the seam; anything else would be a real decode error
    problems = [ln for ln in q.stderr.splitlines()
                if ln.strip()
                and "non monotonically increasing dts" not in ln
                and "Last message repeated" not in ln]
    assert not problems, f"decode errors: {problems[:3]}"


def test_precise_whole_file_honours_audio_selection(info, tmp_path):
    """An UNCUT file rendered with a track selection must not be byte-copied.

    The no-cut shortcut previously copied the source, silently ignoring the
    Precision dialog's audio tracks/merge (owner report 2026-12-11: track
    checks arrived, the rendered audio looked the same as before).
    """
    import shutil
    src = os.path.join(str(tmp_path), "fixture_2a.mkv")
    shutil.copy(FIXTURE, src)
    info2 = probe(src)
    whole = [(0, info2.duration_frames)]
    out = finalize(src, info2, whole, precise=True,
                   settings={"audio_tracks": [0], "audio_merge": False})
    assert os.path.isfile(out) and not os.path.exists(out + ".part")
    assert os.path.getsize(out) != os.path.getsize(src), \
        "the precision pass byte-copied the source instead of selecting tracks"
    streams = json.loads(subprocess.run(
        [_ff("ffprobe"), "-v", "error", "-show_entries", "stream", "-of", "json", out],
        capture_output=True, text=True).stdout)["streams"]
    audio = [s for s in streams if s["codec_type"] == "audio"]
    assert len(audio) == 1, f"selected ONE track, output has {len(audio)}"


def _ff(tool: str) -> str:
    from app.probe import _resolve
    return _resolve(tool)


def test_finalize_cancel_flow(qtbot, info, kept, monkeypatch):
    """Review #11: PLAN §5 cancel must be reachable from the UI — click
    Finalize, a second click requests the cancel, the poll loop sees it."""
    import array
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from app.model import TrimModel
    from app.finalize import FinalizeError
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a: None))
    calls = []

    def fake_finalize(src, i, k, encoder=None, gpu_index=None,
                      progress=None, cancel=None, precise=False,
                      keyframes=None, settings=None):
        # mid-encode: a click must REQUEST the cancel (flag), never re-enter
        # finalize — closing verification caught the re-entrancy bug
        win.btn_finalize.click()                     # click DURING the encode
        calls.append(cancel() if cancel else None)   # sees True now
        calls.append(win.btn_finalize.text())
        raise FinalizeError("boom")                  # encode "fails" fast
    monkeypatch.setattr("app.finalize.finalize", fake_finalize)
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(100, 150, 0, True)])
    wf = Waveform(array.array("h", [16000] * 1250), 100, FIXTURE)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.show()
    win.btn_finalize.click()
    # the busy state says Working… while the fake encode runs; the cancel
    # callback is wired (True is what the fake passes back)
    assert calls == [True, "Cancelling…"], f"cancel not wired: {calls}"
    assert win.btn_finalize.isEnabled()  # clickable — a click CAN request it
    assert win._enc_cancel is False      # encode finished, flag reset
    assert win._encoding is False        # no encode in flight anymore


def test_two_finalize_modes(qtbot, info, kept, monkeypatch):
    """Keyframe cut (instant, stream copy) vs Precision cut (re-encode):
    the buttons must route the flag and explain the trade-off (owner 2026-11-29)."""
    import array
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from app.model import TrimModel
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a: None))
    seen = []

    def fake_finalize(src, i, k, encoder=None, gpu_index=None,
                      progress=None, cancel=None, precise=False,
                      keyframes=None, settings=None):
        seen.append(precise)
        return src + ".trim.mkv"
    monkeypatch.setattr("app.finalize.finalize", fake_finalize)
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(100, 150, 0, True)])
    wf = Waveform(array.array("h", [1000] * 100), 100, FIXTURE)
    from app.ui import precise_dialog
    monkeypatch.setattr(precise_dialog.PreciseCutDialog, "place_above",
                        lambda self, *a, **k: None)
    monkeypatch.setattr(precise_dialog.PreciseCutDialog, "exec",
                        lambda self: int(self.DialogCode.Accepted))
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    win.btn_finalize.click()
    win._reset_busy_buttons()          # the 3 s "Done" window has passed
    win.btn_precise.click()
    assert seen == [False, True], f"routing wrong: {seen}"
    assert "re-encod" in win.btn_precise.toolTip().lower()
    assert "keyframe" in win.btn_finalize.toolTip().lower()


def test_precision_cut_keeps_source_settings_and_shrinks(info, tmp_path):
    """Precision cut: same codec family / resolution / fps / pix_fmt as the
    source, and the output is smaller than the original (owner 2026-11-29)."""
    src = os.path.join(str(tmp_path), "clip.mkv")
    import shutil
    shutil.copy(FIXTURE, src)
    info2 = probe(src)
    kept = [(0, 100), (150, 300)]           # 10 s of the 20 s source
    out = finalize(src, info2, kept, precise=True)
    assert os.path.getsize(out) < os.path.getsize(src), "output grew!"

    def streams(path):
        return json.loads(subprocess.run(
            [_ff("ffprobe"), "-v", "error", "-show_entries", "stream", "-of", "json", path],
            capture_output=True, text=True).stdout)["streams"]

    sv = next(x for x in streams(src) if x["codec_type"] == "video")
    ov = next(x for x in streams(out) if x["codec_type"] == "video")
    for key in ("codec_name", "width", "height", "r_frame_rate", "pix_fmt"):
        assert ov.get(key) == sv.get(key), f"{key} not preserved: {ov.get(key)} != {sv.get(key)}"


def test_both_cut_buttons_show_busy_then_done(qtbot, info, kept, monkeypatch):
    """Each cut button gets the hourglass while working and a tick + "Done"
    for 3 s afterwards — for the keyframe AND the precision button
    (owner question 2026-11-30)."""
    import array
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from app.model import TrimModel
    monkeypatch.setattr("app.finalize.finalize",
                        lambda *a, **k: a[0] + ".trim.mkv")
    # the precision button opens its settings dialog first: auto-accept it so
    # this test exercises the busy/done state, not the modal window
    from app.ui import precise_dialog
    monkeypatch.setattr(precise_dialog.PreciseCutDialog, "place_above",
                        lambda self, *a, **k: None)
    monkeypatch.setattr(precise_dialog.PreciseCutDialog, "exec",
                        lambda self: int(self.DialogCode.Accepted))
    model = TrimModel(info.fps, info.duration_frames,
                      [Region(100, 150, 0, True)])
    wf = Waveform(array.array("h", [1000] * 100), 100, FIXTURE)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, wf)
    for btn, other, label in ((win.btn_finalize, win.btn_precise, "Keyframe cut"),
                              (win.btn_precise, win.btn_finalize, "Precision cut")):
        btn.click()
        assert btn.text() == "Done", f"{label}: no Done state ({btn.text()})"
        assert not btn.icon().isNull(), f"{label}: no tick icon"
        assert other.text() in ("Keyframe cut", "Precision cut"), \
            "the other button must not be touched"
        win._reset_busy_buttons()
        assert btn.text() == label and btn.icon().isNull()


def test_webm_source_gets_a_container_that_fits_the_encoder(info, tmp_path):
    """A .webm source with the Precision cut must not write H.264 into webm
    (that fails with "Invalid argument" and an empty file — macOS report
    2026-11-30): the output moves to .mkv instead of failing."""
    import shutil
    from app.finalize import container_accepts, _muxer_format

    assert not container_accepts("webm", "h264", ["aac"])
    assert container_accepts("webm", "vp9", ["opus"])
    assert container_accepts("matroska", "h264", ["aac"])

    src = os.path.join(str(tmp_path), "clip.webm")
    shutil.copy(FIXTURE, src)
    info2 = probe(src)
    # owner rule: keep the SOURCE format — webm becomes VP9 + Opus in webm
    out = finalize(src, info2, [(0, 100)], precise=True)
    assert out.endswith(".webm"), out
    assert os.path.isfile(out) and os.path.getsize(out) > 0
    codecs = subprocess.run(
        [_ff("ffprobe"), "-v", "error", "-show_entries", "stream=codec_name",
         "-of", "csv=p=0", out], capture_output=True, text=True).stdout.split()
    assert "vp9" in codecs, codecs
    assert "opus" in codecs, codecs


def test_done_window_click_opens_the_output_folder(qtbot, info, monkeypatch):
    """Pressing a cut button again while the tick is up opens the folder with
    the finished file, instead of cutting again (owner 2026-11-30)."""
    import array
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from PySide6.QtGui import QDesktopServices

    monkeypatch.setattr("app.finalize.finalize", lambda *a, **k: a[0] + ".trim.mkv")
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url.toLocalFile())))
    model = TrimModel(info.fps, info.duration_frames, [Region(100, 150, 0, True)])
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(model, Waveform(array.array("h", [1000] * 100), 100, FIXTURE))
    win.btn_finalize.click()
    assert win._busy_done, "no Done state after the cut"
    win.btn_finalize.click()            # inside the 3 s window
    assert opened, "the folder was not opened"
    assert opened[0].endswith(os.path.dirname(FIXTURE).split("/")[-1]) or os.path.isdir(opened[0])


def test_precision_cut_reports_progress(monkeypatch, info):
    """The encoder path must feed the progress callback (it showed 0% for the
    whole encode — owner report 2026-11-30)."""
    from app import finalize as F
    seen = []

    def fake_run_child(argv, err_path, cancel=None, on_ms=None):
        assert on_ms is not None, "no progress callback for the encoder path"
        on_ms(500)                      # half of the kept duration
        open("/tmp/o.part", "wb").write(b"x")     # stand-in for ffmpeg output
        return 0
    monkeypatch.setattr(F, "_run_child", fake_run_child)
    progress = lambda done, total: seen.append((done, total))
    out = F._finalize_precise(FIXTURE, info, [(0, 100)], "/tmp/o.trim.mkv",
                              "/tmp/o.part", "libx264", None, None, progress,
                              100, {})
    assert out == "/tmp/o.trim.mkv"
    assert seen and seen[0][0] > 0, f"progress never moved: {seen}"


def test_hardware_encoder_failure_falls_back_to_cpu(monkeypatch, info):
    """If the selected hardware encoder writes nothing, the cut retries on
    libx264 instead of failing (tester report 2026-11-30: NVENC/AMF
    "Conversion failed!" with an empty output)."""
    from app import finalize as F
    calls = []

    def fake_run_child(argv, err_path, cancel=None, on_ms=None):
        enc = argv[argv.index("-c:v") + 1]
        calls.append(enc)
        if enc != "libx264":
            with open(err_path, "w") as f:
                f.write("[out#0/mp4] Nothing was written into output file\\n"
                        "Conversion failed!\\n")
            return 1
        open(argv[-1], "wb").write(b"x")
        return 0
    monkeypatch.setattr(F, "_run_child", fake_run_child)
    # bypass the real encoder table (no GPU here) and force a "nvenc" plan
    monkeypatch.setattr(F, "build_command",
                        lambda src, i, k, o, enc="libx264", gi=None, st=None:
                        ["ffmpeg", "-c:v", enc, o])
    monkeypatch.setattr(F, "container_plan", lambda i, o, e: (o, {}))
    out = F._finalize_precise(FIXTURE, info, [(0, 100)], "/tmp/fb.mkv",
                              "/tmp/fb.part", "h264_nvenc", None, None, None,
                              100, {})
    assert calls == ["h264_nvenc", "libx264"], calls
    assert out == "/tmp/fb.mkv"


def test_error_text_reports_the_reason_not_the_tail(tmp_path):
    from app.finalize import _err_text
    log = tmp_path / "e.log"
    log.write_text("[out#0/mp4] Nothing was written into output file\\n"
                   "frame= 0 fps=0.0 q=0.0\\n"
                   "[nvenc @ 0x1] OpenEncodeSessionEx failed: unsupported device\\n"
                   "Conversion failed!\\n")
    msg = _err_text(str(log))
    assert "unsupported device" in msg or "Nothing was written" in msg, msg


def test_mp4_target_drops_subtitles_and_fallback_forces_h264(info):
    """Copying ASS/PGS subtitles into mp4 fails the muxer ("Invalid argument");
    only matroska keeps them. The CPU fallback must really be H.264, not the
    encoder key that maps back to libx265 (tester report 2026-12-01)."""
    from app.finalize import build_command
    mp4 = build_command(FIXTURE, info, [(0, 100)], "/tmp/o.mp4", "libx264")
    assert "-sn" in mp4 and "-c:s" not in mp4
    mkv = build_command(FIXTURE, info, [(0, 100)], "/tmp/o.mkv", "libx264")
    assert "-map" in mkv and "0:s?" in mkv and "copy" in mkv


def test_hevc_source_cpu_fallback_uses_h264(monkeypatch, info, tmp_path):
    from app import finalize as F
    import dataclasses
    calls = []
    hevc = dataclasses.replace(
        info, streams=[{**info.streams[0], "codec_name": "hevc"}] + info.streams[1:])

    def fake_run_child(argv, err_path, cancel=None, on_ms=None):
        codec = argv[argv.index("-c:v") + 1] if "-c:v" in argv else "?"
        calls.append(codec)
        if codec != "libx264":
            open(err_path, "w").write("Terminating thread with error: Invalid argument\n")
            return 1
        open(argv[-1], "wb").write(b"x")
        return 0
    monkeypatch.setattr(F, "_run_child", fake_run_child)
    monkeypatch.setattr(F, "container_plan", lambda i, o, e: (o, {}))
    out = F._finalize_precise(FIXTURE, hevc, [(0, 50)], str(tmp_path / "o.mp4"),
                              str(tmp_path / "o.part"), "libx264", None, None,
                              None, 50, {})
    assert calls[0] == "libx265", calls          # the HEVC plan first
    assert calls[-1] == "libx264", calls         # the fallback is real H.264
    assert out.endswith("o.mp4")


def test_cancel_click_during_precision_cut_never_opens_dialog(qtbot, info, monkeypatch):
    """While an encode runs the Precision button is Cancel: clicking it must
    set the cancel flag, not open the settings dialog (owner 2026-12-01)."""
    import array
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.ui import precise_dialog
    from app.waveform import Waveform

    opened = []
    monkeypatch.setattr(precise_dialog.PreciseCutDialog, "exec",
                        lambda self: opened.append(1) or int(self.DialogCode.Accepted))
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(info.fps, info.duration_frames, [Region(100, 150, 0, True)]),
             Waveform(array.array("h", [1000] * 100), 100, FIXTURE))
    win._encoding = True
    win._busy_button = win.btn_precise
    win._on_precise()
    assert opened == [], "the settings dialog opened during an encode"
    assert win._enc_cancel is True
    assert win.btn_precise.text() == "Cancelling…"


def test_cancelled_finalize_shows_no_error_dialog(qtbot, info, monkeypatch):
    """A user cancel is not an error: no warning dialog (owner 2026-12-01)."""
    import array
    from app.model import TrimModel
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from app.finalize import FinalizeError
    from PySide6.QtWidgets import QMessageBox

    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a: warned.append(1)))

    def fake_finalize(src, i, k, encoder=None, gpu_index=None, progress=None,
                      cancel=None, precise=False, keyframes=None, settings=None):
        raise FinalizeError("cancelled")
    monkeypatch.setattr("app.finalize.finalize", fake_finalize)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(info.fps, info.duration_frames, [Region(100, 150, 0, True)]),
             Waveform(array.array("h", [1000] * 100), 100, FIXTURE))
    win.btn_finalize.click()
    assert warned == [], "a user cancel must not pop an error dialog"


def test_green_tick_click_opens_folder_for_both_buttons(qtbot, info, monkeypatch):
    """While the green tick is up, clicking EITHER cut button opens the output
    folder — never a new encode and never the precision settings dialog
    (owner 2026-12-03)."""
    import array
    from app.model import TrimModel
    from app.ui import precise_dialog
    from app.ui.mainwindow import MainWindow
    from app.waveform import Waveform
    from PySide6.QtGui import QDesktopServices

    opened, dialogs = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url.toLocalFile())))
    monkeypatch.setattr(precise_dialog.PreciseCutDialog, "exec",
                        lambda self: dialogs.append(1) or int(self.DialogCode.Rejected))
    monkeypatch.setattr("app.finalize.finalize", lambda *a, **k: a[0] + ".trim.mkv")
    win = MainWindow()
    qtbot.addWidget(win)
    win.load(TrimModel(info.fps, info.duration_frames, [Region(100, 150, 0, True)]),
             Waveform(array.array("h", [1000] * 100), 100, FIXTURE))
    win.btn_finalize.click()                      # produces the tick + path
    assert win._busy_done and win._last_output
    win.btn_precise.click()                       # tick click -> folder
    assert opened, "precision button did not open the folder"
    assert dialogs == [], "the settings dialog opened during the tick window"
    win.btn_finalize.click()                      # keyframe button too
    assert len(opened) == 2, "keyframe button did not open the folder"
