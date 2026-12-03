from __future__ import annotations

from dataclasses import replace
import hashlib
import math

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget

from xrd_finder.services.preprocessing_service import (
    adjust_background_components,
    auto_background_plan,
    auto_smoothing_plan,
    estimate_amorphous_snip_component,
    peak_preserving_smooth,
    restore_amorphous_contribution,
)
from xrd_finder.services.background_model_selection import BackgroundModelSelection, select_background_model
from xrd_finder.services.preprocessing_history import (
    capture_processing,restore_processing,remember_processing,reset_processing,
)
from xrd_finder.ui.observed_patterns import observed_pattern_data
from xrd_finder.ui.preprocessing_dialogs import BackgroundRemovalPanel, SmoothPanel, XrdCropPanel
from xrd_finder.ui.theme import preprocessing_panel_style


_PREPROCESSING_ANALYSIS_MAX_POINTS = 2048


def _preprocessing_analysis_sample(
    x: np.ndarray,
    y: np.ndarray,
    *,
    max_points: int = _PREPROCESSING_ANALYSIS_MAX_POINTS,
) -> tuple[np.ndarray, np.ndarray]:
    """Return an evenly spaced analysis view without copying the full trace."""
    x_values = np.asarray(x, dtype=float)
    y_values = np.asarray(y, dtype=float)
    if len(x_values) != len(y_values):
        raise ValueError("X and Y arrays must have the same length")
    limit = max(32, int(max_points))
    if len(x_values) <= limit:
        return x_values, y_values
    indices = np.linspace(0, len(x_values) - 1, limit, dtype=np.int64)
    indices = np.unique(indices)
    return x_values[indices], y_values[indices]


def _median_positive_step(values: np.ndarray) -> float:
    differences = np.diff(np.asarray(values, dtype=float))
    differences = differences[np.isfinite(differences) & (differences > 0.0)]
    return float(np.nanmedian(differences)) if len(differences) else 0.03


def _smoothing_plan_for_full_signal(
    sampled_plan,
    sampled_x: np.ndarray,
    full_x: np.ndarray,
):
    if len(full_x) < 3 or len(sampled_x) < 3:
        return sampled_plan
    width_degrees = float(sampled_plan.window) * _median_positive_step(sampled_x)
    full_window = max(5, int(round(width_degrees / max(_median_positive_step(full_x), 1.0e-9))))
    full_window = min(full_window, 21, len(full_x) if len(full_x) % 2 else len(full_x) - 1)
    if full_window % 2 == 0:
        full_window = max(5, full_window - 1)
    return replace(sampled_plan, window=full_window)


def _expand_background_model(
    model: BackgroundModelSelection,
    sampled_x: np.ndarray,
    full_x: np.ndarray,
) -> BackgroundModelSelection:
    sampled_x = np.asarray(sampled_x, dtype=float)
    full_x = np.asarray(full_x, dtype=float)
    if len(sampled_x) == len(full_x) and np.array_equal(sampled_x, full_x):
        return model
    if len(sampled_x) < 2:
        physical = np.full_like(full_x, float(model.physical_background[0]) if len(model.physical_background) else 0.0)
        amorphous = np.full_like(full_x, float(model.amorphous_component[0]) if len(model.amorphous_component) else 0.0)
    else:
        physical = np.interp(full_x, sampled_x, np.asarray(model.physical_background, dtype=float))
        amorphous = np.interp(full_x, sampled_x, np.asarray(model.amorphous_component, dtype=float))
    return replace(model, physical_background=physical, amorphous_component=amorphous)


def _expand_sampled_signal(
    sampled_x: np.ndarray,
    sampled_y: np.ndarray,
    full_x: np.ndarray,
) -> np.ndarray:
    """Interpolate a sampled working signal onto the original XRD grid."""
    sampled_x = np.asarray(sampled_x, dtype=float)
    sampled_y = np.asarray(sampled_y, dtype=float)
    full_x = np.asarray(full_x, dtype=float)
    if len(sampled_x) != len(sampled_y):
        raise ValueError("Sampled X and Y arrays must have the same length")
    if len(sampled_x) == len(full_x) and np.array_equal(sampled_x, full_x):
        return sampled_y
    if len(sampled_x) < 2:
        return np.full_like(full_x, float(sampled_y[0]) if len(sampled_y) else 0.0)
    return np.interp(full_x, sampled_x, sampled_y)


