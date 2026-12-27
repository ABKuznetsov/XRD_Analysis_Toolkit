from __future__ import annotations

from dataclasses import dataclass
from bisect import bisect_left, bisect_right
import math

import numpy as np


@dataclass(frozen=True, slots=True)
class MatchWeights:
    observed_coverage: float
    reference_coverage: float
    sufficient_lines: float
    alignment_seed: float

    def __post_init__(self) -> None:
        values = (
            self.observed_coverage,
            self.reference_coverage,
            self.sufficient_lines,
            self.alignment_seed,
        )
        if any(not math.isfinite(value) or value < 0.0 for value in values):
            raise ValueError("Match weights must be finite and non-negative.")
        if not math.isclose(sum(values), 1.0, rel_tol=0.0, abs_tol=1.0e-9):
            raise ValueError("Match weights must sum to one.")

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (
            self.observed_coverage,
            self.reference_coverage,
            self.sufficient_lines,
            self.alignment_seed,
        )


DEFAULT_MATCH_WEIGHTS = MatchWeights(0.44, 0.43, 0.08, 0.05)
MATCH_OBSERVED_LINE_LIMIT = 48
MATCH_REFERENCE_LINE_LIMIT = 64

# Amortize allocation over sufficiently many reference-line/shift tests.
_ALIGNMENT_BATCH_MIN = 200


@dataclass(frozen=True, slots=True)
class FingerprintMatchFeatures:
    observed_coverage: float = 0.0
    reference_coverage: float = 0.0
    sufficient_lines: float = 0.0
    alignment_seed: float = 0.0
    observed_matched: int = 0
    reference_matched: int = 0
    anchor_count: int = 0


def apply_match_weights(
    features: FingerprintMatchFeatures,
    weights: MatchWeights = DEFAULT_MATCH_WEIGHTS,
) -> float:
    score = 100.0 * (
        weights.observed_coverage * features.observed_coverage
        + weights.reference_coverage * features.reference_coverage
        + weights.sufficient_lines * features.sufficient_lines
        + weights.alignment_seed * features.alignment_seed
    )
    anchor_fraction = features.observed_matched / max(features.anchor_count, 1)
    if features.observed_matched < 3 or anchor_fraction < 0.22:
        score = min(score, 28.0)
    elif features.observed_matched < 4 or anchor_fraction < 0.32:
        score = min(score, 48.0)
    elif features.reference_matched < 3:
        score = min(score, 52.0)
    return float(min(max(score, 0.0), 100.0))


@dataclass(frozen=True, slots=True)
class FingerprintMatchResult:
    score: float = 0.0
    pair_score: float = 0.0
    line_coverage: float = 0.0
    observed_coverage: float = 0.0
    matched_lines: int = 0
    total_lines: int = 0
    q_scale: float = 1.0
    position_scale: float = 1.0
    zero_shift: float = 0.0
    profile_fwhm: float = 0.18
    features: FingerprintMatchFeatures = FingerprintMatchFeatures()


