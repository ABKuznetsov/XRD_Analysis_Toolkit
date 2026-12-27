"""Presentation settings shared by the graph editors and both desktop clients."""
from dataclasses import dataclass
from math import isfinite, radians, sin
from types import SimpleNamespace
import re


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    default: object
    group: str
    limits: tuple = ()
    choices: tuple = ()

    @property
    def color(self):
        return isinstance(self.default, str) and self.default.startswith("#")

    def validate(self, value):
        if type(value) is not type(self.default) and not (type(self.default) is float and type(value) is int):
            raise ValueError(self.label)
        if self.limits and not self.limits[0] <= value <= self.limits[1]:
            raise ValueError(self.label)
        if self.choices and value not in dict(self.choices):
            raise ValueError(self.label)
        if self.color and not re.fullmatch("#[0-9a-fA-F]{6}", value):
            raise ValueError(self.label)
        if isinstance(value, str) and (len(value) > 500 or "\x00" in value):
            raise ValueError(self.label)


ASPECTS = ("Fit", "16:9", "3:2", "4:3", "1:1", "2:1", "4:2", "2:4", "18:6", "Custom")
LAYERS = (
    ("observed", "Experimental pattern", True),
    ("preview_sticks", "Candidate preview sticks", True),
    ("total", "Calculated total", False), ("individual", "Individual profiles", False),
    ("background", "Background", False), ("difference", "Difference curve", False),
    ("ticks", "Phase ticks below pattern", False), ("sticks", "Phase sticks on pattern", False),
    ("markers", "Assignment markers", True), ("hkl", "HKL labels", False),
    ("peak_labels", "Peak labels", False), ("unknown", "Unknown peaks", False),
)
FLAGS = ("legend", "alignment", "phase_mode", *(key for key, _, _ in LAYERS))


def options():
    title = "Title and margins"
    yield Option("title_visible", "Show title", True, title)
    yield Option("title_text", "Title (blank for automatic)", "", title)
    yield Option("title_font_size", "Title font size (pt)", 13, title, (5, 72))
    yield Option("title_color", "Title color", "#111111", title)
    for key, label in (("left", "Left margin (%)"), ("right", "Right margin (%)"),
                       ("bottom", "Bottom margin (%)"), ("top", "Top margin (%)")):
        yield Option("margin_" + key, label, 0. if key in ("left", "right") else 4., title, (0, 100))
    area = "Plot area"
    yield Option("aspect", "Aspect", "Fit", area, choices=tuple((s, s) for s in ASPECTS))
    yield Option("custom_aspect_width", "Custom width", 4., area, (.1, 100))
    yield Option("custom_aspect_height", "Custom height", 2., area, (.1, 100))
    yield Option("plot_background", "Plot background", "#ffffff", area)
    yield Option("plot_border_visible", "Show frame", True, area)
    yield Option("plot_border_color", "Frame color", "#111111", area)
    yield Option("plot_border_width", "Frame width", 1., area, (0, 8))
    yield Option("grid", "Grid", True, area)
    yield Option("grid_color", "Grid color", "#8f969e", area)
    yield Option("grid_width", "Grid width", .7, area, (.1, 6))
    yield Option("grid_alpha", "Grid opacity (0–1)", .18, area, (0, 1))
    yield Option("cursor_line", "Vertical cursor line", False, area)
    axes = "Axes and ticks"
    yield Option("label_font_size", "Axis label size (pt)", 12, axes, (5, 72))
    yield Option("tick_font_size", "Tick label size (pt)", 10, axes, (5, 72))
    yield Option("axis_color", "Axis color", "#111111", axes)
    yield Option("axis_width", "Axis width", 1.2, axes, (.1, 8))
    yield Option("tick_length", "Tick length", 5, axes, (0, 24))
    for k, label in (("x_major", "X major step (0 for auto)"), ("x_minor", "X minor step (0 for auto)"),
                     ("y_major", "Y major step (0 for auto)"), ("y_minor", "Y minor step (0 for auto)")):
        yield Option(k + "_tick_spacing", label, 0., axes, (0, 1e12))
    for side, label in (("bottom", "Bottom axis"), ("top", "Top axis"),
                        ("left", "Left axis"), ("right", "Right axis")):
        prefix = side + "_axis_"
        yield Option(prefix + "visible", "Show axis", side in ("bottom", "left"), label)
        yield Option(prefix + "values_visible", "Show tick labels", True, label)
        yield Option(prefix + "label_visible", "Show axis label", True, label)
        if side in ("bottom", "top"):
            yield Option(prefix + "scale", "Scale", "d" if side == "top" else "2theta", label,
                         choices=(("2theta", "2θ (°)"), ("d", "d (Å)")))
        yield Option(prefix + "label", "Label (blank for automatic)", "", label)
        yield Option(prefix + "unit", "Unit", "", label)
    legend = "Legend and labels"
    yield Option("legend", "Legend", True, legend)
    yield Option("legend_font_size", "Legend / XRD text size (pt)", 10, legend, (5, 72))
    yield Option("alignment", "Label alignment", "R", legend,
                 choices=(("L", "Left"), ("M", "Center"), ("R", "Right")))
    yield Option("phase_mode", "Phase legend layout", "common", legend,
                 choices=(("common", "Common to all patterns"), ("individual", "Individual per pattern"),
                          ("hidden", "Hidden")))
    for name, label, value in LAYERS:
        yield Option(name, label, value, "Layers")
    lines = "Lines and colors"
    yield Option("accent", "Observed color", "#202124", lines)
    yield Option("line_width", "Observed line width", 1.45, lines, (.1, 12))
    yield Option("observed_draw_mode", "Display", "Line", lines,
                 choices=tuple((s, s) for s in ("Line", "Scatter", "Line + scatter")))
    yield Option("calculated_color", "Calculated color", "#0b8043", lines)
    yield Option("calculated_width", "Calculated line width", 1.6, lines, (.1, 12))
    yield Option("background_color", "Background curve color", "#9aa0a6", lines)
    yield Option("background_width", "Background line width", .9, lines, (.1, 12))
    yield Option("phase_profile_width", "Phase profile width", 1.1, lines, (.1, 12))
    yield Option("phase_profile_scale", "Phase profile scale", 1., lines, (0, 2))
    yield Option("difference_fraction", "Difference lane height", .24, lines, (.05, .6))
    refs = "Reflections and markers"
    yield Option("reference_color", "Candidate color", "#226fd3", refs)
    yield Option("reference_width", "Reference width", 1.2, refs, (.1, 12))
    yield Option("stick_width", "Stick width", 1.6, refs, (.1, 12))
    yield Option("preview_stick_fraction", "Preview stick height", .16, refs, (.02, 1))
    yield Option("phase_tick_fraction", "Tick lane height", .045, refs, (.01, .18))
    yield Option("marker_size", "Marker size", 7, refs, (3, 24))
    yield Option("marker_shape", "Marker shape", "Circle", refs,
                 choices=tuple((s, s) for s in ("Circle","Triangle","Diamond","Square")))


