from __future__ import annotations

from xrd_finder.services.gain_peak_width import estimate_profile_fwhm

from dataclasses import dataclass, field, replace
from math import ceil

import numpy as np
import pyqtgraph as pg
from PySide6.QtGui import QFont

from xrd_finder.finder.context import CalculationContext
from xrd_finder.finder.profile_calculator import array_fingerprint
from xrd_finder.ui.hkl_labels import HklLabelItem, primary_hkl_peaks


@dataclass(slots=True)
class CalculatedPlotItems:
    profile_items: list[object] = field(default_factory=list)
    peak_items: list[object] = field(default_factory=list)
    hkl_items: list[object] = field(default_factory=list)


def remove_plot_legend(plot: pg.PlotWidget):
    legend = getattr(plot.plotItem, "legend", None)
    if legend is not None:
        try:
            legend.scene().removeItem(legend)
        except Exception:
            pass
    plot.plotItem.legend = None
    return None


def ensure_right_legend(plot: pg.PlotWidget, clear: bool = False):
    legend = getattr(plot.plotItem, "legend", None)
    if legend is not None and legend.scene() is None:
        plot.plotItem.legend = None
        legend = None
    if legend is None:
        legend = plot.addLegend(offset=(-12, 12))
    elif clear:
        legend.clear()
    legend.setVisible(True)
    legend.anchor(itemPos=(1, 0), parentPos=(1, 0), offset=(-12, 12))
    try:
        legend.setLabelTextColor("#111111")
    except Exception:
        pass
    try:
        legend.setLabelTextSize("10pt")
    except Exception:
        pass
    return legend


def calculate_profile_for_structure(calculator, structure, x, instrument):
    from xrd_finder.services.cristma_powder_adapter import CristmaPowderError

    wavelength = instrument.radiation.components[0].wavelength_angstrom
    low, high = float(x[0]), float(x[-1])
    context = CalculationContext(
        wavelength=wavelength,
        primary_wavelength=wavelength,
        fwhm=0.0,
        two_theta_min=low,
        two_theta_max=high,
        x_grid_fingerprint=array_fingerprint(x),
        include_kalpha2=instrument.radiation.mode == "kalpha_doublet",
        instrument_profile_key=instrument.calculation_key(),
    )
    adapter = calculator.line_calculator.cristma_adapter
    support_limit = min(179.999, ceil(adapter._profile_upper_support(x, instrument) * 2.0) / 2.0)
    if structure.source_path:
        try:
            # Prepare the reflections needed by the wings in the first pass.
            line_context = replace(context, two_theta_min=0.001, two_theta_max=support_limit)
            _, lines = calculator.line_calculator.candidate_structure_and_lines(
                structure.source_path, line_context, use_lp=True,
                instrument_profile=instrument, cell_override=structure.cell,
            )
            y = calculator.profile_from_lines(lines, x, context, instrument_profile=instrument)
            peaks = lines.peaks
        except (OSError, ValueError, CristmaPowderError):
            # Older projects can contain a parsed structure without a usable CIF file.
            peaks = None
    else:
        peaks = None
    if peaks is None:
        peaks = calculator.calculated_pattern_service.calculate_sticks(
            structure, wavelength=wavelength, two_theta_min=0.001,
            two_theta_max=support_limit, use_lp=instrument.geometry.apply_lorentz_polarization,
        )
        y = calculator.profile_from_peaks(peaks, x, context, instrument_profile=instrument)
    visible_peaks = [peak for peak in peaks if low <= peak.two_theta <= high]
    maximum = max((peak.intensity for peak in visible_peaks), default=0.0)
    if maximum > 0.0:
        visible_peaks = [replace(peak, intensity=100.0 * peak.intensity / maximum) for peak in visible_peaks]
    return x, y, visible_peaks


def scale_profile_to_reference(y, reference_max: float) -> np.ndarray:
    y = np.asarray(y, dtype=float)
    max_y = float(np.nanmax(y)) if len(y) else 0.0
    if max_y <= 0:
        return y
    return y / max_y * max(reference_max, 1.0)




def _set_legend_label(item, label: str | None):
    if label:
        try:
            item._xrd_legend_label = str(label)
        except Exception:
            pass
    return item


def plot_profile(plot: pg.PlotWidget, x, y, color: str, label: str, width: float = 1.5):
    return _set_legend_label(plot.plot(x, y, pen=pg.mkPen(color, width=width)), label)


def visible_curve_segments(x: np.ndarray, ranges) -> list[slice | np.ndarray]:
    if not ranges:
        return [slice(None)]
    segments = []
    for start, end in ranges:
        indices = np.flatnonzero((x >= start) & (x <= end))
        if indices.size:
            segments.append(indices)
    return segments