def fingerprint_match_score(
    reference_peaks,
    observed_records: list[tuple[float, float]],
    *,
    wavelength: float,
    max_reference_lines: int = MATCH_REFERENCE_LINE_LIMIT,
    max_observed_lines: int = MATCH_OBSERVED_LINE_LIMIT,
    pair_ratio_tolerance: float = 0.014,
    line_tolerance_two_theta: float = 0.55,
    refine_alignment: bool = True,
    weights: MatchWeights = DEFAULT_MATCH_WEIGHTS,
    adaptive_line_tolerance: bool = False,
    fixed_zero_shift: float | None = None,
    prepared_observed=None,
    score_only: bool = False,
) -> FingerprintMatchResult:
    """Score a candidate by a simple two-stage stick-line comparison.

    Stage 1 asks whether the candidate explains the strongest observed peaks.
    Stage 2 asks whether the candidate's own strong lines are supported by the
    observed pattern. This keeps broad auto-search understandable: a phase with
    a few accidental hits no longer scores well if it misses the observed anchors.
    """

    ref_lines = _reference_lines(reference_peaks, max_reference_lines)
    obs_lines = prepared_observed if prepared_observed is not None else _observed_lines(observed_records, max_observed_lines, wavelength)
    if len(ref_lines) < 3 or len(obs_lines) < 3:
        return FingerprintMatchResult(total_lines=len(ref_lines))
    if adaptive_line_tolerance:
        line_tolerance_two_theta = _adaptive_tolerance(
            obs_lines,
            fallback=line_tolerance_two_theta,
        )

    if refine_alignment:
        alignment, reference, observed = _best_position_alignment(
            ref_lines,
            obs_lines,
            tolerance_two_theta=line_tolerance_two_theta,
            fixed_zero_shift=fixed_zero_shift,
        )
        position_scale, zero_shift, seed_weight = alignment
        coverage, matched = reference
        observed_coverage, observed_matched = observed
        if not score_only:
            q_scale = _representative_q_scale(ref_lines, position_scale, zero_shift)
    else:
        q_scale, seed_weight = _direct_scale_estimate(
            ref_lines,
            obs_lines,
            tolerance_two_theta=line_tolerance_two_theta,
        )
        position_scale = 1.0
        zero_shift = 0.0
        (coverage, matched), (observed_coverage, observed_matched) = _q_coverages(
            ref_lines, obs_lines, q_scale, line_tolerance_two_theta,
        )
    anchor_count = min(10, len(obs_lines))
    enough_lines = min(min(matched, observed_matched) / 8.0, 1.0)
    seed_bonus = min(seed_weight / 4.0, 1.0)
    features = FingerprintMatchFeatures(
        observed_coverage=float(observed_coverage),
        reference_coverage=float(coverage),
        sufficient_lines=float(enough_lines),
        alignment_seed=float(seed_bonus),
        observed_matched=int(observed_matched),
        reference_matched=int(matched),
        anchor_count=int(anchor_count),
    )
    score = apply_match_weights(features, weights)
    if score_only:
        return FingerprintMatchResult(score=float(min(max(score, 0.),100.)))
    profile_fwhm = _matched_profile_fwhm(
        ref_lines,
        obs_lines,
        position_scale,
        zero_shift,
        tolerance_two_theta=line_tolerance_two_theta,
    )
    return FingerprintMatchResult(
        score=float(min(max(score, 0.0), 100.0)),
        pair_score=seed_bonus,
        line_coverage=coverage,
        observed_coverage=observed_coverage,
        matched_lines=matched,
        total_lines=len(ref_lines),
        q_scale=float(q_scale),
        position_scale=float(position_scale),
        zero_shift=float(zero_shift),
        profile_fwhm=float(profile_fwhm),
        features=features,
    )


@dataclass(frozen=True, slots=True)
class _Line:
    two_theta: float
    q: float
    weight: float
    fwhm: float = 0.0


@dataclass(frozen=True, slots=True)
class _LinePair:
    left: _Line
    right: _Line
    log_q_ratio: float
    log_intensity_ratio: float
    bin_key: int
    weight: float


def _reference_lines(peaks, limit: int) -> list[_Line]:
    lines = []
    for peak in peaks:
        try:
            two_theta = float(getattr(peak, "two_theta", 0.0) or 0.0)
            intensity = max(float(getattr(peak, "intensity", 0.0) or 0.0), 0.0)
        except Exception:
            continue
        if intensity < 1.0 or not 5.0 <= two_theta <= 120.0:
            continue
        # q is positive throughout the accepted angular range. Only convert
        # retained lines, preserving input order for equal strengths.
        lines.append((two_theta, intensity))
    lines.sort(key=lambda line: line[1], reverse=True)
    strongest = lines[: max(int(limit), 1)]
    max_weight = max((weight for _, weight in strongest), default=1.0)
    normalized = [_Line(angle, _q_from_two_theta(angle), max(weight / max_weight, 0.01))
                  for angle, weight in strongest]
    return sorted(normalized, key=lambda line: line.q)


