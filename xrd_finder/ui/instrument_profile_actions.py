from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import TYPE_CHECKING, Iterable
from uuid import uuid4

import numpy as np
from PySide6.QtWidgets import QMessageBox

from xrd_finder.instrument.library import (
    BUILTIN_PROFILE_ID,
    PACKAGED_PROFILE_IDS,
    InstrumentProfileLibrary,
)
from xrd_finder.instrument.models import InstrumentProfile
from xrd_finder.instrument.resolution import cristma_tch_profile
from xrd_finder.ui.observed_patterns import observed_pattern_data
from xrd_finder.ui.peak_matching import observed_peak_records

if TYPE_CHECKING:
    from xrd_finder.ui.instrument_profile_dialog import InstrumentProfileDialog


def primary_wavelength(profile: InstrumentProfile) -> float:
    return float(profile.radiation.components[0].wavelength_angstrom)


def legacy_constant_fwhm(profile: InstrumentProfile) -> float | None:
    if profile.resolution.model != "constant_fwhm":
        return None
    return float(profile.resolution.constant_fwhm_deg)


def legacy_radiation_settings(profile: InstrumentProfile) -> tuple[float, bool]:
    return (
        primary_wavelength(profile),
        profile.radiation.mode == "kalpha_doublet",
    )


def apply_profile_snapshot(patterns: Iterable[object], profile: InstrumentProfile) -> None:
    snapshot = profile.to_dict()
    wavelength = primary_wavelength(profile)
    for pattern in patterns:
        pattern.instrument_profile = deepcopy(snapshot)
        pattern.wavelength = wavelength


def instrument_width_warning_rows(
    profile: InstrumentProfile, observed: np.ndarray | None,
) -> list[tuple[float, float, float]]:
    """Compare instrument widths with three strong, independently found peaks.

    This is a warning-only plausibility check, not a calibration acceptance
    criterion. Neither the candidate instrument nor fitted phase widths are
    used to detect or measure the observed peaks.
    """
    from scipy.signal import peak_widths
    if observed is None:
        return []
    data = np.asarray(observed, dtype=float)
    if data.ndim != 2 or data.shape[1] < 2 or len(data) < 5:
        return []
    if not np.all(np.isfinite(data[:, :2])):
        return []
    x, y = data[:, 0], data[:, 1]
    steps = np.diff(x)
    if np.any(steps <= 0.0):
        return []
    span = float(np.max(y) - np.min(y))
    if span <= 0.0:
        return []
    detection_y = (y - np.min(y)) * (100.0 / span)
    records = observed_peak_records(x, detection_y, limit=3, instrument_profile=None)
    if len(records) < 3:
        return []
    indices = np.array([int(np.argmin(np.abs(x - record.two_theta))) for record in records])
    # Re-measure without the search record's 0.05--0.90 degree width limits.
    _, _, left, right = peak_widths(detection_y, indices, rel_height=0.5)
    sample_indices = np.arange(len(x))
    observed_widths = np.interp(right, sample_indices, x) - np.interp(left, sample_indices, x)
    resolution = profile.resolution
    native = None if resolution.model == "constant_fwhm" else cristma_tch_profile(resolution)
    rows = []
    for index, measured, start, end in zip(indices, observed_widths, left, right):
        lower = max(0, int(np.floor(start)))
        upper = min(len(steps), int(np.ceil(end)) + 1)
        # Two local sampling intervals allow for the measured crossing positions.
        margin = 2.0 * float(np.max(steps[lower:upper]))
        if measured <= margin:
            return []
        position = float(x[index])
        predicted = (
            float(resolution.constant_fwhm_deg)
            if native is None else float(native.fwhm_deg_at(position))
        )
        if predicted <= measured + margin:
            return []
        rows.append((position, predicted, float(measured)))
    return rows