def join_curve_segments(parts: list[np.ndarray]) -> np.ndarray:
    """Insert pen lifts between visible parts of a curve for display."""
    if not parts:
        return np.empty(0, dtype=float)
    if len(parts) == 1:
        return parts[0]
    with_breaks = [parts[0]]
    for part in parts[1:]:
        with_breaks.extend(([np.nan], part))
    return np.concatenate(with_breaks)


def hkl_stick_arrays(peaks, baseline: float, height: float):
    stick_x = []
    stick_y = []
    for peak in peaks:
        stick_x.extend([peak.two_theta, peak.two_theta, np.nan])
        stick_y.extend([baseline, baseline + height * max(peak.intensity, 0.0) / 100.0, np.nan])
    return stick_x, stick_y


def hkl_tick_arrays(peaks, baseline: float, height: float):
    tick_x = []
    tick_y = []
    for peak in peaks:
        tick_x.extend([peak.two_theta, peak.two_theta, np.nan])
        tick_y.extend([baseline - height * 0.035, baseline - height * 0.015, np.nan])
    return tick_x, tick_y


def plot_hkl_sticks(
    plot: pg.PlotWidget,
    peaks,
    color: str,
    baseline: float,
    height: float,
    label: str | None = None,
    width: float = 1.6,
):
    stick_x, stick_y = hkl_stick_arrays(peaks, baseline, height)
    return _set_legend_label(plot.plot(stick_x, stick_y, pen=pg.mkPen(color, width=width)), label)


def plot_peak_intensity_sticks(
    plot: pg.PlotWidget,
    peaks,
    color: str,
    x_grid,
    baseline,
    height: float,
    label: str | None = None,
    width: float = 1.6,
    ceiling=None,
    reach_ceiling: bool = False,
):
    stick_x, stick_y = peak_intensity_stick_arrays(
        peaks,
        x_grid,
        baseline,
        height,
        ceiling=ceiling,
        reach_ceiling=reach_ceiling,
    )
    return _set_legend_label(plot.plot(stick_x, stick_y, pen=pg.mkPen(color, width=width)), label)


def peak_intensity_stick_arrays(
    peaks,
    x_grid,
    baseline,
    height: float,
    *,
    ceiling=None,
    reach_ceiling: bool = False,
):
    x_grid = np.asarray(x_grid, dtype=float)
    baseline = np.asarray(baseline, dtype=float)
    if baseline.shape != x_grid.shape:
        baseline = np.full_like(x_grid, float(np.nanmedian(baseline)) if len(baseline) else 0.0)
    ceiling_values = None if ceiling is None else np.asarray(ceiling, dtype=float)
    if ceiling_values is not None and ceiling_values.shape != x_grid.shape:
        ceiling_values = None
    stick_x = []
    stick_y = []
    finite_x = x_grid[np.isfinite(x_grid)]
    if not finite_x.size:
        return stick_x, stick_y
    low, high = float(finite_x.min()), float(finite_x.max())
    for peak in peaks:
        two_theta = float(getattr(peak, "two_theta", 0.0))
        if not low <= two_theta <= high:
            continue
        base_y = float(np.interp(two_theta, x_grid, baseline))
        intensity = max(float(getattr(peak, "intensity", 0.0)), 0.0)
        top_y = base_y + height * intensity / 100.0
        if ceiling_values is not None:
            ceiling_y = max(base_y, float(np.interp(two_theta, x_grid, ceiling_values)))
            top_y = ceiling_y if reach_ceiling else min(top_y, ceiling_y)
        stick_x.extend([two_theta, two_theta, np.nan])
        stick_y.extend([base_y, top_y, np.nan])
    return stick_x, stick_y


def plot_hkl_ticks(plot: pg.PlotWidget, peaks, color: str, baseline: float, height: float):
    tick_x, tick_y = hkl_tick_arrays(peaks, baseline, height)
    return plot.plot(tick_x, tick_y, pen=pg.mkPen(color, width=1.5))


def phase_marker_lane_arrays(peaks, baseline: float, height: float, *, frame="both"):
    marker_x = []
    marker_y = []
    center = baseline + height * 0.5
    half_gap = height * 0.0375
    tick_height = height * 0.25
    reference_top = center - half_gap
    refined_bottom = center + half_gap
    for peak in peaks:
        reference_two_theta = float(getattr(peak, "reference_two_theta", peak.two_theta))
        shifted_two_theta = float(peak.two_theta)
        if frame in {"both", "reference"}:
            marker_x.extend([reference_two_theta, reference_two_theta, np.nan])
            marker_y.extend([reference_top - tick_height, reference_top, np.nan])
        if frame in {"both", "scan"}:
            marker_x.extend([shifted_two_theta, shifted_two_theta, np.nan])
            marker_y.extend([refined_bottom, refined_bottom + tick_height, np.nan])
    return marker_x, marker_y