def _observed_lines(records: list[tuple[float, float]], limit: int, wavelength: float) -> list[_Line]:
    lines = []
    for record in records:
        try:
            two_theta_value = getattr(record, "two_theta", None)
            two_theta = float(two_theta_value if two_theta_value is not None else record[0])
            strength_value = getattr(record, "height", None)
            if strength_value is None:
                strength_value = getattr(record, "area", None)
            strength = max(float(strength_value if strength_value is not None else record[1]), 0.0)
        except Exception:
            continue
        if strength <= 0.0 or not 5.0 <= two_theta <= 120.0:
            continue
        q = _q_from_two_theta(two_theta)
        if q > 0:
            try:
                fwhm = max(float(getattr(record, "fwhm", 0.0) or 0.0), 0.0)
            except (TypeError, ValueError):
                fwhm = 0.0
            lines.append(_Line(two_theta=two_theta, q=q, weight=strength, fwhm=fwhm))
    lines.sort(key=lambda line: line.weight, reverse=True)
    strongest = lines[: max(int(limit), 1)]
    max_weight = max((line.weight for line in strongest), default=1.0)
    normalized = [
        _Line(line.two_theta, line.q, max(line.weight / max_weight, 0.01), line.fwhm)
        for line in strongest
    ]
    return sorted(normalized, key=lambda line: line.q)


def _adaptive_tolerance(obs_lines: list[_Line], *, fallback: float) -> float:
    widths = sorted(
        line.fwhm
        for line in obs_lines
        if math.isfinite(line.fwhm) and 0.03 <= line.fwhm <= 1.2
    )
    if len(widths) < 3:
        return float(fallback)
    median = float(np.median(widths))
    return float(min(max(median * 1.7, 0.18), 0.85))


def _line_pairs(lines: list[_Line], bin_width: float) -> list[_LinePair]:
    pairs = []
    for left_index, left in enumerate(lines):
        neighbors = lines[left_index + 1 : left_index + 9]
        for right in neighbors:
            if left.q <= 0 or right.q <= left.q:
                continue
            log_q_ratio = math.log(right.q / left.q)
            if log_q_ratio <= 0.004:
                continue
            log_intensity_ratio = math.log(max(right.weight, 1.0e-6) / max(left.weight, 1.0e-6))
            weight = math.sqrt(max(left.weight, 0.0) * max(right.weight, 0.0))
            pairs.append(
                _LinePair(
                    left=left,
                    right=right,
                    log_q_ratio=log_q_ratio,
                    log_intensity_ratio=log_intensity_ratio,
                    bin_key=int(round(log_q_ratio / max(bin_width, 1.0e-6))),
                    weight=weight,
                )
            )
    return pairs


def _best_scale_cluster(votes: list[tuple[float, float]]) -> tuple[float, float]:
    if not votes:
        return 1.0, 0.0
    ordered = sorted(votes, key=lambda item: item[0])
    best_center = ordered[0][0]
    best_weight = 0.0
    half_width = 0.004
    for center, _weight in ordered:
        cluster = [(scale, weight) for scale, weight in ordered if abs(scale - center) <= half_width]
        total = sum(weight for _scale, weight in cluster)
        if total > best_weight:
            best_weight = total
            best_center = sum(scale * weight for scale, weight in cluster) / max(total, 1.0e-12)
    return float(best_center), float(best_weight)


def _direct_scale_estimate(
    ref_lines: list[_Line],
    obs_lines: list[_Line],
    *,
    tolerance_two_theta: float,
) -> tuple[float, float]:
    if not ref_lines or not obs_lines:
        return 1.0, 0.0
    votes = []
    strongest = sorted(ref_lines, key=lambda line: line.weight, reverse=True)[:24]
    observed_two_theta = np.asarray([line.two_theta for line in obs_lines], dtype=float)
    angles = np.asarray([line.two_theta for line in strongest], dtype=float)
    nearest = np.argmin(np.abs(observed_two_theta - angles[:, None]), axis=1)
    plateau, ramp = _window_parameters(tolerance_two_theta)
    for ref, index in zip(strongest, nearest, strict=True):
        obs = obs_lines[index]
        delta = abs(float(obs.two_theta) - ref.two_theta)
        if delta > tolerance_two_theta:
            continue
        scale = obs.q / max(ref.q, 1.0e-12)
        if not 0.965 <= scale <= 1.035:
            continue
        quality = _window_quality(delta, plateau, ramp)
        intensity_quality = _relative_intensity_quality(ref.weight, obs.weight)
        if intensity_quality <= 0.08:
            continue
        votes.append((scale, ref.weight * max(obs.weight, 0.05) * (0.35 + 0.65 * quality) * intensity_quality))
    return _best_scale_cluster(votes) if votes else (1.0, 0.0)


