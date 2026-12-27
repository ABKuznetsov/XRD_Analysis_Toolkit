from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
import math

import numpy as np

from xrd_finder.finder.models import FinderCandidateResult, ObservedPeak, PeakAssignment, PeakStatus
from xrd_finder.services.calculated_pattern_service import HKLPeak


_MIN_PROFILE_CONTRIBUTION_FRACTION = 0.05


def nearest_index(sorted_values: np.ndarray, value: float) -> int:
    index = int(np.searchsorted(sorted_values, value, side="left"))
    if index <= 0:
        return 0
    if index >= len(sorted_values):
        return len(sorted_values) - 1
    before = index - 1
    return before if abs(float(sorted_values[before]) - value) <= abs(float(sorted_values[index]) - value) else index


def sorted_usable_peaks(peaks: Iterable[HKLPeak], intensity_min: float = 5.0) -> tuple[list[HKLPeak], np.ndarray]:
    usable = sorted((peak for peak in peaks if peak.intensity >= intensity_min), key=lambda peak: peak.two_theta)
    positions = np.fromiter((float(peak.two_theta) for peak in usable), dtype=float, count=len(usable))
    return usable, positions


def nearest_peak_from_sorted(
    observed_two_theta: float,
    usable: list[HKLPeak],
    positions: np.ndarray,
    tolerance: float,
) -> tuple[HKLPeak, float] | None:
    if len(positions) == 0:
        return None
    index = nearest_index(positions, float(observed_two_theta))
    delta = float(observed_two_theta) - float(positions[index])
    if abs(delta) > tolerance:
        return None
    return usable[index], delta


def nearest_phase_peak(
    observed_two_theta: float,
    peaks: list[HKLPeak],
    tolerance: float,
) -> tuple[HKLPeak, float] | None:
    usable, positions = sorted_usable_peaks(peaks, intensity_min=5.0)
    return nearest_peak_from_sorted(observed_two_theta, usable, positions, tolerance)


def _profile_contribution(candidate: FinderCandidateResult, two_theta: float) -> float | None:
    """Return the candidate's fitted contribution at an observed peak."""
    positions = np.asarray(getattr(candidate, "two_theta", []) or [], dtype=float)
    profile = np.asarray(getattr(candidate, "profile", []) or [], dtype=float)
    if positions.size < 2 or positions.size != profile.size:
        return None
    finite = np.isfinite(positions) & np.isfinite(profile)
    positions = positions[finite]
    profile = profile[finite]
    if positions.size < 2:
        return None
    order = np.argsort(positions)
    positions = positions[order]
    profile = profile[order]
    contribution = float(np.interp(float(two_theta), positions, profile, left=0.0, right=0.0))
    return max(contribution, 0.0) if np.isfinite(contribution) else None


def _has_material_profile_contribution(candidate: FinderCandidateResult, observed: ObservedPeak) -> bool:
    """Reject a coincident line when its fitted phase contribution is negligible."""
    contribution = _profile_contribution(candidate, observed.two_theta)
    observed_height = max(float(getattr(observed, "intensity", 0.0) or 0.0), 0.0)
    if contribution is None or observed_height <= 0.0:
        return True
    return contribution >= observed_height * _MIN_PROFILE_CONTRIBUTION_FRACTION


def secondary_radiation_peaks(
    peaks: Iterable[HKLPeak],
    radiation: Sequence[tuple[float, float]],
    low: float,
    high: float,
) -> tuple[tuple[HKLPeak, ...], ...]:
    """Project peaks with primary-relative strengths onto the other wavelengths."""
    if len(radiation) < 2:
        return ()
    primary_wavelength, primary_weight = radiation[0]
    groups = [[] for _ in radiation[1:]]
    for peak in peaks:
        if not math.isfinite(peak.d) or peak.d <= 0.0:
            continue
        primary_argument = primary_wavelength / (2.0 * peak.d)
        if not 0.0 < primary_argument <= 1.0:
            continue
        shift = peak.two_theta - math.degrees(2.0 * math.asin(primary_argument))
        for group, (wavelength, weight) in zip(groups, radiation[1:], strict=True):
            argument = wavelength / (2.0 * peak.d)
            if not 0.0 < argument <= 1.0:
                continue
            angle = math.degrees(2.0 * math.asin(argument)) + shift
            if low <= angle <= high:
                group.append(replace(peak, two_theta=angle,
                                     intensity=peak.intensity * weight / primary_weight))
    return tuple(tuple(group) for group in groups)


class AssignmentBuilder:
    def assign_observed_peaks(
        self,
        observed_peaks: list[ObservedPeak],
        phase_peak_sets: list[tuple[FinderCandidateResult, Sequence[HKLPeak]]],
        tolerance: float,
        *,
        secondary_peaks_by_candidate: dict[str, tuple[tuple[HKLPeak, ...], ...]] | None = None,
    ) -> list[ObservedPeak]:
        assigned = []
        secondary_peaks_by_candidate = secondary_peaks_by_candidate or {}
        prepared_phase_peaks = [
            (candidate, [sorted_usable_peaks(group) for group in (
                peaks, *secondary_peaks_by_candidate.get(candidate.candidate_key, ()))])
            for candidate, peaks in phase_peak_sets
        ]
        for observed in observed_peaks:
            observed_tolerance = max(
                float(tolerance),
                min(0.75, max(0.12, float(getattr(observed, "fwhm", 0.0) or 0.0) * 1.35)),
            )
            assignments = []
            for candidate, component_peaks in prepared_phase_peaks:
                matches = []
                for index, (usable_peaks, peak_positions) in enumerate(component_peaks):
                    nearest = nearest_peak_from_sorted(
                        observed.two_theta, usable_peaks, peak_positions, observed_tolerance)
                    if nearest is not None:
                        peak, delta = nearest
                        matches.append((abs(delta), index, peak, delta))
                if not matches or not _has_material_profile_contribution(candidate, observed):
                    continue
                _, component_index, peak, delta = min(matches, key=lambda match: match[:2])
                assignments.append(
                    PeakAssignment(
                        candidate_key=candidate.candidate_key,
                        phase_name=candidate.name or candidate.formula or candidate.entry_id,
                        hkl=(int(peak.h), int(peak.k), int(peak.l)),
                        calc_two_theta=float(peak.two_theta),
                        delta_two_theta=float(delta),
                        intensity_ratio=float(max(peak.intensity, 0.0) / 100.0),
                        radiation_component_index=component_index,
                    )
                )
            if len(assignments) == 0:
                status = PeakStatus.UNKNOWN
            elif len(assignments) == 1:
                status = PeakStatus.MATCHED
            else:
                status = PeakStatus.OVERLAPPING
            assigned.append(
                ObservedPeak(
                    two_theta=observed.two_theta,
                    intensity=observed.intensity,
                    fwhm=observed.fwhm,
                    assignments=assignments,
                    status=status,
                )
            )
        return assigned