OPTIONS = {o.key: o for o in options()}
LEGACY = frozenset(("line_width", "accent", "grid", "legend", "markers"))


def validate_graph(graph):
    if not isinstance(graph, dict) or set(graph) - (OPTIONS.keys() - LEGACY):
        raise ValueError("Invalid graph settings.")
    for key, value in graph.items():
        OPTIONS[key].validate(value)


def graph_values(prefs):
    return {k: getattr(prefs, k) if k in LEGACY else prefs.graph.get(k, opt.default) for k, opt in OPTIONS.items()}


def style(prefs):
    return SimpleNamespace(**graph_values(prefs))


def aspect_label(values, workbench):
    ratio = values["aspect"]
    if ratio == "Custom":
        return f"{values['custom_aspect_width']}:{values['custom_aspect_height']}"
    return workbench.aspects[0] if ratio == "Fit" else ratio


def axis_title(s, side, default):
    name = getattr(s, side + "_axis_label").strip()
    unit = getattr(s, side + "_axis_unit").strip()
    if not getattr(s, side + "_axis_label_visible"):
        return ""
    if not name and not unit:
        if side in ("bottom", "top"):
            return "d (Å)" if getattr(s, side + "_axis_scale") == "d" else "2θ (°)"
        return default
    if not name:
        name = default.split(" (")[0]
        if side in ("bottom", "top"):
            name = "d" if getattr(s, side + "_axis_scale") == "d" else "2θ"
    return f"{name} ({unit})" if unit else name


def tick_label(value, spacing, scale="2theta", wavelength=None):
    if scale == "d":
        if not wavelength or not 0 < value <= 180:
            return ""
        value = wavelength / (2 * sin(radians(value / 2)))
        return f"{value:.5g}"
    if abs(value) < abs(spacing) * 1e-8:
        return "0"
    return f"{value:.8g}"