def _best_position_alignment(
    ref_lines: list[_Line],
    obs_lines: list[_Line],
    *,
    tolerance_two_theta: float,
    fixed_zero_shift: float | None = None,
) -> tuple[tuple[float, float, float], tuple[float, int], tuple[float, int]]:
    """Select the winning scale and shift, and retain coverage for final Match."""

    pivot = 45.0
    strong_reference = sorted(ref_lines, key=lambda line: line.weight, reverse=True)[:18]
    strong_observed = sorted(obs_lines, key=lambda line: line.weight, reverse=True)[:12]
    initial_shift = 0.0 if fixed_zero_shift is None else float(fixed_zero_shift)
    candidates: list[tuple[float, float, float]] = [(1.0, initial_shift, 0.0)]
    scale_candidates = (0.990, 0.994, 0.997, 1.0, 1.003, 1.006, 1.010)
    for position_scale in scale_candidates:
        if fixed_zero_shift is not None:
            candidates.append((position_scale, float(fixed_zero_shift), 0.0))
            continue
        shift_votes: list[tuple[float, float]] = []
        for ref in strong_reference:
            scaled = pivot + (ref.two_theta - pivot) * position_scale
            for obs in strong_observed:
                shift = obs.two_theta - scaled
                if abs(shift) > 0.80:
                    continue
                intensity_quality = _relative_intensity_quality(ref.weight, obs.weight)
                if intensity_quality <= 0.08:
                    continue
                shift_votes.append(
                    (
                        shift,
                        math.sqrt(max(ref.weight, 0.01) * max(obs.weight, 0.01)) * intensity_quality,
                    )
                )
        clusters: list[tuple[float, float]] = []
        for center, _weight in shift_votes:
            cluster = [(shift, weight) for shift, weight in shift_votes if abs(shift - center) <= 0.055]
            total = sum(weight for _shift, weight in cluster)
            if total <= 0.0:
                continue
            mean = sum(shift * weight for shift, weight in cluster) / total
            clusters.append((float(mean), float(total)))
        clusters.sort(key=lambda item: item[1], reverse=True)
        accepted: list[tuple[float, float]] = []
        for shift, weight in clusters:
            if any(abs(shift - existing) < 0.08 for existing, _value in accepted):
                continue
            accepted.append((shift, weight))
            if len(accepted) >= 3:
                break
        candidates.extend((position_scale, shift, weight) for shift, weight in accepted)

    # The alignment compares the strongest ten anchors. The final score
    # uses sixteen. Keep all sixteen qualities for the winning hypothesis.
    anchors = sorted(range(len(obs_lines)), key=lambda i: obs_lines[i].weight, reverse=True)[:16]
    weights = [obs_lines[i].weight for i in anchors]
    best = None
    best_score = -1.0
    metrics = _alignment_metrics(ref_lines, obs_lines, candidates, tolerance_two_theta, anchors)
    for candidate, (reference, quality, precision) in zip(candidates, metrics, strict=True):
        position_scale, zero_shift, _ = candidate
        observed_coverage, _ = _anchor_coverage(weights[:10], quality[:10])
        deformation_penalty = max(
            0.95,
            1.0 - abs(position_scale - 1.0) * 1.5 - abs(zero_shift) * 0.008,
        )
        score = (0.64 * reference[0] + 0.24 * observed_coverage + 0.12 * precision) * deformation_penalty
        if best is None or score > best_score:
            best_score = score
            best = candidate, reference, quality
    # There is always a unit-scale trial, including for fixed-zero fits.
    candidate, reference, quality = best
    return candidate, reference, _anchor_coverage(weights, quality)


