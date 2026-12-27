"""Client-independent cursor anchoring and bounded scale changes."""
from math import exp, isfinite


def magnification(delta):
    return exp(max(-1., min(1., delta))) if isfinite(delta) else 1.


def scale_interval(bounds, anchor, factor, full_span):
    lo, hi = bounds
    if not all(map(isfinite, (lo, hi, anchor, factor, full_span))) or min(factor, full_span, hi-lo) <= 0:
        return lo, hi
    span = min(full_span * 4, max(full_span / 100000, (hi - lo) / factor))
    ratio = span / (hi - lo)
    return anchor + (lo-anchor)*ratio, anchor + (hi-anchor)*ratio


def wheel_factor(delta):
    """Finder 1.7.8 uses 90% or 110% of the X interval per wheel notch."""
    amount = max(-20., min(20., delta)) if isfinite(delta) else 0.
    return (0.9 if amount > 0 else 1.1) ** -abs(amount)


def xrd_range(bounds):
    from .plot_navigation import bounded_axis
    return bounded_axis(bounds[0], bounds[1]-bounds[0], (0., 125.))


def rectangle_zoom(bounds, box, start, end):
    """Map a client-pixel rectangle to the current data ranges, clipping at the axes."""
    left, top, width, height = box
    if width <= 0 or height <= 0 or not (left <= start[0] <= left+width and top <= start[1] <= top+height):
        return None
    x = sorted((start[0], min(left+width, max(left, end[0]))))
    y = sorted((start[1], min(top+height, max(top, end[1]))))
    if x[1]-x[0] < 4 or y[1]-y[0] < 4:
        return None
    (a,b), (c,d) = bounds
    result = (tuple(a + (px-left)*(b-a)/width for px in x),
              tuple(d - (py-top)*(d-c)/height for py in reversed(y)))
    if all(isfinite(lo) and isfinite(hi) and lo < hi for lo,hi in result):
        return result
