"""Phase-marker positions from Finder 1.7.8, separated from Qt painting.

These are display maxima. The scientific assignment list remains untouched.
"""
import numpy as np
from xrd_finder.finder.models import ObservedPeak, PeakAssignment
from xrd_finder.platform.cancellation import checkpoint


def _robust_noise_sigma(values: np.ndarray) -> float:
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size < 5:
        return 0.0
    differences = np.diff(finite)
    if differences.size:
        median = float(np.median(differences))
        mad = float(np.median(np.abs(differences - median)))
        sigma = 1.4826 * mad / np.sqrt(2.0)
        if np.isfinite(sigma) and sigma > 0.0:
            return sigma
    median = float(np.median(finite))
    mad = float(np.median(np.abs(finite - median)))
    sigma = 1.4826 * mad
    return sigma if np.isfinite(sigma) and sigma > 0.0 else 0.0


def _positive_grid_step(x: np.ndarray) -> float:
    steps = np.diff(np.asarray(x, dtype=float))
    steps = steps[np.isfinite(steps) & (steps > 0.0)]
    return float(np.median(steps)) if steps.size else 0.0


def _positional_marker_lines(candidate, sensitivity, *, all_lines=False):
    """Prepare display-only reflection evidence for a validated single phase."""
    if candidate is None:
        return None
    fields = ('peak_two_theta', 'peak_intensity', 'peak_h', 'peak_k', 'peak_l')
    values = [getattr(candidate, field, []) for field in fields]
    if not values[0] or any(len(value) != len(values[0]) for value in values):
        return None
    # The same slider reveals weak reference reflections as well as weak
    # observed maxima. Its value never changes positional matching tolerance.
    minimum = np.nextafter(0., 1.) if all_lines else 5.0-4.8*float(np.clip(sensitivity, 0, 100))/100.
    rows = sorted((tuple(row) for row in zip(*values, strict=True)
                   if np.isfinite(row[0]) and np.isfinite(row[1]) and row[1] >= minimum),
                  key=lambda row: row[0])
    if not rows:
        return None
    return candidate, rows, np.asarray([row[0] for row in rows], dtype=float)


def _positional_marker_assignment(observed_peak, evidence):
    if evidence is None:
        return []
    candidate, rows, positions = evidence
    angle = float(observed_peak.two_theta)
    index = int(np.searchsorted(positions, angle))
    adjacent = [i for i in (index-1, index) if 0 <= i < len(rows)]
    nearest = min(adjacent, key=lambda i: abs(positions[i]-angle))
    row = rows[nearest]
    delta = angle-float(row[0])
    # Retain the assignment builder's existing positional window. This is
    # annotation evidence, not a change to saved assignments or search scores.
    tolerance = max(.25, min(.75, max(.12, float(getattr(observed_peak, 'fwhm', 0.) or 0.)*1.35)))
    if abs(delta) > tolerance:
        return []
    return [PeakAssignment(candidate_key=candidate.candidate_key,
        phase_name=candidate.name or candidate.formula or candidate.entry_id,
        hkl=tuple(int(value) for value in row[2:]), calc_two_theta=float(row[0]),
        delta_two_theta=delta, intensity_ratio=float(row[1])/100.)]


def phase_marker_level(value) -> int:
    """Read a per-phase display preference; old projects use the standard view."""
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 50


def _marker_maxima_catalogue(x, strength, noise_sigma):
    """Describe experimental maxima throughout the complete angular range.

    Smooth by one sampled point to suppress noise on the sides of large peaks.
    Prominence, rather than absolute height on a peak's tail, orders additions.
    This list is never supplied to the finder or saved as scientific evidence.
    """
    from scipy.ndimage import gaussian_filter1d
    from scipy.signal import find_peaks, peak_prominences, peak_widths
    if len(x) < 3 or len(x) != len(strength):
        return [], None
    values = np.where(np.isfinite(strength), strength, 0.)
    step = _positive_grid_step(x)
    if step <= 0.:
        return [], None
    window = max(3, int(round(.9 / step)) | 1)
    raw_indices, _ = find_peaks(values)
    raw_prominences = peak_prominences(values, raw_indices, wlen=window)[0]
    raw_widths = peak_widths(values, raw_indices, rel_height=.5)[0] * step
    raw = (raw_indices, raw_prominences, raw_widths)
    smooth = gaussian_filter1d(values, sigma=1., mode='nearest')
    indices, properties = find_peaks(smooth, prominence=max(2.5 * noise_sigma, np.finfo(float).eps), wlen=window)
    widths = peak_widths(smooth, indices, rel_height=.5)[0] * step
    records = []
    for index, prominence, width in zip(indices, properties['prominences'], widths):
        # A tiny ripple on a high tail is not another diffraction maximum.
        if prominence < max(float(smooth[index]), 0.) * .08:
            continue
        records.append((float(prominence), ObservedPeak(float(x[index]),
            max(float(values[index]), 0.), float(width)), int(index)))
    return records, raw


