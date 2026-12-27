"""Sampling of one measured curve, independent of projects and renderers."""
from __future__ import annotations

import numpy as np


def _samples(x, y):
    x, y = np.asarray(x), np.asarray(y)
    if x.ndim != 1 or x.shape != y.shape:
        raise ValueError("Expected equally sized 1D arrays.")
    return x, y


def pattern_window(x, y, *, low: float, high: float) -> tuple[np.ndarray, np.ndarray]:
    """Keep the original coordinates and intensities in an inclusive angle range."""
    x, y = _samples(x, y)
    keep = (x >= low) & (x <= high)
    if keep.sum() < 2:
        raise ValueError("В выбранном диапазоне меньше двух точек.")
    return x[keep], y[keep]


def peak_envelope(x, y, *, max_points: int = 1600) -> tuple[np.ndarray, np.ndarray]:
    """Preserve both endpoints and local extrema in acquisition order for display."""
    x, y = _samples(x, y)
    if max_points < 4:
        raise ValueError("At least four points are required for an envelope.")
    if len(x) <= max_points:
        return x, y
    blocks = (max_points - 2) // 2
    step = (len(x) + blocks - 1) // blocks
    n = len(x) // step * step
    values = y[:n].reshape(-1, step)
    offsets = np.arange(0, n, step)
    idx = np.r_[0, offsets + values.argmin(axis=1), offsets + values.argmax(axis=1), len(x) - 1]
    if n < len(x):
        idx = np.r_[idx, n + y[n:].argmin(), n + y[n:].argmax()]
    idx = np.unique(idx)
    return x[idx], y[idx]
