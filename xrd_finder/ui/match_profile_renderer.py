from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import numpy as np

from xrd_finder.finder import FinderCandidateInput
from xrd_finder.core.structure import CellParameters
from xrd_finder.finder.cell_parameter_estimator import FastCellParameterEstimator
from xrd_finder.io.analysis_summary_builder import result_snapshot
from xrd_finder.services.peak_cell_alignment import apply_peak_cell
from xrd_finder.ui.pattern_plot_helpers import (
    add_hkl_labels,
    join_curve_segments,
    plot_peak_intensity_sticks,
    plot_phase_marker_lane,
    plot_profile,
    visible_curve_segments,
)
from xrd_finder.ui.plot_style import PlotStyle



def _tag_plot_item(
    item,
    pattern_id: str | None,
    *,
    phase_id: str | None = None,
    candidate_id: str | None = None,
    object_id: str | None = None,
):
    try:
        item._xrd_profile_render_stage = 1
        if pattern_id is not None:
            item._xrd_pattern_id = str(pattern_id)
        if phase_id is not None:
            item._xrd_phase_id = str(phase_id)
        if candidate_id is not None:
            item._xrd_candidate_id = str(candidate_id)
        if object_id is not None:
            item._xrd_export_object_id = str(object_id)
    except Exception:
        pass
    return item


def _tag_plot_items(
    items,
    pattern_id: str | None,
    *,
    phase_id: str | None = None,
    candidate_id: str | None = None,
    object_id: str | None = None,
):
    for index, item in enumerate(items):
        _tag_plot_item(
            item,
            pattern_id,
            phase_id=phase_id,
            candidate_id=candidate_id,
            object_id=f"{object_id}-{index}" if object_id is not None else None,
        )
    return items


def _tag_new_layer_items(plot_layers: dict[str, list], before_counts: dict[str, int], pattern_id: str | None) -> None:
    for layer, count in before_counts.items():
        _tag_plot_items(plot_layers.get(layer, [])[count:], pattern_id)

def _candidate_iic_value(candidate: dict[str, str], estimate_candidate_iic: Callable[[dict[str, str]], float]) -> float:
    # PDF2 values come from the reference database. A numeric structural-cache
    # field (including old project rows) is not a traceable RIR.
    if str(candidate.get("Source") or "").upper() != "PDF2":
        return 0.0
    raw_value = candidate.get("I/Ic*", "") or candidate.get("I/Ic", "")
    text = str(raw_value).replace(",", ".").strip()
    if text.startswith("~"):
        text = text[1:]
    elif candidate.get("_IicProvenance") != "reference":
        return 0.0
    if text:
        try:
            value = float(text)
        except ValueError:
            value = 0.0
        if np.isfinite(value) and value > 0.0:
            return value
    # No synchronous calculation or unlabelled legacy estimate during drawing.
    return 0.0


def _peak_values(value, length: int, default):
    if value is None:
        return [default] * length
    try:
        values = list(value)
    except TypeError:
        values = [value]
    if len(values) < length:
        values.extend([default] * (length - len(values)))
    return values[:length]


def _safe_int(value, default: int = 0) -> int:
    try:
        if value is None:
            return default
        if isinstance(value, str) and not value.strip():
            return default
        return int(round(float(value)))
    except Exception:
        return default


def _store_estimated_cell_state(candidate: dict[str, object], candidate_result) -> None:
    for key in (
        "_EstimatedCell",
        "_CellFitPeaks",
        "_CellFitInitialRmsDeg",
        "_CellFitRmsDeg",
    ):
        candidate.pop(key, None)
    estimated_cell = getattr(candidate_result, "estimated_cell", None)
    if not isinstance(estimated_cell, dict) or not estimated_cell:
        return
    candidate["_EstimatedCell"] = {
        str(key): float(value)
        for key, value in estimated_cell.items()
        if np.isfinite(float(value))
    }
    candidate["_CellFitPeaks"] = int(getattr(candidate_result, "cell_fit_peaks", 0) or 0)
    candidate["_CellFitInitialRmsDeg"] = float(
        getattr(candidate_result, "cell_fit_initial_rms_deg", 0.0) or 0.0
    )
    candidate["_CellFitRmsDeg"] = float(
        getattr(candidate_result, "cell_fit_rms_deg", 0.0) or 0.0
    )