class _PhaseTickLinks(pg.PlotDataItem):
    """Connect each reference tick to its fitted tick in display coordinates."""

    def __init__(self, reference, refined, color: str):
        super().__init__(pen=pg.mkPen(color, width=1.0), connect="finite")
        self._reference = reference
        self._refined = refined
        # The endpoints already follow the translations of their own rows.
        self._xrd_zero_correction_frame = "reference"
        self._update_endpoints()
        for row in (reference, refined):
            row.xChanged.connect(self._update_endpoints)
            row.yChanged.connect(self._update_endpoints)

    def _update_endpoints(self):
        lower, upper = self._reference, self._refined
        if lower.xData is None or upper.xData is None:
            return
        x = np.column_stack((lower.xData[1::3] + lower.x(),
                             upper.xData[::3] + upper.x(), lower.xData[2::3]))
        y = np.column_stack((lower.yData[1::3] + lower.y(),
                             upper.yData[::3] + upper.y(), lower.yData[2::3]))
        self.setData(x.ravel(), y.ravel())


def plot_phase_marker_lane(
    plot: pg.PlotWidget,
    peaks,
    color: str,
    baseline: float,
    height: float,
    label: str | None,
    x_label: float,
):
    # The original card and fitted positions use different angular frames.
    # They must be separate items: Correct zero moves only the fitted row.
    items = []
    for frame, tooltip in (("reference", "Original reference positions"),
                           ("scan", "Refined positions (cell and scan zero)")):
        marker_x, marker_y = phase_marker_lane_arrays(peaks, baseline, height, frame=frame)
        marker_item = plot.plot(marker_x, marker_y, pen=pg.mkPen(color, width=1.8), connect="finite")
        marker_item._xrd_zero_correction_frame = frame
        marker_item.setToolTip(tooltip)
        items.append(marker_item)
    links = _PhaseTickLinks(*items, color)
    plot.addItem(links)
    items.append(links)
    if not label:
        return items
    label_item = pg.TextItem(label, color=color, anchor=(0.0, 0.5))
    label_font = QFont()
    label_font.setPointSize(7 if "\n" in label else 8)
    label_font.setWeight(QFont.Weight.DemiBold)
    label_item.setFont(label_font)
    label_item.setPos(x_label, baseline + height * 0.45)
    plot.addItem(label_item)
    label_item._xrd_zero_correction_frame = "reference"
    return [*items, label_item]


def add_hkl_labels(
    plot: pg.PlotWidget,
    peaks,
    color: str,
    y,
    height: float | None = None,
    limit: int = 30,
    angle: float = 90,
    above_peaks: bool = False,
    x_grid=None,
    *,
    pattern_id: str | None = None,
    phase_id: str | None = None,
):
    labels = []
    y_values = np.asarray(y, dtype=float)
    x_values = np.asarray(x_grid, dtype=float) if x_grid is not None else None

    def base_y_at(two_theta: float) -> float:
        if y_values.shape == ():
            return float(y_values)
        if x_values is not None and x_values.shape == y_values.shape and y_values.size:
            return float(np.interp(two_theta, x_values, y_values))
        return float(np.nanmedian(y_values)) if y_values.size else 0.0

    display_peaks = sorted(primary_hkl_peaks(peaks), key=lambda item: getattr(item, "intensity", 0.0), reverse=True)[:limit]
    display_peaks = sorted(display_peaks, key=lambda item: getattr(item, "two_theta", 0.0))
    for peak in display_peaks:
        h = getattr(peak, "h", "")
        k = getattr(peak, "k", "")
        l = getattr(peak, "l", "")
        item = HklLabelItem(f"({h}{k}{l})", plot=plot, hkl=(h,k,l), color=color, anchor=(0.5, 1.0), angle=angle)
        label_font = QFont()
        label_font.setPointSize(10)
        label_font.setWeight(QFont.Weight.DemiBold)
        item.setFont(label_font)
        two_theta = float(getattr(peak, "two_theta", 0.0))
        if above_peaks and height is not None:
            intensity = max(float(getattr(peak, "intensity", 0.0)), 0.0)
            label_y = base_y_at(two_theta) + float(height) * intensity / 100.0 + float(height) * 0.09
        else:
            label_y = base_y_at(two_theta)
        plot.addItem(item)
        item.set_label_origin(two_theta, float(label_y), pattern_id=pattern_id, phase_id=phase_id)
        labels.append(item)
    return labels


def right_label_y(x, y) -> float:
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(x) == 0:
        return 0.0
    x_max = float(np.nanmax(x))
    x_min = float(np.nanmin(x))
    right_start = x_min + (x_max - x_min) * 0.86
    mask = x >= right_start
    right_y = y[mask] if np.any(mask) else y
    return float(np.nanmedian(right_y))


def add_right_side_labels(plot: pg.PlotWidget, labels: list[tuple[str, float, float, str]]):
    items = []
    for label, x, y, color in labels:
        item = pg.TextItem(label, color=color, anchor=(1, 0.5))
        item.setPos(x, y)
        plot.addItem(item)
        items.append(item)
    return items
