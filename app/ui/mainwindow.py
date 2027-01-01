"""Main window shell (PLAN step 4): preview label on top, waveform timeline at
the bottom, marker/segment buttons. Playback engine arrives in step 6."""
from __future__ import annotations

import os
import time
from fractions import Fraction

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QLineEdit,QComboBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from ..audio import AudioTrack
from ..model import TrimModel
from ..version import VERSION
from .. import waveform as waveform_mod
from ..waveform import Waveform
from .previewview import PreviewView
from .waveformwidget import WaveformWidget


def _settings():
    """Native settings store (Windows registry, macOS plist, ~/.config ini) —
    no file is written next to the executable (owner 2026-11-29)."""
    from PySide6.QtCore import QSettings
    return QSettings("live.sneakyjoe", "MinimalVideoTrimmer")


class PlayButton(QPushButton):
    """Play/pause with a long-press: holding it for half a second plays the
    keyframe preview instead (owner 2026-11-30)."""

    long_pressed = Signal()

    HOLD_MS = 500

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.setInterval(self.HOLD_MS)
        self._hold.timeout.connect(self._fire_long)
        self.long_fired = False

    def _fire_long(self):
        self.long_fired = True
        self.long_pressed.emit()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.long_fired = False
            self._hold.start()
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        self._hold.stop()
        super().mouseReleaseEvent(ev)      # Qt emits `clicked` itself


def cut_preview_points(model, keyframes) -> list[float]:
    """Where a keyframe cut really starts/stops, as drawn by the purple
    triangles. Derived from `keyframe_ranges` so the picture can never disagree
    with the actual cut, and every point lies INSIDE a removed span (owner
    2026-12-03: "keyframes to start and stop at must all be inside deleted
    regions")."""
    if model is None:
        return []
    kfs = sorted(keyframes or [])
    fps = float(model.fps)
    dur = int(getattr(model, "duration_frames", 0) or 0)

    def _deleted_frame(fr: int) -> bool:      # ranges below are FRAMES
        return bool(model.is_deleted(int(fr)))

    if not kfs:
        # scan still running: show the edge RIGHT AWAY, just inside the removed
        # span; it snaps to the real keyframe when the scan arrives
        out: list[float] = []
        for s, e in model.kept_ranges():
            if s / fps > 0.05:
                out.append(round(max(0.0, s / fps - 0.35), 3))
            if e < dur:
                out.append(round(e / fps + 0.35, 3))
        return sorted(set(out))

    from ..finalize import keyframe_ranges, unremovable_regions
    kept_by_cut = unremovable_regions(
        getattr(model, "regions", []), model.kept_ranges(), kfs,
        model.fps, dur)

    def _kept_by_cut(fr: int) -> bool:
        return any(a <= fr < b for a, b in kept_by_cut)

    pts: set[float] = set()
    for s, e in keyframe_ranges(model.kept_ranges(), kfs, model.fps, dur):
        # a boundary inside a removal the fast cut cannot remove gets NO
        # triangle — the red hatch explains that span instead
        if s > 0 and _deleted_frame(s) and not _kept_by_cut(s):
            pts.add(round(s / fps, 6))
        # only a boundary that IS a removed frame gets a triangle: an end that
        # fell back to the kept edge has no keyframe there and must not be
        # drawn as if it had one (owner report 2026-12-03)
        if e < dur and _deleted_frame(e) and not _kept_by_cut(e):
            pts.add(round(e / fps, 6))
    return sorted(pts)


