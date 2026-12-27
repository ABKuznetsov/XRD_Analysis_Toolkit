"""Weighted fit score for two background-corrected profiles."""
import numpy as np


def fit_weights(corrected_y: np.ndarray) -> np.ndarray:
    from scipy.signal import find_peaks
    y = np.asarray(corrected_y, dtype=float)
    if len(y) == 0:
        return np.ones_like(y)
    scale = max(float(np.nanpercentile(y, 98)), 1.0)
    weights = 0.15 + np.clip(y / scale, 0.0, 1.0) ** 0.7
    peak_indices, _properties = find_peaks(
        y,
        prominence=max(scale * 0.015, float(np.nanstd(y)) * 2.0, 1.0),
        distance=max(3, len(y) // 1000),
    )
    half_width = max(2, len(y) // 900)
    for index in peak_indices:
        left = max(0, index - half_width)
        right = min(len(y), index + half_width + 1)
        weights[left:right] *= 3.0
    return weights


def corrected_profile_fit_quality(observed_corrected: np.ndarray, calculated_corrected: np.ndarray) -> float:
    observed_corrected = np.clip(np.asarray(observed_corrected, dtype=float), 0.0, None)
    calculated_corrected = np.clip(np.asarray(calculated_corrected, dtype=float), 0.0, None)
    if len(observed_corrected) == 0 or float(np.nanmax(observed_corrected)) <= 0:
        return 0.0
    if len(calculated_corrected) != len(observed_corrected):
        return 0.0
    weights = fit_weights(observed_corrected)
    residual = observed_corrected - calculated_corrected
    numerator = float(np.nansum(weights * residual * residual))
    denominator = float(np.nansum(weights * observed_corrected * observed_corrected))
    if denominator <= 0:
        return 0.0
    return float(np.clip(100.0 * (1.0 - numerator / denominator), 0.0, 100.0))