def _anchor_coverage(weights, quality) -> tuple[float, int]:
    hits = 0.0
    misses = matched = 0
    for weight, value in zip(weights, quality, strict=True):
        if value <= 0.0:
            continue
        if value < 0.22 and weight >= 0.30:
            misses += 1
            if misses > 2:
                value *= 0.35
        hits += weight * value
        matched += 1
    return min(max(hits / max(sum(weights), 1.0e-12), 0.0), 1.0), matched


def _matched_profile_fwhm(
    ref_lines: list[_Line],
    obs_lines: list[_Line],
    position_scale: float,
    zero_shift: float,
    *,
    tolerance_two_theta: float,
) -> float:
    """Estimate width independently for the current candidate's matched lines."""

    observed = [line for line in obs_lines if 0.03 <= line.fwhm <= 1.2]
    if not observed:
        return 0.18
    available = set(range(len(observed)))
    widths: list[tuple[float, float]] = []
    for ref in sorted(ref_lines, key=lambda line: line.weight, reverse=True)[:24]:
        if not available:
            break
        transformed = _transform_two_theta(ref.two_theta, position_scale, zero_shift)
        index = min(available, key=lambda item: abs(observed[item].two_theta - transformed))
        if abs(observed[index].two_theta - transformed) > max(float(tolerance_two_theta), 0.05):
            continue
        available.remove(index)
        widths.append((observed[index].fwhm, math.sqrt(max(ref.weight, 0.01))))
    if len(widths) < 3:
        return 0.18
    widths.sort(key=lambda item: item[0])
    threshold = 0.5 * sum(weight for _width, weight in widths)
    accumulated = 0.0
    for width, weight in widths:
        accumulated += weight
        if accumulated >= threshold:
            return float(min(max(width, 0.05), 1.2))
    return 0.18


def _alignment_metrics(ref_lines, obs_lines, candidates, tolerance, anchors):
    """Reuse the same line pairs across all trial shifts for this card.

    The angular envelope is only a prefilter. Test each transformed distance
    against the original tolerance and accumulate in the original line order.
    """
    scales, shifts, _ = zip(*candidates)
    min_scale, max_scale = min(scales), max(scales)
    min_shift, max_shift = min(shifts), max(shifts)
    anchor_index = {i: rank for rank, i in enumerate(anchors)}
    reference_total = max(sum(r.weight for r in ref_lines), 1.0e-12)
    strongest = sorted(range(len(ref_lines)), key=lambda i: ref_lines[i].weight, reverse=True)[:16]
    precision_weights = [(i, max(ref_lines[i].weight, 0.01) ** 0.6) for i in strongest]
    ordered = sorted(enumerate(obs_lines), key=lambda pair: pair[1].two_theta)
    positions = [o.two_theta for _, o in ordered]
    windows = []
    for i, ref in enumerate(ref_lines):
        a = _transform_two_theta(ref.two_theta, min_scale, 0.0)
        b = _transform_two_theta(ref.two_theta, max_scale, 0.0)
        left = math.nextafter(min(a, b) + min_shift - tolerance, -math.inf)
        right = math.nextafter(max(a, b) + max_shift + tolerance, math.inf)
        pairs = []
        for j, obs in ordered[bisect_left(positions, left):bisect_right(positions, right)]:
            # Intensity thresholds are directional. Each pair can contribute
            # to reference coverage and to coverage of the strongest anchors.
            anchor = anchor_index.get(j)
            forward = _relative_intensity_quality(obs.weight, ref.weight)
            reverse = _relative_intensity_quality(ref.weight, obs.weight) if anchor is not None else None
            pairs.append((obs.two_theta, forward, anchor, reverse))
        if pairs:
            windows.append((i, ref.two_theta, ref.weight, pairs))

    # Bound the temporary arrays to one standard card and the unit trial
    # plus three shifts per scale. Short cards use the scalar loop below.
    if (len(windows) * len(candidates) >= _ALIGNMENT_BATCH_MIN and len(candidates) <= 1 + 7 * 3
            and len(ref_lines) <= MATCH_REFERENCE_LINE_LIMIT
            and len(obs_lines) <= MATCH_OBSERVED_LINE_LIMIT
            and math.isfinite(reference_total) and math.isfinite(tolerance)
            and all(math.isfinite(s) for s in shifts)
            and all(math.isfinite(o.weight) for o in obs_lines)):
        yield from _batched_alignment_metrics(
            windows, scales, shifts, len(anchors), reference_total, precision_weights, tolerance,
        )
        return

    plateau, ramp = _window_parameters(tolerance)
    precision_scale = max(tolerance, 1.0e-6)
    for scale, shift, _ in candidates:
        nearest = [math.inf] * len(ref_lines)
        quality = [0.0] * len(anchors)
        hits = 0.0
        matched = 0
        for i, angle, weight, pairs in windows:
            center = _transform_two_theta(angle, scale, shift)
            best = 0.0
            for position, forward, anchor, reverse in pairs:
                delta = abs(position - center)
                if delta > tolerance:
                    continue
                if delta < nearest[i]:
                    nearest[i] = delta
                factor = 0.35 + 0.65 * _window_quality(delta, plateau, ramp)
                if factor * forward > best:
                    best = factor * forward
                if anchor is not None and factor * reverse > quality[anchor]:
                    quality[anchor] = factor * reverse
            if best > 0.0:
                hits += weight * best
                matched += 1

        weighted = total = 0.0
        for i, weight in precision_weights:
            if nearest[i] <= tolerance:
                weighted += weight * max(0.0, 1.0 - nearest[i] / precision_scale)
                total += weight
        precision = weighted / total if total > 0.0 else 0.0
        coverage = min(max(hits / reference_total, 0.0), 1.0)
        yield (coverage, matched), quality, precision


