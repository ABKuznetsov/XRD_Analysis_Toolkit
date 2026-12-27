"""Linear SNR metrics. All estimates are made in measurement coordinates."""
from hashlib import sha256
import math
import numpy as np

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.finder.gain_evidence import estimate_noise_sigma, phase_signal_to_noise


def scan_quality(y):
    """Quick, baseline-relative estimate at import, before display transforms."""
    values = np.asarray(y, dtype="<f8")
    if len(values) < 7 or not np.isfinite(values).all():
        return None

    def calculate():
        differences = np.diff(values)
        sigma = float(1.4826 * np.median(np.abs(differences - np.median(differences))) / math.sqrt(2.))
        if not math.isfinite(sigma) or sigma <= 0.:
            return None
        signal = float(np.max(values) - np.median(values))
        ratio = signal / sigma
        if not math.isfinite(ratio):
            return None
        return dict(snr=ratio, sigma=sigma, method="max-minus-median/mad-diff-v1")

    return incremental("xrd.scan_snr", [sha256(values.tobytes()).hexdigest()], calculate)


def phase_quality(x, residual, result, dependencies):
    def calculate():
        if len(x) < 5 or estimate_noise_sigma(residual) <= 1.e-9:
            return [None] * len(result.candidates)
        values = []
        for candidate in result.candidates:
            checkpoint()
            if not len(candidate.peak_two_theta):
                values.append(None)
                continue
            value = phase_signal_to_noise(x=x, residual_after=residual,
                candidate_curve=candidate.profile, peak_positions=candidate.peak_two_theta,
                peak_amplitudes=candidate.peak_intensity, fwhm=candidate.fwhm or result.fwhm)
            values.append(value if math.isfinite(value) else None)
        return values

    return incremental("xrd.phase_snr", dependencies, calculate)