def resolve_candidate_initial_cell(candidate, structure=None) -> CellParameters | None:
    """Use the accepted CIF cell even when the working structure was unloaded."""
    cell = getattr(structure, "cell", None)
    if cell is not None and FastCellParameterEstimator._valid_cell(cell):
        return cell
    saved = candidate.get("_ReferenceCell")
    if not isinstance(saved, dict):
        return None
    try:
        cell = CellParameters(**{name: float(saved[name])
                                for name in ("a", "b", "c", "alpha", "beta", "gamma")})
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return cell if FastCellParameterEstimator._valid_cell(cell) else None


def store_accepted_cell_results(result, candidates, candidate_key) -> None:
    """Persist per-pattern cells on working cards, not transient render copies."""
    by_key = {item.entry_id: item for item in result.candidates}
    for candidate in candidates:
        candidate['_QuantificationError'] = getattr(result, 'quantification_error', '')
        candidate['_LeBailMessage'] = result.position_refinement.get('le_bail', {}).get('message', '')
        item = by_key.get(candidate_key(candidate))
        if item is not None:
            _store_estimated_cell_state(candidate, item)


@dataclass(slots=True)
class FinderCandidateBuildResult:
    ready: list[FinderCandidateInput]
    candidate_by_key: dict[str, dict[str, str]]
    needs_index: list[dict[str, str]]


def build_finder_candidate_inputs(
    candidates: list[dict[str, str]],
    candidate_cif_path: Callable[[dict[str, str]], Path],
    candidate_key: Callable[[dict[str, str]], str],
    candidate_phase_name: Callable[[dict[str, str]], str],
    candidate_source: Callable[[dict[str, str]], str],
    *,
    line_resolver: Callable[[dict[str, str]], object] | None = None,
    cell_resolver: Callable[[dict[str, str]], object] | None = None,
    quantification_cif_path: Callable[[dict[str, str]], Path | None] | None = None,
) -> FinderCandidateBuildResult:
    finder_candidates = []
    candidate_by_key = {}
    needs_index = []
    for candidate in candidates:
        key = candidate_key(candidate)
        candidate_by_key[key] = candidate
        source = str(candidate_source(candidate) or "").upper()
        resolution = line_resolver(candidate) if line_resolver is not None else None
        line_set = getattr(resolution, "line_set", None)
        if line_set is not None:
            try:
                local_cif = quantification_cif_path(candidate) if quantification_cif_path else None
                local_cif = str(local_cif) if local_cif is not None and Path(local_cif).is_file() else ''
            except Exception:
                local_cif=''
            finder_candidates.append(
                FinderCandidateInput(
                    reference_lines=line_set,
                    entry_id=key,
                    name=candidate_phase_name(candidate) or candidate.get("Entry", ""),
                    formula=candidate.get("Formula", ""),
                    source=source,
                    quantification_cif_path=local_cif,
                    initial_cell=cell_resolver(candidate) if cell_resolver is not None else None,
                )
            )
            continue
        incomplete_range = getattr(resolution, 'status', None) == 'incomplete'
        local_fallback = incomplete_range or (
            bool(getattr(resolution, 'needs_index', False)) and source != 'USER'
        )
        try:
            if local_fallback:
                # An obsolete/missing SQL index is not a missing structure.
                # Calculate the available project/local CIF in the background;
                # never use stale reflections or download during restoration.
                cif_path = quantification_cif_path(candidate) if quantification_cif_path is not None else None
                if cif_path is None or not Path(cif_path).is_file():
                    raise ValueError('No local structure for the requested calculation')
            else:
                cif_path = candidate_cif_path(candidate)
        except Exception:
            if bool(getattr(resolution, "needs_index", False)):
                needs_index.append(candidate)
            continue
        finder_candidates.append(
            FinderCandidateInput(
                cif_path=str(cif_path),
                entry_id=key,
                name=candidate_phase_name(candidate) or candidate.get("Entry", ""),
                formula=candidate.get("Formula", ""),
                source=candidate_source(candidate),
                initial_cell=cell_resolver(candidate) if cell_resolver is not None else None,
            )
        )
    return FinderCandidateBuildResult(finder_candidates, candidate_by_key, needs_index)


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