def _batched_alignment_metrics(windows, scales, shifts, nanchors, total, precision_weights, tolerance):
    """One row per potentially matching pair, one column per alignment.

    Use the same arithmetic, pair order and ordered accumulation as the scalar
    path. In particular np.sum may reorder the floating point additions.
    """
    starts, angles, weights, pairs = [], [], [], []
    index = {}
    for i, angle, weight, group in windows:
        index[i] = len(starts)
        starts.append(len(pairs))
        weights.append(weight)
        angles.extend([angle] * len(group))
        pairs.extend(group)
    positions, forward, anchors, reverse = zip(*pairs)
    centers = 45.0 + (np.asarray(angles)[:, None] - 45.0) * scales + shifts
    delta = np.abs(np.asarray(positions)[:, None] - centers)
    plateau, ramp = _window_parameters(tolerance)
    factor = 0.35 + 0.65 * np.clip(1.0 - (delta - plateau) / ramp, 0.0, 1.0)
    factor[delta > tolerance] = 0.0
    best = np.maximum.reduceat(factor * np.asarray(forward)[:, None], starts, axis=0)
    hits = np.add.accumulate(best * np.asarray(weights)[:, None], axis=0)[-1]
    coverage = np.clip(hits / total, 0.0, 1.0).tolist()
    matched = np.count_nonzero(best, axis=0).tolist()

    # Several reference lines may point to the same observed anchor.
    # Indexed assignment alone would retain only the last of those pairs.
    quality = np.zeros((nanchors, len(scales)))
    selected = [i for i, rank in enumerate(anchors) if rank is not None]
    if selected:
        back = factor[selected] * np.asarray([reverse[i] for i in selected])[:, None]
        np.maximum.at(quality, [anchors[i] for i in selected], back)

    # Precision follows reference strength order, unlike coverage.
    precision = np.zeros(len(scales))
    strong = [(index[i], w) for i, w in precision_weights if i in index]
    if strong:
        rows, strong_weights = zip(*strong)
        distances = np.minimum.reduceat(delta, starts, axis=0)[list(rows)]
        terms = np.asarray(strong_weights)[:, None] * (distances <= tolerance)
        scale = max(tolerance, 1.0e-6)
        weighted = np.add.accumulate(terms * np.maximum(0.0, 1.0 - distances / scale), axis=0)[-1]
        denominator = np.add.accumulate(terms, axis=0)[-1]
        np.divide(weighted, denominator, out=precision, where=denominator > 0.0)
    yield from zip(zip(coverage, matched, strict=True), quality.T.tolist(), precision.tolist(), strict=True)