def padded_bounds(bounds, s):
    """Expand actual data ranges once, before applying user zoom."""
    def pad(interval, start, end):
        lo, hi = interval
        if not isfinite(lo) or not isfinite(hi) or hi < lo:
            return 0., 1.
        if hi == lo:
            extra = max(1., abs(lo)*.01)
            lo, hi = lo-extra, hi+extra
        span = hi-lo
        return float(lo-span*start/100), float(hi+span*end/100)
    x, y = bounds
    from .zoom import xrd_range
    return xrd_range(pad(x, s.margin_left, s.margin_right)), pad(y, s.margin_bottom, s.margin_top)


def reference_bounds(data, s):
    """Keep the original sampling domain. The historic display limits include headroom."""
    x, _ = data["plot_bounds"]
    low, high = 0., 100.
    for layer in data.get("reference_layers", ()):
        base = layer.get("baseline", 0.)
        low = min(low, base)
        high = max(high, base + max(layer.get("y", layer.get("intensities", ())), default=0.))
    return padded_bounds((x, (low, high)), s)


def curve_style(curves, observed, s, background=None):
    """Style only the view. Keep the saved fit, residual and phase profiles intact."""
    if not s:
        yield from curves
        return
    pens = {
        "total": (s.calculated_color, s.calculated_width),
        "background": (s.background_color, s.background_width),
        "difference": ("#6f45a3", max(s.background_width + .4, 1.4)),
        "preview": (s.reference_color, s.reference_width),
    }
    for curve in curves:
        layer = curve.get("layer", "total")
        color, width = pens.get(layer, (curve["color"], s.phase_profile_width))
        y = curve["y"]
        if layer == "individual" and (background is not None or s.phase_profile_scale != 1.):
            # A fitted component is a contribution, measured from the fitted baseline.
            y = [(background[i] if background is not None else 0.) + v * s.phase_profile_scale
                 if v is not None and (background is None or background[i] is not None) else None
                 for i, v in enumerate(y)]
        elif layer == "difference":
            low = min(observed)
            span = max(observed) - low
            peak = max((abs(v) for v in y if v is not None), default=0.)
            factor = min(1., span * s.difference_fraction / max(peak, 1e-9))
            if background is not None:
                from numpy import nanpercentile
                low = min(low, float(nanpercentile(background, 5)))
            y = [low - span*.24 + v*factor if v is not None else None for v in y]
        yield dict(curve, y=y, color=color, width=width)


def tick_levels(s, axis, low, high, pixels):
    """Two finite tick sequences. Tiny user steps cannot allocate an unbounded array."""
    from math import ceil, floor, log10
    span = high - low
    if not (isfinite(span) and span > 0):
        return [(1., []), (.2, [])]
    base = max(span / max(2, pixels / max(40, s.tick_font_size * (7 if axis == "x" else 4))), 1e-300)
    unit = 10. ** floor(log10(base))
    auto = next((k*unit for k in (1, 2, 5, 10) if k*unit >= base), 10*unit)
    major = getattr(s, axis + "_major_tick_spacing")
    minor = getattr(s, axis + "_minor_tick_spacing")
    if major <= 0 or major < span / 512:
        major = auto
    if minor <= 0 or minor < span / 2048:
        minor = major / 5

    def values(step):
        start, stop = low / step, high / step
        if not (isfinite(start) and isfinite(stop)):
            return []
        return [v*step for v in range(ceil(start-1e-9), floor(stop+1e-9)+1)]

    return [(major, values(major)), (minor, [v for v in values(minor)
                                              if abs(v/major-round(v/major)) > 1e-7])]


def measured_bounds(rows, selected, visible, s):
    """Determine extents from curve data. Symbol pixel sizes never add X padding."""
    import numpy as np
    axes = [[], []]

    def include(axis, values):
        if len(values):
            array = np.asarray(values, dtype=float)
            if np.isfinite(array).any():
                axes[axis].extend((float(np.nanmin(array)), float(np.nanmax(array))))

    for row in rows:
        if row["id"] not in visible or "z" in row:
            continue
        p = row.get("presentation", {})
        include(0, row["x"])
        include(1, row["y"])
        if p.get("plot_bounds"):
            for i, limits in enumerate(p["plot_bounds"]):
                include(i, limits)
        if row["id"] == selected:
            for curve in p.get("draw_curves", ()):
                if "x" in curve and len(curve["x"]):
                    axes[0].extend((curve["x"][0], curve["x"][-1]))
                include(1, curve["y"])
            for angle, low, high, _ in p.get("sticks", ()):
                axes[0].append(angle)
                axes[1].extend((low, high))
    limits = tuple((min(a), max(a)) if a else default for a, default in zip(axes, ((10.,120.), (0.,100.))))
    return padded_bounds(limits, s)