class PhaseFinderPreprocessingActionsMixin:
    def _pattern_zero_shift_deg(self, pattern_id: str) -> float:
        state = self.profile_states.get(pattern_id, {})
        value = state.get("zero_shift_auto_deg")
        if value is None:
            value = state.get("result_snapshot", {}).get("fit", {}).get("zero_shift_deg", 0.)
        value = float(value)
        return value if math.isfinite(value) else 0.

    def _pattern_display_zero_shift_deg(self, pattern_id: str) -> float:
        extra = self.profile_states.get(pattern_id, {}).get("zero_shift_visual_deg")
        return self._pattern_zero_shift_deg(pattern_id) + (float(extra) if extra is not None else 0.)

    def _position_alignment_signature(self, pattern) -> str:
        from xrd_finder.io.finder_result_cache import _digest, _engine_identity
        candidates = self._profile_candidates_for_pattern(pattern)
        return _digest((_engine_identity(), self._finder_cache_key(pattern, candidates, portable=True)))

    def _allow_uncertain_position_alignment(self, pattern) -> bool:
        decision = self.profile_states.get(pattern.id, {}).get('position_alignment_decision', {})
        return not (decision.get('signature') == self._position_alignment_signature(pattern)
                    and decision.get('accepted') is False)

    def _confirm_position_alignment(self, pattern, result, finished) -> None:
        signature = self._position_alignment_signature(pattern)
        state = self.profile_states.setdefault(pattern.id, {})
        decision = state.get('position_alignment_decision', {})
        if decision.get('signature') == signature and isinstance(decision.get('accepted'), bool):
            finished(decision['accepted'])
            return
        zero = float(result.global_zero_shift)
        if math.isfinite(zero) and abs(zero) <= .5:
            # Keep the numerical uncertainty diagnostic, but do not interrupt
            # routine peak alignment for a small supported correction.
            result.position_refinement['requires_confirmation'] = False
            result.position_refinement['acceptance'] = 'automatic_small_correction'
            finished(True)
            return
        project = self.project
        sigma = float(result.position_refinement.get('zero_sigma_deg', 0.))
        message = QMessageBox(self)
        message.setWindowTitle('Confirm peak alignment')
        message.setIcon(QMessageBox.Icon.Warning)
        message.setText(
            f'{pattern.name}\n\n'
            f'Proposed zero shift: {result.global_zero_shift:+.3f} deg.\n'
            f'Estimated zero uncertainty: {sigma:.3f} deg.\n\n'
            'This correction exceeds 0.500 deg. Check the phase alignment and '
            'instrument calibration.\n'
            'Continue to apply the proposed shift and cell, or reject these changes. '
            'Le Bail remains available as a separate action.')
        proceed = message.addButton('Continue', QMessageBox.ButtonRole.AcceptRole)
        reject = message.addButton('Reject', QMessageBox.ButtonRole.RejectRole)
        message.setDefaultButton(reject)
        message.setEscapeButton(reject)
        message.setWindowModality(Qt.WindowModality.WindowModal)
        message.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def decided(_code):
            if self.project is not project or self._position_alignment_signature(pattern) != signature:
                finished(None)
                return
            accepted = message.clickedButton() is proceed
            self.profile_states.setdefault(pattern.id, {})['position_alignment_decision'] = {
                'signature': signature, 'accepted': accepted,
            }
            finished(accepted)

        message.finished.connect(decided)
        message.open()

    def _record_pattern_zero_shift(self, pattern, result) -> None:
        state = self.profile_states.setdefault(pattern.id, {})
        state["zero_shift_auto_deg"] = float(result.global_zero_shift)
        widths = [float(peak.fwhm) for peak in getattr(result, "observed_peaks", ())
                  if math.isfinite(float(peak.fwhm)) and float(peak.fwhm) > 0.]
        state["zero_shift_observed_width_deg"] = float(np.median(widths)) if len(widths) >= 3 else None
        if pattern.id == self._current_profile_pattern_id():
            self._sync_zero_shift_controls()
        if (abs(result.global_zero_shift)>0.5
                and getattr(result, 'position_refinement', {}).get('user_decision') != 'continue' and any(
                item.id == pattern.id for item in self._patterns_to_display())):
            self._warn_large_zero_shift(pattern)

    def _zero_shift_warning_text(self, pattern_id: str) -> str:
        shift = self._pattern_zero_shift_deg(pattern_id)
        if abs(shift) <= 0.5:
            return ""
        return (f"Zero correction {shift:+.3f} deg exceeds 0.500 deg in magnitude. "
                "Check the phase alignment and instrument calibration. "
                "The correction has not been clipped.")

    def _warn_large_zero_shift(self, pattern=None) -> None:
        pattern = pattern if pattern is not None else self._active_pattern()
        if pattern is None:
            return
        text = self._zero_shift_warning_text(pattern.id)
        if not text:
            return
        key = (pattern.id, self._instrument_profile_for_pattern(pattern).calculation_key())
        warned = getattr(self, "_zero_shift_warned_patterns", set())
        if key in warned:
            return
        warned.add(key)
        self._zero_shift_warned_patterns = warned
        message = QMessageBox(self)
        message.setIcon(QMessageBox.Icon.Warning)
        message.setWindowTitle("Check zero correction")
        message.setText(f"{pattern.name}\n\n{text}")
        message.setStandardButtons(QMessageBox.StandardButton.Ok)
        message.setWindowModality(Qt.WindowModality.WindowModal)
        message.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        message.show()

    def _sync_zero_shift_controls(self) -> None:
        pattern = self._active_pattern()
        action_bar = self.finder_action_bar
        check = self.finder_plot_control_bar.correct_zero_checkbox
        controls = (action_bar.zero_shift_value, check)
        blocked = [control.blockSignals(True) for control in controls]
        try:
            state = self.profile_states.get(pattern.id, {}) if pattern is not None else {}
            action_bar.zero_shift_refined_value.setText(
                f"{self._pattern_zero_shift_deg(pattern.id):.3f}" if pattern else "-")
            action_bar.zero_shift_refined_value.setEnabled(pattern is not None)
            warning = self._zero_shift_warning_text(pattern.id) if pattern else ""
            action_bar.zero_shift_warning_label.setText(warning)
            action_bar.zero_shift_warning_label.setVisible(bool(warning))
            action_bar.zero_shift_refined_value.setToolTip(warning or "Scan-zero displacement from the current refinement")
            action_bar.zero_shift_value.setValue(float(state.get("zero_shift_visual_deg") or 0.))
            check.setChecked(bool(state.get("correct_zero", False)))
            for control in controls:
                control.setEnabled(pattern is not None)
        finally:
            for control, previous in zip(controls, blocked):
                control.blockSignals(previous)

    def _set_manual_zero_shift(self, value: float | None) -> None:
        pattern = self._active_pattern()
        if pattern is None:
            return
        value = float(value) if value is not None else 0.
        if not math.isfinite(value):
            raise ValueError("Manual zero shift must be finite")
        state = self.profile_states.setdefault(pattern.id, {})
        if float(state.get("zero_shift_visual_deg") or 0.) == value:
            self._sync_zero_shift_controls()
            return
        state["zero_shift_visual_deg"] = value
        self.analysis_preview_paths.pop(pattern.id, None)
        self._sync_zero_shift_controls()
        self._apply_zero_shift_display()
        self._refresh_multi_pattern_legends()
        self.project.touch()
        self.project_changed.emit()

    def _set_zero_correction_visible(self, enabled: bool) -> None:
        pattern = self._active_pattern()
        if pattern is None:
            return
        self.profile_states.setdefault(pattern.id, {})["correct_zero"] = bool(enabled)
        self.analysis_preview_paths.pop(pattern.id, None)
        self._apply_zero_shift_display()
        self._refresh_multi_pattern_legends()
        self.project.touch()
        self.project_changed.emit()

    def _apply_zero_shift_display(self) -> None:
        # A translation at the canvas boundary keeps fitting arrays, marker
        # interpolation and stored data on their original, common scan grid.
        seen = set()
        for layer, items in self.plot_layers.items():
            if layer in {"pattern_legends", "legend_info"}:
                continue
            for item in items:
                if id(item) in seen:
                    continue
                seen.add(id(item))
                pattern_id = getattr(item, "_xrd_pattern_id", "")
                if not pattern_id:
                    continue
                state = self.profile_states.get(pattern_id, {})
                shift = self._pattern_zero_shift_deg(pattern_id) if state.get("correct_zero", False) else 0.
                reference_frame = getattr(item, "_xrd_zero_correction_frame", "scan") == "reference"
                if reference_frame:
                    # PDF-2/RRUFF reference positions never contained the
                    # sample zero that is being removed from the scan.
                    shift = 0.
                # Only experimental layers receive the independent visual trim.
                # Calculated geometry and all analysis results stay unchanged.
                if not reference_frame and state.get("correct_zero", False) and layer in {
                    "observed", "background", "amorphous", "coverage_markers", "unknown_peaks", "peak_labels", "search_peak_selection"
                }:
                    shift = self._pattern_display_zero_shift_deg(pattern_id)
                previous = float(getattr(item, "_finder_zero_display_shift", 0.))
                if previous != shift:
                    item.setPos(item.pos().x() + previous - shift, item.pos().y())
                    item._finder_zero_display_shift = shift

    def _close_preprocessing_panel(self) -> None:
        panel = getattr(self, "_preprocessing_panel", None)
        timer = getattr(panel, '_preview_timer', None)
        if timer is not None:
            timer.stop()
        self._preprocessing_cancel_callback = None
        self._preprocessing_panel_pattern_id = None
        action_bar = getattr(self, "finder_action_bar", None)
        close_embedded = getattr(action_bar, "close_preprocessing_panel", None)
        if callable(close_embedded):
            close_embedded()
            self._preprocessing_panel = None
            self._preprocessing_panel_key = None
            return
        if panel is not None:
            panel.hide()
            panel.deleteLater()
        self._preprocessing_panel = None
        self._preprocessing_panel_key = None

    def _prepare_preprocessing_panel(self,key) -> bool:
        if getattr(self._active_pattern(), 'input_kind', '') == 'peak_list':
            QMessageBox.information(self, 'Processing', 'This is a manual peak list, not a measured profile. Edit its peaks through Peaks → Add peak.')
            return False
        if getattr(self,'_preprocessing_panel',None) is not None:
            active=self._active_pattern()
            if (getattr(self,'_preprocessing_panel_key',None)==key
                    and getattr(self,'_preprocessing_panel_pattern_id',None)==getattr(active,'id',None)):
                return False
            cancel=getattr(self,'_preprocessing_cancel_callback',None)
            self._close_preprocessing_panel()
            if cancel is not None:
                cancel()
        return True

    def _refresh_preprocessing_state(self,pattern,*,modified=False) -> None:
        if modified:
            self._discard_scores_for_changed_scan(pattern.id)
            self.project.touch()
            self.project_changed.emit()
        if hasattr(self,'_set_scoring_source_status'):
            self._set_scoring_source_status('Visible' if pattern.processed_points else 'Auto')
        if hasattr(self,'_auto_scoring_cache'):
            self._auto_scoring_cache.clear()
        self._clear_probability_caches()
        if hasattr(self,'_invalidate_match_profile_cache'):
            self._invalidate_match_profile_cache(pattern.id)
        self._refresh_observed_pattern_plot()
        self._rerun_active_calculation()

    def _reset_preprocessing_step(self,pattern,kind,opening_state) -> None:
        restore_processing(pattern,opening_state)
        modified=reset_processing(pattern,kind)
        self._refresh_preprocessing_state(pattern,modified=modified)

    def _show_preprocessing_panel(
        self,
        key: str,
        button: QWidget,
        panel: QWidget,
        preview_callback,
        cancel_callback,
        subtract_callback=None,
        apply_callback=None,
        reset_callback=None,
    ) -> None:
        if getattr(self, "_preprocessing_panel", None) is not None:
            if getattr(self, "_preprocessing_panel_key", None) == key:
                return
            self._close_preprocessing_panel()

        action_bar = getattr(self, "finder_action_bar", None)
        embedded_host = getattr(action_bar, "show_preprocessing_panel", None)
        panel_parent = action_bar if callable(embedded_host) else self
        panel.setParent(panel_parent)
        panel.setWindowFlags(Qt.WindowType.Widget)
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel.setAutoFillBackground(True)
        panel.setStyleSheet(preprocessing_panel_style(self._is_dark_theme()))

        project = self.project
        pattern = self._active_pattern()

        def current_panel() -> bool:
            return self._preprocessing_panel is panel

        def current_target() -> bool:
            return self.project is project and (key == "xrd_crop" or self._active_pattern() is pattern)

        def finish_panel(callback) -> None:
            if not current_panel():
                return
            if current_target():
                callback()
            if current_panel():
                self._close_preprocessing_panel()

        panel.previewRequested.connect(lambda: preview_callback() if current_panel() and current_target() else None)
        panel.applyRequested.connect(lambda: finish_panel(apply_callback or preview_callback))
        if subtract_callback is not None and hasattr(panel, "subtractRequested"):
            panel.subtractRequested.connect(lambda: finish_panel(subtract_callback))
        panel.cancelRequested.connect(lambda: finish_panel(cancel_callback))
        if reset_callback is not None:
            def reset_panel() -> None:
                if not current_panel():
                    return
                reset = current_target()
                self._close_preprocessing_panel()
                if reset:
                    reset_callback()
            panel.resetRequested.connect(reset_panel)
        self._preprocessing_panel = panel
        self._preprocessing_panel_key = key
        self._preprocessing_panel_pattern_id = getattr(pattern, "id", None)
        self._preprocessing_cancel_callback = cancel_callback
        if callable(embedded_host):
            title = {
                "smooth": "Smoothing",
                "background": "Background",
                "xrd_crop": "Crop XRD",
            }.get(key, "Preprocessing")
            embedded_host(key, panel, title)
            return
        panel.adjustSize()
        position = button.mapTo(self, button.rect().bottomLeft())
        max_x = max(0, self.width() - panel.width() - 8)
        max_y = max(0, self.height() - panel.height() - 8)
        panel.move(min(max(position.x(), 8), max_x), min(max(position.y() + 4, 8), max_y))
        panel.raise_()
        panel.show()

    def _smooth_active_pattern_plot(self) -> None:
        if not PhaseFinderPreprocessingActionsMixin._prepare_preprocessing_panel(self,'smooth'):
            return
        data = self._active_processed_observed_data()
        if data is None:
            data = self._active_observed_data()
        if data is None:
            return
        x = np.asarray(data[:, 0], dtype=float)
        y = np.asarray(data[:, 1], dtype=float)
        pattern = self._active_pattern()
        if pattern is None:
            return
        opening_state = capture_processing(pattern)
        source_label = pattern.processed_label or "Observed"
        analysis_x, analysis_y = _preprocessing_analysis_sample(x, y)
        sampled_plan = auto_smoothing_plan(analysis_x, analysis_y)
        plan = _smoothing_plan_for_full_signal(sampled_plan, analysis_x, x)
        panel = SmoothPanel(plan.window, auto_plan=plan, parent=self)

        def smoothed_curve() -> tuple[np.ndarray, str]:
            window = panel.window_size()
            strength = panel.noise_reduction()
            smooth_y = peak_preserving_smooth(y, window=window, strength=strength)
            label = f"{source_label} noise reduced ({strength:.0%}, peak-preserving SG w{window})"
            return smooth_y, label

        def preview_smoothing() -> None:
            smooth_y, label = smoothed_curve()
            self._replace_observed_curve(x, smooth_y, label)

        def apply_smoothing() -> None:
            smooth_y, label = smoothed_curve()
            remember_processing(pattern,'smooth',opening_state)
            self._set_preprocessed_observed_curve(
                x,
                smooth_y,
                label,
                pattern.processed_background_removed,
            )

        def cancel_smoothing() -> None:
            self._refresh_observed_pattern_plot()
            self._rerun_active_calculation()

        self._show_preprocessing_panel(
            "smooth",
            self.finder_action_bar.smooth_button,
            panel,
            preview_smoothing,
            cancel_smoothing,
            apply_callback=apply_smoothing,
            reset_callback=lambda:self._reset_preprocessing_step(pattern,'smooth',opening_state),
        )
    def _subtract_active_background_plot(self) -> None:
        if not PhaseFinderPreprocessingActionsMixin._prepare_preprocessing_panel(self,'background'):
            return
        data = self._active_processed_observed_data()
        if data is None:
            data = self._active_observed_data()
        if data is None:
            return
        x = np.asarray(data[:, 0], dtype=float)
        y = np.asarray(data[:, 1], dtype=float)
        pattern = self._active_pattern()
        if pattern is None:
            return
        opening_state = capture_processing(pattern)
        source_label = pattern.processed_label or "Observed"
        analysis_x, analysis_y = _preprocessing_analysis_sample(x, y)
        sampled_background_fit_y = self._background_estimation_signal(pattern, analysis_x, analysis_y)
        preview_background_fit_y = _expand_sampled_signal(analysis_x, sampled_background_fit_y, x)
        fit_signature = hashlib.blake2b(
            np.asarray(sampled_background_fit_y, dtype="<f8").tobytes(),
            digest_size=12,
        ).hexdigest()
        preparation_key = (
            str(getattr(pattern, "id", "")),
            len(x),
            round(float(x[0]), 6) if len(x) else 0.0,
            round(float(x[-1]), 6) if len(x) else 0.0,
            fit_signature,
        )
        cached_preparation = getattr(self, "_background_panel_preparation_cache", None)
        if cached_preparation is not None and cached_preparation[0] == preparation_key:
            plan, sampled_auto_model = cached_preparation[1], cached_preparation[2]
        else:
            plan = auto_background_plan(analysis_x, sampled_background_fit_y)
            sampled_auto_model = select_background_model(analysis_x, sampled_background_fit_y)
            self._background_panel_preparation_cache = (
                preparation_key,
                plan,
                sampled_auto_model,
            )
        auto_model = _expand_background_model(
            sampled_auto_model,
            analysis_x,
            x,
        )
        panel = BackgroundRemovalPanel(
            default_degree=plan.degree,
            auto_plan=plan,
            auto_model=auto_model,
            initial_state=getattr(self, "_background_removal_panel_state", None),
            parent=self,
        )
        preview_amorphous_component = estimate_amorphous_snip_component(
            x,
            preview_background_fit_y,
            np.asarray(auto_model.physical_background, dtype=float),
        )

        def save_background_panel_state() -> None:
            self._background_removal_panel_state = panel.export_state()

        def estimate_components(*, exact: bool = False) -> tuple[np.ndarray, np.ndarray]:
            save_background_panel_state()
            selected_model = auto_model
            background = np.asarray(selected_model.physical_background, dtype=float)
            combined = background + preview_amorphous_component
            combined = np.maximum(combined, background)
            if panel.low_angle_cuvette():
                halo = np.clip(combined - background, 0.0, None)
                end = float(panel.low_angle_end())
                width = max(float(panel.low_angle_width()), 1.0)
                start = end - width
                transition = np.clip((x - start) / width, 0.0, 1.0)
                transition = transition * transition * (3.0 - 2.0 * transition)
                strength = float(panel.low_angle_strength())
                keep_fraction = (1.0 - strength) + strength * transition
                combined = background + halo * keep_fraction
            level = float(getattr(panel, "background_level", lambda: 0.0)())
            background, combined = adjust_background_components(
                x,
                y,
                background,
                combined,
                level,
            )
            return np.asarray(background, dtype=float), np.asarray(combined, dtype=float)

        def processed_background_result(
            background: np.ndarray,
            combined: np.ndarray,
        ) -> tuple[np.ndarray, np.ndarray, str]:
            include_amorphous = bool(getattr(panel, "include_amorphous", lambda: False)())
            strength = float(getattr(panel, "amorphous_strength", lambda: 1.0)()) if include_amorphous else 0.0
            corrected, restored = restore_amorphous_contribution(
                y,
                background,
                combined,
                strength,
            )
            if include_amorphous:
                label = f"{source_label} - background; amorphous phase restored {strength:.0%}"
            else:
                label = f"{source_label} - background - amorphous contribution"
            return corrected, background + restored, label

        def preview_background_components() -> None:
            background, combined = estimate_components()
            corrected, displayed_total, processed_label = processed_background_result(background, combined)
            preview = replace(
                pattern,
                estimated_background_points=(np.column_stack([x, background]).tolist()
                                             if panel.estimate_background() else []),
                estimated_background_with_halo_points=(np.column_stack([x, displayed_total]).tolist()
                                                       if panel.estimate_amorphous() else []),
                processed_background_removed=True,
            )
            self._replace_observed_curve(
                x,
                corrected,
                processed_label,
                display_pattern=preview,
            )

        def apply_background_components() -> None:
            save_background_panel_state()
            background, combined = estimate_components(exact=True)
            corrected, displayed_total, processed_label = processed_background_result(background, combined)
            remember_processing(pattern,'background',opening_state)
            pattern.estimated_background_points = (
                np.column_stack([x, background]).astype(float).tolist() if panel.estimate_background() else []
            )
            pattern.estimated_background_with_halo_points = (
                np.column_stack([x, displayed_total]).astype(float).tolist() if panel.estimate_amorphous() else []
            )
            self._set_preprocessed_observed_curve(
                x,
                corrected,
                processed_label,
                True,
            )

        def cancel_background_removal() -> None:
            self._refresh_observed_pattern_plot()
            self._rerun_active_calculation()

        preview_background_components()
        self._show_preprocessing_panel(
            "background",
            self.finder_action_bar.background_button,
            panel,
            preview_background_components,
            cancel_background_removal,
            apply_background_components,
            apply_callback=apply_background_components,
            reset_callback=lambda:self._reset_preprocessing_step(pattern,'background',opening_state),
        )

    def _background_estimation_signal(self, pattern, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        from scipy.signal import find_peaks
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        fit_y = np.array(y, dtype=float, copy=True)
        if len(x) < 12 or len(x) != len(y):
            return fit_y

        finite = np.isfinite(x) & np.isfinite(fit_y)
        if int(np.count_nonzero(finite)) < max(8, len(x) // 5):
            return fit_y

        step_values = np.diff(x[finite])
        step_values = step_values[np.isfinite(step_values) & (step_values > 0.0)]
        step = float(np.nanmedian(step_values)) if len(step_values) else 0.03
        mask = np.zeros(len(x), dtype=bool)
        known_positions: list[float] = []
        fwhm = 0.18

        try:
            candidates = self._profile_candidates_for_pattern(pattern) if hasattr(self, "_profile_candidates_for_pattern") else []
            if candidates and hasattr(self, "_finder_result_for_pattern"):
                result, _ = self._finder_result_for_pattern(pattern, candidates)
                if result is not None:
                    fwhm = float(getattr(result, "fwhm", fwhm) or fwhm)
                    for candidate_result in getattr(result, "candidates", []) or []:
                        for value in getattr(candidate_result, "peak_two_theta", []) or []:
                            position = float(value)
                            if np.isfinite(position) and float(x[0]) <= position <= float(x[-1]):
                                known_positions.append(position)
        except Exception:
            known_positions = []

        known_radius = max(0.12, min(0.75, fwhm * 2.6))
        for position in known_positions:
            mask |= np.abs(x - position) <= known_radius

        local_y = fit_y[finite]
        span = max(float(np.nanpercentile(local_y, 99) - np.nanpercentile(local_y, 5)), 1.0)
        noise = self._background_signal_noise(local_y)
        try:
            peak_indices, _ = find_peaks(
                fit_y,
                prominence=max(4.5 * noise, 0.025 * span, 1.0),
                distance=max(3, int(round(0.10 / max(step, 1.0e-6)))),
            )
            observed_radius = max(2, int(round(max(0.12, min(0.45, fwhm * 2.0)) / max(step, 1.0e-6))))
            for peak_index in peak_indices:
                left = max(0, int(peak_index) - observed_radius)
                right = min(len(mask), int(peak_index) + observed_radius + 1)
                mask[left:right] = True
        except Exception:
            pass

        valid = finite & ~mask
        if int(np.count_nonzero(valid)) < max(8, int(0.18 * len(x))):
            return fit_y

        interpolated = np.interp(x, x[valid], fit_y[valid])
        suppressed = np.array(fit_y, copy=True)
        suppressed[mask & finite] = interpolated[mask & finite]
        return np.minimum(suppressed, fit_y)

    @staticmethod
    def _background_signal_noise(y: np.ndarray) -> float:
        differences = np.diff(np.asarray(y, dtype=float))
        if len(differences) == 0:
            return 1.0
        median = float(np.nanmedian(differences))
        mad = float(np.nanmedian(np.abs(differences - median)))
        return max(1.4826 * mad / np.sqrt(2.0), 1.0)

    def _crop_xrd_patterns_plot(self) -> None:
        if not self._prepare_preprocessing_panel('xrd_crop'):
            return
        patterns = []
        ranges_by_pattern = {}
        for pattern in self.project.patterns:
            data = observed_pattern_data(pattern)
            if data is None or not len(data):
                continue
            x = np.asarray(data[:, 0], dtype=float)
            finite = x[np.isfinite(x)]
            if not len(finite):
                continue
            patterns.append((pattern.id, pattern.name, float(np.nanmin(finite)), float(np.nanmax(finite))))
            ranges_by_pattern[pattern.id] = [list(item[:2]) for item in getattr(pattern, "crop_ranges", [])]
        if not patterns:
            return
        active = self._active_pattern()
        active_id = active.id if active is not None else patterns[0][0]
        panel = XrdCropPanel(patterns, ranges_by_pattern, active_pattern_id=active_id, parent=self)

        def preview_ranges() -> None:
            ranges = panel.ranges_by_pattern()
            display_patterns = {
                pattern.id: replace(pattern, crop_ranges=ranges.get(pattern.id, []))
                for pattern in self._patterns_to_display()
            }
            self.match_plot_view_initialized = False
            self._draw_observed_patterns(display_patterns=display_patterns)

        def apply_ranges() -> None:
            ranges = panel.ranges_by_pattern()
            changed = False
            for pattern in self.project.patterns:
                crop_ranges = ranges.get(pattern.id, [])
                if pattern.crop_ranges != crop_ranges:
                    pattern.crop_ranges = crop_ranges
                    self._discard_scores_for_changed_scan(pattern.id)
                    changed = True
            if changed:
                self.project.touch()
                self.project_changed.emit()
            self.match_plot_view_initialized = False
            self._refresh_observed_pattern_plot()
            self._rerun_active_calculation(active_only=False)

        def cancel_ranges() -> None:
            self.match_plot_view_initialized = False
            self._refresh_observed_pattern_plot()
            self._rerun_active_calculation(active_only=False)

        self._show_preprocessing_panel(
            "xrd_crop",
            self.finder_action_bar.crop_button,
            panel,
            preview_ranges,
            cancel_ranges,
            apply_callback=apply_ranges,
        )

    def _reset_observed_preprocessing(self) -> None:
        cancel=getattr(self,'_preprocessing_cancel_callback',None)
        self._close_preprocessing_panel()
        if cancel is not None:
            cancel()
        pattern = self._active_pattern()
        if pattern is not None:
            pattern.processed_points.clear()
            pattern.processed_label = ""
            pattern.processed_background_removed = False
            pattern.estimated_background_points.clear()
            pattern.estimated_background_with_halo_points.clear()
            pattern.crop_ranges.clear()
            pattern.preprocessing_history.clear()
            pattern.angle_calibration_deg = 0.
            self._discard_scores_for_changed_scan(pattern.id)
            self.project.touch()
            self.project_changed.emit()
        if hasattr(self, "_set_scoring_source_status"):
            self._set_scoring_source_status("Auto")
        if hasattr(self, "_auto_scoring_cache"):
            self._auto_scoring_cache.clear()
        self._clear_probability_caches()
        if hasattr(self, "_invalidate_match_profile_cache"):
            self._invalidate_match_profile_cache(pattern.id if pattern is not None else None)
        self._refresh_observed_pattern_plot()
        self._rerun_active_calculation()

    def _set_preprocessed_observed_curve(
        self,
        x: np.ndarray,
        y: np.ndarray,
        name: str,
        background_removed: bool,
    ) -> None:
        pattern = self._active_pattern()
        if pattern is None:
            return
        processed = np.column_stack([x, y])
        pattern.processed_points = processed.astype(float).tolist()
        pattern.processed_label = name
        pattern.processed_background_removed = background_removed
        self._discard_scores_for_changed_scan(pattern.id)
        if hasattr(self, "_set_scoring_source_status"):
            self._set_scoring_source_status("Visible")
        if hasattr(self, "_auto_scoring_cache"):
            self._auto_scoring_cache.clear()
        self.project.touch()
        self.project_changed.emit()
        self._clear_probability_caches()
        if hasattr(self, "_invalidate_match_profile_cache"):
            self._invalidate_match_profile_cache(pattern.id)
        self._replace_observed_curve(x, y, name)
        self._rerun_active_calculation()

    def _rerun_active_calculation(self, *, active_only: bool = True) -> None:
        has_profile_candidates = bool(self.match_candidates)
        if self.show_all_selected_patterns and hasattr(self, "_profile_candidates_for_pattern"):
            has_profile_candidates = has_profile_candidates or any(
                self._profile_candidates_for_pattern(pattern)
                for pattern in self._patterns_to_display()
            )
        if has_profile_candidates:
            self._recalculate_match_profile(active_only=active_only)
        elif self.active_overlay_entry_id:
            candidate = self._selected_candidate_row()
            if candidate is not None:
                self.active_overlay_entry_id = None
                self._calculate_candidate_overlay(candidate, show_errors=False)

    def _replace_observed_curve(self, x: np.ndarray, y: np.ndarray, name: str, *, display_pattern=None) -> None:
        pattern = self._active_pattern()
        self._draw_observed_patterns(
            active_override=(pattern.id if pattern is not None else "", np.column_stack([x, y]), name),
            display_patterns={display_pattern.id: display_pattern} if display_pattern is not None else None,
        )