def _q_coverages(ref_lines, obs_lines, q_scale, tolerance):
    """Calculate both directed coverages from one pass over the scaled pairs."""
    anchors = sorted(range(len(obs_lines)), key=lambda j: obs_lines[j].weight, reverse=True)[:16]
    anchor_rank = {j: rank for rank, j in enumerate(anchors)}
    quality = [0.0] * len(anchors)
    positions = _line_position_index(obs_lines)
    plateau, ramp = _window_parameters(tolerance)
    hits = 0.0
    matched = 0
    for ref in ref_lines:
        angle = _two_theta_from_q(ref.q * q_scale)
        if angle is None:
            continue
        # Expand the window by one ULP and retain the exact tolerance test.
        if positions is None:
            nearby = range(len(obs_lines))
        else:
            first = bisect_left(positions, math.nextafter(angle - tolerance, -math.inf))
            last = bisect_right(positions, math.nextafter(angle + tolerance, math.inf))
            nearby = range(first, last)
        best = 0.0
        for j in nearby:
            obs = obs_lines[j]
            delta = abs(obs.two_theta - angle)
            if delta > tolerance:
                continue
            factor = 0.35 + 0.65 * _window_quality(delta, plateau, ramp)
            best = max(best, factor * _relative_intensity_quality(obs.weight, ref.weight))
            rank = anchor_rank.get(j)
            if rank is not None:
                reverse = _relative_intensity_quality(ref.weight, obs.weight)
                quality[rank] = max(quality[rank], factor * reverse)
        if best > 0.0:
            hits += ref.weight * best
            matched += 1
    total = max(sum(line.weight for line in ref_lines), 1.0e-12)
    coverage = float(min(max(hits / total, 0.0), 1.0))

    weights = [obs_lines[i].weight for i in anchors]
    hits = 0.0
    anchor_matches = 0
    for weight, value in zip(weights, quality, strict=True):
        if value > 0.0:
            hits += weight * value
            anchor_matches += 1
    anchor_coverage = float(min(max(hits / max(sum(weights), 1.0e-12), 0.0), 1.0))
    return (coverage, matched), (anchor_coverage, anchor_matches)


def _relative_intensity_quality(reference_weight: float, observed_weight: float) -> float:
    reference = max(float(reference_weight), 1.0e-6)
    observed = max(float(observed_weight), 1.0e-6)
    ratio = min(reference, observed) / max(reference, observed)
    if observed >= 0.55 and reference < 0.08:
        return 0.10
    if observed >= 0.30 and reference < 0.04:
        return 0.14
    return float(min(max(0.18 + 0.82 * (ratio ** 0.42), 0.0), 1.0))


def _line_position_index(lines):
    positions = tuple(line.two_theta for line in lines)
    return positions if all(a <= b for a, b in zip(positions, positions[1:])) else None


def _window_parameters(tolerance_two_theta: float) -> tuple[float, float]:
    tolerance = max(float(tolerance_two_theta), 1.0e-6)
    plateau = min(0.20, tolerance * 0.45)
    return plateau, max(tolerance - plateau, 1.0e-6)


def _window_quality(delta: float, plateau: float, ramp: float) -> float:
    if delta <= plateau:
        return 1.0
    return max(1.0 - (delta - plateau) / ramp, 0.0)


def _q_from_two_theta(two_theta: float) -> float:
    theta = math.radians(float(two_theta) / 2.0)
    return math.sin(theta)


def _transform_two_theta(two_theta: float, position_scale: float, zero_shift: float) -> float:
    pivot = 45.0
    return pivot + (float(two_theta) - pivot) * float(position_scale) + float(zero_shift)


def _representative_q_scale(
    ref_lines: list[_Line],
    position_scale: float,
    zero_shift: float,
) -> float:
    if not ref_lines:
        return 1.0
    representative = float(np.median([line.two_theta for line in ref_lines]))
    original_q = _q_from_two_theta(representative)
    transformed_q = _q_from_two_theta(_transform_two_theta(representative, position_scale, zero_shift))
    return transformed_q / max(original_q, 1.0e-12)


def _two_theta_from_q(q_value: float) -> float | None:
    argument = float(q_value)
    if not 0.0 < argument < 1.0:
        return None
    return math.degrees(2.0 * math.asin(argument))
