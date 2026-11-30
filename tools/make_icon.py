"""Generate the app icon: a film-strip frame with a pink play triangle.

No image library is available, so the PNG is written by hand (RGBA, one
deflate stream), then wrapped into .ico (Windows) and .icns (macOS) containers.
Owner: "make app icon a piece of film tape with pink triangle inside".
"""
import math
import struct
import zlib
import pathlib

S = 512
FILM = (24, 24, 28)          # film base
HOLE = (245, 245, 245)       # sprocket holes
EDGE = (60, 60, 66)
PINK = (255, 105, 180)

HOLE_W = 32
HOLE_COUNT = 7


def _hole_centres():
    body_lo, body_hi = 24, S - 24
    pitch = (body_hi - body_lo) / HOLE_COUNT
    return [body_lo + (k + 0.5) * pitch for k in range(HOLE_COUNT)]


def _in_hole(x):
    return any(abs(x - c) <= HOLE_W / 2 for c in _hole_centres())


def _frame_x_ranges():
    """(left piece, centre frame, right piece) x-ranges inside the strip."""
    body_lo, body_hi = 24, S - 24
    gutter = 18
    f_lo, f_hi = 96, S - 96                  # centre frame
    return ((body_lo, f_lo - gutter), (f_lo, f_hi),
            (f_hi + gutter, body_hi))


def _in_triangle(x, y, f_lo, f_hi):
    """Equilateral triangle, apex up, centred in the centre frame."""
    side = 0.72 * (f_hi - f_lo)
    height = side * math.sqrt(3) / 2
    cx = (f_lo + f_hi) / 2
    apex_y = (f_lo + f_hi) / 2 - height / 2
    if not (apex_y <= y <= apex_y + height):
        return False
    return abs(x - cx) <= (y - apex_y) * (side / 2) / height


def px(x, y):
    """Colour of one pixel: a film strip whose CENTRE frame carries an
    equilateral pink triangle pointing up, with partial frames (pieces of the
    same black box) on the left and right (owner 2026-11-30)."""
    body_lo, body_hi = 24, S - 24            # the strip itself
    if not (body_lo <= x <= body_hi and body_lo <= y <= body_hi):
        return 0, 0, 0, 0                    # transparent outside the strip
    # sprocket holes inside the strip, above and below the frames
    hole_lo, hole_hi = body_lo + 8, body_lo + 34
    if hole_lo <= y <= hole_hi or (S - hole_hi) <= y <= (S - hole_lo):
        # holes are laid out symmetrically about the vertical centre line
        if _in_hole(x):
            return *HOLE, 255
        return *EDGE, 255
    f_lo, f_hi = 96, S - 96
    if not (f_lo <= y <= f_hi):
        return *EDGE, 255                    # gutter row between strip and frame
    left, centre, right = _frame_x_ranges()
    if centre[0] <= x <= centre[1]:
        if _in_triangle(x, y, f_lo, f_hi):
            return *PINK, 255
        return *FILM, 255
    if left[0] <= x <= left[1] or right[0] <= x <= right[1]:
        return *FILM, 255                    # side pieces of the same box
    return *EDGE, 255                        # gutters between the frames


def write_png(path, size=S):
    raw = bytearray()
    for y in range(size):
        raw.append(0)                          # filter: none
        for x in range(size):
            r, g, b, a = px(x * S // size, y * S // size)
            raw += bytes((r, g, b, a))
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    pathlib.Path(path).write_bytes(png)
    return png

def write_ico(path, png_bytes):
    """Single-image ICO holding a PNG (Vista+ format)."""
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png_bytes), 6 + 16)
    pathlib.Path(path).write_bytes(header + entry + png_bytes)

def write_icns(path, png512, png256):
    def block(kind, data):
        return kind + struct.pack(">I", len(data) + 8) + data
    body = block(b"ic09", png512) + block(b"ic08", png256)
    pathlib.Path(path).write_bytes(b"icns" + struct.pack(">I", len(body) + 8) + body)

if __name__ == "__main__":
    out = pathlib.Path(__file__).resolve().parents[1] / "build" / "icons"
    out.mkdir(parents=True, exist_ok=True)
    big = write_png(out / "app.png", 512)
    small = write_png(out / "app-256.png", 256)
    write_ico(out / "app.ico", big)
    write_icns(out / "app.icns", big, small)
    print("wrote", *(p.name for p in sorted(out.iterdir())))
