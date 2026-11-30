"""Waveform timeline widget (PLAN §3): peaks + six half-transparent delete lanes
+ playhead. Wheel zooms around the cursor, drag pans, click/drag moves the
playhead. View state is (view_start, view_end) seconds — zoom/pan never
re-extracts peaks."""
from __future__ import annotations

from fractions import Fraction

from PySide6.QtCore import QPoint, Qt, QRect, Signal
from PySide6.QtGui import (QBrush, QColor, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPolygon, QWheelEvent)
from PySide6.QtWidgets import QWidget, QSizePolicy

from ..model import TRACK_COLORS, TrimModel
from ..waveform import Waveform, column_indices, normalise_gain

MIN_SPAN = 0.02  # 20 ms zoom clamp (PLAN §3)
LANE_ALPHA = 88  # QColor.setAlpha(88) — "half-transparent"


def _lane_qcolors() -> dict[str, QColor]:
    """Qt named colors keep this table honest against the model palette."""
    named = {"red": (220, 50, 47), "green": (60, 179, 112), "blue": (47, 111, 214),
             "orange": (234, 124, 45), "violet": (122, 63, 154), "pink": (233, 122, 160)}
    return {name: QColor(*rgb, LANE_ALPHA) for name, rgb in named.items()}


LANE_QCOLORS = _lane_qcolors()
# Dimmed lane variants for kept (non-deleted) segments — precomputed instead of
# building a QColor per region per paint (PySide6 refcount hazard, 2026-11-28).
LANE_QCOLORS_DIM = {n: QColor(c.red(), c.green(), c.blue(), 40)
                    for n, c in LANE_QCOLORS.items()}
WHITE = QColor("white")
BG = QColor(30, 30, 30)
TEXT_COLOR = QColor(180, 180, 180)
PEN_TEXT = QPen(TEXT_COLOR, 1)
PEN_WAVE = QPen(QColor(200, 200, 200), 1)
PEN_HEAD = QPen(WHITE, 2)
BRUSH_HEAD = QBrush(WHITE)
WAVE_TOP = QColor(96, 165, 250)      # soft blue envelope
WAVE_BOT = QColor(37, 99, 235)
CENTER_LINE = QColor(120, 120, 130, 120)
PEN_CENTER = QPen(CENTER_LINE, 1)
MARKER_COLOR = QColor(250, 204, 21)          # amber, distinct from lanes
PEN_MARKER = QPen(MARKER_COLOR, 2, Qt.DashLine)
PEN_MARKER_TEXT = QPen(MARKER_COLOR, 1)
BRUSH_MARKER_BADGE = QBrush(QColor(40, 40, 40, 235))
BRUSH_CUT = QBrush(QColor(168, 85, 247))      # keyframe-cut triangle (purple)
PEN_MARKER_BADGE_TEXT = QPen(QColor(250, 204, 21), 1)