def _complete_marker_catalogue(*, x, strength, noise_sigma, peak_records,
                               prepared, evidence):
    """Describe all phase-supported experimental maxima before filtering.

    One catalogue entry represents one actual local maximum, even when several
    reflections/phases coincide. Slider values never participate in detection.
    """
    detected, raw = _marker_maxima_catalogue(x, strength, noise_sigma)
    if raw is None:
        return {}, {}
    indices, prominences, widths = raw
    step = _positive_grid_step(x)
    positions = x[indices]
    proposals = []
    def measured_maximum(angle):
        if not len(indices):
            return None
        offset = int(np.searchsorted(positions, angle))
        adjacent = [i for i in (offset - 1, offset) if 0 <= i < len(indices)]
        nearest = min(adjacent, key=lambda i: abs(float(positions[i]) - angle))
        index = int(indices[nearest])
        prominence = float(prominences[nearest])
        if (abs(float(x[index]) - angle) > max(.04, step * 2.) or prominence <= 0.
                or prominence < max(float(strength[index]), 0.) * .08):
            return None
        return index, prominence, float(widths[nearest])
    original_by_maximum = {}
    for original_index, ((_, peak, _), assignments) in enumerate(zip(peak_records, prepared)):
        maximum = measured_maximum(peak.two_theta)
        if maximum is None:
            continue
        index, prominence, width = maximum
        original_by_maximum.setdefault(index, original_index)
        if assignments:
            proposals.append((index, prominence, width, assignments))
    # Include weaker maxima missing from the capped identification peak list.
    # In a mixture coincident references remain coincident annotations; no
    # scientific assignment or phase fraction is inferred or modified here.
    for _prominence, peak, _index in detected:
        maximum = measured_maximum(peak.two_theta)
        if maximum is None:
            continue
        index, prominence, width = maximum
        measured_peak = ObservedPeak(float(x[index]), max(float(strength[index]), 0.), width)
        assignments = {}
        for item in evidence:
            for assignment in _positional_marker_assignment(measured_peak, item):
                assignments[assignment.candidate_key] = assignment
        if assignments:
            proposals.append((index, prominence, width, assignments))
    catalogue, strengths, targets = {}, {}, {}
    for index, prominence, width, assignments in sorted(proposals, key=lambda row: row[1], reverse=True):
        target = targets.get(index)
        if target is None:
            target = original_by_maximum.get(index)
            measured_peak = ObservedPeak(float(x[index]), max(float(strength[index]), 0.), width)
            record = (measured_peak.intensity, measured_peak, index)
            if target is None:
                target = len(peak_records)
                peak_records.append(record)
                prepared.append({})
            else:
                # Replace a local display record, never the saved ObservedPeak.
                peak_records[target] = record
            targets[index] = target
            strengths[target] = prominence
        for key, assignment in assignments.items():
            prepared[target].setdefault(key, assignment)
            if target not in catalogue.setdefault(key, []):
                catalogue[key].append(target)
    return catalogue, strengths


