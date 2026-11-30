"""Main window shell (PLAN step 4): preview label on top, waveform timeline at
the bottom, marker/segment buttons. Playback engine arrives in step 6."""
from __future__ import annotations

import os
from fractions import Fraction

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from ..audio import AudioTrack
from ..model import TrimModel
from ..waveform import Waveform
from .previewview import PreviewView
from .waveformwidget import WaveformWidget


def _settings():
    """Native settings store (Windows registry, macOS plist, ~/.config ini) —
    no file is written next to the executable (owner 2026-11-29)."""
    from PySide6.QtCore import QSettings
    return QSettings("live.sneakyjoe", "MinimalVideoTrimmer")


class MainWindow(QWidget):
    # worker threads (waveform analysis, GPU probing) report back through
    # queued signals so nothing blocks the GUI thread (owner report 2026-11-28:
    # the waveform took >1 min with the window frozen)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Minimal Video Trimmer")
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
        self.btn_play = QPushButton()
        self.btn_play_kf = QPushButton()
        self.btn_play_kf.setObjectName("btn_play_kf")
        self.btn_play.setObjectName("btn_play")
        self.btn_play.setFixedWidth(44)
        self.btn_play_kf.setFixedWidth(44)
        self.btn_play.setEnabled(False)
        self.gpu_selector = QComboBox()
        self.gpu_selector.setObjectName("gpu_selector")
        self.gpu_selector.setMinimumWidth(280)      # device names were cut off
        self.gpu_selector.setMinimumHeight(28)
        self.gpu_selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents)

        # bar sits ON TOP of the timeline, next to the markers it acts on
        self._set_transport(False)
        self._set_transport(False, keyframe=True)   # purple triangle
        self._sync_buttons()                        # nothing loaded yet
        marker_bar = QHBoxLayout()
        for b in (self.btn_marker, self.btn_del_segment, self.btn_restore,
                  self.btn_undo, self.btn_install):
            marker_bar.addWidget(b)
        marker_bar.addStretch(1)

        # keyboard belongs to the app, not the buttons: Qt would otherwise
        # treat Space as "click the focused button" and arrows as focus moves
        # (owner 2026-11-29: Space set a marker, arrows switched buttons)
        for b in (self.btn_marker, self.btn_del_segment, self.btn_restore,
                  self.btn_undo, self.btn_install, self.btn_play,
                  self.btn_play_kf, self.btn_finalize, self.btn_precise):
            b.setFocusPolicy(Qt.NoFocus)
        self.preview.btn_add.setFocusPolicy(Qt.NoFocus)
        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_play)
        buttons.addWidget(self.btn_play_kf)
        buttons.addStretch(1)
        buttons.addWidget(QLabel("GPU:"))
        buttons.addWidget(self.gpu_selector)
        buttons.addWidget(self.btn_precise)      # precision cut (re-encode)
        buttons.addWidget(self.btn_finalize)     # keyframe cut (instant)

        layout = QVBoxLayout(self)
        layout.addWidget(self.preview, 3)
        layout.addLayout(marker_bar)
        layout.addWidget(self.wave, 1)
        layout.addLayout(buttons)

        self.btn_marker.setToolTip("Set marker at the playhead  (X / S / I)")
        self.btn_del_segment.setToolTip(
            "Skip the span between the closest left and right markers "
            "…or just right-click that region on the timeline")
        self.btn_restore.setToolTip(
            "Restore that span for playback and the final cut")
        self.btn_undo.setToolTip("Undo the last timeline change  (Ctrl+Z)")
        self.btn_install.setToolTip(
            "Download the newest portable ffmpeg/ffprobe into this app's folder "
            "(no admin rights, the system PATH is not modified)")
        self.btn_play.setToolTip(
            "Play / pause as a PRECISION cut will do it — frame-accurate  (Space)")
        self.btn_play_kf.setToolTip(
            "Play as a KEYFRAME cut will do it — each kept segment starts at the "
            "keyframe before the cut, so you hear/see what the instant cut keeps")
        self.btn_play_kf.clicked.connect(self._on_play_keyframe)
        self.wave.marker_add_requested.connect(self._set_marker_at)
        self.btn_finalize.setToolTip(
            "Keyframe cut (instant): stream copy, no re-encode — every stream "
            "keeps the source parameters. Cuts snap to the nearest keyframe "
            "(the previous I-frame), so a fraction of a second can shift.")
        self.btn_precise.setToolTip(
            "Precision cut: re-encodes the video with the selected encoder and "
            "every audio track to AAC 256k, so cuts land exactly on the marked "
            "frame. Slower and it changes the source's encoding parameters; "
            "use the keyframe cut when speed and untouched quality matter.")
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
        self.btn_install.clicked.connect(self._on_install_ffmpeg)
        self.btn_play.clicked.connect(self._on_play)
        self.btn_finalize.clicked.connect(self._on_finalize)
        self.btn_precise.clicked.connect(self._on_precise)
        self._engine = None                      # PlaybackEngine, step 6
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
        self.gpu_selector.clear()
        for opt in opts:
            self.gpu_selector.addItem(opt.label, opt)
        if not opts:
            from ..gpu import GpuOption
            self.gpu_selector.addItem(GpuOption("libx264", "CPU (libx264)", None).label,
                                      GpuOption("libx264", "CPU (libx264)", None))
        idx = self.gpu_selector.findText(label)
        self.gpu_selector.setCurrentIndex(max(0, idx))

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
        # draw with whatever is scanned so far; stop when the scan is complete
        if self._kf_live:
            self._keyframes = sorted(set(self._kf_live))
            self.refresh_cut_preview()
        if self._kf_result is None:
            return
        self._kf_timer.stop()
        self._keyframes = self._kf_result or []
        self.refresh_cut_preview()

    def refresh_cut_preview(self):
        """Where a keyframe cut starts: the keyframe at/just before each kept
        range (ffmpeg's copy behaviour)."""
        if self._model is None or self.wave is None:
            return
        if not self._keyframes:
            self.wave.set_cut_preview([])
            return
        pts = []
        for s, _e in self._model.kept_ranges():
            if s <= 0:
                continue
            t = float(self._model.frame_to_seconds(s))
            snap = max((k for k in self._keyframes if k <= t + 1e-6),
                       default=None)
            if snap is not None:
                pts.append(snap)
        self.wave.set_cut_preview(pts)

    def start_waveform(self, path: str):
        """Analyse audio in the background and draw it as it arrives."""
        import threading
        self._wf = Waveform(__import__("array").array("h"), 100, path)
        self._wave_title = self.windowTitle()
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

    def _on_wave_peaks(self, wf: Waveform):
        self._wf = Waveform(wf.peaks, wf.peaks_per_sec, wf.path or self._wf.path)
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

    def _on_wave_failed(self, msg: str):
        if getattr(self, "_wave_title", None):
            self.setWindowTitle(self._wave_title)
        self.preview.set_message(f"waveform failed: {msg[:120]}")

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
        self.setWindowTitle(f"Minimal Video Trimmer — {os.path.basename(path)}")
        self.load(model)
        self.start_waveform(path)
        self.start_gpu_detect()     # background, after the UI + file are up
        self.start_keyframe_scan(path)   # feeds the keyframe-cut preview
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

    def _mark_done(self, ok: bool = True):
        btn = getattr(self, "_busy_button", None)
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
        if getattr(self, "_busy_button", None) is not None:
            return
        self.btn_finalize.setIcon(QIcon())
        self.btn_finalize.setText("Keyframe cut")
        self.btn_precise.setIcon(QIcon())
        self.btn_precise.setText("Precision cut")
        self._sync_buttons()

    def _set_transport(self, playing: bool, keyframe: bool = False):
        btn = self.btn_play_kf if keyframe else self.btn_play
        btn.setIcon(self._transport_icon(playing, keyframe=keyframe))
        btn.setIconSize(QSize(22, 22))
        if keyframe:
            btn.setToolTip("Pause keyframe preview  (Space: precision)" if playing
                           else "Play as a KEYFRAME cut will do it")
            return
        self._playing = playing
        self.btn_play.setIcon(self._transport_icon(playing))
        self.btn_play.setIconSize(QSize(22, 22))
        self.btn_play.setToolTip("Pause  (Space)" if playing else "Play  (Space)")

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
        self.show_frame(0)

    # --- playback (PLAN step 6 engine) ------------------------------------------
    def _keyframe_ranges(self):
        """kept ranges expanded to the keyframes a stream copy really uses —
        the extra material sits inside the removed regions around them."""
        if self._model is None or not self._keyframes:
            return None
        from ..finalize import keyframe_ranges
        return keyframe_ranges(self._model.kept_ranges(), self._keyframes,
                               self._model.fps, self._model.duration_frames)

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
        w = max(2, round(self.PREVIEW_H * info.width / max(1, info.height) / 2) * 2)
        self._engine = PlaybackEngine(self._wf.path, self._model, width=w,
                                      height=self.PREVIEW_H, ranges=ranges)
        self._engine.playhead.connect(self._on_engine_playhead)
        # start where the playhead is (owner 2026-11-29); inside a removed
        # span, resume at the next kept segment
        f = self._playhead_frame()
        start = next((s for s, e in ranges if s <= f < e),
                     next((s for s, e in ranges if s > f), ranges[0][0]))
        self._engine.play(start)
        self.audio.load(self._wf.path)
        self.audio.play_at(self._frame_ms(start))
        self._set_transport(True, keyframe=True)

    def _on_play(self):
        if self._model is None:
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
            return
        if self._engine is None:
            from ..probe import probe as _probe
            info = _probe(self._wf.path)
            # pipe geometry: scale=-2:H keeps the source aspect — the QImage
            # stride must match the pipe's ACTUAL width (review #8: 854 was
            # hardcoded and garbled 4:3 sources)
            w = max(2, round(self.PREVIEW_H * info.width / max(1, info.height)
                             / 2) * 2)
            self._engine = PlaybackEngine(self._wf.path, self._model,
                                          width=w, height=self.PREVIEW_H)
            self._engine.playhead.connect(self._on_engine_playhead)
        start = self._play_start_frame()
        # show the frame immediately: the pipe can take a moment on a deep seek
        self._show_still(start)
        self._engine.play(start)
        self.audio.load(self._wf.path)          # PLAN: sound while playing
        self.audio.play_at(self._frame_ms(start))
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

    def _on_engine_playhead(self, frame: int):
        # this slot runs 25x/s during playback; an exception here used to kill
        # the process silently (owner report 2026-11-28) — log and keep going
        try:
            self._present_engine_frame(frame)
        except Exception as exc:                      # noqa: BLE001
            from ..diag import record_exception
            record_exception("_on_engine_playhead", exc)

    def _present_engine_frame(self, frame: int):
        self.audio.sync(self._frame_ms(frame))     # drift > 400 ms -> reseek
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
        # bytesPerLine MUST be w*3: Qt pads scanlines to a 4-byte boundary for
        # a 3-byte format whenever the raw width does not divide evenly, which
        # sheared every row of the preview (owner: "skews and interlaces")
        img = QImage(raw_rgb, w, self.PREVIEW_H, w * 3,
                     QImage.Format.Format_RGB888)
        self.preview.set_image(img.copy())

    PREVIEW_W, PREVIEW_H = 854, 480      # playback pipe geometry (scale=-2:480)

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
        frame = getattr(self, "_scrub_frame", 0)
        try:
            from PySide6.QtGui import QImage
            from ..preview import scrub_png
            img = QImage()
            img.loadFromData(scrub_png(self._wf.path, frame, self._model.fps,
                                       height=self.PREVIEW_H),
                             "PNG")
            self.preview.set_image(img)
        except (OSError, RuntimeError):     # ffmpeg missing/failed — never
            self.preview.set_message(f"frame {frame}")   # swallow test failures

    def _on_precise(self):
        """Precision cut: ask for the output format, then re-encode."""
        if self._model is None or not self._wf or not getattr(self._wf, "path", ""):
            return
        try:
            from ..probe import probe as _probe
            from .precise_dialog import PreciseCutDialog, store_values
            info = _probe(self._wf.path)
            dlg = PreciseCutDialog(info, self)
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
        self._run_finalize(precise=False)

    def _run_finalize(self, precise: bool = False, settings: dict | None = None):
        """Write <name>.trim.<ext> (PLAN §5) with a visible busy/done state."""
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
        poll.timeout.connect(lambda: btn.setText(f"Cancel ({pct_box[0]}%)"))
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
            self._mark_done(True)
            done_ok = True            # keep the tick + "Done" for 3 s
        except FinalizeError as e:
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
                  self.btn_play, self.btn_play_kf):
            b.setEnabled(has_media)
        self.btn_undo.setEnabled(has_media and bool(self._undo))
        cuttable = bool(has_media and self._model and self._model.regions)
        self.btn_finalize.setEnabled(cuttable)
        self.btn_precise.setEnabled(cuttable)

    # --- marker buttons (PLAN step 4: two-marker region flow) ------------------
    def closeEvent(self, ev):
        _settings().setValue("geometry", self.saveGeometry())
        super().closeEvent(ev)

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
            self._on_play()
        else:
            super().keyPressEvent(ev)

    def _show_still(self, frame: int):
        """Paint the frame at `frame` right away (no waiting for the pipe)."""
        if self._wf is None or not getattr(self._wf, "path", ""):
            return
        try:
            from ..still import extract_still
            from ..probe import probe as _probe
            info = _probe(self._wf.path)
            raw, w, h = extract_still(self._wf.path,
                                      float(frame) / float(self._model.fps),
                                      height=self.PREVIEW_H,
                                      src_width=info.width, src_height=info.height)
            if raw and w > 1 and h > 1:
                from PySide6.QtGui import QImage
                self.preview.set_image(QImage(raw, w, h, w * 3,
                                              QImage.Format.Format_RGB888))
        except Exception:                              # noqa: BLE001
            pass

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
        self.seek_to_frame(frame)
        if self._engine is not None and self._engine.state == "playing":
            # PLAN §2 "seek while playing = kill + respawn at mapped time":
            # play() kills the pipe and respawns at frame — and the preview
            # keeps coming from the playback pipe (no second ffmpeg child,
            # review #8 one-child contract)
            self._engine.play(frame)
            self.audio.play_at(self._frame_ms(frame))
        else:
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
        self.wave.update()
        self._sync_buttons()
        self.btn_undo.setEnabled(bool(self._undo))
        return True

    def _set_marker_at(self, frame: int):
        if len(self._markers) >= self.MAX_MARKERS:
            self.preview.set_message("marker limit reached (256)")
            return
        self._snapshot()
        self._markers = sorted(self._markers + [frame])
        self.wave.set_markers(self._markers)
        self.btn_marker.setText("Set marker")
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

    def _on_marker_moved(self, index: int, frame: int):
        """Drag handle below the ✕ moves that marker on the timeline."""
        ms = sorted(self._markers)
        if not (0 <= index < len(ms)):
            return
        if not self._marker_dragging:
            self._marker_dragging = True
            self._snapshot()               # one undo step per drag
        self._markers[index] = frame       # clamped between neighbours already
        self.wave.update()

    def _on_markers_settled(self):
        if self._marker_dragging:
            self._marker_dragging = False
            self.wave.set_markers(self._markers)

    def _on_marker_close(self, index: int):
        """The ✕ on top of a marker deletes exactly that marker."""
        ms = sorted(self._markers)
        if not (0 <= index < len(ms)):
            return
        self._snapshot()
        self._markers = [m for m in self._markers if m != ms[index]]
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
        self._sync_buttons()
        self.refresh_cut_preview()
        self.wave.update()
