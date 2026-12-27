"""Prepare the signal for measured-peak Gain from caller-supplied data."""
from __future__ import annotations

import numpy as np

from xrd_finder.services.preprocessing_service import estimate_background


def clear_gain_column(rows):
    result = []
    for row in rows:
        copied = list(row)
        copied.extend([''] * max(0, 7-len(copied)))
        copied[6] = ''
        result.append(copied)
    return result


def peak_gain_signal(observed, *, background=None, finder_observed=None, background_removed=False,
                     scoring_source="Auto", fitted_x=None, fitted_target=None):
    """Use a coherent Fit snapshot first. Otherwise correct measured intensities once."""
    if fitted_x is not None or fitted_target is not None:
        if fitted_x is None or fitted_target is None:
            raise ValueError("Both Fit coordinates and corrected intensities are required.")
        return np.asarray(fitted_x, dtype=float), np.asarray(fitted_target, dtype=float)
    data = finder_observed if background is not None and finder_observed is not None else observed
    x = np.asarray(data[:, 0], dtype=float)
    y = np.asarray(data[:, 1], dtype=float)
    if background is not None:
        return x, y - np.interp(x, background[:, 0], background[:, 1])
    if scoring_source == "Auto" or background_removed:
        return x, y.copy()
    return x, y - np.asarray(estimate_background(x, y, degree=10, method="auto"), dtype=float)
