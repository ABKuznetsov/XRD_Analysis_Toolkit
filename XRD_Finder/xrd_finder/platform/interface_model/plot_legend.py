"""Visible plot labels shared by interactive renderers."""
from dataclasses import dataclass


COLORS = ("#1587c9", "#e27d30", "#10a18d", "#9d71e7", "#c64d76")


def pattern_color(row, index, active, accent):
    """Use the same pen and caption color in both clients."""
    style = row.get("presentation", {})
    color = COLORS[1 + index % (len(COLORS) - 1)]
    if row["id"] == active:
        color = style.get("observed") or accent
        if color == "#202124":
            color = accent
    return style.get("overlay", color)


@dataclass(frozen=True)
class LegendEntry:
    label: str
    color: str
    symbol: str = "line"


def _pattern_label(row):
    """Report unconfirmed geometry separately from the assignment symbol."""
    for group in row.get("presentation", {}).get("markers", ()):
        if group.get("pending") and group["x"]:
            return row["name"] + " · " + group.get("label", "Pending alignment")
    return row["name"]


def curve_legend(curves):
    """Only curves qualify. Markers, ticks and labels carry no legend entry."""
    order = ("observed", "individual", "preview", "background", "amorphous", "total", "difference", "unknown")
    seen = set()
    for layer in order:
        for curve in curves:
            if curve.get("layer") != layer:
                continue
            label = curve["label"].strip()
            if label.startswith("preview peaks "):
                continue
            if layer == "individual":
                label = label.removeprefix("phase ")
            for prefix in ("PDF-2", "RRUFF"):
                if label.startswith(prefix+" reference "):
                    label = label.replace(" reference ", " ", 1)
            if label and label not in seen:
                seen.add(label)
                yield LegendEntry(label, curve["color"], "phase" if layer == "individual" else "line")


def pattern_legend(rows, multi, phase_mode):
    """Rows are (pattern, rendered color), in visible order."""
    if not rows:
        return []
    entries = []
    common = {}
    for row, color in rows:
        style = row.get("presentation", {})
        names = style.get("legend", True)
        if not multi:
            if not names:
                return []
            curves = []
            if style.get("show_observed", True):
                curves.append(dict(label=_pattern_label(row), color=color, layer="observed"))
            curves.extend(style.get("draw_curves", ()))
            entries.extend(curve_legend(curves))
            break
        if names:
            entries.append(LegendEntry(_pattern_label(row), color, "pattern"))
        if phase_mode != "hidden":
            phases = dict.fromkeys((key, label, tint) for key, label, tint in style.get("phase_legend", ()) if label)
            if phase_mode == "common":
                common.update(phases)
            else:
                entries.extend(LegendEntry(label,tint,"dot") for _, label, tint in phases)
    entries.extend(LegendEntry(label,tint,"dot") for _, label, tint in common)
    return entries


def series_labels(rows, phase_mode, *, keyed=False):
    """Anchor a caption to each displayed scan. Store common phase symbols separately."""
    import numpy as np
    shared = {}
    captions = []
    for row, color in rows:
        style = row.get("presentation", {})
        title = _pattern_label(row) if style.get("legend", True) else ""
        phases = tuple(dict.fromkeys((text, tint) for _, text, tint in style.get("phase_legend", ()) if text))
        if phase_mode == "common":
            shared.update(dict.fromkeys(phases))
        if phase_mode != "individual":
            phases = ()
        if not (title or phases):
            continue
        y = np.asarray(row["y"], dtype=float)
        y = y[np.isfinite(y)]
        if y.size:
            caption = (float(np.percentile(y, 8)), title, color, phases)
            captions.append((*caption, row["id"]) if keyed else caption)
    return sorted(captions, key=lambda row: -row[0]), tuple(shared)