def draw_match_profile_result(
    *,
    result,
    candidate_by_key: dict[str, dict[str, str]],
    match_plot,
    plot_layers: dict[str, list],
    show_all_selected_patterns: bool,
    active_plot_context: dict[str, object],
    pattern_id: str | None = None,
    phase_color: Callable[[dict[str, str], int], str],
    phase_legend_label: Callable[[dict[str, str]], str],
    candidate_key: Callable[[dict[str, str]], str],
    estimate_candidate_iic: Callable[[dict[str, str]], float],
    profile_fit_quality: Callable[[np.ndarray, np.ndarray, np.ndarray], float],
    add_peak_coverage_markers: Callable[..., tuple[int, int]],
    match_scales: dict[str, float],
    match_quantities: dict[str, float],
    match_iic: dict[str, float],
    match_zero_shifts: dict[str, float],
    match_cell_scales: dict[str, float],
    match_alignment_scores: dict[str, str],
    style: PlotStyle | None = None,
    show_hkl_labels: bool = False,
    show_peak_labels: bool = False,
    show_background_line: bool = True,
    reference_wavelength: float | None = None,
    reference_structure: Callable[[dict[str, str]], object | None] | None = None,
) -> dict[str, object]:
    from scipy.ndimage import gaussian_filter1d
    style = style or PlotStyle()
    x = np.asarray(result.pattern_x, dtype=float)
    curve_segments = visible_curve_segments(x, active_plot_context.get("crop_ranges", ()))
    curve_x_parts = [x[indices] for indices in curve_segments]
    curve_x = join_curve_segments(curve_x_parts)

    def plot_fit_curve(values, color, label, width):
        curve_y = join_curve_segments([values[indices] for indices in curve_segments])
        return plot_profile(match_plot, curve_x, curve_y, color, label, width=width)

    result_observed_y = np.asarray(result.pattern_y, dtype=float)
    finite_result_y = result_observed_y[np.isfinite(result_observed_y)]
    source_min = float(np.nanmin(finite_result_y)) if finite_result_y.size else 0.0
    source_max = float(np.nanmax(finite_result_y)) if finite_result_y.size else 1.0
    try:
        target_min = float(active_plot_context.get("raw_min", source_min))
        target_max = float(active_plot_context.get("raw_max", source_max))
    except (TypeError, ValueError):
        target_min, target_max = source_min, source_max
    source_span = source_max - source_min
    target_span = target_max - target_min
    if (
        np.isfinite(source_span)
        and np.isfinite(target_span)
        and source_span > 1.0e-12
        and target_span > 1.0e-12
    ):
        intensity_scale = target_span / source_span
        intensity_intercept = target_min - source_min * intensity_scale
    else:
        intensity_scale = 1.0
        intensity_intercept = 0.0
    background = np.asarray(result.background, dtype=float) * intensity_scale + intensity_intercept
    calculated_total = np.asarray(result.calculated_total, dtype=float) * intensity_scale + intensity_intercept
    observed_y = result_observed_y * intensity_scale + intensity_intercept
    observed_ymax = float(np.nanmax(observed_y)) if observed_y.size else 100.0
    observed_ymin = float(np.nanmin(observed_y)) if observed_y.size else 0.0
    y_span = max(observed_ymax - observed_ymin, observed_ymax, float(active_plot_context.get("height", 0.0)), 1.0)
    active_plot_offset = float(active_plot_context.get("offset", 0.0))
    observed_y_plot = observed_y + active_plot_offset
    observed_ymin_plot = observed_ymin + active_plot_offset
    background_plot = background + active_plot_offset
    calculated_total_plot = calculated_total + active_plot_offset
    marker_observed_y_plot = observed_y_plot
    stick_grid, stick_ceiling = x, observed_y_plot
    try:
        display_x = np.asarray(active_plot_context.get("display_x", []), dtype=float)
        display_y = np.asarray(active_plot_context.get("display_y", []), dtype=float)
        display_mask = np.isfinite(display_x) & np.isfinite(display_y)
        display_x = display_x[display_mask]
        display_y = display_y[display_mask]
        if display_x.size >= 2 and display_x.size == display_y.size:
            order = np.argsort(display_x)
            display_x = display_x[order]
            display_y = display_y[order]
            marker_observed_y_plot = np.interp(x, display_x, display_y)
            stick_grid, stick_ceiling = display_x, display_y
    except (TypeError, ValueError):
        marker_observed_y_plot = observed_y_plot
    stick_baseline = np.full_like(stick_grid, active_plot_offset)
    tick_lane_count = sum(
        1 for phase in result.candidates
        if len(phase.peak_two_theta) and candidate_by_key.get(phase.entry_id) is not None
    )
    lane_scale = 0.4 if show_all_selected_patterns else 1.0
    lane_floor = float(np.nanmin(stick_ceiling, initial=active_plot_offset))
    display_top = float(np.nanmax(stick_ceiling, initial=active_plot_offset))
    display_height = max(display_top - lane_floor, 1.0)
    # Budget the whole band, including its clearance below the scan, as a
    # fraction of the final plot height rather than sizing each phase alone.
    band_fraction = 0.12
    band_height = display_height * band_fraction / (1.0 - band_fraction) * lane_scale
    scan_gap = min(y_span * 0.06 * lane_scale, band_height / 3.0)
    inter_lane_gap = 0.10
    lane_units = max(tick_lane_count, 1) + max(tick_lane_count - 1, 0) * inter_lane_gap
    requested_height = y_span * max(float(getattr(style, "phase_tick_fraction", 0.045)), 0.01) * lane_scale
    shift_lane_height = min(requested_height, (band_height - scan_gap) / lane_units)
    shift_lane_step = shift_lane_height * (1.0 + inter_lane_gap)
    shift_lane_top = lane_floor - scan_gap
    tick_lane_index = 0
    residual = observed_y - calculated_total
    fit_quality = profile_fit_quality(observed_y, background, calculated_total)
    residual_parts = []
    fwhm = float(getattr(result, "fwhm", 0.18) or 0.18)
    for indices, part_x in zip(curve_segments, curve_x_parts, strict=True):
        part = residual[indices]
        if len(part_x) > 2:
            step = abs(float(np.nanmedian(np.diff(part_x))))
            sigma = max(1.0, min(14.0, fwhm / max(step, 1.0e-6) / 4.0))
            part = gaussian_filter1d(part, sigma=sigma, mode="nearest")
        residual_parts.append(part)
    display_residual = join_curve_segments(residual_parts)
    phase_peak_sets: list[tuple[str, str, np.ndarray]] = []
    phase_assignment_styles: dict[str, tuple[str, str]] = {}
    phase_marker_levels = {}

    match_scales.clear()
    match_quantities.clear()
    match_iic.clear()
    match_zero_shifts.clear()
    match_cell_scales.clear()
    match_alignment_scores.clear()

    for index, candidate_result in enumerate(result.candidates):
        candidate = candidate_by_key.get(candidate_result.entry_id)
        if candidate is None:
            continue
        _store_estimated_cell_state(candidate, candidate_result)
        candidate['_QuantificationError'] = getattr(result, 'quantification_error', '')
        candidate['_LeBailMessage'] = result.position_refinement.get('le_bail', {}).get('message', '')
        key = candidate_key(candidate)
        color = phase_color(candidate, index)
        phase_label = phase_legend_label(candidate)
        phase_marker_levels[candidate_result.candidate_key] = candidate.get("_MarkerLevel", 50)
        phase_assignment_styles[str(candidate_result.candidate_key)] = (color, phase_label)
        profile = np.asarray(candidate_result.profile, dtype=float) * intensity_scale
        match_scales[key] = float(candidate_result.scale)
        quantity = candidate_result.quantity_percent
        if quantity is not None and np.isfinite(quantity):
            match_quantities[key] = float(quantity)
        else:
            match_quantities.pop(key, None)
        match_iic[key] = _candidate_iic_value(candidate, estimate_candidate_iic)
        match_zero_shifts[key] = float(result.global_zero_shift)
        match_cell_scales[key] = float(candidate_result.cell_scale)
        match_alignment_scores[key] = f"fit {fit_quality:.1f}% ({candidate_result.matched_peaks}/{candidate_result.total_peaks})"
        phase_profile_scale = max(float(getattr(style, "phase_profile_scale", 1.0)), 0.0)
        contribution_item = plot_fit_curve(
            background_plot + profile * phase_profile_scale,
            color,
            f"phase {phase_label}",
            width=style.phase.width,
        )
        _tag_plot_item(
            contribution_item,
            pattern_id,
            phase_id=key,
            object_id="phase-profile",
        )
        plot_layers["phase_profiles"].append(contribution_item)
        phase_peak_sets.append(
            (
                color,
                phase_label,
                np.asarray(candidate_result.peak_two_theta, dtype=float),
            )
        )
        peak_two_theta_values = _peak_values(candidate_result.peak_two_theta, len(candidate_result.peak_two_theta), 0.0)
        peak_count = len(peak_two_theta_values)
        reference_two_theta_values = _peak_values(
            getattr(candidate_result, "peak_reference_two_theta", None),
            peak_count,
            None,
        )
        intensity_values = _peak_values(getattr(candidate_result, "peak_intensity", None), peak_count, 100.0)
        h_values = _peak_values(getattr(candidate_result, "peak_h", None), peak_count, 0)
        k_values = _peak_values(getattr(candidate_result, "peak_k", None), peak_count, 0)
        l_values = _peak_values(getattr(candidate_result, "peak_l", None), peak_count, 0)
        tick_peaks = []
        for peak_two_theta, reference_two_theta, peak_intensity, h, k, l in zip(
            peak_two_theta_values,
            reference_two_theta_values,
            intensity_values,
            h_values,
            k_values,
            l_values,
        ):
            try:
                two_theta = float(peak_two_theta)
                if not np.isfinite(two_theta):
                    continue
            except Exception:
                continue
            try:
                reference_two_theta = two_theta if reference_two_theta is None else float(reference_two_theta)
            except Exception:
                reference_two_theta = two_theta
            try:
                intensity = float(peak_intensity)
            except Exception:
                intensity = 100.0
            tick_peaks.append(
                SimpleNamespace(
                    two_theta=two_theta,
                    reference_two_theta=reference_two_theta,
                    intensity=max(intensity, 0.0),
                    h=_safe_int(h),
                    k=_safe_int(k),
                    l=_safe_int(l),
                )
            )
        preview_height = max(y_span * float(getattr(style, "preview_stick_fraction", 0.16)), y_span * 0.015)
        if tick_peaks:
            if reference_wavelength is not None:
                # Saved matching angles can already include cell refinement
                # and scan zero. Reconstruct the original CIF positions for the lower row.
                cell = resolve_candidate_initial_cell(candidate)
                if cell is None and reference_structure is not None:
                    cell = resolve_candidate_initial_cell(candidate, reference_structure(candidate))
                if cell is not None:
                    original_peaks = apply_peak_cell(
                        tick_peaks, cell, wavelength=reference_wavelength, zero_shift=0.0,
                    )
                    if original_peaks is not None:
                        for tick, original in zip(tick_peaks, original_peaks, strict=True):
                            if original is not tick:
                                tick.reference_two_theta = original.two_theta
            shift_lane_baseline = shift_lane_top - shift_lane_height - tick_lane_index * shift_lane_step
            shift_items = plot_phase_marker_lane(
                match_plot,
                tick_peaks,
                color,
                shift_lane_baseline,
                shift_lane_height,
                None,
                0.0,
            )
            _tag_plot_items(
                shift_items,
                pattern_id,
                phase_id=key,
                object_id="phase-shift-lane",
            )
            plot_layers["phase_ticks"].extend(shift_items)
            tick_lane_index += 1
        stick_item = plot_peak_intensity_sticks(
            match_plot,
            tick_peaks,
            color,
            stick_grid,
            stick_baseline,
            preview_height,
            f"preview peaks {phase_label}",
            width=style.stick.width,
            ceiling=stick_ceiling,
            reach_ceiling=True,
        )
        _tag_plot_item(
            stick_item,
            pattern_id,
            phase_id=key,
            object_id="phase-intensity-sticks",
        )
        plot_layers["phase_peak_sticks"].append(stick_item)
        if show_hkl_labels:
            hkl_items = add_hkl_labels(
                match_plot,
                tick_peaks,
                color,
                background_plot,
                preview_height,
                limit=18,
                above_peaks=True,
                x_grid=x,
                pattern_id=pattern_id,
                phase_id=key,
            )
            _tag_plot_items(
                hkl_items,
                pattern_id,
                phase_id=key,
                object_id="phase-hkl-label",
            )
            plot_layers["hkl"].extend(hkl_items)

    if show_background_line:
        background_item = plot_fit_curve(
            background_plot,
            style.background.color or "#9aa0a6",
            "background",
            width=style.background.width,
        )
        _tag_plot_item(background_item, pattern_id, object_id="physical-background")
        plot_layers["background"].append(background_item)
    residual_peak = float(np.nanmax(np.abs(display_residual))) if display_residual.size else 0.0
    if residual_peak > 0.0:
        difference_height = max(y_span * float(getattr(style, "difference_fraction", 0.24)), y_span * 0.03)
        difference_scale = min(1.0, difference_height / max(residual_peak, 1.0e-9))
        difference_baseline = min(observed_ymin_plot, float(np.nanpercentile(background_plot, 5))) - y_span * 0.24
        difference_y = difference_baseline + display_residual * difference_scale
        difference_item = plot_profile(
            match_plot,
            curve_x,
            difference_y,
            style.difference_color,
            "difference",
            width=max(style.background.width + 0.4, 1.4),
        )
        _tag_plot_item(difference_item, pattern_id, object_id="difference-profile")
        plot_layers["difference"].append(difference_item)
    marker_layer_counts = {layer: len(plot_layers.get(layer, [])) for layer in ("coverage_markers", "peak_labels", "unknown_peaks")}
    explained, total_observed = add_peak_coverage_markers(
        x,
        marker_observed_y_plot,
        np.clip(observed_y - background, 0.0, None),
        phase_peak_sets,
        getattr(result, "observed_peaks", []),
        phase_assignment_styles,
        show_peak_labels=show_peak_labels,
        positional_marker_candidate=positional_marker_candidate(result, candidate_by_key),
        weak_marker_candidates=weak_marker_candidates(result, candidate_by_key),
        phase_marker_levels=phase_marker_levels,
    )
    _tag_new_layer_items(plot_layers, marker_layer_counts, pattern_id)
    sum_item = plot_fit_curve(
        calculated_total_plot,
        style.calculated.color or "#0b8043",
        f"{'Le Bail total' if result.position_refinement.get('le_bail', {}).get('status') == 'applied' else 'calculated total'} | fit {fit_quality:.0f}% | peaks {explained}/{total_observed}",
        width=style.calculated.width,
    )
    _tag_plot_item(sum_item, pattern_id, object_id="calculated-total")
    plot_layers["total_profile"].append(sum_item)
    return result_snapshot(
        result,
        candidate_by_key,
        fit_score_percent=fit_quality,
        explained_peaks=explained,
        total_peaks=total_observed,
    )
