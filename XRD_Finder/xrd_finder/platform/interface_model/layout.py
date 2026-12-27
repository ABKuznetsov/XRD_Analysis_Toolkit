"""Portable relative sizes. Invalid or collapsed panels fall back to the product layout."""
import math


def normalized_proportions(values, count):
    if not isinstance(values, (list, tuple)) or len(values) != count or count < 1:
        return None
    try:
        if any(isinstance(value, bool) for value in values):
            return None
        numbers = [float(value) for value in values]
        if not all(math.isfinite(value) and value > 0 for value in numbers):
            return None
        largest = max(numbers)
        scaled = [value/largest for value in numbers]
        total = sum(scaled)
        result = [value/total for value in scaled]
        return result if all(value > 0 for value in result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def panel_sizes(values, count, extent=10000):
    proportions = normalized_proportions(values, count)
    if not proportions:
        return None
    if type(extent) is not int or extent < count:
        raise ValueError("Too little space for panels.")
    # Largest remainders with a one-pixel minimum.
    exact = [v * extent for v in proportions]
    sizes = [max(1, int(v)) for v in exact]
    delta = extent - sum(sizes)
    if delta >= 0:
        for i in sorted(range(count), key=lambda i: exact[i]-sizes[i], reverse=True)[:delta]:
            sizes[i] += 1
    else:
        for _ in range(-delta):
            i = max((i for i in range(count) if sizes[i] > 1), key=lambda i: sizes[i]-exact[i])
            sizes[i] -= 1
    return sizes


def column_sizes(saved, defaults, extent=0):
    """Undo oversized stretch-last sections left by previously collapsed splitters."""
    ratios = normalized_proportions(saved, len(defaults))
    total = sum(defaults)
    if not ratios or ratios[-1] > max(.35, defaults[-1] / total * 2.5):
        return list(defaults)
    # Reuse the actual viewport so every restart does not shrink the first columns.
    return panel_sizes(ratios, len(defaults), max(total, extent))


LAYOUT_HINT = "On: resize panels and columns. Off: save and lock sizes."


def workspace_sizes(key, saved, defaults, extent):
    """Restore proportions in actual logical pixels, ignoring collapsed legacy layouts."""
    fractions = normalized_proportions(saved, len(defaults))
    if key == "main" and len(defaults) == 3:
        if fractions and (fractions[1] < .35 or fractions[2] > .50 or fractions[0] > .35):
            fractions = None
        sizes = panel_sizes(fractions, 3, extent) if fractions else defaults
        left = max(min(180, extent // 5), min(sizes[0], extent // 3))
        right = max(min(370, extent * 3 // 10), min(sizes[2], extent * 42 // 100))
        return [left, extent - left - right, right]
    if fractions and min(fractions) < .1:
        fractions = None
    return panel_sizes(fractions or defaults, len(defaults), extent)