def _visible_phase_maxima(indices, strengths, level, noise_sigma):
    """Apply a common height-above-background threshold across the whole scan.

    The logarithmic scale keeps useful control when the strongest peak is
    orders of magnitude higher than weak lines. 50 retains the standard
    five-sigma sensitivity; 1 leaves the strongest, 0 hides all, 100 shows all.
    """
    level = phase_marker_level(level)
    if level == 0 or not indices:
        return set()
    if level == 100:
        return set(indices)
    maximum = max(strengths[index] for index in indices)
    minimum = min(strengths[index] for index in indices)
    standard = min(maximum, max(5. * noise_sigma, np.finfo(float).eps))
    if level < 50:
        if level == 1:
            threshold = maximum
        else:
            weight = (50. - level) / 49.
            threshold = float(np.exp((1. - weight) * np.log(standard) + weight * np.log(maximum)))
    else:
        weight = (level - 50.) / 50.
        lower = min(minimum, standard)
        threshold = float(np.exp((1. - weight) * np.log(standard) + weight * np.log(lower)))
    threshold = min(threshold, maximum)
    return {index for index in indices if strengths[index] >= threshold}


def positional_marker_candidate(result, candidate_by_key):
    """A confirmed single phase can annotate positions despite intensity misfit.

    Do not infer ownership in mixtures, missing-phase fits or pending geometry.
    The returned reference is consumed only by the marker renderer.
    """
    geometry = result.position_refinement
    if (len(result.candidates) != 1 or len(candidate_by_key) != 1
            or getattr(result, 'candidate_failures', [])
            or geometry.get('zero_confirmed') is not True or geometry.get('requires_confirmation')):
        return None
    candidate = result.candidates[0]
    return candidate if (candidate.entry_id in candidate_by_key
                         and np.isfinite(candidate.scale) and candidate.scale > 0.) else None


def weak_marker_candidates(result, candidate_by_key):
    """Fitted positions for weak display annotations, including mixtures.

    The accepted global geometry and a complete fit are required. Coincident
    phases remain coincident on the figure; scientific assignments stay intact.
    """
    geometry = result.position_refinement
    if (len(result.candidates) != len(candidate_by_key)
            or getattr(result, 'candidate_failures', [])
            or geometry.get('zero_confirmed') is not True or geometry.get('requires_confirmation')):
        return []
    return [candidate for candidate in result.candidates
            if candidate.entry_id in candidate_by_key
            and np.isfinite(candidate.scale) and candidate.scale > 0.]


def display_peaks(x, raw_y, y, result, *, with_styles=False):
    keys = {c.entry_id for c in result.candidates}
    standard = _positional_marker_lines(positional_marker_candidate(result, keys), 0)
    evidence = [_positional_marker_lines(c, 0, all_lines=True) for c in weak_marker_candidates(result, keys)]
    strength = np.maximum(y - np.asarray(result.background), 0.)
    sigma = max(_robust_noise_sigma(strength), _robust_noise_sigma(raw_y))
    records = []
    for peak in result.observed_peaks:
        if np.isfinite(peak.two_theta):
            i = int(np.searchsorted(x, peak.two_theta))
            records.append((peak.intensity, peak, min(i, len(x)-1)))
    records.sort(key=lambda r: r[0], reverse=True)
    prepared = [{a.candidate_key: a for a in (peak.assignments or _positional_marker_assignment(peak, standard))}
                for _, peak, _ in records]
    checkpoint()
    catalogue, strengths = _complete_marker_catalogue(
        x=x, strength=strength, noise_sigma=sigma, peak_records=records, prepared=prepared,
        evidence=[item for item in evidence if item is not None])
    groups = []
    for candidate in result.candidates:
        key = candidate.candidate_key
        indices = _visible_phase_maxima(catalogue.get(key, []), strengths, 50, sigma)
        positions, styles = [], []
        for i in sorted(indices, key=lambda n: records[n][2]):
            _, peak, index = records[i]
            positions.append(float(x[index]))
            assignment = prepared[i][key]
            styles.append([float(assignment.intensity_ratio), float(peak.fwhm), len(prepared[i]) > 1])
        groups.append((positions, styles) if with_styles else positions)
    return groups


def saved_annotations(profile, refs, data, processed=False):
    """Read the operator's assignments and accepted reflections, never fit a scan.

    XPFF may store a smoothed pattern_y alongside a raw experimental trace.
    Its heights are not integrated Match areas. Do not reconstruct them here.
    """
    record = profile.get("calculated_result")
    return _validated_annotations(record, profile, refs, data, processed)