class MainWindow(QWidget):
    # worker threads (waveform analysis, GPU probing) report back through
    # queued signals so nothing blocks the GUI thread (owner report 2026-11-28:
    # the waveform took >1 min with the window frozen)

    def __init__(self, parent=None):
        super().__init__(parent)
        # the version rides in the title bar: "which build am I running" was
        # unanswerable when an update silently failed (owner 2026-12-12)
        self.setWindowTitle(f"Minimal Video Trimmer v{VERSION}")
        icon_path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "assets", "app.png")
        if os.path.isfile(icon_path):
            from PySide6.QtGui import QIcon
            self.setWindowIcon(QIcon(icon_path))
        self._model: TrimModel | None = None
        self._wf: Waveform | None = None
        self._markers: list[int] = []       # pending marker frames (max 256)
        self._undo: list[tuple] = []        # (regions, markers) snapshots
        self._marker_dragging = False
        self._gpu_started = False          # GPU probing starts with the window
        self._playing = False
        self._keyframes: list[float] = []   # keyframe times, for the cut preview
        self._kf_result = None
        self._enc_cancel = False       # cancel requested mid-encode
        self._encoding = False         # an encode is in flight (guard vs re-entrancy)
        self._audio_obj: AudioTrack | None = None   # built on first playback

        self.preview = PreviewView()
        self.preview.add_requested.connect(self._on_add_file)
        self.preview.file_dropped.connect(self.load_path)

        self.wave = WaveformWidget()
        self.wave.setObjectName("waveform")

        self.btn_marker = QPushButton("Set marker (X/S)")
        self.btn_marker.setObjectName("btn_marker")
        self.btn_del_segment = QPushButton("Delete region")
        self.btn_del_segment.setObjectName("btn_del_segment")
        self.btn_restore = QPushButton("Restore region")
        self.btn_restore.setObjectName("btn_restore")
        # time popup: ABOVE the timeline, on the playhead's x (owner 2026-12-01)
        self.time_popup = None          # created on first show, see _ensure_popup
        self._POPUP_QSS = ("background: rgba(35,35,38,235); color: #f0f0f0;"
                           " border-radius: 4px; padding: 2px 6px;")
        self._popup_hide = QTimer(self)
        self._popup_hide.setSingleShot(True)
        self._popup_hide.setInterval(250)
        self._popup_hide.timeout.connect(self._maybe_hide_time_popup)


        # async still extraction (worker -> attribute -> poll), one per source
        self._still_gen = 0
        self._still_target = None
        self._still_result = None
        self._still_thread = None
        self._still_timer = QTimer(self)
        self._still_timer.setInterval(60)
        self._still_timer.timeout.connect(self._still_poll)
        self._still_timer.start()

        self._play_mode = "normal"
        self._respawning = False
        self._space_fired = False
        self._space_timer = QTimer(self)
        self._space_timer.setSingleShot(True)
        self._space_timer.setInterval(500)      # hold Space -> keyframe preview
        self._space_timer.timeout.connect(self._space_long_pressed)

        self.time_entry = QLineEdit()
        self.time_entry.setObjectName("time_entry")
        self.time_entry.setPlaceholderText("h:mm:ss.mmm")
        self.time_entry.setFixedWidth(120)
        self.time_entry.setEnabled(False)
        self.btn_install = QPushButton("Install ffmpeg")
        self.btn_install.setObjectName("btn_install")
        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setObjectName("btn_undo")
        self.btn_undo.setEnabled(False)
        self.btn_finalize = QPushButton("Keyframe cut")
        self.btn_finalize.setObjectName("btn_finalize")
        self.btn_finalize.setEnabled(False)
        self.btn_precise = QPushButton("Precision cut")
        self.btn_precise.setObjectName("btn_precise")
        self.btn_precise.setEnabled(False)
        self.btn_play = PlayButton()
        self.btn_play.setObjectName("btn_play")
        self.btn_play.setFixedWidth(44)
        self.btn_play.setEnabled(False)
        self.gpu_selector = QComboBox()
        self.gpu_selector.setObjectName("gpu_selector")
        self.gpu_selector.setMinimumWidth(280)      # device names were cut off
        self.gpu_selector.setMinimumHeight(28)
        self.gpu_selector.currentIndexChanged.connect(self._save_encoder)
        self.gpu_selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents)
        # `activated` is the USER-only signal: a programmatic refill must not
        # mark the choice explicit (owner 2026-12-12: an old auto-saved
        # "libx264" pinned macOS to the CPU forever)
        self.gpu_selector.activated.connect(self._on_gpu_activated)
        # the update check runs from the moment the window is up, video or
        # not (owner 2026-12-12: the check waited for the first video)
        self._update_started = False
        self._upd_delay = QTimer(self)
        self._upd_delay.setSingleShot(True)
        self._upd_delay.timeout.connect(self._maybe_start_update_check)
        self._upd_delay.start(3000)

        # bar sits ON TOP of the timeline, next to the markers it acts on
        self._set_transport(False)
        self._sync_buttons()                        # nothing loaded yet
        marker_bar = QHBoxLayout()
        for b in (self.btn_marker, self.btn_del_segment, self.btn_restore,
                  self.btn_undo):
            marker_bar.addWidget(b)
        marker_bar.addWidget(self.time_entry)      # type a time to jump there
        marker_bar.addStretch(1)            # Install ffmpeg on the far right
        marker_bar.addWidget(self.btn_install)

        # keyboard belongs to the app, not the buttons: Qt would otherwise
        # treat Space as "click the focused button" and arrows as focus moves
        # (owner 2026-11-29: Space set a marker, arrows switched buttons)
        for b in (self.btn_marker, self.btn_del_segment, self.btn_restore,
                  self.btn_undo, self.btn_install, self.btn_play,
                  self.btn_finalize, self.btn_precise):
            b.setFocusPolicy(Qt.NoFocus)
        self.preview.btn_add.setFocusPolicy(Qt.NoFocus)
        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_play)
        buttons.addStretch(1)
        buttons.addWidget(QLabel("GPU:"))
        buttons.addWidget(self.gpu_selector)
        buttons.addWidget(self.btn_precise)      # precision cut (re-encode)
        buttons.addWidget(self.btn_finalize)     # keyframe cut (instant)

        layout = QVBoxLayout(self)
        layout.setSpacing(4)             # tight gaps between the rows only;
        # the default window margins stay, so the buttons keep their distance
        # from the window border (owner 2026-12-03)
        layout.addWidget(self.preview, 3)
        layout.addLayout(marker_bar)
        layout.addWidget(self.wave, 1)
        # the timeline keeps a compact, fixed band: extra window height goes to
        # the preview instead of leaving dead space above/below the peaks
        # FIXED band height: a stretchy widget left leftover space above and
        # below the clamped peaks (owner 2026-12-03: "still too much wasted
        # space"). A fixed height means the preview takes every extra pixel.
        self.wave.setFixedHeight(150)
        layout.addLayout(buttons)

        self.btn_marker.setToolTip("Set marker at the playhead  (X / S / I)")
        self.btn_del_segment.setToolTip(
            "Skip the span between the closest left and right markers "
            "…or just right-click that region on the timeline")
        self.btn_restore.setToolTip(
            "Restore that span for playback and the final cut")
        self.btn_undo.setToolTip("Undo the last timeline change  (Ctrl+Z)")
        self.time_entry.setToolTip(
            "Jump the playhead to a time — paste a copied playhead time here "
            "(h:mm:ss.mmm, hours supported). Enter applies it.")
        self.btn_install.setToolTip(
            "Download the newest portable ffmpeg/ffprobe into this app's folder "
            "(no admin rights, the system PATH is not modified)")
        self.btn_play.setToolTip(
            "Play / pause (Space) — frame-accurate. HOLD for half a second to "
            "play the KEYFRAME cut preview instead: each kept segment starts at "
            "the keyframe before the cut, showing what the instant cut keeps.")
        self.btn_play.long_pressed.connect(self._on_play_keyframe)
        self.btn_play.clicked.connect(self._on_play_clicked)
        self.wave.marker_add_requested.connect(self._set_marker_at)
        self.wave.playhead_hover_changed.connect(self._on_playhead_hover)
        self.wave.timecode_clicked.connect(self._copy_playhead_time)
        self.time_entry.returnPressed.connect(self._jump_to_typed_time)
        self.btn_finalize.setToolTip(
            "Keyframe cut (instant): stream copy, no re-encode — every stream "
            "keeps the source parameters. Cuts snap to the nearest keyframe "
            "(the previous I-frame), so a fraction of a second can shift.")
        self.btn_precise.setToolTip(
            "Precision cut: re-encodes the video with the selected encoder, so "
            "cuts land exactly on the marked frame. Keeps the source's codec "
            "family, resolution, fps and container and caps the video bitrate "
            "below it; each audio track keeps its codec where possible (exotic "
            "ones fall back to AAC 256k). Slower — use the keyframe cut when "
            "speed and untouched quality matter.")
        self.wave.setToolTip(
            "Click/drag to seek · wheel to zoom · drag left/right to pan")
        self.setFocusPolicy(Qt.StrongFocus)
        geo = _settings().value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        self.wave.seek_requested.connect(self._on_seek)
        self.wave.marker_close_requested.connect(self._on_marker_close)
        self.wave.marker_moved.connect(self._on_marker_moved)
        self.wave.markers_settled.connect(self._on_markers_settled)
        self.wave.region_right_clicked.connect(self._on_region_right_click)
        self.btn_marker.clicked.connect(self._on_set_marker)
        self.btn_del_segment.clicked.connect(self._on_delete_segment)
        self.btn_restore.clicked.connect(self._on_restore_region)
        self.btn_undo.clicked.connect(self.undo)
        self.btn_install.clicked.connect(self._on_install_clicked)
        self.btn_finalize.clicked.connect(self._on_finalize)
        self.btn_precise.clicked.connect(self._on_precise)
        self._engine = None                      # PlaybackEngine, step 6
        self._src_h = 0                          # source height, for the pipe
        self.preview.resized.connect(self._on_preview_resized)
        self._scrub_timer = None                 # 60 ms scrub debounce (PLAN §2)
        self._scrub_frame = 0

    # --- model wiring ----------------------------------------------------------
    def start_gpu_detect(self):
        """Detect encoders OFF the GUI thread, from the moment the window is
        up; the probes keep running in the background while the user works and
        the combo offers CPU until they finish (owner 2026-11-29). Single-shot:
        a second call (e.g. on file load) is a no-op."""
        import threading
        if self._gpu_started:
            return
        self._gpu_started = True
        if self.gpu_selector.count() == 0:      # usable before the probes end
            self.gpu_selector.addItem("CPU (libx264)", None)
        # NOTE: deliberately NO cross-thread signal — a queued slot on a
        # widget that is being destroyed (window closed / test teardown) is an
        # access violation (measured 2026-11-29). The worker stores the result
        # and a GUI-thread timer picks it up.
        self._gpu_result = None
        threading.Thread(target=self._gpu_worker, daemon=True).start()
        self._gpu_timer = QTimer(self)
        self._gpu_timer.setInterval(150)
        self._gpu_timer.timeout.connect(self._gpu_poll)
        self._gpu_timer.start()

    def _gpu_worker(self):
        from ..gpu import detect_encoders
        try:
            opts = detect_encoders()
        except Exception:            # never kill the app for a probe failure
            opts = []
        self._gpu_result = opts

    def _gpu_poll(self):
        if self._gpu_result is None:
            return
        self._gpu_timer.stop()
        self._fill_gpu_options(self._gpu_result)

    def _fill_gpu_options(self, opts):
        label = self.gpu_selector.currentText()
        want = _settings().value("encoder/key") or ""
        self.gpu_selector.clear()
        for opt in opts:
            self.gpu_selector.addItem(opt.label, opt)
        if not opts:
            from ..gpu import GpuOption
            self.gpu_selector.addItem(GpuOption("libx264", "CPU (libx264)", None).label,
                                      GpuOption("libx264", "CPU (libx264)", None))
        # priority (owner 2026-12-12): the remembered choice first, then the
        # first GPU entry — a fresh install must not sit on CPU while a GPU
        # encoder is present — and only then the label the combo showed while
        # the probes ran ("CPU (libx264)" matched and stuck).
        idx = -1
        explicit = str(_settings().value("encoder/explicit") or "") in ("1",
                                                                        "true")
        # an old auto-saved "libx264" (the placeholder refill of pre-1.0.73
        # builds) must not pin a GPU machine to the CPU: only an EXPLICIT
        # user pick, or a GPU key, outranks the GPU-first default
        if want and (explicit or want != "libx264"):
            for i in range(self.gpu_selector.count()):
                data = self.gpu_selector.itemData(i)
                if data is not None and getattr(data, "key", "") == want:
                    idx = i
                    break
        if idx < 0:
            for i in range(self.gpu_selector.count()):
                data = self.gpu_selector.itemData(i)
                if data is not None and getattr(data, "key", "libx264") != "libx264":
                    idx = i
                    break
        if idx < 0:
            idx = self.gpu_selector.findText(label)
        self.gpu_selector.setCurrentIndex(max(0, idx))
        self._save_encoder()

    def start_keyframe_scan(self, path: str):
        """Keyframe times power the pink cut markers; scanned in the background
        (no cross-thread signals — the GUI timer picks the result up)."""
        import threading
        self._keyframes = []
        self._kf_result = None
        self._kf_live: list[float] = []        # filled while ffprobe runs

        def work():
            try:
                from ..keyframes import iter_keyframe_seconds
                for t in iter_keyframe_seconds(path):
                    self._kf_live.append(t)
                self._kf_result = sorted(set(self._kf_live))
            except Exception:                      # noqa: BLE001
                self._kf_result = sorted(set(self._kf_live))
        threading.Thread(target=work, daemon=True).start()
        self._kf_timer = QTimer(self)
        self._kf_timer.setInterval(200)
        self._kf_timer.timeout.connect(self._kf_poll)
        self._kf_timer.start()

    def _kf_poll(self):
        # the scan fills _kf_live silently; the triangles are drawn only when
        # the complete list is known (owner 2026-12-01)
        if self._kf_result is None:
            return
        self._kf_timer.stop()
        self._keyframes = self._kf_result or []
        self.refresh_cut_preview()

    def refresh_cut_preview(self):
        """Purple triangles at the keyframes the instant cut uses, plus the red
        hatch on removals the fast cut cannot remove."""
        if self._model is None or self.wave is None:
            return
        self.wave.set_cut_preview(cut_preview_points(self._model,
                                                     self._keyframes))
        spans = []
        if self._keyframes:
            from ..finalize import unremovable_regions
            spans = unremovable_regions(self._model.regions,
                                        self._model.kept_ranges(),
                                        self._keyframes, self._model.fps,
                                        self._model.duration_frames)
        self.wave.set_unremovable_regions(spans)

    def start_waveform(self, path: str):
        """Analyse audio in the background and draw it as it arrives."""
        import threading
        self._wf = Waveform(__import__("array").array("h"), 100, path)
        self._wave_title = self.windowTitle()
        self._wave_t0 = time.monotonic()
        self.setWindowTitle(f"{self._wave_title}  —  analysing audio…")
        self._wave_pending = None
        self._wave_final = None
        self._wave_error = None
        threading.Thread(target=self._waveform_worker, args=(path,),
                         daemon=True).start()
        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(200)
        self._wave_timer.timeout.connect(self._wave_poll)
        self._wave_timer.start()

    def _waveform_worker(self, path: str):
        from ..waveform import iter_waveform
        try:
            final = None
            for wf in iter_waveform(path):
                final = wf
                self._wave_pending = wf          # GUI timer draws it
            self._wave_final = final
        except Exception as e:                        # noqa: BLE001
            self._wave_error = str(e)

    def _wave_poll(self):
        if self._wave_error is not None:
            self._wave_timer.stop()
            self._on_wave_failed(self._wave_error)
            return
        if self._wave_pending is not None:
            wf, self._wave_pending = self._wave_pending, None
            self._on_wave_peaks(wf)
        if self._wave_final is not None:
            self._wave_timer.stop()
            wf, self._wave_final = self._wave_final, None
            self._on_wave_done(wf)
            return
        # a moving clock while analysing: on a 57 GB recording the decode runs
        # minutes and a static "analysing audio…" looked like a hang
        # (owner 2027-01-01: "takes forever to open")
        if getattr(self, "_wave_t0", None) is not None:
            dt = int(time.monotonic() - self._wave_t0)
            self.setWindowTitle(
                f"{self._wave_title}  —  analysing audio… {dt // 60}:"
                f"{dt % 60:02d}")

    def _chain_keyframe_scan(self, path: str):
        """The keyframe scan is a SECOND full-file pass; running it while the
        waveform decode already saturates the disk doubled the wait (owner
        2027-01-01). It starts once the waveform is done or failed."""
        if not self.KF_ENABLED:
            return
        if getattr(self, "_kf_chain_armed", False):
            return
        self._kf_chain_armed = True
        self._kf_delay = QTimer(self)
        self._kf_delay.setSingleShot(True)
        self._kf_delay.timeout.connect(lambda: self.start_keyframe_scan(path))
        self._kf_delay.start(250)

    def _on_wave_peaks(self, wf: Waveform):
        self._wf = Waveform(wf.peaks, wf.peaks_per_sec, wf.path or self._wf.path,
                            wf.mins, wf.maxs, wf.tracks)
        if self._model is not None:
            # set_peaks keeps the user's zoom/pan: a streamed snapshot used to
            # reset the view to the whole file (owner: "setting 2 markers
            # shrinks timeline")
            self.wave.set_peaks(self._wf)
        self.wave.update()

    def _on_wave_done(self, wf: Waveform):
        self._on_wave_peaks(wf)
        if getattr(self, "_wave_title", None):
            self.setWindowTitle(self._wave_title)
        self._chain_keyframe_scan(getattr(self._wf, "path", "") or "")

    def _on_wave_failed(self, msg: str):
        if getattr(self, "_wave_title", None):
            self.setWindowTitle(self._wave_title)
        self.preview.set_message(f"waveform failed: {msg[:120]}")
        self._chain_keyframe_scan(getattr(self._wf, "path", "") or "")

    def _on_add_file(self):
        from PySide6.QtWidgets import QFileDialog
        path = QFileDialog.getOpenFileName(
            self, "Open video", "",
            "Videos (*.mp4 *.mkv *.mov *.webm *.m4v *.avi);;All files *")[0]
        if path:
            self.load_path(path)

    def load_path(self, path: str):
        """Open a video: probe (fast), then load and analyse in the background."""
        from ..model import TrimModel
        from ..probe import probe
        info = probe(path)
        model = TrimModel(info.fps, info.duration_frames, [])
        self._media_info = info
        self._src_h = max(1, info.height)
        self.setWindowTitle(
            f"Minimal Video Trimmer v{VERSION} — {os.path.basename(path)}")
        self.load(model)
        self.start_waveform(path)
        self.start_gpu_detect()     # background, after the UI + file are up
        # timeline navigation has priority: the keyframe scan waits until the
        # waveform is done (owner 2026-12-01; chained after the waveform on
        # 2027-01-01 — two concurrent full-file passes doubled the wait on a
        # 57 GB recording). The update check is one tiny API call, it waits on
        # the window only. Parented single-shot timers: a static
        # QTimer.singleShot outlived the window in tests and faulted on a
        # deleted widget (2026-12-01)
        self._kf_chain_armed = False
        self._upd_delay = QTimer(self)
        self._upd_delay.setSingleShot(True)
        self._upd_delay.timeout.connect(self._maybe_start_update_check)
        self._upd_delay.start(3000)
        self.show_frame(0)
        return model

    # --- arrow stepping --------------------------------------------------------
    def _step_frames(self, delta: int):
        if self._model is None:
            return
        f = max(0, min(self._model.duration_frames - 1,
                       self._playhead_frame() + delta))
        self.seek_to_frame(f)
        self.show_frame(f)

    def _step_seconds(self, delta: float):
        if self._model is None:
            return
        sec = self.wave.playhead_sec + delta
        sec = max(0.0, min(sec, self.wave.duration))
        f = max(0, min(self._model.duration_frames - 1,
                       int(round(sec * float(self._model.fps)))))
        self.seek_to_frame(f)
        self.show_frame(f)

    def _step_keyframe_unused(self, direction: int):
        if self._model is None or not self._keyframes:
            return
        t = float(self._playhead_frame()) / float(self._model.fps)
        if direction > 0:
            nxt = next((k for k in self._keyframes if k > t + 1e-6), None)
        else:
            prev = self._keyframes
            nxt = next((k for k in reversed(prev) if k < t - 1e-6), None)
        if nxt is None:
            return
        f = max(0, min(self._model.duration_frames - 1,
                       int(round(nxt * float(self._model.fps)))))
        self.seek_to_frame(f)
        self.show_frame(f)

    @staticmethod
    def _transport_icon(playing: bool, keyframe: bool = False) -> "QIcon":
        """Play/pause drawn with QPainter: font glyphs (\u25b6/\u23f8) render
        inconsistently across platforms and looked broken (owner 2026-11-29)."""
        from PySide6.QtCore import QPoint, Qt as _Qt
        from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QPolygon

        pm = QPixmap(30, 30)
        pm.fill(_Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(_Qt.NoPen)
        # the regular white transport glyph; the keyframe button adds a small
        # purple triangle at its top-right (owner 2026-11-30)
        p.setBrush(QColor(235, 235, 235))
        if playing:
            p.drawRect(8, 8, 4, 15)
            p.drawRect(15, 8, 4, 15)
        else:
            p.drawPolygon(QPolygon([QPoint(9, 7), QPoint(22, 15), QPoint(9, 23)]))
        if keyframe:
            p.setBrush(QColor(168, 85, 247))
            # flat base, apex up (owner 2026-11-30)
            p.drawPolygon(QPolygon([QPoint(18, 10), QPoint(28, 10), QPoint(23, 2)]))
        p.end()
        return QIcon(pm)

    @staticmethod
    def _status_icon(kind: str) -> "QIcon":
        """Hourglass while a cut runs, green tick for 3 s after it finishes —
        drawn with QPainter so no font glyph is involved (owner 2026-11-29)."""
        from PySide6.QtCore import Qt as _Qt
        from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

        pm = QPixmap(22, 22)
        pm.fill(_Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        if kind == "busy":
            pen = QPen(QColor(250, 204, 21), 2)
            p.setPen(pen)
            p.drawLine(6, 4, 16, 4)
            p.drawLine(6, 18, 16, 18)
            p.drawLine(7, 5, 15, 11)
            p.drawLine(15, 5, 7, 11)
            p.drawLine(7, 17, 15, 11)
            p.drawLine(15, 17, 7, 11)
        else:
            pen = QPen(QColor(60, 200, 90), 3)
            p.setPen(pen)
            p.drawLine(4, 11, 9, 17)
            p.drawLine(9, 17, 18, 6)
        p.end()
        return QIcon(pm)

    def _mark_busy(self, btn, label: str):
        self._busy_button = btn
        self._busy_label = label
        btn.setIcon(self._status_icon("busy"))
        btn.setText("Working… (click to cancel)")
        # keep the running button clickable: a click requests the cancel
        other = self.btn_precise if btn is self.btn_finalize else self.btn_finalize
        other.setEnabled(False)

    def _open_output_folder(self, path: str):
        """Reveal the finished file in the system file manager."""
        import os
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        folder = os.path.dirname(os.path.abspath(path))
        if os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _mark_done(self, ok: bool = True):
        btn = getattr(self, "_busy_button", None)
        self._busy_done = bool(ok)
        if btn is None:
            return
        if ok:
            btn.setIcon(self._status_icon("done"))
            btn.setText("Done")
        else:
            btn.setIcon(QIcon())
            btn.setText(getattr(self, "_busy_label", "Finalize"))
        self._busy_button = None
        self._sync_buttons()
        QTimer.singleShot(3000, self._reset_busy_buttons)

    def _reset_busy_buttons(self):
        self._busy_done = False
        if getattr(self, "_busy_button", None) is not None:
            return
        self.btn_finalize.setIcon(QIcon())
        self.btn_finalize.setText("Keyframe cut")
        self.btn_precise.setIcon(QIcon())
        self.btn_precise.setText("Precision cut")
        self._sync_buttons()

    def _set_transport(self, playing: bool, keyframe: bool = False):
        self._playing = playing
        self._keyframe_mode = keyframe and playing
        self.btn_play.setIcon(self._transport_icon(playing, keyframe=keyframe))
        self.btn_play.setIconSize(QSize(22, 22))
        if playing:
            self.btn_play.setToolTip(
                "Pause the KEYFRAME preview  (Space plays the precise result)"
                if keyframe else "Pause  (Space)")
        else:
            self.btn_play.setToolTip(
                "Play / pause (Space). HOLD for half a second for the keyframe "
                "cut preview.")

    @property
    def audio(self) -> AudioTrack:
        """Created on first playback: QtMultimedia start-up cost stays out of
        the window-show path (owner 2026-11-29)."""
        if self._audio_obj is None:
            self._audio_obj = AudioTrack()
        return self._audio_obj

    def load_gpu_options(self):
        """Fill the encoder selector with detected devices (main GPU first,
        CPU fallback last) — PLAN §6/step 8."""
        from ..gpu import detect_encoders
        self.gpu_selector.clear()
        for opt in detect_encoders():
            self.gpu_selector.addItem(opt.label, opt)
        return self.gpu_selector.count()

    def _save_encoder(self):
        try:
            opt = self.gpu_selector.currentData()
            if opt is not None:                 # remembered across restarts
                _settings().setValue("encoder/key", opt.key)
        except (AttributeError, RuntimeError):
            pass

    def _on_gpu_activated(self, _index: int):
        """The USER touched the selector: the pick counts as explicit and
        survives restarts even when it is the CPU fallback."""
        try:
            _settings().setValue("encoder/explicit", 1)
        except (AttributeError, RuntimeError):
            pass

    def selected_encoder(self):
        opt = self.gpu_selector.currentData()
        return (opt.key, opt.index) if opt is not None else ("libx264", None)

    def load(self, model: TrimModel, wf: Waveform | None = None):
        self._model = model
        # a new file invalidates the playback engine: it holds the OLD source
        # and ranges (owner report 2026-11-29: after dragging another video in,
        # Play/Stop behaved wrongly because the engine still pointed at the
        # previous file)
        if self._engine is not None:
            self._engine.stop()
            self._engine = None
            self.audio.stop()
            self._set_transport(False)
        self._clear_markers()
        if wf is None:               # async path: start_waveform fills it in
            import array
            wf = Waveform(array.array("h"), 100,
                          self._wf.path if self._wf is not None else "")
        self._wf = wf
        self.wave.set_sources(model, wf)
        self._sync_buttons()
        if not getattr(self, "_update_started", False):
            self._update_started = True
            self._upd_delay = QTimer(self)
            self._upd_delay.setSingleShot(True)
            self._upd_delay.timeout.connect(self._maybe_start_update_check)
            self._upd_delay.start(3000)
        self.show_frame(0)

    # --- playback (PLAN step 6 engine) ------------------------------------------
    def _keyframe_ranges(self):
        """Ranges the KEYFRAME preview plays — the same boundaries the instant
        cut uses, i.e. the purple triangles.

        Each segment runs [keyframe inside the preceding removal, keyframe
        inside the following removal). The keyframes are strictly inside those
        removals (a keyframe on a removal's far edge is never used), so a
        segment can start early inside a deletion — that IS the preview — but it
        can never run past the next triangle or swallow a whole removal
        (owner 2026-12-03).
        """
        if self._model is None or not self._keyframes:
            return None
        from ..finalize import keyframe_ranges
        return keyframe_ranges(self._model.kept_ranges(), self._keyframes,
                               self._model.fps, self._model.duration_frames)

    def _on_play_clicked(self):
        """A short click plays the precise result; a hold already acted."""
        if getattr(self.btn_play, "long_fired", False):
            self.btn_play.long_fired = False
            return
        self._on_play()

    def _on_play_keyframe(self):
        """Preview the keyframe cut: segments begin at the preceding keyframe."""
        ranges = self._keyframe_ranges()
        if not ranges or self._model is None or not self._wf or not self._wf.path:
            return
        if self._engine is not None:
            self._engine.stop()
            self._engine = None
        from ..playback import PlaybackEngine
        from ..probe import probe as _probe
        info = _probe(self._wf.path)
        self._src_h = max(1, info.height)
        self._engine = PlaybackEngine(self._wf.path, self._model,
                                      height=self._pipe_h(),
                                      aspect=info.width / max(1, info.height),
                                      ranges=ranges, keyframe_mode=True)
        self._engine.playhead.connect(self._on_engine_playhead)
        self._engine.started.connect(self._on_engine_started)
        self._engine.state_changed.connect(self._on_engine_state)
        # start where the playhead (= the last marker set) is; inside a removed
        # span, resume at the next kept segment (owner 2026-11-30)
        f = self._play_start_frame()
        seg = next(((s, e) for s, e in ranges if s <= f < e), None)
        if seg is None:
            seg = next(((s, e) for s, e in ranges if s > f), ranges[0])
        # Start ON THE KEYFRAME the instant cut starts on — the preview must
        # mimic the final file, whose first frame is that keyframe (owner
        # 2026-12-03: "keyframe playback starts at marker, not at keyframe").
        start = seg[0]
        if seg[1] - start < 2:                  # degenerate tail: next segment
            nxt = next(((s0, e0) for s0, e0 in ranges if s0 > seg[1] - 2), None)
            if nxt is not None:
                start = nxt[0]
        self._show_still(start)
        self._play_mode = "keyframe"
        self._engine.play(start)
        self.audio.load(self._wf.path)
        self.audio.cue(self._frame_ms(start))   # plays with the first picture
        self._set_transport(True, keyframe=True)

    def _on_play(self):
        if self._model is None:
            return
        # nothing kept -> say so before anything else (this used to spin the
        # engine with start >= end: black picture, sound, hung UI, 2026-11-30)
        if not self._model.kept_ranges():
            self.preview.set_message(
                "Nothing left to play — every region is deleted (Restore region)")
            return
        if not self._wf or not self._wf.path or not os.path.isfile(self._wf.path):
            return                      # no real source on disk: nothing to pipe
        from ..playback import PlaybackEngine
        if self._engine is not None and self._engine.state != "stopped":
            # stop works even if the engine already said "finished" — the
            # button used to restart playback instead (owner 2026-11-29)
            self._engine.stop()
            self.audio.stop()
            self._set_transport(False)
            self._play_mode = "normal"      # explicit pause = back to normal
            return
        if self._engine is None:
            from ..probe import probe as _probe
            info = _probe(self._wf.path)
            # pipe geometry: scale=-2:H keeps the source aspect — the QImage
            # stride must match the pipe's ACTUAL width (review #8: 854 was
            # hardcoded and garbled 4:3 sources). The height follows the
            # preview widget so a maximised 1440p window is not upscaled from
            # 480p twice (owner 2026-12-12)
            self._src_h = max(1, info.height)
            self._engine = PlaybackEngine(self._wf.path, self._model,
                                          height=self._pipe_h(),
                                          aspect=info.width / max(1, info.height))
            self._engine.playhead.connect(self._on_engine_playhead)
            self._engine.started.connect(self._on_engine_started)
        self._engine.state_changed.connect(self._on_engine_state)
        self._play_mode = "normal"
        start = self._play_start_frame()
        # show the frame immediately: the pipe can take a moment on a deep seek
        self._show_still(start)
        self._engine.play(start)
        self.audio.load(self._wf.path)          # PLAN: sound while playing
        self.audio.cue(self._frame_ms(start))   # plays with the first picture
        self._set_transport(True)

    def _play_start_frame(self) -> int:
        """Where playback must start: the playhead if it is inside a kept span,
        else the next kept segment (starting inside a removed span produced no
        frames at all — tester report 2026-11-30)."""
        f = self._playhead_frame()
        kept = self._model.kept_ranges() if self._model is not None else []
        for s, e in kept:
            if s <= f < e:
                return f
        nxt = next((s for s, e in kept if s > f), None)
        if nxt is not None:
            return nxt
        return kept[0][0] if kept else 0

    def _frame_ms(self, frame: int) -> float:
        if self._model is None or not self._model.fps:
            return 0.0
        return float(frame) * 1000.0 / float(self._model.fps)

    def _on_engine_state(self, state: str):
        """Keep the transport icon in sync with the mode that is playing.

        `play()` emits stopped→playing on every respawn, which used to drop the
        keyframe (pause) icon back to the normal one mid-preview (owner
        2026-12-03).
        """
        if state == "playing":
            waveform_mod.PLAYING.set()
            self._set_transport(True,
                                keyframe=self._play_mode == "keyframe")
            return
        if state in ("finished", "stopped"):
            waveform_mod.PLAYING.clear()
            self.audio.stop()
            self._set_transport(False)
            # 'stopped' arrives ASYNCHRONOUSLY after every respawn too, so it
            # must NEVER clear the mode — only a true finish does. The
            # _respawning flag never covered this: the signal lands after the
            # seek returns (owner 2026-12-03: triangle still missing).
            if state == "finished":
                self._play_mode = "normal"

    def _on_engine_started(self, frame: int):
        """First picture after play, a seek or a jump over a removed region:
        the sound starts exactly there."""
        self.audio.play_at(self._frame_ms(frame))

    def _on_engine_playhead(self, frame: int):
        # this slot runs 25x/s during playback; an exception here used to kill
        # the process silently (owner report 2026-11-28) — log and keep going
        try:
            self._present_engine_frame(frame)
        except Exception as exc:                      # noqa: BLE001
            from ..diag import record_exception
            record_exception("_on_engine_playhead", exc)

    def _present_engine_frame(self, frame: int):
        pos = self.audio.clock_ms()
        if pos is not None and self._engine is not None \
                and not self._engine.align(pos):
            self.audio.play_at(self._frame_ms(frame))
        self.seek_to_frame(frame)
        # preview comes from the playback pipeline (no re-scrub subprocess per
        # presented frame — review #2 fix 2026-11-27)
        self.show_preview_bytes(self._engine.last_frame_bytes if self._engine
                                else None)

    def show_preview_bytes(self, raw_rgb: bytes | None):
        """Preview label from the playback pipe's raw rgb24 frame."""
        if not raw_rgb:
            return
        w = self._engine._width if self._engine is not None else self.PREVIEW_W
        h = self._engine.height if self._engine is not None else self.PREVIEW_H
        # bytesPerLine MUST be w*3: Qt pads scanlines to a 4-byte boundary for
        # a 3-byte format whenever the raw width does not divide evenly, which
        # sheared every row of the preview (owner: "skews and interlaces")
        img = QImage(raw_rgb, w, h, w * 3,
                     QImage.Format.Format_RGB888)
        self.preview.set_image(img.copy())

    PREVIEW_W, PREVIEW_H = 854, 480      # playback pipe geometry (scale=-2:480)

    def _pipe_h(self) -> int:
        """Pipe height follows the preview widget: a maximised window on a
        1440p monitor used to upscale 480p twice (once in Qt, smoothly, on
        the GUI thread) and crawl (owner 2026-12-12). Capped at the source
        height and at the pixel count of 1920x1080: an ultrawide picture of
        1080 lines is a third bigger and could not be held at 60 fps."""
        h = self.preview.height() or self.PREVIEW_H
        info = getattr(self, "_media_info", None)
        aspect = info.width / max(1, info.height) if info else 16 / 9
        h = max(self.PREVIEW_H,
                min(1080, int((1920 * 1080 / max(0.1, aspect)) ** 0.5), h))
        if self._src_h:
            h = min(h, self._src_h)
        return h - (h % 2)

    def _on_preview_resized(self, _h: int):
        if getattr(self, "_preview_resize_timer", None) is None:
            self._preview_resize_timer = QTimer(self)
            self._preview_resize_timer.setSingleShot(True)
            self._preview_resize_timer.timeout.connect(self._retarget_pipe)
        self._preview_resize_timer.start(250)

    def _retarget_pipe(self):
        if self._engine is not None:
            self._engine.retarget_height(self._pipe_h())

    def show_frame(self, frame: int):
        """Preview label: the frame under the playhead (scrub path, PLAN §2),
        DEBOUNCED 60 ms dropping stale requests (PLAN §2 contract; review #2)."""
        if self._wf is None or not self._wf.path:
            return
        self._scrub_frame = frame
        if self._scrub_timer is None:
            from PySide6.QtCore import QTimer
            self._scrub_timer = QTimer(self)
            self._scrub_timer.setSingleShot(True)
            self._scrub_timer.timeout.connect(self._do_scrub)
        self._scrub_timer.start(60)

    def _do_scrub(self):
        # timeline clicks/drag route through the SAME cache-first path as the
        # playback stills: a spawn per scrub cost 2-4 s on a 1440p60 recording
        # (seek-to-keyframe distance decoded on the CPU), which is exactly the
        # "navigation wasn't snappy" report (owner 2026-12-28)
        self._show_still(getattr(self, "_scrub_frame", 0))

    def _on_precise(self):
        """Precision cut: ask for the output format, then re-encode."""
        if not self._encoding and self._open_done_output():
            return                          # green tick up: reveal the file
        # the button doubles as Cancel while an encode runs: a click here must
        # request the cancel, never open the settings dialog again (owner
        # 2026-12-01: "Cancel doesn't actually cancel")
        if self._encoding:
            self._enc_cancel = True
            if getattr(self, "_busy_button", None) is not None:
                self._busy_button.setText("Cancelling…")
            return
        if self._model is None or not self._wf or not getattr(self._wf, "path", ""):
            return
        try:
            from ..probe import probe as _probe
            from .precise_dialog import PreciseCutDialog, store_values
            info = _probe(self._wf.path)
            # default the keyframe interval to the source's own GOP
            kf_sec = 0.0
            kfs = sorted(getattr(self, "_keyframes", []) or [])
            if len(kfs) > 2:
                gaps = sorted(b - a for a, b in zip(kfs, kfs[1:]) if b - a > 0.05)
                if gaps:
                    kf_sec = round(gaps[len(gaps) // 2], 1)
            kept_sec = sum(e - s for s, e in self._model.kept_ranges()) \
                / float(self._model.fps)
            dlg = PreciseCutDialog(info, self, source_keyframe_sec=kf_sec,
                                   kept_sec=kept_sec)
            dlg.place_above(self.btn_precise)      # Render above the button
            if dlg.exec() != int(dlg.DialogCode.Accepted):
                return
            values = dlg.values()
            store_values(values)                   # survives restarts
        except Exception as exc:                   # noqa: BLE001
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Precision cut", str(exc))
            return
        self._run_finalize(precise=True, settings=values)

    def _on_finalize(self):
        """Keyframe cut: instant stream copy, source parameters untouched."""
        if self._open_done_output():
            return
        self._run_finalize(precise=False)

    def _open_done_output(self) -> bool:
        """While the green tick is up, a click opens the finished file's folder
        instead of starting another cut (owner 2026-11-30 / 2026-12-03)."""
        if getattr(self, "_busy_done", False) and getattr(self, "_last_output", ""):
            self._open_output_folder(self._last_output)
            return True
        return False

    def _run_finalize(self, precise: bool = False, settings: dict | None = None):
        """Write <name>.trim.<ext> (PLAN §5) with a visible busy/done state."""
        if self._open_done_output():
            return
        btn = self.btn_precise if precise else self.btn_finalize
        label = "Precision cut" if precise else "Keyframe cut"
        self._mark_busy(btn, label)
        if self._model is None:
            return
        if self._encoding:
            # PLAN §5 cancel IS reachable: an in-flight cut must set the cancel
            # flag, never start a second run on the same .part
            self._enc_cancel = True
            if getattr(self, "_busy_button", None) is not None:
                self._busy_button.setText("Cancelling…")
            return
        self._enc_cancel = False
        from ..finalize import FinalizeError, finalize
        from ..probe import probe
        key, idx = self.selected_encoder()
        info = probe(self._wf.path)
        kept = self._model.kept_ranges()
        # Qt own-thread rule (review #10/#11): the progress callback fires on
        # the finalize reader thread, so it may only touch a plain int; the
        # GUI thread reflects it through a QTimer poll (the finalize poll loop
        # pumps the event loop, so the timer DOES fire). The button doubles as
        # Cancel — clicking it again requests the cancel, never a second encode.
        pct_box = [0]

        def _prog(done_frames, total):            # PLAN §5 parsed progress
            pct_box[0] = int(done_frames * 100 / max(1, total))

        poll = QTimer(self)
        poll.setInterval(200)
        # progress belongs to the button that was pressed (a Precision cut used
        # to write into the Keyframe button)
        def _tick_text():
            if not self._enc_cancel:          # once cancel is requested the
                btn.setText(f"Cancel ({pct_box[0]}%)")   # label stays "Cancelling…"
        poll.timeout.connect(_tick_text)
        btn.setText("Cancel (0%)")
        self._encoding = True
        done_ok = False
        poll.start()
        try:
            out = finalize(self._wf.path, info, kept, encoder=key,
                           gpu_index=idx, progress=_prog,
                           cancel=lambda: self._enc_cancel, precise=precise,
                           keyframes=list(self._keyframes),
                           settings=settings)
            self.setWindowTitle(f"Minimal Video Trimmer — done: {out}")
            self._last_output = out
            self._mark_done(True)
            done_ok = True            # keep the tick + "Done" for 3 s
        except FinalizeError as e:
            if "cancelled" not in str(e).lower():
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(self, "Finalize", str(e))
        finally:
            poll.stop()
            self._encoding = False
            if not done_ok:
                btn.setText(label)    # failure/cancel: restore the label now
                self._mark_done(False)
            self._enc_cancel = False
            self._sync_buttons()


    def _sync_buttons(self):
        """Enablement follows the loaded media: with no video open only
        `Add file…` (and the GPU selector) work (owner 2026-11-30)."""
        # a loaded model IS a loaded video (the waveform path is only needed
        # once playback actually starts)
        has_media = self._model is not None
        for b in (self.btn_marker, self.btn_del_segment, self.btn_restore,
                  self.btn_play):
            b.setEnabled(has_media)
        self.btn_undo.setEnabled(has_media and bool(self._undo))
        cuttable = bool(has_media and self._model and self._model.regions)
        self.btn_finalize.setEnabled(cuttable)
        self.btn_precise.setEnabled(cuttable)
        if getattr(self, "time_entry", None) is not None:
            self.time_entry.setEnabled(has_media)
        if not has_media and getattr(self, "time_popup", None) is not None:
            self.time_popup.hide()

    # --- marker buttons (PLAN step 4: two-marker region flow) ------------------
    def eventFilter(self, obj, ev):
        # the popup stays while the cursor is on it, and hides when it leaves
        if obj is getattr(self, "time_popup", None):
            if ev.type() == QEvent.Type.Enter:
                self._popup_hide.stop()
            elif ev.type() == QEvent.Type.Leave:
                self._popup_hide.start()
        return super().eventFilter(obj, ev)

    def closeEvent(self, ev):
        for name in ("_kf_delay", "_upd_delay"):
            t = getattr(self, name, None)
            if t is not None:
                t.stop()
        try:
            if self.time_popup is not None:
                self.time_popup.hide()
                self.time_popup.close()
                self.time_popup.deleteLater()
                self.time_popup = None
        except (AttributeError, RuntimeError):
            pass
        _settings().setValue("geometry", self.saveGeometry())
        super().closeEvent(ev)

    def keyReleaseEvent(self, ev):
        if ev.key() == Qt.Key.Key_Space and not ev.isAutoRepeat():
            self._space_timer.stop()
            if not getattr(self, "_space_fired", False):
                self._on_play()             # a tap = normal play/pause
            self._space_fired = False
            return
        super().keyReleaseEvent(ev)

    def _space_long_pressed(self):
        self._space_fired = True
        self._on_play_keyframe()

    def keyPressEvent(self, ev):
        """PLAN §8 borrowed hotkeys: I/O markers, Del removes the region under
        the playhead, Space plays/stops (review #6: these had no handler)."""
        if (ev.modifiers() & Qt.ControlModifier) and ev.key() == Qt.Key.Key_Z:
            self.undo()
            return
        if ev.key() == Qt.Key.Key_Left:
            self._step_frames(-1)
            return
        if ev.key() == Qt.Key.Key_Right:
            self._step_frames(1)
            return
        if ev.key() == Qt.Key.Key_Up:
            self._step_seconds(1.0)         # inverted per owner 2026-11-29
            return
        if ev.key() == Qt.Key.Key_Down:
            self._step_seconds(-1.0)
            return
        if ev.key() in (Qt.Key.Key_X, Qt.Key.Key_I, Qt.Key.Key_S) and self._model is not None:
            self._set_marker_at(self._playhead_frame())
        elif ev.key() == Qt.Key.Key_O and self._model is not None:
            self._set_marker_at(self._playhead_frame())
        elif ev.key() == Qt.Key.Key_Delete and self._model is not None:
            f = self._playhead_frame()
            hit = next((r for r in self._model.regions if r.start <= f < r.end),
                       None)
            if hit is not None:
                # Del removes the WHOLE region under the playhead (the
                # model's remove_region only drops an overlapping marker
                # range; a hotkey deletes the track segment itself)
                self._model.regions.remove(hit)
                self._sync_buttons()
                self.wave.update()
        elif ev.key() == Qt.Key.Key_Space:
            if ev.isAutoRepeat():
                return
            # hold Space for 0.5 s -> keyframe preview; a tap plays normally
            self._space_fired = False
            self._space_timer.start()
        else:
            super().keyPressEvent(ev)

    def _scrub_cache(self, info):
        """One cache per source; frames inside its window paint with no ffmpeg."""
        from ..scrub_cache import ScrubCache
        path = getattr(self._wf, "path", "")
        if getattr(self, "_scrub_src", None) != path:
            w = max(2, round(self.PREVIEW_H * info.width
                             / max(1, info.height) / 2) * 2)
            self._scrub = ScrubCache(path, w, self.PREVIEW_H,
                                     float(self._model.fps) if self._model else 25.0)
            self._scrub_src = path
        return self._scrub

    def _paint_rgb(self, raw: bytes, w: int, h: int) -> bool:
        if not raw or w < 2 or h < 2 or len(raw) < w * h * 3:
            return False
        from PySide6.QtGui import QImage
        self.preview.set_image(QImage(raw[:w * h * 3], w, h, w * 3,
                                      QImage.Format.Format_RGB888))
        return True

    def _ensure_info(self):
        """The source is probed ONCE per load — a probe spawn on every scrub
        made timeline clicks feel slow (owner 2026-12-01)."""
        if getattr(self, "_media_info", None) is None and self._wf is not None \
                and getattr(self._wf, "path", ""):
            from ..probe import probe
            self._media_info = probe(self._wf.path)
        return getattr(self, "_media_info", None)

    def _show_still(self, frame: int):
        """Paint the frame at `frame` without ever blocking the GUI.

        Cache hit paints instantly; a miss primes the scrub window and lets a
        worker extract the exact frame, which the poll timer paints when done.
        """
        if self._wf is None or not getattr(self._wf, "path", ""):
            return
        try:
            info = self._ensure_info()
            if info is None:
                return
            seconds = float(frame) / float(self._model.fps)
            if not self.SCRUB_ENABLED:
                self._request_still(seconds, info)
                return
            cache = self._scrub_cache(info)
            hit = cache.frame_at(seconds)
            if self._paint_rgb(hit, cache.width, cache.height):
                cache.prime(seconds)          # keep the next window warm
                return
            cache.prime(seconds)
            self._request_still(seconds, info)
        except Exception:                              # noqa: BLE001
            # ffmpeg missing/failed: keep the old "frame N" fallback text so
            # the timeline is never silent about why the preview is blank
            if not self.preview.has_image():
                self.preview.set_message(
                    f"frame {getattr(self, '_scrub_frame', 0)}")

    def _request_still(self, seconds: float, info):
        """One worker extracts stills; only the NEWEST request is painted."""
        import threading
        self._still_gen += 1
        self._still_target = (self._still_gen, seconds,
                              info.width, info.height)
        if self._still_thread is None or not self._still_thread.is_alive():
            self._still_thread = threading.Thread(target=self._still_worker,
                                                  daemon=True)
            self._still_thread.start()

    def _still_worker(self):
        from ..still import extract_still
        while True:
            target = self._still_target
            if target is None:
                return
            gen, seconds, src_w, src_h = target
            try:
                raw, w, h = extract_still(self._wf.path, seconds,
                                          height=self.PREVIEW_H,
                                          src_width=src_w, src_height=src_h)
            except Exception:                          # noqa: BLE001
                raw, w, h = b"", 0, 0
            self._still_result = (gen, raw, w, h)
            if self._still_target is target:
                self._still_target = None

    def _still_poll(self):
        """GUI-side: paint the newest finished still (worker -> attr -> timer,
        the pattern that avoids cross-thread signals)."""
        if not self.isVisible():
            return                          # window going away: never paint
        result = getattr(self, "_still_result", None)
        if not result:
            return
        gen, raw, w, h = result
        if gen != getattr(self, "_still_gen", 0):
            self._still_result = None          # stale, a newer seek happened
            return
        self._still_result = None
        self._paint_rgb(raw, w, h)

    def seek_to_frame(self, frame: int):
        """Programmatic seek (playback engine, step 6): source frame -> playhead."""
        if self._model is None:
            return
        self.wave.set_playhead(self._model.frame_to_seconds(frame))
        if not (self._engine is not None and self._engine.state == "playing"):
            self._show_still(frame)

    def _on_seek(self, frame: int):
        # markers are marks; spans are only changed by the Delete/Restore
        # region buttons (owner 2026-11-29) — a click just seeks
        # widget already moved its own playhead; here we refresh the preview
        # (REQUIREMENTS "preview of current frame": seek while paused = one
        # debounced scrub — review #7: show_frame had no seek caller)
        if self._engine is not None and self._engine.state == "playing":
            # seek while playing: land on a frame the engine can actually play
            # (keyframe mode has its own snapped ranges, and a seek into a
            # removed span used to stall the video while the audio ran on —
            # owner 2026-12-03)
            target = self._engine.playable_frame(frame)
            if target is None:                 # nothing playable ahead
                self._engine.stop()
                self.audio.stop()
                self._set_transport(False)
                self.seek_to_frame(frame)
                return
            self.seek_to_frame(target)         # playhead shows the real spot
            self._respawning = True
            try:
                self._engine.play(target)
            finally:
                self._respawning = False
            self.audio.cue(self._frame_ms(target))
        else:
            self.seek_to_frame(frame)
            self.show_frame(frame)

    def _on_set_marker(self):
        """Each press drops a marker; the segment between two markers becomes
        a region when the user clicks that span (owner redesign 2026-11-28:
        markers are marks, regions come from interacting with the span)."""
        if self._model is None:
            return
        self._set_marker_at(self._playhead_frame())

    MAX_MARKERS = 256

    def _snapshot(self):
        """Push an undo state before a timeline mutation (Ctrl+Z)."""
        import copy
        if self._model is None:
            return
        self._undo.append((copy.deepcopy(self._model.regions),
                           list(self._markers)))
        del self._undo[:-100]
        self.btn_undo.setEnabled(True)

    def undo(self):
        if not self._undo or self._model is None:
            self.btn_undo.setEnabled(False)
            return False
        regions, markers = self._undo.pop()
        self._model.regions = regions
        self._markers = markers
        self.wave.set_markers(markers)
        self.refresh_cut_preview()        # hatch/triangles follow the undo too
        self.wave.update()
        self._sync_buttons()
        self.btn_undo.setEnabled(bool(self._undo))
        return True

    def _set_marker_at(self, frame: int):
        if len(self._markers) >= self.MAX_MARKERS:
            self.preview.set_message("marker limit reached (256)")
            return
        self._snapshot()
        if frame in self._markers:          # a marker already sits there
            self._undo.pop()
            return
        self._markers = sorted(self._markers + [frame])
        self._normalise_regions()           # a marker inside a removal slices it
        self.refresh_cut_preview()          # and the hatch must follow
        self.wave.set_markers(self._markers)
        self.btn_marker.setText("Set marker")
        # a marker is a MARK, not a position change: the playhead stays where
        # the user put it (owner 2026-11-30: playback follows the PLAYHEAD)
        self.wave.update()

    def _nearest_marker_span(self, frame: int) -> tuple[int, int] | None:
        """(left, right) = the closest markers on each side of `frame`.
        Both must exist — Delete/Restore region act ONLY on that span
        (owner 2026-11-29)."""
        ms = sorted(self._markers)
        left = [m for m in ms if m <= frame]
        right = [m for m in ms if m > frame]
        # clip start/end are implicit markers, so the first/last part of the
        # video can be removed without adding a marker at the very edge
        # (owner 2026-11-29)
        a = left[-1] if left else 0
        b = right[0] if right else self._model.duration_frames
        if b <= a:
            return None
        return a, b

    def _on_playhead_hover(self, near: bool):
        if not near:
            self._popup_suppressed = False    # moving away re-arms it
        if near:
            self._popup_hide.stop()
            self._show_time_popup()
        else:
            self._popup_hide.start()          # 250 ms grace to reach the popup

    def _show_time_popup_stub(self):
        pass

    def _hover_tick(self):
        """Keeps the popup correct regardless of hover-signal delivery: shown
        while the cursor is near the playhead, hidden (with grace) otherwise."""
        if self._model is None:
            return
        try:
            near = self.wave.near_playhead()
        except Exception:                              # noqa: BLE001
            return
        if near:
            self._popup_hide.stop()
            self._show_time_popup()
        elif self.time_popup is not None and self.time_popup.isVisible() \
                and not self.time_popup.underMouse():
            self._popup_hide.start()

    PID_POPUP_ENABLED = os.environ.get("MVT_POPUP", "1") != "0"

    def _ensure_popup(self):
        if self.time_popup is None:
            self.time_popup = QLabel(
                self, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            self.time_popup.setObjectName("time_popup")
            self.time_popup.setStyleSheet(self._POPUP_QSS)
            self.time_popup.setCursor(Qt.PointingHandCursor)
            self.time_popup.setToolTip("Click to copy this time")
            self.time_popup.installEventFilter(self)
            self.time_popup.mousePressEvent = self._popup_pressed
            self.time_popup.setAttribute(Qt.WA_ShowWithoutActivating, True)
        return self.time_popup

    def _show_time_popup(self):
        return                          # retired: the badge lives in the widget
        if not self.PID_POPUP_ENABLED:
            from ..timecode import format_timecode
            self.preview.set_message(format_timecode(self.wave.playhead_sec))
            return
        if getattr(self, "_popup_suppressed", False):
            return                            # just copied: don't re-popping
        self._ensure_popup()
        from ..timecode import format_timecode
        self.time_popup.setText(format_timecode(self.wave.playhead_sec))
        self.time_popup.adjustSize()
        from PySide6.QtCore import QPoint
        wave = self.wave
        px = int(wave.time_to_x(wave.playhead_sec))
        y = wave.mapToGlobal(QPoint(0, 0)).y() - self.time_popup.height() - 2
        x = wave.mapToGlobal(QPoint(px, 0)).x() - self.time_popup.width() // 2
        self.time_popup.setStyleSheet(self._POPUP_QSS)
        self.time_popup.move(max(0, x), max(0, y))
        self.time_popup.show()
        self.time_popup.raise_()      # some platforms need this for tool windows

    def _maybe_hide_time_popup(self):
        if not self.PID_POPUP_ENABLED or self.time_popup is None:
            return
        if not self.time_popup.isVisible():
            return
        if self.time_popup.underMouse() or self.wave.near_playhead():
            return
        self.time_popup.hide()

    def _popup_pressed(self, ev):
        if ev.button() != Qt.LeftButton:
            return
        self._copy_playhead_time(self.wave.playhead_sec)
        self._popup_suppressed = True         # don't pop up again instantly
        self._animate_time_popup()

    def _animate_time_popup(self):
        """Brief confirmation after a copy: the popup hides at once.

        The grow/fade animation on a tool window aborted Qt on Windows, so it
        is deferred until it can be reimplemented safely (owner 2026-12-01).
        """
        self.time_popup.hide()

    def _copy_playhead_time(self, seconds: float):
        """The badge above the playhead copies the time in pasteable form."""
        from PySide6.QtWidgets import QApplication
        from ..timecode import format_timecode
        text = format_timecode(seconds)
        QApplication.clipboard().setText(text)
        self.preview.set_message(f"copied {text}")
        try:
            self.wave.start_badge_anim()      # grow + fade, no instant re-show
        except AttributeError:                           # noqa: BLE001
            pass

    def _jump_to_typed_time(self):
        """Move the playhead to the time typed in the field (hours allowed)."""
        from ..timecode import parse_timecode
        if self._model is None:
            return
        seconds = parse_timecode(self.time_entry.text())
        if seconds is None:
            self.time_entry.setStyleSheet("border: 1px solid #d05050;")
            return
        self.time_entry.setStyleSheet("")
        max_sec = float(self._model.duration_frames) / float(self._model.fps)
        seconds = min(seconds, max_sec)
        frame = int(round(seconds * float(self._model.fps)))
        self._on_seek(frame)

    def _on_marker_moved(self, index: int, frame: int):
        """Drag handle below the ✕ moves that marker on the timeline."""
        ms = sorted(self._markers)
        if not (0 <= index < len(ms)):
            return
        if not self._marker_dragging:
            self._marker_dragging = True
            self._marker_drag_from = ms[index]   # region edges follow it
            self._snapshot()               # one undo step per drag
        ms[index] = frame                  # the widget indexes the SORTED list
        self._markers = ms                 # (writing an unsorted list replaced
        self._marker_drag_to = frame       #  the WRONG marker, owner report)
        self.wave.update()

    def _on_markers_settled(self):
        """Finish a marker drag: move the deletions with it; a drop ON a
        neighbour (or within one frame) MERGES the two markers; a micro-drag
        changes nothing (owner 2026-12-03)."""
        if not self._marker_dragging:
            return
        self._marker_dragging = False
        old = getattr(self, "_marker_drag_from", None)
        new = getattr(self, "_marker_drag_to", None)
        if old is None or self._model is None or new is None or new == old:
            self.wave.set_markers(self._markers)
            self.refresh_cut_preview()
            self._sync_buttons()
            return
        ms = sorted(set(self._markers))
        if old in ms and new != old:       # settle without a move event: fix it
            ms = [m for m in ms if m != old]
            ms = sorted(set(ms + [new]))
        others = [m for m in ms if m != new]
        near = [m for m in others if abs(m - new) <= 1]
        deleted = sorted((r.start, r.end) for r in self._model.regions
                         if r.deleted)
        if near:
            # MERGE at the neighbour's position: the dragged marker disappears
            at = near[0]
            self._markers = sorted([m for m in others if m != at] + [at])
            self._model.regions = [r for r in self._model.regions
                                   if r.start != new and r.end != new]
        else:
            self._model.move_region_edges(old, new)
            self._markers = sorted(others + [new])
        self._rebuild_regions_from_markers(deleted)
        self._normalise_regions()
        self.wave.set_markers(self._markers)
        self.refresh_cut_preview()
        self._sync_buttons()

    def _normalise_regions(self):
        """Slice every deleted region at markers inside it, so each deleted
        region spans exactly one interval between consecutive markers and every
        edge is an existing marker (owner 2026-12-03: unexpected states after
        marker moves)."""
        if self._model is None:
            return
        from ..model import Region
        ms = sorted(self._markers)
        out = []
        for r in self._model.regions:
            if not r.deleted:
                out.append(r)
                continue
            cuts = [m for m in ms if r.start < m < r.end]
            bounds = [r.start] + cuts + [r.end]
            for a, b in zip(bounds, bounds[1:]):
                if b > a:
                    out.append(Region(a, b, r.track, True))
        self._model.regions = out

    def _rebuild_regions_from_markers(self, deleted: list[tuple[int, int]]):
        """Regions are exactly the spans between adjacent markers that were
        removed before this change — never a floating or overlapping region."""
        from ..model import Region
        spans = list(zip(self._markers, self._markers[1:]))
        rebuilt = []
        for a, b in spans:
            if any(da < b and a < db for da, db in deleted):
                rebuilt.append(Region(a, b, 0, True))
        self._model.regions[:] = rebuilt

    def _on_marker_close(self, index: int):
        """The ✕ on top of a marker deletes exactly that marker — and the
        deletions are rebuilt from the markers that remain, so no region can
        keep an edge that is no longer a marker (owner 2026-12-03)."""
        ms = sorted(self._markers)
        if not (0 <= index < len(ms)):
            return
        self._snapshot()
        deleted = sorted((r.start, r.end) for r in self._model.regions
                         if r.deleted) if self._model is not None else []
        self._markers = [m for m in self._markers if m != ms[index]]
        if self._model is not None:
            self._rebuild_regions_from_markers(deleted)
            self._normalise_regions()
            self.refresh_cut_preview()
            self._sync_buttons()
        self.wave.set_markers(self._markers)
        self.wave.update()

    def _clear_markers(self):
        self._markers = []
        self.wave.set_markers([])
        self.btn_marker.setText("Set marker")

    def _playhead_frame(self) -> int:
        """Source frame under the playhead (playhead lives on the kept timeline)."""
        if self._model is None:
            return 0
        f = int(round(self.wave.playhead_sec * float(self._model.fps)))
        return max(0, min(f, max(0, self._model.duration_frames - 1)))

    def _on_delete_marker(self):
        """Remove the marker nearest the playhead (the button sits on top of
        the markers it deletes — owner 2026-11-28)."""
        if not self._markers:
            return
        self._snapshot()
        f = self._playhead_frame()
        nearest = min(self._markers, key=lambda m: abs(m - f))
        self._markers = [m for m in self._markers if m != nearest]
        self.wave.set_markers(self._markers)
        self.wave.update()

    UPDATE_ENABLED = os.environ.get("MVT_UPDATE", "1") != "0"
    KF_ENABLED = os.environ.get("MVT_KF", "1") != "0"
    SCRUB_ENABLED = os.environ.get("MVT_SCRUB", "1") != "0"

    def _maybe_start_update_check(self):
        if not self.UPDATE_ENABLED:
            return
        # never in a transient window: the worker lands back on a possibly
        # deleted widget (access violation, 2026-12-01)
        if not self.isVisible():
            return
        if not getattr(self, "_update_check_started", False):
            self._update_check_started = True
            self.start_update_check()

    def start_update_check(self):
        """Background check for a newer GitHub release (yellow button)."""
        import threading
        self._update_info = None
        self._update_checked = False

        def work():
            from ..update import latest_release
            self._update_info = latest_release()
            self._update_checked = True
        threading.Thread(target=work, daemon=True).start()
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(500)
        self._update_timer.timeout.connect(self._update_poll)
        self._update_timer.start()

    def _update_poll(self):
        if not self.isVisible():
            # window not up yet (or going away): retry once the UI shows, so
            # the check runs without a loaded video (owner 2026-12-12)
            self._upd_delay.start(3000)
            return
        timer = getattr(self, "_update_timer", None)
        if not self._update_checked:
            return
        if timer is not None:
            timer.stop()
        info = self._update_info
        from ..update import is_newer
        if not info or not is_newer(info.get("tag", "")):
            return
        self._pending_update = info
        self.btn_install.setText(f"Update to {info['tag']}")
        self.btn_install.setStyleSheet("color: #ffd23f;")   # yellow, not grey
        self.btn_install.setToolTip(
            f"{info['tag']} is available (you are on v{VERSION}) — the app "
            "closes, downloads the new build and replaces its own files")
        self.btn_install.setEnabled(True)

    def _on_install_clicked(self):
        info = getattr(self, "_pending_update", None)
        if info:
            # never re-run the swap when the "new" release is the one already
            # running: that loop cost the owner several update cycles
            # (owner 2026-12-12: "if version number is current it won't try
            # to update the app")
            from ..update import is_newer
            if not is_newer(info.get("tag", "")):
                self._pending_update = None
                self.btn_install.setText("Install ffmpeg")
                self.btn_install.setStyleSheet("")
                self.preview.set_message(
                    f"Already up to date: running v{VERSION}, "
                    f"latest release is {info.get('tag')}")
                return
            self._start_self_update(info)
        else:
            self._on_install_ffmpeg()

    def _start_self_update(self, info):
        """Queue the update for when the app closes: the button reverts to the
        Install-ffmpeg one immediately and the app keeps running (owner
        2026-12-01: the updater must run after the app is closed)."""
        try:
            from ..update import queue_update
            queue_update(info["url"])
        except Exception as exc:                     # noqa: BLE001
            self.preview.set_message(f"update failed: {exc}")
        self._pending_update = None
        self.btn_install.setText("Install ffmpeg")
        self.btn_install.setStyleSheet("")
        self.btn_install.setToolTip(
            "Download the newest portable ffmpeg/ffprobe into this app's folder "
            "(no admin rights, the system PATH is not modified)")
        self.preview.set_message(
            f"Update to {info['tag']} will be applied when the app closes")

    def _quit_app(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()

    def _on_install_ffmpeg(self):
        """Install a portable ffmpeg in the app folder (background thread)."""
        import threading
        self.btn_install.setEnabled(False)
        self.btn_install.setText("Installing…")
        self._install_state = {"done": None, "err": None}

        def work():
            try:
                from ..install_ffmpeg import install
                self._install_state["done"] = install()
            except Exception as e:                       # noqa: BLE001
                self._install_state["err"] = str(e)
        threading.Thread(target=work, daemon=True).start()
        self._install_timer = QTimer(self)
        self._install_timer.setInterval(300)
        self._install_timer.timeout.connect(self._install_poll)
        self._install_timer.start()

    def _install_poll(self):
        state = getattr(self, "_install_state", None)
        if not state:
            return
        if state["done"]:
            self._install_timer.stop()
            self.btn_install.setText("ffmpeg ready")
            self.btn_install.setEnabled(True)
            self.preview.set_message(f"ffmpeg installed: {state['done']}")
        elif state["err"]:
            self._install_timer.stop()
            self.btn_install.setText("Install ffmpeg")
            self.btn_install.setEnabled(True)
            self.preview.set_message(f"ffmpeg install failed: {state['err'][:120]}")

    def _on_region_right_click(self, frame: int):
        """Right-click on the timeline: a skipped (red) region comes back, any
        other spot deletes the span between the closest markers there."""
        if self._model is None:
            return
        hit = next((r for r in self._model.regions
                    if r.deleted and r.start <= frame < r.end), None)
        if hit is not None:
            self._snapshot()
            # a region exists only to mark a skipped span: restoring drops it
            self._model.set_span_deleted(hit.start, hit.end, deleted=False)
            self._sync_buttons()
            self.refresh_cut_preview()
            self.wave.update()
            return
        span = self._nearest_marker_span(frame)
        if span is None:
            return
        self._snapshot()
        self._model.set_span_deleted(*span, deleted=True)
        self._normalise_regions()
        self._sync_buttons()
        self.refresh_cut_preview()
        self.wave.update()

    def _on_restore_region(self):
        """Restore acts ONLY on the span between the closest left and right
        markers (owner 2026-11-29): it returns that segment to playback and
        the final cut."""
        if self._model is None:
            return
        span = self._nearest_marker_span(self._playhead_frame())
        if span is None:
            self.preview.set_message("need a marker on both sides")
            return
        self._snapshot()
        self._model.set_span_deleted(*span, deleted=False)
        self._normalise_regions()
        self._sync_buttons()
        self.refresh_cut_preview()
        self.wave.update()

    def _on_delete_segment(self):
        """Delete acts ONLY on the span between the closest left and right
        markers (owner 2026-11-29). Markers stay put."""
        if self._model is None:
            return
        span = self._nearest_marker_span(self._playhead_frame())
        if span is None:
            self.preview.set_message("need a marker on both sides")
            return
        self._snapshot()
        self._model.set_span_deleted(*span, deleted=True)
        self._normalise_regions()
        self._sync_buttons()
        self.refresh_cut_preview()
        self.wave.update()
