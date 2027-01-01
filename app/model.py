"""Core timeline model: markers, colored regions, kept ranges, frame snapping.

Everything is stored in FRAMES (integers) — never float seconds — per PLAN.md §4.
fps is a Fraction from ffprobe r_frame_rate. Regions are half-open [start, end)
in frames; kept ranges are the complement of union(deleted regions).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

# PLAN §3: six delete lanes, in order. UI maps index -> QColor with alpha 88.
TRACK_COLORS = ["red", "green", "blue", "orange", "violet", "pink"]
MAX_TRACKS = len(TRACK_COLORS)


def snap_to_frame(seconds: float, fps: Fraction) -> int:
    """frame = round(sec * fps) (PLAN §4)."""
    return round(Fraction(seconds).limit_denominator(10**9) * fps)


def frame_to_seconds(frame: int, fps: Fraction) -> float:
    """sec = frame / fps, as exact float (frame integers are small)."""
    return float(Fraction(frame) / fps)


@dataclass(frozen=True)
class Region:
    """A marked region on one colored track. Half-open [start, end) in frames."""
    start: int
    end: int
    track: int
    deleted: bool = False

    def __post_init__(self):
        if self.start < 0 or self.end <= self.start:
            raise ValueError(f"bad region [{self.start},{self.end})")
        if not 0 <= self.track < MAX_TRACKS:
            raise ValueError(f"bad track {self.track}")

    @property
    def length(self) -> int:
        return self.end - self.start


@dataclass
class TrimModel:
    """Timeline state: duration + regions; kept ranges are derived."""
    fps: Fraction
    duration_frames: int
    regions: list[Region] = field(default_factory=list)

    # --- markers -> region (UI "set marker" flow) --------------------------
    def add_region(self, start_frame: int, end_frame: int, track: int | None = None,
                   deleted: bool = True) -> Region:
        """Create a region from two marker frames; track=None picks the next free
        track (lowest index with no overlapping region) — PLAN §3 colour cycling."""
        if end_frame <= start_frame:
            raise ValueError("end must be after start")
        if track is None:
            track = self._next_free_track(start_frame, end_frame)
        region = Region(start_frame, end_frame, track, deleted)
        # same-track overlap replaces the old mark; other tracks keep theirs
        self.regions = [r for r in self.regions
                        if not (r.track == track and self._overlaps(r, region))] + [region]
        return region

    def delete_region(self, start_frame: int, end_frame: int) -> bool:
        """'delete segment' button: mark the region covering this range deleted.
        Exact-match regions are replaced by their deleted flag; partial overlaps
        are split so only the covered part becomes deleted."""
        hit = [r for r in self.regions
               if self._overlaps(r, Region(start_frame, end_frame, 0))]
        if not hit:
            return False
        for r in hit:
            self.regions.remove(r)
            if r.start == start_frame and r.end == end_frame:
                self.regions.append(Region(r.start, r.end, r.track, True))
            else:
                # split: [r.start,s) kept-ish, [s,e) deleted, [e,r.end) kept-ish
                s, e = max(r.start, start_frame), min(r.end, end_frame)
                if r.start < s:
                    self.regions.append(Region(r.start, s, r.track, r.deleted))
                self.regions.append(Region(s, e, r.track, True))
                if e < r.end:
                    self.regions.append(Region(e, r.end, r.track, r.deleted))
        return True

    def _free_track(self, start: int, end: int) -> int:
        used = {r.track for r in self.regions
                if r.start < end and r.end > start}
        track = 0
        while track in used:
            track += 1
        return track

    def set_span_deleted(self, a: int, b: int, deleted: bool) -> None:
        """The span [a, b) becomes one deleted region (or is restored): every
        region overlapping it is removed first, so the span is exactly the
        state requested (owner 2026-11-29: delete/restore act ONLY between the
        closest markers)."""
        if b <= a:
            return
        self.regions = [r for r in self.regions if r.end <= a or r.start >= b]
        if deleted:
            self.regions.append(Region(a, b, self._free_track(a, b), True))

    def region_at(self, frame: int) -> "Region | None":
        """The region covering `frame` (markers/segment actions use it)."""
        for r in self.regions:
            if r.start <= frame < r.end:
                return r
        return None

    def set_region_deleted(self, frame: int, deleted: bool) -> bool:
        """Mark the WHOLE region covering `frame` deleted/kept.

        The old 1-frame slice left a sliver behind — the "additional red line"
        the owner saw after Delete segment, and why Restore did not clear it
        (owner report 2026-11-29).
        """
        r = self.region_at(frame)
        if r is None or r.deleted == deleted:
            return False
        self.regions[self.regions.index(r)] = Region(r.start, r.end, r.track,
                                                     deleted)
        return True

    def move_region_edges(self, old: int, new: int) -> int:
        """Move every region edge sitting on marker `old` to `new` (owner
        2026-11-30: dragging a marker must carry its deleted regions)."""
        if old == new:
            return 0
        out = []
        hit = 0
        for r in self.regions:
            start = new if r.start == old else r.start
            end = new if r.end == old else r.end
            if start != r.start or end != r.end:
                hit += 1
            if end > start:
                out.append(Region(start, end, r.track, r.deleted))
        self.regions = out
        return hit

    def restore_range(self, start_frame: int, end_frame: int) -> int:
        """Mark overlapping DELETED regions as kept again (owner 2026-11-28:
        "option to restore region for playback and final cut"). Regions are
        frozen, so they are replaced. Returns how many changed."""
        hit = 0
        out = []
        for r in self.regions:
            if r.deleted and r.start < end_frame and r.end > start_frame:
                out.append(Region(r.start, r.end, r.track, False))
                hit += 1
            else:
                out.append(r)
        if hit:
            self.regions = out
        return hit

    def remove_region(self, start_frame: int, end_frame: int) -> bool:
        """'delete marker' button: drop the region(s) overlapping this range
        (undo a mark), restoring coverage there."""
        hit = [r for r in self.regions
               if self._overlaps(r, Region(start_frame, end_frame, 0))]
        if not hit:
            return False
        for r in hit:
            self.regions.remove(r)
            s, e = max(r.start, start_frame), min(r.end, end_frame)
            if r.start < s:
                self.regions.append(Region(r.start, s, r.track, r.deleted))
            if e < r.end:
                self.regions.append(Region(e, r.end, r.track, r.deleted))
        return True

    def _next_free_track(self, start: int, end: int) -> int:
        cand = (start, end)
        for track in range(MAX_TRACKS):
            if not any(r.track == track and self._ranges_overlap(
                    (r.start, r.end), cand) for r in self.regions):
                return track
        raise ValueError("all six tracks are occupied for this range")

    @staticmethod
    def _overlaps(a: Region, b: Region) -> bool:
        """True when the two frame ranges intersect (half-open)."""
        return a.start < b.end and b.start < a.end

    @staticmethod
    def _ranges_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
        return a[0] < b[1] and b[0] < a[1]

    # --- derived ranges -----------------------------------------------------
    def deleted_ranges(self) -> list[tuple[int, int]]:
        """Union of all deleted regions, sorted, disjoint."""
        iv = sorted((r.start, r.end) for r in self.regions if r.deleted)
        out: list[list[int]] = []
        for s, e in iv:
            if out and s <= out[-1][1]:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([s, e])
        return [(s, e) for s, e in out]

    def kept_ranges(self) -> list[tuple[int, int]]:
        """Complement of deleted_ranges inside [0, duration_frames) — the
        segments Finalize concatenates (PLAN §5)."""
        out: list[list[int]] = []
        cursor = 0
        for s, e in self.deleted_ranges():
            if s > cursor:
                out.append([cursor, s])
            cursor = max(cursor, e)
        if self.duration_frames > cursor:
            out.append([cursor, self.duration_frames])
        return [(a, b) for a, b in out if b > a]

    def kept_frames(self) -> int:
        return sum(e - s for s, e in self.kept_ranges())

    # --- gap mapping (playback: output timeline <-> source timeline) --------
    def source_to_output(self, frame: int) -> Fraction | None:
        """Source frame -> position on the kept (output) timeline, or None if the
        frame lies inside a deleted range (playback skips it)."""
        if not 0 <= frame < self.duration_frames or self.is_deleted(frame):
            return None  # out-of-range or inside a deleted range
        pos = 0
        for s, e in self.kept_ranges():
            if frame < s:
                return Fraction(pos)  # before first kept range
            if frame < e:
                return Fraction(pos + frame - s)
            pos += e - s
        return Fraction(pos)  # at/after last kept range (or fully deleted source)

    def output_to_source(self, pos: Fraction) -> int:
        """Kept-timeline position -> source frame (always a kept frame).

        Fixed 2026-11-27 (executor note): the accumulator must be the OUTPUT
        length of each kept segment (the output timeline is compressed), not
        its source endpoint — with two gaps, source-end accumulation mapped
        output position 175 to source frame 325 instead of 175.
        """
        out_pos = 0   # position on the COMPRESSED output timeline
        for s, e in self.kept_ranges():
            length = e - s
            # half-open [out_pos, out_pos+length): a position AT a segment
            # end is the next segment's first frame (the compressed output
            # has no gaps); round trip with source_to_output stays exact
            if pos < out_pos + length:
                return s + int(pos - out_pos)
            out_pos += length
        # at/after the end of the kept timeline -> last kept source frame
        kept = self.kept_ranges()
        return kept[-1][1] - 1 if kept else self.duration_frames

    def is_deleted(self, frame: int) -> bool:
        return any(s <= frame < e for s, e in self.deleted_ranges())

    # --- output-SECONDS maps (the waveform widget axis, PLAN §3) -------------
    def output_seconds_to_source(self, sec: float) -> int:
        """Kept-timeline SECONDS -> source frame (frame = sec·fps, exact)."""
        return self.output_to_source(Fraction(str(sec)) * self.fps)

    def source_to_output_seconds(self, frame: int) -> float:
        """Source frame -> kept-timeline seconds (gap interiors clamp)."""
        pos = self.source_to_output(frame)
        if pos is not None:
            return float(Fraction(pos) / self.fps)
        kept = self.kept_ranges()
        acc = sum(min(e, frame) - s for s, e in kept if s <= frame)
        return acc / float(self.fps)

    # --- convenience wrappers for UI code (seconds <-> frames) ----------------
    def snap_to_frame(self, seconds: float) -> int:
        return snap_to_frame(seconds, self.fps)

    def frame_to_seconds(self, frame: int) -> float:
        return frame_to_seconds(frame, self.fps)

    # --- serialization (project sidecar, tests) ------------------------------
    def to_dict(self) -> dict:
        return {
            "fps": str(Fraction(self.fps).limit_denominator(10**6)),
            "duration_frames": self.duration_frames,
            "regions": [{"start": r.start, "end": r.end, "track": r.track,
                         "deleted": r.deleted} for r in self.regions],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "TrimModel":
        m = cls(Fraction(d["fps"]), d["duration_frames"])
        m.regions = [Region(r["start"], r["end"], r["track"], r["deleted"])
                     for r in d["regions"]]
        return m