def pending_preview(profile, refs, data, processed=False):
    """Keep proposals apart from saved lines until a decision is available."""
    record = profile.get("pending_position_alignment")
    if not isinstance(record, dict) or not isinstance(record.get("result"), dict):
        return {}
    refinement = record["result"].get("position_refinement")
    if (not isinstance(refinement, dict) or refinement.get("requires_confirmation") is not True
            or refinement.get("zero_confirmed") or refinement.get("position_rejected")):
        return {}
    marks = _validated_annotations(record, profile, refs, data, processed)
    if not marks or not any(marks["positions"].values()):
        return {}
    signature = record.get("signature") or record["result_sha256"]
    decision = profile.get("position_alignment_decision") or {}
    if not isinstance(decision, dict) or not isinstance(signature, str):
        return {}
    accepted = decision.get("accepted") if decision.get("signature") == signature else None
    if accepted is False:
        return {}
    try:
        sigma = float(refinement.get("zero_sigma_deg") or 0.)
    except (TypeError, ValueError, OverflowError):
        return {}
    if not np.isfinite(sigma) or sigma < 0:
        return {}
    return dict(positions=marks["positions"], styles=marks["styles"],
                alignment=dict(signature=signature, zero=marks["zero"], sigma=sigma,
                               automatic=accepted is True or abs(marks["zero"]) <= .5))


def _validated_annotations(record, profile, refs, data, processed):
    from xrd_finder.io.finder_result_cache import _digest, RESULT_FORMAT_VERSION
    if not refs or not isinstance(record, dict) or record.get("format") != RESULT_FORMAT_VERSION:
        return None
    try:
        payload = record["result"]
        if payload.get("candidate_failures") or _digest(payload) != record["result_sha256"]:
            return None
        hashes = {(p["source"], p["source_id"]): p.get("structure_sha256")
                  for p in profile["result_snapshot"]["phases"]}
        ids = {r["source"]+":"+r["entry"]: r["asset"] for r in refs}
        # Early XPFF snapshots had no CIF digest. Require an exact source/id
        # match in that case. Never ignore a conflicting digest.
        for ref in refs:
            digest = hashes[ref["source"], ref["entry"]]
            if digest and digest != ref["asset"].split(".")[0]:
                return None
        x = data[:, 0]
        if not np.array_equal(x, payload["pattern_x"]) or len(payload["pattern_y"]) != len(x):
            return None
        if processed and not np.array_equal(data[:, 1], payload["pattern_y"]):
            return None
        zero, width = float(payload["global_zero_shift"]), float(payload["fwhm"])
        if not np.isfinite([zero, width]).all() or width <= 0:
            return None
        lines = {}
        for c in payload["candidates"]:
            asset = ids[c["candidate_key"]]
            angles, weights = c["peak_two_theta"], c["peak_intensity"]
            if asset in lines or not angles or len(angles) != len(weights):
                return None
            if not np.isfinite([angles, weights]).all():
                return None
            lines[asset] = dict(positions=angles, intensities=weights,
                                hkl=[list(t) for t in zip(c["peak_h"], c["peak_k"], c["peak_l"])])
        if set(lines) != set(ids.values()):
            return None
        positions = {asset: [] for asset in lines}
        styles = {asset: [] for asset in lines}
        unknown = []
        for peak in payload["observed_peaks"]:
            angle = float(peak["two_theta"])
            if not x[0] <= angle <= x[-1]:
                return None
            # Keep the strongest reflection per phase. Multiple HKLs of the
            # same phase never occupy separate sectors of a shared marker.
            assigned = {}
            for assignment in peak["assignments"]:
                asset = ids[assignment["candidate_key"]]
                ratio = float(assignment.get("intensity_ratio") or 0.)
                if not np.isfinite(ratio):
                    return None
                assigned[asset] = max(assigned.get(asset, 0.), ratio)
            if not assigned:
                unknown.append(angle)
            fwhm = float(peak.get("fwhm") or 0.)
            if not np.isfinite(fwhm):
                return None
            for asset, ratio in assigned.items():
                positions[asset].append(angle)
                styles[asset].append([ratio, fwhm, peak.get("status") == "overlapping"])
        return dict(positions=positions, styles=styles, unknown=unknown, lines=lines, zero=zero, fwhm=width)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, ArithmeticError):
        return None
