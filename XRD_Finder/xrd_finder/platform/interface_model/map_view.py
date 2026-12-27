"""RGB raster and pixel-to-cell mapping without GUI objects."""
from dataclasses import dataclass
from math import isfinite

from ..cancellation import checkpoint


_RAMP = [(32, 18, 75), (53, 63, 144), (33, 129, 158), (26, 176, 138), (140, 211, 85), (255, 235, 82)]


def _color(index):
    i = min(4, index // 51)
    t = (index - i * 51) / 51
    return bytes(round(a * (1 - t) + b * t) for a, b in zip(_RAMP[i], _RAMP[i+1]))


_COLORS = tuple(map(_color, range(256)))


class Heatmap:
    def __init__(self, values, shape, pitch=None):
        self.rows, self.columns = shape
        if not all(type(n) is int and n > 0 for n in shape) or len(values) != self.rows * self.columns:
            raise ValueError("Invalid map shape.")
        dx, dy = pitch if pitch is not None else (1, 1)
        if not (dx > 0 and dy > 0):
            raise ValueError("Invalid pixel pitch.")
        self.aspect = (self.columns / self.rows) * (dx / dy)
        if not isfinite(self.aspect) or self.aspect <= 0:
            raise ValueError("Invalid spatial calibration.")
        if not all(isfinite(v) for v in values):
            raise ValueError("Invalid cell value.")
        self.low, self.high = min(values), max(values)
        span = self.high - self.low
        if not isfinite(span):
            raise ValueError("Map value range overflow.")
        indices = bytearray()
        for start in range(0, len(values), 8192):
            checkpoint()
            if span:
                indices.extend(round((v - self.low) / span * 255) for v in values[start:start+8192])
            else:
                indices.extend(bytes([128]) * min(8192, len(values)-start))
        self._indices = bytes(indices)
        self._cache = None

    def raster(self, width, height):
        """Nearest cell sampling keeps measured pixel boundaries visible."""
        if (type(width) is not int or type(height) is not int or min(width, height) <= 0
                or max(width, height) > 32768 or width * height > 32_000_000):
            raise ValueError("Invalid raster dimensions.")
        if self._cache and self._cache[:2] == (width, height):
            return self._cache[2]
        columns = [int((x + .5) * self.columns / width) for x in range(width)]
        rows = []
        prev = None
        for y in range(height):
            checkpoint()
            offset = int((y + .5) * self.rows / height) * self.columns
            if prev != offset:
                row = b"".join(_COLORS[self._indices[offset + col]] for col in columns)
                prev = offset
            rows.append(row)
        self._cache = width, height, b"".join(rows)
        return self._cache[2]


@dataclass(frozen=True)
class MapRect:
    x: int
    y: int
    w: int
    h: int
    columns: int
    rows: int

    def __post_init__(self):
        if not all(type(n) is int and n > 0 for n in (self.w, self.h, self.columns, self.rows)):
            raise ValueError("Invalid map rectangle.")

    def cell(self, x, y, clamp=False):
        if not clamp and not (self.x <= x < self.x + self.w and self.y <= y < self.y + self.h):
            return None
        return (max(0, min(self.columns - 1, (2*(x - self.x)+1) * self.columns // (2*self.w))),
                max(0, min(self.rows - 1, (2*(y - self.y)+1) * self.rows // (2*self.h))))

    def outline(self, box):
        x, y, right, bottom = box
        return (self.x + x*self.w/self.columns, self.y + y*self.h/self.rows,
                self.x + right*self.w/self.columns, self.y + bottom*self.h/self.rows)


def drag_box(start, end):
    return min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0])+1, max(start[1], end[1])+1


