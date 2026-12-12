"""Waveform timeline widget (PLAN §3): peaks + six half-transparent delete lanes
+ playhead. Wheel zooms around the cursor, drag pans, click/drag moves the
playhead. View state is (view_start, view_end) seconds — zoom/pan never
re-extracts peaks."""
from __future__ import annotations

from fractions import Fraction

from PySide6.QtCore import QPoint, QRect, QRectF, QTimer, Signal, Qt
from PySide6.QtGui import (QBrush, QColor, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygon, QWheelEvent)
from PySide6.QtWidgets import QWidget, QSizePolicy

from ..model import TRACK_COLORS, TrimModel
from ..waveform import (TrackWave, Waveform, column_indices,
                        normalise_gain)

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
# one colour pair per lane, in track order (owner 2026-12-11: six tracks at
# once must stay distinguishable): blue, green, amber, pink, violet, teal
WAVE_PALETTE = [
    (QColor(96, 165, 250), QColor(37, 99, 235)),
    (QColor(110, 231, 183), QColor(5, 150, 105)),
    (QColor(252, 211, 77), QColor(217, 119, 6)),
    (QColor(249, 168, 212), QColor(219, 39, 119)),
    (QColor(196, 181, 253), QColor(124, 58, 237)),
    (QColor(153, 246, 228), QColor(13, 148, 136)),
]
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

    BADGE_STRIP = 28        # top strip: the badge sits at y=0 inside it
    HEAD_Y = BADGE_STRIP + 4  # head circle centre -> its TOP = BADGE_STRIP

    seek_requested = Signal(int)   # source frame the user asked to seek to
    view_changed = Signal(float, float)
    marker_close_requested = Signal(int)   # index into sorted markers
    marker_moved = Signal(int, int)        # (index into sorted markers, frame)
    marker_add_requested = Signal(int)     # double-click at this frame
    region_right_clicked = Signal(int)     # right-click: delete/restore region
    timecode_clicked = Signal(float)       # popup clicked -> copy the time
    playhead_hover_changed = Signal(bool)  # cursor near the playhead line
    markers_settled = Signal()             # marker drag released

    def __init__(self, parent=None):
        super().__init__(parent)
        # hover positions drive the time badge: without tracking, Qt only sends
        # mouse moves while a button is held (owner 2026-12-01)
        self.setMouseTracking(True)
        self._wf: Waveform | None = None
        self._model: TrimModel | None = None
        self._view: tuple[float, float] = (0.0, 0.0)   # seconds
        self._span: float = 0.0
        self._playhead_sec: float = 0.0
        self._playhead_color: QColor = WHITE
        self._markers: list[float] = []        # pending marker times (source s)
        self._marker_xs: list[float] = []      # paint-time x of each marker
        self._cut_points: list[float] = []     # where a keyframe cut lands (s)
        self._unremovable: list[tuple[int, int]] = []   # frames a fast cut keeps
        self._base_tooltip = ""                # the widget's normal hint
        self._drag_marker: int | None = None   # marker being dragged by its grip
        self._hover_x: float | None = None     # cursor position (badge shown)
        self._badge_rect = None                # painted time badge hit area
        self._badge_anim: float | None = None  # 0..1 grow+fade after a click
        self._badge_suppress = False          # until the cursor leaves
        # static-layer cache: lanes+waveform+labels only change on resize /
        # zoom / new audio / region edits, while PLAYBACK repaints the widget
        # on every presented frame (owner 2026-12-12: fullscreen playback
        # crawled because the per-column Python loop ran 60x per second)
        self._layer: QPixmap | None = None
        self._layer_key_cached = None
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._anim_step)
        self._press_x: float | None = None     # where the left press started
        self._dragged = False                  # left drag happened since press
        self._pan_armed = False                # button held: drag = pan
        self._pan_origin_x = 0.0
        self._pan_origin_view: tuple[float, float] = (0.0, 0.0)
        self._drag_seek = False
        self._drag_pan_origin_x: int | None = None
        self.setMinimumHeight(150)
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

    def set_unremovable_regions(self, spans: list[tuple[int, int]]) -> None:
        """Removed spans the KEYFRAME cut cannot remove (frames): hatched red
        and explained by a tooltip (owner 2026-12-03)."""
        self._unremovable = list(spans)
        self.update()

    def setToolTip(self, text):            # noqa: N802 (Qt naming)
        """Remember the normal hint so the region warning can win and revert."""
        self._base_tooltip = text
        super().setToolTip(text)

    def unremovable_tip_at(self, x: float) -> str:
        """Tooltip text for the hatched span under the cursor ('' if none)."""
        if self._model is None or not self._unremovable:
            return ""
        frame = self._frame_at_x(x)
        for a, b in self._unremovable:
            if a <= frame < b:
                return ("This region is too short for the keyframe grid — the "
                        "fast (keyframe) cut cannot remove it. Use the "
                        "Precision cut to cut it out.")
        return ""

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
        lo = int(round(ordered[i - 1] * float(self._model.fps))) if i > 0 else 0
        hi = (int(round(ordered[i + 1] * float(self._model.fps)))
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
        rect = self.badge_rect()
        if (ev.button() == Qt.LeftButton and rect is not None
                and rect.contains(ev.position().toPoint())):
            self.timecode_clicked.emit(self._playhead_sec)
            self.start_badge_anim()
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
        # marker badges live at the BOTTOM of the marker line and only the
        # DRAWN badges react: an exact 16 px hit box, so a click meant to place
        # the playhead next to a marker can never delete it (owner 2026-12-03:
        # a deletion turned a whole marker group red)
        hgt = self.height()
        for i, mx in enumerate(self._marker_xs):
            if abs(x - mx) > 8:
                continue
            if hgt - 36 <= y <= hgt - 20:
                self.marker_close_requested.emit(i)             # ✕ deletes it
                return
            if hgt - 18 <= y <= hgt - 2:
                self._drag_marker = i                           # ≡ drags it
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

    def badge_rect(self) -> QRect | None:
        """The time badge, drawn ABOVE the playhead head (owner: v1 look, v2
        position). Shown while the cursor is near the playhead or while the
        click animation runs."""
        if self._model is None:
            return None
        w = max(1, self.width())
        px = self.time_to_x(self._playhead_sec)
        anim = self._badge_anim is not None
        hover = (0 <= px <= w - 1 and self._hover_x is not None
                 and abs(self._hover_x - px) <= 24
                 and not self._badge_suppress)
        if not (hover or anim):
            return None
        from PySide6.QtGui import QFontMetrics
        from ..timecode import format_timecode
        fm = QFontMetrics(self.font())
        grow = 0.0 if self._badge_anim is None else self._badge_anim
        scale = 1.0 + 0.45 * grow
        tw = int((fm.horizontalAdvance(format_timecode(self._playhead_sec)) + 12) * scale)
        th = int((fm.height() + 4) * scale)
        bx = int(min(max(px - tw / 2, 2), w - tw - 2))
        by = 0                                # very top of the timeline
        return QRect(bx, by, tw, th)

    def _anim_step(self):
        if self._badge_anim is None:
            self._anim_timer.stop()
            return
        self._badge_anim += 0.06
        if self._badge_anim >= 1.0:
            self._badge_anim = None
            self._anim_timer.stop()
        self.update()

    def start_badge_anim(self):
        """The v1 grow-and-fade animation, with no re-show until the cursor
        leaves and returns (owner 2026-12-01)."""
        self._badge_anim = 0.0
        self._badge_suppress = True
        self._anim_timer.start()
        self.update()

    def near_playhead(self) -> bool:
        """True when the cursor is within 24 px of the playhead line."""
        if self._model is None or self._hover_x is None:
            return False
        px = self.time_to_x(self._playhead_sec)
        return abs(self._hover_x - px) <= 24

    def leaveEvent(self, ev):
        self._hover_x = None
        self._badge_suppress = False        # leaving re-arms the badge
        self.update()
        super().leaveEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._wf is None or self._model is None:
            return
        tip = self.unremovable_tip_at(float(ev.position().x()))
        if tip:
            # the region warning BEATS the generic hint (owner 2026-12-03)
            if self.toolTip() != tip:
                super().setToolTip(tip)
            from PySide6.QtWidgets import QToolTip
            QToolTip.showText(ev.globalPosition().toPoint(), tip, self)
        elif self.toolTip() != self._base_tooltip:
            super().setToolTip(self._base_tooltip)
        self._hover_x = float(ev.position().x())
        self.update()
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

    def _layer_key(self, w: int, h: int):
        return (w, h, self._view, id(self._wf),
                tuple((r.start, r.end, r.deleted, r.track)
                      for r in (self._model.regions if self._model else [])),
                tuple(self._unremovable), tuple(self._markers),
                tuple(self._cut_points))

    def paintEvent(self, ev):
        w, h = self.width(), self.height()
        key = self._layer_key(w, h)
        if self._layer is None or self._layer_key_cached != key:
            pix = QPixmap(self.size())
            p = QPainter(pix)
            self._paint_static(p, w, h)
            p.end()
            self._layer = pix
            self._layer_key_cached = key
        p = QPainter(self)
        p.drawPixmap(0, 0, self._layer)
        self._paint_dynamic(p, w, h)
        p.end()
        self.update()

    def _paint_static(self, p: QPainter, w: int, h: int):
        p.fillRect(0, 0, w, h, BG)
        if self._wf is None or self._model is None:
            p.setPen(PEN_TEXT)
            # PySide6 has no drawText(int, int, str, flags) overload — passing
            # it raised TypeError inside paintEvent and killed the app on a
            # file with no audio track (owner report 2026-11-28). Use QRect.
            p.drawText(QRect(8, 4, 200, 20), Qt.AlignLeft | Qt.AlignTop,
                       "no audio")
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
            p.fillRect(QRect(int(x0), self.BADGE_STRIP,
                             max(1, int(x1 - x0)), h - self.BADGE_STRIP),
                       LANE_QCOLORS[lane])
        # 2) waveform: the FIRST track fills the envelope (the old single blue
        # look); every further track overlays as a coloured CONTOUR line, no
        # fill (owner 2026-12-12: "render one waveform first, and the rest as
        # colored lines on top of it - without filling"). Each track gets its
        # own auto-gain, so a quiet track stays readable over a loud one.
        content = max(1, h - self.BADGE_STRIP)   # peaks render below the strip
        h_mid = self.BADGE_STRIP + content / 2
        amp = content / 2 * 0.88
        pps = self._wf.peaks_per_sec
        lanes_src = list(self._wf.tracks)
        if not lanes_src:
            # v1/v2 caches and synthetic waveforms carry no per-track data:
            # one envelope from the compat fields (v1 stores magnitudes only)
            lanes_src = [TrackWave("", self._wf.peaks, self._wf.mins,
                                   self._wf.maxs)]
        n_show = min(len(lanes_src), 6)
        font = p.font()
        font.setPixelSize(9)
        p.setFont(font)

        def column_raw(tw):
            """(x, hi, lo) per pixel column + the loudest sample of this track."""
            n = len(tw.peaks)
            if not n:
                return [], 0
            raw = []
            peak_abs = 0
            for x in range(w):
                t0 = self.x_to_time(x)            # SOURCE seconds
                t1 = self.x_to_time(x + 1)
                i0, i1 = column_indices(t0, t1, pps, n)
                if tw.mins is not None and tw.maxs is not None:
                    hi = max(tw.maxs[i0:i1])
                    lo = min(tw.mins[i0:i1])
                else:                             # v1 cache: mirror magnitudes
                    hi = max(tw.peaks[i0:i1])
                    lo = -hi
                raw.append((x, hi, lo))
                peak_abs = max(peak_abs, abs(hi), abs(lo))
            return raw, peak_abs

        # ONE gain for every track (owner 2026-12-12: "per-track waveform must
        # be different"): per-track auto-gain normalised all of them to the
        # same height, so the contours stacked on one row and only the last
        # stayed visible. A shared gain keeps the volume differences.
        raws = []
        gmax = 0
        for li in range(n_show):
            raw, pa = column_raw(lanes_src[li])
            raws.append(raw)
            gmax = max(gmax, pa)
        gain = normalise_gain(gmax)

        # base: the first track, filled envelope above AND below the midline
        tw0 = lanes_src[0]
        raw = raws[0]
        if raw:
            path = QPainterPath()
            for k, (x, hi, lo) in enumerate(raw):
                y = h_mid - (hi * gain) / 32768.0 * amp
                path.moveTo(x, y) if k == 0 else path.lineTo(x, y)
            for k, (x, hi, lo) in reversed(list(enumerate(raw))):
                path.lineTo(x, h_mid - (lo * gain) / 32768.0 * amp)
            path.closeSubpath()
            top_c, bot_c = WAVE_PALETTE[0]
            grad = QLinearGradient(0.0, float(self.BADGE_STRIP),
                                   0.0, float(h))
            grad.setColorAt(0.0, top_c)
            grad.setColorAt(1.0, bot_c)
            p.setPen(PEN_CENTER)
            p.fillPath(path, QBrush(grad))
            p.setPen(PEN_CENTER)
            p.drawLine(0, int(h_mid), w, int(h_mid))
            if tw0.name:
                p.setPen(PEN_TEXT)
                p.drawText(QRect(4, self.BADGE_STRIP + 2, 140, 12),
                           Qt.AlignLeft | Qt.AlignVCenter, tw0.name)
        # overlays: contour lines of the remaining tracks (top AND bottom),
        # no fill, each in its own colour
        for li in range(1, n_show):
            tw = lanes_src[li]
            raw = raws[li]
            if not raw:
                continue
            line_c = WAVE_PALETTE[li % len(WAVE_PALETTE)][0]
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(QPen(line_c, 1))
            for pick in (1, 2):                   # 1 = hi (top), 2 = lo (bottom)
                path = QPainterPath()
                for k, (x, hi, lo) in enumerate(raw):
                    v = hi if pick == 1 else lo
                    # +0.5 row: a width-1 pen centred on an integer y splits
                    # across two rows at half intensity (measured: the
                    # contours vanished); +0.5 lands it on exactly one row
                    y = int(h_mid - (v * gain) / 32768.0 * amp) + 0.5
                    if k == 0:
                        path.moveTo(x, y)
                    else:
                        path.lineTo(x, y)
                p.drawPath(path)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            if tw.name:
                p.setPen(QPen(line_c, 1))
                p.drawText(QRect(4, self.BADGE_STRIP + 14 + (li - 1) * 10,
                                 140, 10), Qt.AlignLeft | Qt.AlignVCenter,
                           tw.name)
        # 2b) audio-end marker: when the container spans further than the
        # audio data, the flat tail used to read as a broken waveform (owner
        # report 2026-12-12); naming it makes it silence, not a bug
        aud = float(getattr(self._wf, "duration_sec", 0) or 0)
        v0, v1 = self._view
        span = v1 - v0
        if aud > 0 and span > 0 and aud < span * 0.995:
            x = int(self.time_to_x(aud))
            p.setPen(QPen(QColor(255, 210, 63, 200), 1, Qt.DashLine))
            p.drawLine(x, self.BADGE_STRIP, x, h)
            p.setPen(QPen(QColor(255, 210, 63), 1))
            p.drawText(QRect(x + 4, self.BADGE_STRIP + 2, 120, 12),
                       Qt.AlignLeft | Qt.AlignVCenter, "audio ends")
        # 1c) removals the fast cut cannot remove: SUBTLE diagonal hatch
        # (drawn AFTER the waveform so it shows over the peaks too),
        # clipped to that span only — same red family as the lane, thin and
        # transparent (owner 2026-12-03: the first version was far too bright
        # and spilled over the neighbouring regions)
        if self._unremovable:
            fps_now = float(self._model.fps)
            for a, b in self._unremovable:
                # a marker move can leave a stale span behind: only the frames
                # that are STILL removed may be hatched (owner 2026-12-03:
                # half of a removed region was painted red)
                live = [f for f in range(a, b)
                        if self._model.is_deleted(f)]
                if not live:
                    continue
                a, b = live[0], live[-1] + 1
                x0 = int(self.time_to_x(max(a / fps_now, s)))
                x1 = int(self.time_to_x(min(b / fps_now, e)))
                if x1 - x0 < 2:
                    continue
                p.save()
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.setClipRect(QRect(x0, self.BADGE_STRIP, x1 - x0,
                                    h - self.BADGE_STRIP))
                # stripes as thick as the video-background shading: a 4 px line
                # with a 4 px gap, drawn in the region's own darkened red
                p.setPen(QPen(QColor(0, 0, 0, 70), 4))
                span = h - self.BADGE_STRIP
                step = 9
                x = x0 - span
                while x <= x1 + span:
                    p.drawLine(x, h, x + span, self.BADGE_STRIP)
                    x += step
                p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                p.restore()
        # 2b) markers: amber line + a small ✕ delete badge ON TOP (owner
        # 2026-11-29: "delete button on top instead of letter")
        if self._markers:
            self._marker_xs = [self.time_to_x(t) for t in sorted(self._markers)]
            for x in self._marker_xs:
                p.setPen(PEN_MARKER)
                p.drawLine(int(x), self.BADGE_STRIP, int(x), h)
                bx = int(x) - 8
                arrow_y = h - 36                 # ✕ badge
                grip_y = h - 18                  # ≡ drag grip under it
                p.setPen(Qt.NoPen)
                p.setBrush(BRUSH_MARKER_BADGE)
                p.drawRoundedRect(QRect(bx, arrow_y, 16, 16), 3, 3)
                p.setPen(PEN_MARKER_BADGE_TEXT)
                p.drawText(QRect(bx, arrow_y, 16, 16), Qt.AlignCenter, "\u2715")
                p.setPen(Qt.NoPen)
                p.setBrush(BRUSH_MARKER_BADGE)
                p.drawRoundedRect(QRect(bx, grip_y, 16, 14), 3, 3)
                p.setPen(PEN_MARKER_BADGE_TEXT)
                p.drawText(QRect(bx, grip_y, 16, 14), Qt.AlignCenter, "\u2261")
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
    def _paint_dynamic(self, p: QPainter, w: int, h: int):
        # 2d) time badge ABOVE the playhead head (v1 look, v2 position):
        # hover-driven, so it lives in the dynamic pass, not the cached layer
        rect = self.badge_rect()
        self._badge_rect = rect
        if rect is not None:
            from ..timecode import format_timecode
            grow = 0.0 if self._badge_anim is None else self._badge_anim
            alpha = max(0, int(255 * (1.0 - grow)))
            p.setOpacity(max(0.0, 1.0 - grow))
            p.setPen(QPen(QColor(20, 20, 20, alpha), 1))
            p.setBrush(QBrush(QColor(35, 35, 38, alpha)))
            p.drawRoundedRect(rect, 4, 4)
            p.setPen(QPen(QColor(240, 240, 240, alpha)))
            p.drawText(rect, Qt.AlignCenter, format_timecode(self._playhead_sec))
            p.setOpacity(1.0)
        # 3) playhead: 2 px line with a head matching the track under it
        px = self.time_to_x(self._playhead_sec)
        if 0 <= px <= w - 1:
            ph_color = self._playhead_color_now()
            p.setPen(PEN_HEAD)
            p.drawLine(int(px), self.HEAD_Y, int(px), h)
            p.setPen(Qt.NoPen)
            p.setBrush(BRUSH_HEAD)
            p.drawEllipse(int(px) - 4, self.HEAD_Y - 4, 8, 8)
        # 4) edge fade when zoomed in: a 20 px ramp at the view edges so the
        # waveform melts into the backdrop instead of ending in a hard cut;
        # the video's own start/end keep their hard edge (owner 2026-12-12)
        FADE = 20
        dur = self._source_duration()
        s, e = self._view
        fade_out = QColor(BG.red(), BG.green(), BG.blue(), 0)
        if s > 0.005 and FADE < w:
            g = QLinearGradient(0, 0, FADE, 0)
            g.setColorAt(0.0, BG)
            g.setColorAt(1.0, fade_out)
            p.fillRect(QRect(0, self.BADGE_STRIP, FADE,
                             h - self.BADGE_STRIP), QBrush(g))
        if dur > 0 and e < dur - 0.005 and FADE < w:
            g = QLinearGradient(w - FADE, 0, w, 0)
            g.setColorAt(0.0, fade_out)
            g.setColorAt(1.0, BG)
            p.fillRect(QRect(w - FADE, self.BADGE_STRIP, FADE,
                             h - self.BADGE_STRIP), QBrush(g))