def caption_positions(bounds, height, header, labels):
    """Place labels above their baselines, packed inside the visible plot."""
    low, high = bounds
    placed = []
    end = header + 3
    for i, (baseline, size) in enumerate(labels):
        if not low <= baseline <= high or high <= low:
            continue
        top = (high - baseline) * height / (high - low) - size - 3
        top = max(end, top)
        placed.append((i, top))
        end = top + size + 1
    end = height - 3
    for i, top in reversed(placed):
        top = min(top, end - labels[i][1])
        if top >= header:
            yield i, top
            end = top - 1


class LabelLayout:
    """Manual offsets relative to the available plot area, independent of DPI."""
    def __init__(self):
        self.positions = {}
        self.drag = None

    def begin(self, key, pointer, origin):
        self.drag = key, pointer, origin

    def move(self, pointer, area, size):
        key, start, origin = self.drag
        limits = [max(1., a-b) for a,b in zip(area, size)]
        self.positions[key] = tuple(min(1., max(0., (o+p-s)/span))
                                    for o,p,s,span in zip(origin, pointer, start, limits))

    def resolve(self, key, initial, area, size):
        if key not in self.positions:
            return initial
        return tuple(v*max(0., a-b) for v,a,b in zip(self.positions[key], area, size))

    def reset(self):
        self.positions.clear()
        self.drag = None


def _interpolate(x, y, angle):
    from bisect import bisect_left
    i = bisect_left(x, angle)
    if not i or x[i] == angle:
        return y[i]
    return y[i-1] + (y[i] - y[i-1]) * (angle - x[i-1]) / (x[i] - x[i-1])


def marker_points(row):
    """Use each transformed scan's own angular grid and stacking offset."""
    style = row.get("presentation", {})
    if style.get("hidden") or not row["x"]:
        return
    x, y = row["x"], row["y"]
    for group in style.get("markers", ()):
        points = [(v, _interpolate(x, y, v)) for v in group["x"] if x[0] <= v <= x[-1]]
        if points:
            yield group["color"], points


def marker_symbols(row, diameter):
    """One symbol per observed maximum, with the strongest phase on the left."""
    from bisect import bisect_left, bisect_right
    import numpy as np
    style = row.get("presentation", {})
    groups = style.get("markers", ())
    if not groups or style.get("hidden") or not row["x"]:
        return
    x, y = row["x"], row["y"]
    peaks = {}
    for group in groups:
        styles = group.get("styles", ())
        for index, angle in enumerate(group["x"]):
            if not x[0] <= angle <= x[-1]:
                continue
            ratio, width, overlap = styles[index] if index < len(styles) else (0., 0., False)
            peaks.setdefault(angle, []).append((ratio, width, overlap, group))

    if not peaks:
        return
    # Finder 1.7.8 measures the offset against each trace, before stacking.
    steps = np.diff(x)
    steps = steps[steps > 0]
    step = float(np.median(steps)) if steps.size else .01
    offset = max((max(y) - min(y)) * .02, 3.)
    phase_size = max(round(diameter * 1.4), diameter + 3)
    batches = {}
    for angle, assignments in peaks.items():
        assignments.sort(key=lambda a: a[0], reverse=True)
        _, width, overlap, group = assignments[0]
        if group.get("unknown") or group.get("peaks"):
            symbol = "unknown" if group.get("unknown") else "full"
            point = (angle, _interpolate(x, y, angle))
            batches.setdefault((group["color"], symbol, diameter), []).append(point)
            continue
        radius = max(2 * step, min(.12, .30 * width))
        left, right = bisect_left(x, angle-radius), bisect_right(x, angle+radius)
        height = max(y[left:right]) if right > left else y[min(left, len(y)-1)]
        point = (angle, height + offset)
        colors = list(dict.fromkeys(g["color"] for _, _, _, g in assignments))
        count = len(colors)
        if count == 1:
            parts = ("diamond" if overlap else "full",)
        elif count == 2:
            parts = ("left", "right")
        else:
            parts = tuple((index, count) for index in range(count))
        size = phase_size if count <= 2 else max(phase_size, 3 * min(count, 6))
        for color, part in zip(colors, parts):
            batches.setdefault((color, part, size), []).append(point)
    for (color, part, size), points in batches.items():
        yield color, points, part, size