class PhaseFinderInstrumentProfileActionsMixin:
    def _init_instrument_profile_state(self) -> None:
        self.instrument_profile_library = InstrumentProfileLibrary()
        self._instrument_profile_dialog = None
        preferred_id = str(
            self.settings.value("instrument/active_profile_id", BUILTIN_PROFILE_ID, type=str)
            or BUILTIN_PROFILE_ID
        )
        if self.instrument_profile_library.get(preferred_id) is None:
            preferred_id = BUILTIN_PROFILE_ID
        self._selected_instrument_profile_id = preferred_id
        profile = self.instrument_profile_library.get(preferred_id) or InstrumentProfile.default_cu_kalpha()
        for pattern in self.project.patterns:
            if getattr(pattern, "instrument_profile", None):
                self._normalize_known_project_instrument_profile(pattern)
            else:
                apply_profile_snapshot([pattern], profile)

    def _normalize_known_project_instrument_profile(self, pattern: object) -> None:
        try:
            project_profile = InstrumentProfile.from_dict(dict(getattr(pattern, "instrument_profile", {}) or {}))
        except (TypeError, ValueError):
            return
        matching_saved = self._matching_saved_instrument_profile(project_profile)
        if matching_saved is None or matching_saved.profile_id == project_profile.profile_id:
            return
        apply_profile_snapshot([pattern], matching_saved)

    def _active_instrument_profile(self) -> InstrumentProfile:
        pattern = self._active_pattern()
        return self._instrument_profile_for_pattern(pattern)

    def _instrument_profile_for_pattern(self, pattern) -> InstrumentProfile:
        if pattern is not None:
            snapshot = getattr(pattern, "instrument_profile", None)
        else:
            snapshot = getattr(self.project.finder_state, "project_cif_instrument", None)
        if snapshot:
            try:
                project_profile = InstrumentProfile.from_dict(dict(snapshot))
                matching_saved = self._matching_saved_instrument_profile(project_profile)
                return matching_saved or project_profile
            except (TypeError, ValueError):
                pass
        profile = self.instrument_profile_library.get(self._selected_instrument_profile_id)
        return profile or InstrumentProfile.default_cu_kalpha()

    def _legacy_fwhm_for_pattern(self, pattern) -> float | None:
        return legacy_constant_fwhm(self._instrument_profile_for_pattern(pattern))

    def _legacy_radiation_for_pattern(self, pattern) -> tuple[float, bool]:
        return legacy_radiation_settings(self._instrument_profile_for_pattern(pattern))

    def _active_wavelength(self) -> float:
        return primary_wavelength(self._active_instrument_profile())

    def _ensure_active_instrument_profile(self) -> None:
        pattern = self._active_pattern()
        if pattern is None or getattr(pattern, "instrument_profile", None):
            return
        profile = self.instrument_profile_library.get(self._selected_instrument_profile_id)
        apply_profile_snapshot([pattern], profile or InstrumentProfile.default_cu_kalpha())

    def _refresh_instrument_profile_selector(self) -> None:
        action_bar = getattr(self, "finder_action_bar", None)
        if action_bar is None:
            return
        current = self._active_instrument_profile()
        profiles = list(self.instrument_profile_library.list_profiles())
        matching_saved = self._matching_saved_instrument_profile(current)
        active_id = matching_saved.profile_id if matching_saved is not None else f"__current__:{current.profile_id}"
        display_profiles = profiles if matching_saved is not None else [current, *profiles]
        entries = []
        for profile in display_profiles:
            name = profile.identity.name
            if matching_saved is None and profile is current:
                name = f"Project profile - {name}"
            entry_id = (active_id if matching_saved is None and profile is current else profile.profile_id)
            entries.append((entry_id, name))
        action_bar.set_instrument_profiles(
            entries,
            active_id,
        )
        pattern = self._active_pattern()
        series = self.project.series_for_object('pattern', pattern.id) if pattern is not None else None
        series_count = len(self._patterns_for_instrument_profile(scope='series'))
        action_bar.set_instrument_targets(
            pattern.name if pattern is not None else None,
            series.name if series is not None else None,
            series_count, len(self.project.patterns),
            cif_only=not self.project.patterns and bool(self.project.structures),
        )

    def _matching_saved_instrument_profile(self, profile: InstrumentProfile) -> InstrumentProfile | None:
        profile_key = profile.calculation_key()
        for saved in self.instrument_profile_library.list_profiles():
            if saved.profile_id == profile.profile_id and saved.calculation_key() == profile_key:
                return saved
        for saved in self.instrument_profile_library.list_profiles():
            if saved.calculation_key() == profile_key:
                return saved
        return None

    def _apply_processing_instrument_profile(self, profile_id: str, scope: str) -> None:
        current = self._active_instrument_profile()
        profile = (current if profile_id == f'__current__:{current.profile_id}'
                   else self.instrument_profile_library.get(profile_id))
        if profile is None:
            return
        if not self.project.patterns and self.project.structures:
            self.project.finder_state.project_cif_instrument = profile.to_dict()
            self._selected_instrument_profile_id = profile.profile_id
            self.settings.setValue("instrument/active_profile_id", profile.profile_id)
            self._refresh_instrument_profile_selector()
            self._refresh_observed_pattern_plot()
            return
        self._apply_instrument_profile(profile, selected=False, scope=scope)

    def _open_instrument_profile_editor(self, section: str = "identity") -> None:
        profile = self._active_instrument_profile()
        pattern = self._active_pattern()
        phase_ids = set(getattr(pattern, 'linked_phase_ids', ()))
        phases = [phase for phase in self.project.phases if phase.id in phase_ids]
        if not phases and len(self.project.phases) == 1:
            phases = list(self.project.phases)
        from xrd_finder.services.calibration_references import CalibrationReferenceLibrary, STRUCTURE_SOURCES
        from xrd_finder.services.security_mode import offline_mode_enabled
        online = not offline_mode_enabled()
        options = replace(self._candidate_search_options(include_observed_peaks=False),
            local_sources=sorted(STRUCTURE_SOURCES), required_elements=[], optional_elements=[], excluded_elements=[],
            restrict_to_selected_elements=False, material_class_allowed=lambda _formula: True,
            structural_data_enabled=True, reference_patterns_enabled=False, rruff_enabled=False, match_pdf2_enabled=False,
            defer_candidate_preparation=True, observed_peak_positions=[],
            cod_online_enabled=online and self._source_enabled('sources/cod_online', True),
            materials_project_enabled=online and self._source_enabled('materials_project/enabled',False)
                and bool(getattr(self.materials_project,'api_key','')),
            aflow_enabled=online and self._source_enabled('sources/aflow',False),
            oqmd_enabled=online and self._source_enabled('sources/oqmd',False))
        references = CalibrationReferenceLibrary(self.local_phase_cache,
            search_service=self.candidate_search_service, options=options, resolver=self._candidate_cif_path,
            project_rows=[dict(Source='PROJECT', Entry=phase.id, Formula=phase.formula,
                Phase=phase.name, _Path=phase.source_path) for phase in self.project.phases if phase.source_path])
        from xrd_finder.ui.instrument_profile_dialog import InstrumentProfileDialog

        dialog = InstrumentProfileDialog(
            profile,
            profiles=self.instrument_profile_library.list_profiles(),
            packaged_profile_ids=PACKAGED_PROFILE_IDS,
            section=section,
            parent=self,
            calibration_pattern_path=(getattr(pattern, 'source_path', '')
                if getattr(pattern, 'input_kind', '') != 'peak_list' else ''),
            calibration_cif_path=phases[0].source_path if len(phases) == 1 else '',
            calibration_reference_library=references,
        )
        dialog.saveAsRequested.connect(self._save_instrument_profile_as_new)
        dialog.updateRequested.connect(self._update_instrument_profile)
        dialog.deleteRequested.connect(self._delete_instrument_profile)
        dialog.importRequested.connect(self._import_instrument_profile)
        dialog.finished.connect(lambda _result: self._clear_instrument_profile_dialog(dialog))
        self._instrument_profile_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _clear_instrument_profile_dialog(self, dialog: InstrumentProfileDialog) -> None:
        if self._instrument_profile_dialog is dialog:
            self._instrument_profile_dialog = None

    def _import_instrument_profile(self, profile: InstrumentProfile) -> None:
        try:
            imported = self.instrument_profile_library.add_imported_profile(profile)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Import instrument profile", str(exc))
            return
        if self._instrument_profile_dialog is not None:
            self._instrument_profile_dialog.set_profiles(self.instrument_profile_library.list_profiles(), current_profile=imported)
        # Library management never applies a calibration to measurements.
        # The explicit application controls live in Processing.
        self._refresh_instrument_profile_selector()

    def _save_instrument_profile_as_new(self, profile: InstrumentProfile) -> None:
        existing = self._matching_saved_instrument_profile(profile)
        if existing is not None and replace(profile, profile_id=existing.profile_id) == existing:
            self._selected_instrument_profile_id = existing.profile_id
            self.settings.setValue("instrument/active_profile_id", existing.profile_id)
            QMessageBox.information(
                self,
                "Instrument profile",
                f"This instrument profile is already saved as '{existing.identity.name}'.",
            )
            if self._instrument_profile_dialog is not None:
                self._instrument_profile_dialog.set_profiles(
                    self.instrument_profile_library.list_profiles(),
                    current_profile=existing,
                )
            self._refresh_instrument_profile_selector()
            return
        saved = replace(profile, profile_id=f"instrument-{uuid4()}")
        try:
            self.instrument_profile_library.save_profile(saved)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Instrument profile", str(exc))
            return
        self._selected_instrument_profile_id = saved.profile_id
        self.settings.setValue("instrument/active_profile_id", saved.profile_id)
        if self._instrument_profile_dialog is not None:
            self._instrument_profile_dialog.set_profiles(
                self.instrument_profile_library.list_profiles(),
                current_profile=saved,
            )
        self._refresh_instrument_profile_selector()

    def _update_instrument_profile(self, profile: InstrumentProfile) -> None:
        try:
            self.instrument_profile_library.save_profile(profile, overwrite=True)
        except ValueError as exc:
            QMessageBox.warning(self, "Instrument profile", str(exc))
            return
        if self._instrument_profile_dialog is not None:
            self._instrument_profile_dialog.set_profiles(
                self.instrument_profile_library.list_profiles(),
                current_profile=profile,
            )
        self._refresh_instrument_profile_selector()

    def _delete_instrument_profile(self, profile_id: str) -> None:
        try:
            self.instrument_profile_library.delete(profile_id)
        except ValueError as exc:
            QMessageBox.warning(self, "Instrument profile", str(exc))
            return
        self._selected_instrument_profile_id = BUILTIN_PROFILE_ID
        self.settings.setValue("instrument/active_profile_id", BUILTIN_PROFILE_ID)
        if self._instrument_profile_dialog is not None:
            self._instrument_profile_dialog.close()
        self._refresh_instrument_profile_selector()

    def _patterns_for_instrument_profile(self, *, selected: bool = False, scope: str | None = None) -> list[object]:
        if scope is not None:
            if scope == 'all':
                return list(self.project.patterns)
            active = self._active_pattern()
            if active is None:
                return []
            if scope == 'active':
                return [active]
            if scope == 'series':
                series = self.project.series_for_object('pattern', active.id)
                if series is None:
                    return []
                ids = set(series.pattern_ids)
                return [pattern for pattern in self.project.patterns if pattern.id in ids]
            return []
        if not selected:
            active = self._active_pattern()
            return [active] if active is not None else []
        checked_ids = set(self.tree.checked_pattern_ids())
        patterns = [pattern for pattern in self.project.patterns if pattern.id in checked_ids]
        if patterns:
            return patterns
        active = self._active_pattern()
        return [active] if active is not None else []

    def _confirm_instrument_profile_widths(self, profile: InstrumentProfile, patterns: list[object]) -> bool:
        findings = []
        for pattern in patterns:
            try:
                rows = instrument_width_warning_rows(profile, observed_pattern_data(pattern))
            except ValueError as exc:
                findings.append(f"{pattern.name}: instrument widths cannot be evaluated: {exc}")
                continue
            if rows:
                values = "\n".join(
                    f"2theta {position:.3f} deg: instrument FWHM {predicted:.4f} deg; "
                    f"observed FWHM about {measured:.4f} deg"
                    for position, predicted, measured in rows
                )
                findings.append(f"{pattern.name}\n{values}")
        if not findings:
            return True
        resolution = profile.resolution
        units = (
            "Constant FWHM [deg]" if resolution.model == "constant_fwhm" else
            "GSAS-II: U/V/W variance [centideg^2]; X/Y [centideg]"
            if resolution.coefficient_units == "gsas_cw" else
            "Finder: U/V/W FWHM^2 [deg^2]; X/Y [deg]"
        )
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle("Check instrument profile")
        dialog.setText("The instrument profile may not match the experimental peak widths.")
        summary = f"Profile: {profile.identity.name}\nUnits: {units}\n\n{findings[0]}"
        if len(findings) > 1:
            summary += f"\n\nSimilar issues in {len(findings) - 1} other pattern(s)."
        dialog.setInformativeText(
            summary + "\n\nCheck the coefficient units and calibration. Observed widths are approximate; "
            "this warning does not establish that the calibration is wrong. "
            "Coefficients will not be changed automatically."
        )
        dialog.setDetailedText("\n\n".join(findings))
        back = dialog.addButton("Back", QMessageBox.ButtonRole.RejectRole)
        apply = dialog.addButton("Apply anyway", QMessageBox.ButtonRole.AcceptRole)
        dialog.setDefaultButton(back)
        dialog.setEscapeButton(back)
        dialog.exec()
        return dialog.clickedButton() is apply

    def _apply_instrument_profile(self, profile: InstrumentProfile, *, selected: bool, refresh: bool = True,
                                  scope: str | None = None) -> bool:
        patterns = self._patterns_for_instrument_profile(selected=selected, scope=scope)
        if not patterns:
            return False
        if not self._confirm_instrument_profile_widths(profile, patterns):
            self._refresh_instrument_profile_selector()
            return False
        queue = getattr(self, "visible_profile_calculation_queue", None)
        if queue is not None:
            queue.clear()
        changed_scans = {pattern.id for pattern in patterns
                         if self._instrument_profile_for_pattern(pattern).calculation_key() != profile.calculation_key()}
        apply_profile_snapshot(patterns, profile)
        self._selected_instrument_profile_id = profile.profile_id
        self.settings.setValue("instrument/active_profile_id", profile.profile_id)
        for cache_name in (
            "_candidate_peak_cache",
            "_candidate_json_peak_cache",
            "_candidate_probability_cache",
            "_candidate_gain_profile_cache",
            "_corundum_peak_cache",
            "_auto_scoring_cache",
        ):
            cache = getattr(self, cache_name, None)
            if cache is not None:
                cache.clear()
        for pattern in patterns:
            if pattern.id in changed_scans:
                self._discard_scores_for_changed_scan(pattern.id)
            state = getattr(self, "profile_states", {}).get(getattr(pattern, "id", ""), {})
            if isinstance(state, dict):
                state.pop("result_snapshot", None)
            self._invalidate_match_profile_cache(pattern.id)
        self.project.touch()
        self.project_changed.emit()
        self._refresh_instrument_profile_selector()
        self._refresh_observed_pattern_plot()
        if refresh:
            self._recalculate_match_profile()
            self._rerank_loaded_candidates_for_instrument_change()
        self._schedule_project_profiles()
        return True
