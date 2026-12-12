"""Preview area: diagonal-stripe backdrop, aspect-correct video, drop target.

Owner redesign (2026-11-28): the preview never opens a modal file dialog by
itself — it shows an "Add file" button and accepts a dropped video, and the
image always FITS the area instead of being drawn at native size.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QRect, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QPushButton, QWidget

STRIPE_W = 3          # owner: 3 px stripes
STRIPE_GAP = 3        # equal spacing between them
C_BG = QColor(18, 18, 18)
C_STRIPE = QColor(38, 38, 38)
C_TEXT = QColor(150, 150, 150)
VIDEO_SUFFIXES = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi", ".ts", ".m2ts")


class PreviewView(QWidget):
    """Video surface: stripes behind, image fitted, Add-file button when empty."""

    file_dropped = Signal(str)
    add_requested = Signal()
    resized = Signal(int)          # widget height in px (pipe retarget)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("preview")
        self.setMinimumHeight(240)
        self.setAcceptDrops(True)
        self._image: QImage | None = None
        self._message = ""
        self._bg: QPixmap | None = None     # cached stripe backdrop
        self._scaled: QPixmap | None = None  # per-frame smooth upscale cache
        self._scaled_for: tuple | None = None
        self.btn_add = QPushButton("Add file…", self)
        self.btn_add.setObjectName("btn_add_file")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.setStyleSheet(
            "QPushButton{background:#2a2a2a;color:#e8e8e8;border:1px solid #4a4a4a;"
            "border-radius:6px;padding:10px 22px;font-size:15px;}"
            "QPushButton:hover{background:#3a3a3a;}")
        self.btn_add.clicked.connect(self.add_requested)
        self.btn_add.adjustSize()

    # --- content ---------------------------------------------------------------
    def set_image(self, image: QImage | None) -> None:
        self._image = image
        self._scaled_for = None          # force a re-scale on the next paint
        if image is not None:
            self._message = ""
        self.btn_add.setVisible(self._image is None)
        self.update()

    def set_message(self, text: str) -> None:
        self._message = text
        self.update()

    def has_image(self) -> bool:
        return self._image is not None

    def image(self) -> QImage | None:
        return self._image

    def message(self) -> str:
        return self._message

    # --- geometry --------------------------------------------------------------
    def resizeEvent(self, ev):
        self._place_button()
        self._bg = None                  # stripes depend on the widget size
        self.resized.emit(self.height())
        super().resizeEvent(ev)

    def _place_button(self):
        self.btn_add.adjustSize()
        x = (self.width() - self.btn_add.width()) // 2
        y = (self.height() - self.btn_add.height()) // 2
        self.btn_add.move(max(0, x), max(0, y))

    def showEvent(self, ev):
        self._place_button()
        super().showEvent(ev)

    # --- painting --------------------------------------------------------------
    def paintEvent(self, ev):
        p = QPainter(self)
        w, h = self.width(), self.height()
        # 45-degree stripes, 3 px on / 3 px off, cached per size: painting
        # ~600 lines per frame on the GUI thread added up during playback
        if self._bg is None or self._bg.size() != self.size():
            self._bg = QPixmap(self.size())
            self._bg.fill(C_BG)
            bp = QPainter(self._bg)
            bp.setPen(QPen(C_STRIPE, STRIPE_W))
            step = STRIPE_W + STRIPE_GAP
            for x in range(-h, w + h, step * 2):
                bp.drawLine(x, h, x + h, 0)
            bp.end()
        p.drawPixmap(0, 0, self._bg)
        if self._image is not None:
            # scale ONCE per frame, not once per paint: playback repaints on
            # every playhead/marker event and the smooth upscale of a 1440p
            # window dominated the GUI thread (owner 2026-12-12)
            key = (w, h, id(self._image))
            if self._scaled is None or self._scaled_for != key:
                scaled = self._image.scaled(self.size(), Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation)
                self._scaled = QPixmap.fromImage(scaled)
                self._scaled_for = key
            px = self._scaled
            pw, ph = px.width(), px.height()
            p.drawPixmap((w - pw) // 2, (h - ph) // 2, px)
        elif self._message:
            p.setPen(QPen(C_TEXT, 1))
            p.drawText(QRect(8, 8, w - 16, h - 16),
                       Qt.AlignHCenter | Qt.AlignTop, self._message)
        p.end()

    # --- drag & drop -----------------------------------------------------------
    @staticmethod
    def _first_video(event) -> str | None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = url.toLocalFile()
                if path.lower().endswith(VIDEO_SUFFIXES):
                    return path
        return None

    def dragEnterEvent(self, ev):
        if self._first_video(ev):
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        if self._first_video(ev):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        path = self._first_video(ev)
        if path:
            ev.acceptProposedAction()
            self.file_dropped.emit(path)