class WaveformWidget(QWidget):
    """Timeline view; emits seek_requested(frame) for click/drag playhead moves."""

    seek_requested = Signal(int)   # source frame the user asked to seek to
    view_changed = Signal(float, float)
    marker_close_requested = Signal(int)   # index into sorted markers
    marker_moved = Signal(int, int)        # (index into sorted markers, frame)
    marker_add_requested = Signal(int)     # double-click at this frame
    region_right_clicked = Signal(int)     # right-click: delete/restore region
    markers_settled = Signal()             # marker drag released

    def __init__(self, parent=None):
        super().__init__(parent)
        self._wf: Waveform | None = None
        self._model: TrimModel | None = None
        self._view: tuple[float, float] = (0.0, 0.0)   # seconds
        self._span: float = 0.0
        self._playhead_sec: float = 0.0
        self._playhead_color: QColor = WHITE
        self._markers: list[float] = []        # pending marker times (source s)
        self._marker_xs: list[float] = []      # paint-time x of each marker
        self._cut_points: list[float] = []     # where a keyframe cut lands (s)
        self._drag_marker: int | None = None   # marker being dragged by its grip
        self._press_x: float | None = None     # where the left press started
        self._dragged = False                  # left drag happened since press
        self._pan_armed = False                # button held: drag = pan
        self._pan_origin_x = 0.0
        self._pan_origin_view: tuple[float, float] = (0.0, 0.0)
        self._drag_seek = False
        self._drag_pan_origin_x: int | None = None
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    # --- state ---------------------------------------------------------------
    def set_markers(self, frames: list[int]) -> None:
        """Pending marker frames drawn on the timeline; empty clears."""
        if self._model is None:
            self._markers = []
        else:
            self._markers = [self._out_sec(f) for f in frames]
        self._marker_xs = [self.time_to_x(t) for t in sorted(self._markers)]
        self.update()

    def set_cut_preview(self, points: list[float]) -> None:
        """Pink triangles at the bottom mark where a KEYFRAME cut will actually
        start (owner 2026-11-29)."""
        self._cut_points = list(points)
        self.update()

    def set_peaks(self, wf: Waveform) -> None:
        """Waveform arrived/grew: keep the user's zoom & pan (owner report
        2026-11-28: setting markers made the timeline shrink because every
        streamed snapshot reset the view to the whole file)."""
        had_view = self._span > 0 and self._wf is not None
        self._wf = wf
        if self._model is None:
            return
        dur = max(self._source_duration(), 0.0)
        if not had_view:
            self._view = (0.0, dur)
            self._span = dur
        else:
            v0, v1 = self._view
            v1 = max(v1, min(dur, v1))
            self._view = (min(v0, dur), min(v1, dur) if dur else v1)
            self._span = max(self._span, dur)
        self.update()

    def set_sources(self, model: TrimModel, wf: Waveform):
        self._model, self._wf = model, wf
        # Axis = SOURCE time (owner 2026-11-28: "setting markers shrinks the
        # timeline - shouldn't be an issue"). The output axis compressed every
        # deleted region away, so marking a chunk rescaled the whole timeline.
        # Regions are drawn where they are; playback still skips them.
        dur = self._source_duration()
        self._view = (0.0, dur)
        self._span = dur
        self.update()

    def _source_duration(self) -> float:
        if self._model is None:
            return self._wf.duration_sec if self._wf else 0.0
        return self._model.frame_to_seconds(self._model.duration_frames)

    def set_playhead(self, seconds: float):
        self._playhead_sec = max(0.0, seconds)
        self.update()

    def set_playhead_color(self, color: QColor):
        self._playhead_color = color
        self.update()

    def _playhead_color_now(self) -> QColor:
        """PLAN §3 'playhead … matching colored head': the line takes the
        color of the region track under it (review #4: set_playhead_color
        had no callers). White when the playhead is on a kept gap."""
        if self._model is not None:
            f = int(round(self._playhead_sec * float(self._model.fps)))
            for r in self._model.regions:
                if r.start <= f < r.end:
                    return LANE_QCOLORS[TRACK_COLORS[r.track]]
        return WHITE

    @property
    def view(self) -> tuple[float, float]:
        return self._view

    @property
    def span(self) -> float:
        """Stored span (float start+span loses ulp against a big start)."""
        return self._span

    @property
    def playhead_sec(self) -> float:
        return self._playhead_sec

    @property
    def duration(self) -> float:
        return self._source_duration()

    # --- coordinate maps -------------------------------------------------------
    def time_to_x(self, t: float) -> float:
        s, e = self._view
        w = max(1, self.width())
        if e <= s:
            return 0.0
        return (t - s) / (e - s) * (w - 1)

    def x_to_time(self, x: float) -> float:
        s, e = self._view
        w = max(1, self.width())
        if w <= 1:
            return s
        return s + (e - s) * x / (w - 1)

    # --- interaction -------------------------------------------------------------
    def set_view(self, start: float, end: float):
        """Set the visible span, clamped to [MIN_SPAN, duration] inside [0, dur]."""
        dur = self.duration
        span = max(MIN_SPAN, end - start)
        if dur > 0:
            span = min(span, dur)
            start = max(0.0, min(start, dur - span))
            end = start + span
            if end > dur:                 # clamped against the right edge
                end = dur
                start = max(0.0, end - span)
        else:
            end = start + span
        self._view = (start, end)
        self._span = span
        self.update()

    def zoom_at(self, x: float, factor: float):
        """Mouse-wheel zoom keeping the time under the cursor fixed (PLAN §3)."""
        t = self.x_to_time(x)
        s, e = self._view
        span = (e - s) * factor
        dur = self.duration
        if dur > 0:
            span = max(MIN_SPAN, min(span, dur))
        else:
            span = MIN_SPAN
        frac = 0.0 if e <= s else (t - s) / (e - s)
        self.set_view(t - frac * span, t - frac * span + span)

    def pan(self, dx_px: float):
        dt = self.x_to_time(dx_px) - self.x_to_time(0)
        s, e = self._view
        self.set_view(s + dt, e + dt)

    def _drag_marker_move(self, x: float):
        """Move the dragged marker with the cursor (frame grid on release)."""
        if self._model is None or self._drag_marker is None:
            return
        if not 0 <= self._drag_marker < len(self._markers):
            return
        sec = max(0.0, min(self.x_to_time(x), self.duration))
        frame = int(round(sec * float(self._model.fps)))
        frame = max(0, min(frame, self._model.duration_frames - 1))
        ordered = sorted(self._markers)
        i = self._drag_marker
        lo = int(round(ordered[i - 1] * float(self._model.fps))) + 1 if i > 0 else 0
        hi = (int(round(ordered[i + 1] * float(self._model.fps))) - 1
              if i + 1 < len(ordered) else self._model.duration_frames - 1)
        frame = max(lo, min(frame, hi))
        self._markers[self._drag_marker] = self._model.frame_to_seconds(frame)
        self._marker_xs = [self.time_to_x(t) for t in sorted(self._markers)]
        self.marker_moved.emit(self._drag_marker, frame)
        self.update()

    def _frame_at_x(self, x: float) -> int:
        assert self._model is not None
        # SOURCE axis: x -> source seconds -> source frame
        f = int(round(self.x_to_time(x) * float(self._model.fps)))
        return max(0, min(f, self._model.duration_frames - 1))
    def mousePressEvent(self, ev):
        if self._wf is None:
            return
        if ev.button() == Qt.MiddleButton:
            # middle-drag pans the zoomed view from anywhere (owner 2026-11-30)
            self._pan_armed = True
            self._pan_origin_x = float(ev.position().x())
            self._pan_origin_view = self._view
            return
        if ev.button() == Qt.RightButton:
            # right-click a region: delete it / restore it (owner 2026-11-29)
            self.region_right_clicked.emit(
                self._frame_at_x(float(ev.position().x())))
            return
        if ev.button() != Qt.LeftButton:
            return
        x = float(ev.position().x())
        y = float(ev.position().y())
        # badges above/below each marker: ✕ deletes it, ≡ drags it
        if y <= 38:
            for i, mx in enumerate(self._marker_xs):
                if abs(x - mx) <= 10:
                    if y <= 20:
                        self.marker_close_requested.emit(i)
                    else:
                        self._drag_marker = i
                    return
        self._press_x = x
        self._dragged = False
        px = self.time_to_x(self._playhead_sec)
        if abs(x - px) <= 8:
            self._drag_seek = True          # grabbed the playhead: scrub it
        else:
            # a press does NOT move the playhead: a click (release without
            # movement) seeks, a drag only pans (owner 2026-11-30)
            self._drag_seek = False
            self._pan_armed = True
            self._pan_origin_x = x
            self._pan_origin_view = self._view

    def mouseMoveEvent(self, ev):
        if self._wf is None or self._model is None:
            return
        x = float(ev.position().x())
        if self._press_x is not None and abs(x - self._press_x) >= 3:
            self._dragged = True          # this gesture is a drag, not a click
        if self._drag_marker is not None:
            self._drag_marker_move(x)
        elif self._drag_seek:
            self.set_playhead(self.x_to_time(x))
            self.seek_requested.emit(self._frame_at_x(x))
        elif self._pan_armed:
            # bound 1:1 to the mouse: the timeline follows the grab point
            # (owner 2026-11-29: dragging was inverted and drifted)
            if abs(x - self._pan_origin_x) >= 3:
                v0, v1 = self._pan_origin_view
                span = max(1e-6, v1 - v0)
                per_px = span / max(1, self.width() - 1)
                shift = (x - self._pan_origin_x) * per_px
                self.set_view(v0 - shift, v1 - shift)

    def mouseReleaseEvent(self, ev):
        if self._drag_marker is not None:
            self._drag_marker = None
            self.markers_settled.emit()
        was_click = (self._pan_armed and not self._dragged
                     and self._press_x is not None)
        click_x = self._press_x
        self._drag_seek = False
        self._pan_armed = False
        self._drag_pan_origin_x = None
        # the gesture is over: a later double-click starts from this state
        self._dragged = False
        self._press_x = None
        if was_click and click_x is not None:
            # only a single click (no movement) moves the playhead
            self.set_playhead(self.x_to_time(click_x))
            self.seek_requested.emit(self._frame_at_x(click_x))

    def mouseDoubleClickEvent(self, ev):
        """Double-click drops a marker — but a DRAG must never create one
        (owner 2026-11-30)."""
        if self._wf is None or self._model is None or ev.button() != Qt.LeftButton:
            return
        x = float(ev.position().x())
        if self._dragged or (self._press_x is not None
                             and abs(x - self._press_x) >= 4):
            return                        # it was a drag/pan, not a double-click
        self.marker_add_requested.emit(self._frame_at_x(x))

    def wheelEvent(self, ev: QWheelEvent):
        if self._wf is None or self._model is None:
            return
        d = ev.angleDelta().y()
        if d:
            self.zoom_at(float(ev.position().x()), 1.0 / 1.25 if d > 0 else 1.25)
            ev.accept()

    # --- painting ------------------------------------------------------------
    def _out_sec(self, frame: int) -> float:
        """Source frame -> SOURCE seconds (the widget axis)."""
        return self._model.frame_to_seconds(frame)

    def paintEvent(self, ev):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, BG)
        if self._wf is None or self._model is None:
            p.setPen(PEN_TEXT)
            # PySide6 has no drawText(int, int, str, flags) overload — passing
            # it raised TypeError inside paintEvent and killed the app on a
            # file with no audio track (owner report 2026-11-28). Use QRect.
            p.drawText(QRect(8, 4, 200, 20), Qt.AlignLeft | Qt.AlignTop,
                       "no audio")
            p.end()
            return
        s, e = self._view
        # 1) ONLY deleted segments get a colored lane; every other segment is
        # invisible (owner 2026-11-29: "the only segments with different color
        # are deleted segments")
        for r in self._model.regions:
            if not r.deleted:
                continue
            t0 = self._out_sec(r.start)
            t1 = self._out_sec(max(r.end, r.start + 1))
            if t1 < s or t0 > e:
                continue
            x0, x1 = self.time_to_x(max(t0, s)), self.time_to_x(min(t1, e))
            lane = TRACK_COLORS[r.track]
            p.fillRect(QRect(int(x0), 0, max(1, int(x1 - x0)), h),
                       LANE_QCOLORS[lane])
        # 2) waveform: filled envelope from the SIGNED extremes, so it draws
        # above AND below the midline and stays continuous at strong zoom
        # (owner 2026-11-29: "line breaks … show peaks above and below")
        h_mid = h / 2
        amp = h / 2 * 0.88
        peaks = self._wf.peaks
        pps = self._wf.peaks_per_sec
        n = len(peaks)
        if n:
            tops: list[tuple[float, float]] = []
            bots: list[tuple[float, float]] = []
            mins = self._wf.mins
            maxs = self._wf.maxs
            raw: list[tuple[int, int, int]] = []
            peak_abs = 0
            for x in range(w):
                t0 = self.x_to_time(x)            # SOURCE seconds
                t1 = self.x_to_time(x + 1)
                i0, i1 = column_indices(t0, t1, pps, n)
                if maxs is not None and mins is not None:
                    hi = max(maxs[i0:i1])
                    lo = min(mins[i0:i1])
                else:                             # v1 cache: mirror magnitudes
                    hi = max(peaks[i0:i1])
                    lo = -hi
                raw.append((x, hi, lo))
                peak_abs = max(peak_abs, abs(hi), abs(lo))
            gain = normalise_gain(peak_abs)
            for x, hi, lo in raw:
                tops.append((x, h_mid - (hi * gain) / 32768.0 * amp))
                bots.append((x, h_mid - (lo * gain) / 32768.0 * amp))
            if tops:
                path = QPainterPath()
                path.moveTo(tops[0][0], tops[0][1])
                for x, y in tops[1:]:
                    path.lineTo(x, y)
                for x, y in reversed(bots):
                    path.lineTo(x, y)
                path.closeSubpath()
                grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
                grad.setColorAt(0.0, WAVE_TOP)
                grad.setColorAt(1.0, WAVE_BOT)
                p.setPen(PEN_CENTER)
                p.fillPath(path, QBrush(grad))
                p.setPen(PEN_CENTER)
                p.drawLine(0, int(h_mid), w, int(h_mid))
        # 2b) markers: amber line + a small ✕ delete badge ON TOP (owner
        # 2026-11-29: "delete button on top instead of letter")
        if self._markers:
            self._marker_xs = [self.time_to_x(t) for t in sorted(self._markers)]
            for x in self._marker_xs:
                p.setPen(PEN_MARKER)
                p.drawLine(int(x), 0, int(x), h)
                bx = int(x) - 8
                p.setPen(Qt.NoPen)
                p.setBrush(BRUSH_MARKER_BADGE)
                p.drawRoundedRect(QRect(bx, 2, 16, 16), 3, 3)
                p.setPen(PEN_MARKER_BADGE_TEXT)
                p.drawText(QRect(bx, 2, 16, 16), Qt.AlignCenter, "\u2715")
                # drag grip right below the ✕ (owner 2026-11-29)
                p.setPen(Qt.NoPen)
                p.setBrush(BRUSH_MARKER_BADGE)
                p.drawRoundedRect(QRect(bx, 20, 16, 14), 3, 3)
                p.setPen(PEN_MARKER_BADGE_TEXT)
                p.drawText(QRect(bx, 20, 16, 14), Qt.AlignCenter, "\u2261")
        else:
            self._marker_xs = []
        # 2c) keyframe-cut preview: pink triangles at the bottom edge
        for t in self._cut_points:
            cx = self.time_to_x(t)
            if not (0 <= cx <= w):
                continue
            p.setPen(Qt.NoPen)
            p.setBrush(BRUSH_CUT)
            p.drawPolygon(QPolygon([QPoint(int(cx) - 5, h - 1),
                                    QPoint(int(cx) + 5, h - 1),
                                    QPoint(int(cx), h - 9)]))
        # 3) playhead: 2 px line with a head matching the track under it
        px = self.time_to_x(self._playhead_sec)
        if 0 <= px <= w - 1:
            ph_color = self._playhead_color_now()
            p.setPen(PEN_HEAD)
            p.drawLine(int(px), 0, int(px), h)
            p.setPen(Qt.NoPen)
            p.setBrush(BRUSH_HEAD)
            p.drawEllipse(int(px) - 4, 0, 8, 8)
        p.end()
