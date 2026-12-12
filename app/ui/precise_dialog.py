"""Settings window for the Precision cut (owner 2026-11-30).

The precision cut re-encodes, so it can change the output format: final
vertical resolution (width follows the aspect ratio), frame rate, video and
audio bitrate. Defaults are the SOURCE's values, edits are remembered across
videos and app restarts (QSettings), and "Original" restores the source values.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QPushButton, QSpinBox,
                               QVBoxLayout)


def qsettings() -> QSettings:
    return QSettings("live.sneakyjoe", "MinimalVideoTrimmer")


def source_values(info) -> dict:
    """The source's own values — the default and what "Original" restores.

    The VIDEO bitrate is the source's own: the stream's `bit_rate` when the
    container reports it, otherwise the file bitrate minus the audio tracks
    (mkv rarely reports per-stream rates). Verified against a re-encode of
    known bitrate in the tests (owner 2026-11-30).
    """
    from ..finalize import source_video, _kbps
    v = source_video(info)
    fps = float(info.fps) if info.fps else 25.0

    # audio rates: the raw stream entries carry bit_rate even when the
    # shortened audio_tracks dicts do not (owner 2026-11-30)
    audio_streams = [st for st in info.streams
                     if st.get("codec_type") == "audio"]
    audio_kbps = [_kbps(st, 0) for st in audio_streams] or \
        [_kbps(t, 0) for t in info.audio_tracks]
    known_audio = sum(k for k in audio_kbps if k > 0)
    vk = _kbps(v, 0)
    if vk < 100:                       # no per-stream rate: derive from the file
        try:
            import os
            size = os.path.getsize(info.path)
            dur = float(info.duration_sec or 0)
            total = int(size * 8 / dur / 1000) if dur > 0 else 0
            vk = max(0, total - known_audio)
        except OSError:
            vk = 0
    if vk < 100:                       # last resort
        vk = max(400, int(getattr(info, "bitrate_kbps", 0) or 1000))
    ak = next((k for k in audio_kbps if k > 0), 128)
    return {"height": int(v.get("height") or info.height or 720),
            "fps": fps, "video_kbps": int(vk), "audio_kbps": int(ak),
            "target_mb": 0.0}          # off: the source bitrate decides


def saved_values() -> dict | None:
    s = qsettings()
    if not s.value("precise/height"):
        return None
    try:
        raw = s.value("precise/audio_tracks")
        tracks = None
        if raw is not None and raw != "":
            txt = raw if isinstance(raw, str) else \
                ",".join(str(x) for x in raw)
            tracks = [int(x) for x in txt.split(",") if x != ""] or None
        # QSettings hands bools back as "true"/"false" STRINGS on some
        # backends: bool("false") would be True
        raw_merge = s.value("precise/audio_merge")
        if isinstance(raw_merge, str):
            merge = raw_merge.strip().lower() in ("1", "true", "yes", "on")
        else:
            merge = bool(raw_merge)
        return {"height": int(s.value("precise/height")),
                "fps": float(s.value("precise/fps")),
                "video_kbps": int(s.value("precise/video_kbps")),
                "audio_kbps": int(s.value("precise/audio_kbps")),
                "target_mb": float(s.value("precise/target_mb") or 0.0),
                "keyframe_sec": float(s.value("precise/keyframe_sec") or 0.0),
                "audio_tracks": tracks,
                "audio_merge": merge}
    except (TypeError, ValueError):
        return None


def store_values(values: dict) -> None:
    s = qsettings()
    for k, v in values.items():
        if isinstance(v, (list, tuple)):     # QSettings stores lists poorly
            v = ",".join(str(x) for x in v)  # across backends: use a string
        s.setValue(f"precise/{k}", v)


class PreciseCutDialog(QDialog):
    def __init__(self, info, parent=None, source_keyframe_sec: float = 0.0,
                 kept_sec: float = 0.0):
        super().__init__(parent)
        self.setWindowTitle("Precision cut settings")
        self.source = source_values(info)
        self.source["keyframe_sec"] = float(source_keyframe_sec or 0.0)
        start = saved_values() or dict(self.source)

        self.spin_h = QSpinBox()
        self.spin_h.setRange(16, 4320)
        self.spin_h.setSingleStep(2)
        self.spin_h.setSuffix(" px")
        self.spin_fps = QDoubleSpinBox()
        self.spin_fps.setRange(1.0, 240.0)
        self.spin_fps.setDecimals(2)
        self.spin_fps.setSuffix(" fps")
        self.spin_v = QSpinBox()
        self.spin_v.setRange(50, 200_000)
        self.spin_v.setSuffix(" kbit/s")
        self.spin_gop = QDoubleSpinBox()
        self.spin_gop.setRange(0.0, 30.0)
        self.spin_gop.setDecimals(1)
        self.spin_gop.setSingleStep(0.5)
        self.spin_gop.setSuffix(" s")
        self.spin_gop.setSpecialValueText("encoder default")
        self.spin_gop.setToolTip(
            "Keyframe interval for the re-encode (0 = the encoder's own "
            "default). Shorter intervals make later keyframe cuts land closer "
            "to the wanted frame.")
        self.spin_a = QSpinBox()
        self.spin_a.setRange(32, 1536)
        self.spin_a.setSuffix(" kbit/s")
        # target file size (owner 2026-12-12): a size in MB derives the video
        # bitrate (minus the audio share); editing either bitrate moves the
        # size back, so all three stay in sync while the window is open
        self.spin_t = QDoubleSpinBox()
        self.spin_t.setRange(0.0, 100_000.0)
        self.spin_t.setDecimals(1)
        self.spin_t.setSuffix(" MB")
        self.spin_t.setSpecialValueText("off (source bitrate)")
        # the special text is long: without this the spin arrows cover the
        # tail of "off (source bitrate)" (owner 2026-12-12)
        self.spin_t.setMinimumWidth(200)
        self.spin_t.setToolTip(
            "Target file size: derives the video bitrate from the duration "
            "(audio share subtracted). Below 51 MB the audio bitrate drops a "
            "little to keep the size. Edit a bitrate and the size follows.")
        # the target-size maths must use the KEPT clip length, not the whole
        # source: on a trimmed clip the old full-length duration halved the
        # derived bitrate and the output came out half the target size
        # (owner 2026-12-12: "Target size failed. Video is 40mb")
        self._dur = float(kept_sec) if kept_sec > 0 else float(
            getattr(info, "duration_sec", 0.0) or 0.0)
        self._sync_guard = False
        self.spin_t.valueChanged.connect(self._on_target_changed)
        self.spin_v.valueChanged.connect(self._on_bitrate_changed)
        self.spin_a.valueChanged.connect(self._on_bitrate_changed)

        form = QFormLayout()
        form.addRow("Vertical resolution", self.spin_h)
        form.addRow("Frame rate", self.spin_fps)
        form.addRow("Video bitrate", self.spin_v)
        form.addRow("Audio bitrate", self.spin_a)
        form.addRow("Target size", self.spin_t)
        form.addRow("Keyframe interval", self.spin_gop)

        # audio track selection (owner 2026-12-11): a 4-track OBS replay lists
        # Desktop/Game/Mic/Discord by name; checked tracks go into the output,
        # 2+ checked with Merge on become ONE mixed track
        self.track_boxes: list[QCheckBox] = []
        group = QGroupBox("Audio tracks")
        gbox = QVBoxLayout(group)
        for a, t in enumerate(info.audio_tracks):
            cb = QCheckBox(str(t.get("name") or f"Track {a + 1}"))
            cb.setChecked(True)
            cb.setToolTip("%s · %s ch · %d kHz" % (
                t.get("codec") or "?", t.get("channels") or 0,
                int(t.get("sample_rate") or 0) // 1000))
            self.track_boxes.append(cb)
            gbox.addWidget(cb)
        self.chk_merge = QCheckBox("Merge selected into one track")
        self.chk_merge.setToolTip(
            "Sum the checked tracks into a single audio track (a limiter keeps "
            "loud combinations from clipping). Off: every checked track stays "
            "its own output stream.")
        self.chk_merge.setEnabled(len(info.audio_tracks) > 1)
        gbox.addWidget(self.chk_merge)
        if not info.audio_tracks:
            gbox.addWidget(QLabel("This file has no audio tracks."))
        hint = QLabel("Checked tracks are written to the output; the keyframe "
                      "cut keeps every track as in the source.")
        hint.setWordWrap(True)
        gbox.addWidget(hint)

        self.btn_original = QPushButton("Original")
        self.btn_original.setToolTip(
            "Match the source: %d px, %.2f fps, %d kbit/s video, %d kbit/s audio"
            % (self.source["height"], self.source["fps"],
               self.source["video_kbps"], self.source["audio_kbps"]))
        self.btn_original.clicked.connect(self.load_source)

        buttons = QDialogButtonBox()
        self.btn_render = buttons.addButton("Render",
                                            QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        row = QHBoxLayout()
        row.addWidget(self.btn_original)
        row.addStretch(1)
        row.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(group)
        layout.addLayout(row)
        self.set_values(start)

    def load_source(self):
        self.set_values(self.source)

    def _n_out(self) -> int:
        """Audio streams the output will carry (checked tracks, merge = 1)."""
        if self.chk_merge.isEnabled() and self.chk_merge.isChecked():
            return 1
        return max(1, len([cb for cb in self.track_boxes if cb.isChecked()]))

    def _on_target_changed(self, mb: float) -> None:
        if self._sync_guard or mb <= 0 or self._dur <= 0:
            return
        self._sync_guard = True
        try:
            audio = self.spin_a.value()
            if mb < 51.0:            # small targets: trim the audio a little
                audio = max(96, int(audio * 0.75))
            self.spin_a.setValue(audio)
            video = max(50, round((mb * 8.0 * 1000.0
                                   - audio * self._n_out()) / self._dur))
            self.spin_v.setValue(video)
        finally:
            self._sync_guard = False

    def _on_bitrate_changed(self) -> None:
        if self._sync_guard or self.spin_t.value() <= 0 or self._dur <= 0:
            return
        self._sync_guard = True
        try:
            mb = round((self.spin_v.value()
                        + self.spin_a.value() * self._n_out())
                       * self._dur / 8000.0, 1)
            self.spin_t.setValue(mb)
        finally:
            self._sync_guard = False

    def set_values(self, values: dict):
        self._sync_guard = True
        try:
            self.spin_h.setValue(int(values["height"]))
            self.spin_fps.setValue(float(values["fps"]))
            self.spin_v.setValue(int(values["video_kbps"]))
            self.spin_a.setValue(int(values["audio_kbps"]))
            self.spin_gop.setValue(float(values.get("keyframe_sec", 0.0) or 0.0))
            self.spin_t.setValue(float(values.get("target_mb", 0.0) or 0.0))
        finally:
            self._sync_guard = False
        tracks = values.get("audio_tracks")
        if tracks is not None and self.track_boxes:
            sel = set(tracks)
            for a, cb in enumerate(self.track_boxes):
                cb.setChecked(a in sel)
        self.chk_merge.setChecked(
            bool(values.get("audio_merge")) and self.chk_merge.isEnabled())

    def values(self) -> dict:
        return {"height": self.spin_h.value(), "fps": self.spin_fps.value(),
                "video_kbps": self.spin_v.value(),
                "audio_kbps": self.spin_a.value(),
                "target_mb": self.spin_t.value(),
                "keyframe_sec": self.spin_gop.value(),
                "audio_tracks": [a for a, cb in enumerate(self.track_boxes)
                                 if cb.isChecked()],
                "audio_merge": bool(self.chk_merge.isChecked() and
                                    self.chk_merge.isEnabled())}

    def place_above(self, button, gap: int = 8) -> None:
        """Put the Render button right above `button`, on the SAME screen.

        On macOS the unclamped global position landed the window on another
        display (owner report 2026-11-30), so the position is clamped into the
        available geometry of the screen the button is on.
        """
        self.adjustSize()
        top_left = button.mapToGlobal(QPoint(button.width() - self.width(), 0))
        x = top_left.x()
        y = top_left.y() - self.height() - gap

        from PySide6.QtGui import QGuiApplication
        screen = button.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            g = screen.availableGeometry()
            x = min(max(x, g.left() + 8), g.right() - self.width() - 8)
            y = min(max(y, g.top() + 8), g.bottom() - self.height() - 8)
        self.move(max(0, x), max(0, y))
