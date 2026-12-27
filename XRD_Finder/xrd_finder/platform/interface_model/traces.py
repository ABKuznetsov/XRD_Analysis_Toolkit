"""Aligned channels in screen coordinates, with exact source indices and explicit gaps."""
from dataclasses import dataclass
import math

from ..core.scientific_core_runtime import require_scientific_core
from ..intervals import with_gaps
from ..cancellation import checkpoint


def auto_y(ys, log, *, lanes=False, zero=False):
    """Bounds in plot coordinates. Keep the low-intensity end away from the frame."""
    lo, hi = min(ys), max(ys)
    if zero and not log:
        lo = min(0, lo)
    span = hi-lo
    pad = span * (0.07 if lanes else 0.045) or (0.25 if log else abs(lo)*0.1 or 1)
    if log and span >= 1:
        # A full low-end decade for a multi-order trace. Preserve fine structure
        # when the visible subrange itself is narrower than one order.
        bottom = max(pad, min(1., span * .24))
        return lo-bottom, hi+max(pad, .09)
    return lo-pad, hi+pad


@dataclass(frozen=True)
class Trace:
    indices: tuple[int | None, ...]
    points: tuple[tuple[float, float] | None, ...]


@dataclass(frozen=True)
class TraceWindow:
    curves: dict[str, Trace]
    xlim: tuple[float, float]
    ylim: tuple[float, float]
    log: bool


def prepare_traces(x, channels, *, width, masks=(), start=0, log=False, full=False):
    """Use Core M4 for display only. X must be strictly increasing and shared by all channels."""
    if (type(width) is not int or not 1 <= width <= 65536 or type(start) is not int or start < 0
            or len(x) < 2 or not channels or any(len(y) != len(x) for y in channels.values())):
        raise ValueError("Invalid channel dimensions.")
    require_scientific_core()
    from scientific_core.data import TimeSeries
    masks = tuple(masks)
    unknown = {c for m in masks for c in m.channels} - channels.keys()
    if unknown:
        raise ValueError("Unknown channel in exclusion.")
    rows = {name: with_gaps(y, masks, name, start=start) if masks else y for name, y in channels.items()}
    checkpoint()
    series = TimeSeries(x, rows, cache_points=0)
    try:
        pixels = width if len(x) > 4 * width and not full else None
        window = series.window(x[0], x[-1], width=pixels, aggregation="m4", positive_only=log)
        curves, limits = {}, []
        for name, line in window.curves.items():
            checkpoint()
            pts = tuple((p[0], math.log10(p[1])) if p is not None else None
                        for p in line.points) if log else tuple(line.points)
            indices = tuple(None if i is None else i+start for i in line.indices)
            curves[name] = Trace(indices, pts)
            if line.bounds:
                limits.extend(map(math.log10, line.bounds) if log else line.bounds)
        if not limits:
            raise ValueError("Нет видимых значений на выбранной шкале.")
        return TraceWindow(curves, (x[0], x[-1]), auto_y(limits, log), log)
    finally:
        series.close()

