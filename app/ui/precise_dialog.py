"""Settings window for the Precision cut (owner 2026-11-30).

The precision cut re-encodes, so it can change the output format: final
vertical resolution (width follows the aspect ratio), frame rate, video and
audio bitrate. Defaults are the SOURCE's values, edits are remembered across
videos and app restarts (QSettings), and "Original" restores the source values.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QHBoxLayout, QPushButton,
                               QSpinBox, QVBoxLayout)


def qsettings() -> QSettings:
    return QSettings("live.sneakyjoe", "MinimalVideoTrimmer")


def source_values(info) -> dict:
    """The source's own values — the default and what "Original" restores."""
    from ..finalize import source_video, _kbps
    v = source_video(info)
    fps = float(info.fps) if info.fps else 25.0
    vk = _kbps(v, 0)
    if vk < 100:
        vk = max(400, int(getattr(info, "bitrate_kbps", 0) or 1000))
    ak = _kbps(info.audio_tracks[0], 128) if info.audio_tracks else 128
    return {"height": int(v.get("height") or info.height or 720),
            "fps": fps, "video_kbps": int(vk), "audio_kbps": int(ak)}


def saved_values() -> dict | None:
    s = qsettings()
    if not s.value("precise/height"):
        return None
    try:
        return {"height": int(s.value("precise/height")),
                "fps": float(s.value("precise/fps")),
                "video_kbps": int(s.value("precise/video_kbps")),
                "audio_kbps": int(s.value("precise/audio_kbps"))}
    except (TypeError, ValueError):
        return None


def store_values(values: dict) -> None:
    s = qsettings()
    for k, v in values.items():
        s.setValue(f"precise/{k}", v)


class PreciseCutDialog(QDialog):
    def __init__(self, info, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Precision cut settings")
        self.source = source_values(info)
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
        self.spin_a = QSpinBox()
        self.spin_a.setRange(32, 1536)
        self.spin_a.setSuffix(" kbit/s")

        form = QFormLayout()
        form.addRow("Vertical resolution", self.spin_h)
        form.addRow("Frame rate", self.spin_fps)
        form.addRow("Video bitrate", self.spin_v)
        form.addRow("Audio bitrate", self.spin_a)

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
        layout.addLayout(row)
        self.set_values(start)

    def load_source(self):
        self.set_values(self.source)

    def set_values(self, values: dict):
        self.spin_h.setValue(int(values["height"]))
        self.spin_fps.setValue(float(values["fps"]))
        self.spin_v.setValue(int(values["video_kbps"]))
        self.spin_a.setValue(int(values["audio_kbps"]))

    def values(self) -> dict:
        return {"height": self.spin_h.value(), "fps": self.spin_fps.value(),
                "video_kbps": self.spin_v.value(),
                "audio_kbps": self.spin_a.value()}

    def place_above(self, button, gap: int = 8) -> None:
        """Put the Render button right above `button` in the main window."""
        self.adjustSize()
        top_left = button.mapToGlobal(QPoint(button.width() - self.width(), 0))
        x = top_left.x()
        y = top_left.y() - self.height() - gap
        self.move(max(0, x), max(0, y))
