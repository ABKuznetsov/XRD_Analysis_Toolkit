from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtWidgets import QInputDialog, QMessageBox

from xrd_finder.core.series import SeriesAnalysis
from xrd_finder.core.base import new_id, utc_now
from xrd_finder.io.cif_loader import create_phase_from_cif


class PhaseFinderProjectTreeActionsMixin:
    def _create_project_series(self) -> None:
        default_name = f"Series {len(self.project.series) + 1}"
        name, accepted = QInputDialog.getText(self, "Add series", "Name:", text=default_name)
        name = name.strip()
        if not accepted or not name:
            return
        series = SeriesAnalysis.create(name=name, kind="collection")
        self.project.series.append(series)
        self.project.touch()
        self.tree.set_project(self.project)
        self.tree.select_object("series", series.id)
        self.project_changed.emit()

    def _move_project_object_to_series(self, object_type: str, object_id: str, series_id: str) -> None:
        if object_type not in {"pattern", "phase"}:
            return
        objects = self.project.patterns if object_type == "pattern" else self.project.phases
        if not any(project_object.id == object_id for project_object in objects):
            return
        if series_id and not any(series.id == series_id for series in self.project.series):
            return
        self.project.assign_object_to_series(object_type, object_id, series_id or None)
        self.project.touch()
        self.tree.set_project(self.project)
        self.tree.select_object(object_type, object_id)
        self.project_changed.emit()

    def _series_id_for_new_project_object(self) -> str | None:
        return self.tree.current_series_id()

    def _copy_pattern_to_series(self, pattern_id: str, series_id: str) -> None:
        source = next((pattern for pattern in self.project.patterns if pattern.id == pattern_id), None)
        if source is None:
            return
        new_series = None
        if series_id == "__new__":
            name, accepted = QInputDialog.getText(
                self, "Copy to new series", "Name:", text=f"Series {len(self.project.series) + 1}",
            )
            if not accepted or not name.strip():
                return
            new_series = SeriesAnalysis.create(name.strip(), kind="collection")
            series_id = new_series.id
        elif series_id and not any(series.id == series_id for series in self.project.series):
            return

        self._save_active_profile_state()
        copied = deepcopy(source)
        copied.id = new_id("pattern")
        copied.created_at = copied.updated_at = utc_now()
        copied.metadata["copied_from_pattern_id"] = source.id
        names = {pattern.name for pattern in self.project.patterns
                 if getattr(self.project.series_for_object("pattern", pattern.id), "id", "") == series_id}
        number = 1
        while copied.name in names:
            suffix = "copy" if number == 1 else f"copy {number}"
            copied.name = f"{source.name} ({suffix})"
            number += 1

        # Sample-linked models must not be shared: later cell refinement on a
        # figure-set copy must leave the original sample's model untouched.
        phase_ids = {}
        phases, structures = [], []
        for phase_id in source.linked_phase_ids:
            if phase_id in phase_ids:
                continue
            phase = next((item for item in self.project.phases if item.id == phase_id), None)
            if phase is None:
                continue
            clone = deepcopy(phase)
            clone.id = new_id("phase")
            clone.created_at = clone.updated_at = copied.created_at
            clone.metadata["copied_for_pattern_id"] = copied.id
            structure = self._structure_for_phase(phase_id)
            clone.structure_id = None
            if structure is not None:
                model = deepcopy(structure)
                model.id = new_id("structure")
                model.phase_id = clone.id
                model.created_at = model.updated_at = copied.created_at
                clone.structure_id = model.id
                structures.append(model)
            phase_ids[phase_id] = clone.id
            phases.append(clone)
        copied.linked_phase_ids = [phase_ids[phase_id] for phase_id in source.linked_phase_ids if phase_id in phase_ids]
        state = deepcopy(self.profile_states.get(source.id, {}))
        state.pop("result_snapshot", None)
        for candidate in state.get("candidates", []):
            old_key = self._candidate_key(candidate)
            color = candidate.get("_Color") or self.phase_colors.get(old_key)
            if color:
                candidate["_Color"] = color
            candidate["_LocalAppearance"] = True
            if self._candidate_source(candidate) == "USER" and candidate.get("Entry") in phase_ids:
                candidate["Entry"] = phase_ids[candidate["Entry"]]
                paths = self.project.finder_state.candidate_cif_paths
                if old_key in paths:
                    paths[self._candidate_key(candidate)] = paths[old_key]
        self.profile_states[copied.id] = state
        if source.id in self.observed_pattern_colors:
            self.observed_pattern_colors[copied.id] = self.observed_pattern_colors[source.id]
        sample_refs = self.project.finder_state.pattern_sample_refs
        if source.id in sample_refs:
            sample_refs[copied.id] = deepcopy(sample_refs[source.id])
        checked_patterns = self.tree.checked_pattern_ids()
        checked_phases = self.tree.checked_phase_ids()
        self.project.patterns.append(copied)
        self.project.phases.extend(phases)
        self.project.structures.extend(structures)
        if new_series is not None:
            self.project.series.append(new_series)
        self.project.assign_object_to_series("pattern", copied.id, series_id or None)
        for phase in phases:
            self.project.assign_object_to_series("phase", phase.id, series_id or None)
        self.project.touch()
        blocked = self.tree.blockSignals(True)
        try:
            self.tree.set_project(self.project)
            self.tree.set_checked_pattern_ids([*checked_patterns, copied.id])
            self.tree.set_checked_phase_ids(checked_phases)
            self.tree.select_object("pattern", copied.id)
        finally:
            self.tree.blockSignals(blocked)
        self._on_project_tree_selection_changed()
        self.project_changed.emit()

    def _after_cif_import(self, path: Path, phase, structure) -> None:
        try:
            entry = self.local_phase_cache.add_user_cif(path)
        except Exception:
            return
        if entry.cif_path:
            phase.source_path = entry.cif_path
            structure.source_path = entry.cif_path

    def _project_phase_user_entry(self, phase) -> str:
        if not phase.source_path:
            return phase.id
        path = Path(phase.source_path)
        entry_id = path.stem
        cached_path = self.local_phase_cache.cif_path("USER", entry_id)
        if cached_path is not None:
            return entry_id
        try:
            entry = self.local_phase_cache.add_user_cif(path)
        except Exception:
            return phase.id
        if entry.cif_path:
            phase.source_path = entry.cif_path
            structure = self._structure_for_phase(phase.id)
            if structure is not None:
                structure.source_path = entry.cif_path
        return entry.entry_id or phase.id

    def _structure_for_phase(self, phase_id: str):
        phase = next((item for item in self.project.phases if item.id == phase_id), None)
        if phase is None:
            return None
        if phase.structure_id:
            structure = next((item for item in self.project.structures if item.id == phase.structure_id), None)
            if structure is not None:
                return structure
        return next((item for item in self.project.structures if item.phase_id == phase_id), None)

    def _current_tree_phase_structure(self):
        current = self.tree.current_object()
        if current is None:
            return None
        object_type, object_id = current
        if object_type != "phase":
            return None
        structure = self._structure_for_phase(object_id)
        if structure is not None:
            return structure
        phase = next((item for item in self.project.phases if item.id == object_id), None)
        if phase is None or not phase.source_path:
            return None
        try:
            _phase, structure = create_phase_from_cif(phase.source_path)
            structure.name = phase.name or structure.name
            structure.formula = phase.formula or structure.formula
            structure.phase_id = phase.id
            structure.id = phase.structure_id or structure.id
            return structure
        except Exception:
            return None


    def _rename_project_object(self, object_type: str, object_id: str) -> None:
        current_name = ""
        if object_type == "project" and object_id == self.project.id:
            current_name = self.project.name
        elif object_type == "pattern":
            current = next((pattern for pattern in self.project.patterns if pattern.id == object_id), None)
            current_name = current.name if current is not None else ""
        elif object_type == "phase":
            current = next((phase for phase in self.project.phases if phase.id == object_id), None)
            current_name = current.name if current is not None else ""
        elif object_type == "series":
            current = next((series for series in self.project.series if series.id == object_id), None)
            current_name = current.name if current is not None else ""
        if not current_name:
            return
        new_name, accepted = QInputDialog.getText(self, "Rename", "Name:", text=current_name)
        if not accepted:
            return
        new_name = new_name.strip()
        if not new_name or new_name == current_name:
            return
        if object_type == "project" and object_id == self.project.id:
            self.project.name = new_name
            self.setWindowTitle(f"{self._base_title} - {self.project.name}")
        elif object_type == "pattern":
            current = next((pattern for pattern in self.project.patterns if pattern.id == object_id), None)
            if current is None:
                return
            current.name = new_name
        elif object_type == "phase":
            current = next((phase for phase in self.project.phases if phase.id == object_id), None)
            if current is None:
                return
            current.name = new_name
            structure = self._structure_for_phase(object_id)
            if structure is not None:
                structure.name = new_name
        elif object_type == "series":
            current = next((series for series in self.project.series if series.id == object_id), None)
            if current is None:
                return
            current.name = new_name
        self.project.touch()
        self.tree.set_project(self.project)
        self.tree.select_object(object_type, object_id)
        self._refresh_project_phase_candidates()
        self._refresh_observed_pattern_plot()

    def _delete_project_objects(self, targets: list[tuple[str, str]]) -> None:
        selected = {tuple(target) for target in targets}
        patterns = [pattern for pattern in self.project.patterns if ("pattern", pattern.id) in selected]
        phases = [phase for phase in self.project.phases if ("phase", phase.id) in selected]
        series = [group for group in self.project.series if ("series", group.id) in selected]
        count = len(patterns) + len(phases) + len(series)
        if not count:
            return

        pattern_ids = {item.id for item in patterns}
        phase_ids = {item.id for item in phases}
        series_ids = {item.id for item in series}
        if count == 1:
            label, item = next((label, items[0]) for label, items in (
                ("XRD pattern", patterns), ("CIF phase", phases), ("series", series),
            ) if items)
            title = f"Delete {label}"
            message = f"Delete {label} '{item.name}' from this project?"
        else:
            title = "Delete selected items"
            message = (f"Delete {count} selected items from this project?\n\n"
                       f"XRD patterns: {len(patterns)}\nCIF phases: {len(phases)}\nSeries: {len(series)}")
        if series:
            message += "\n\nUnselected items in deleted series will move to 'No series'."
        message += "\n\nThis action cannot be undone."
        answer = QMessageBox.question(
            self, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        if self.active_profile_pattern_id in pattern_ids:
            self._cancel_candidate_search_jobs()
            self.active_profile_pattern_id = None
            self._load_profile_state(None)
        self.project.patterns = [pattern for pattern in self.project.patterns if pattern.id not in pattern_ids]
        self.project.phases = [phase for phase in self.project.phases if phase.id not in phase_ids]
        self.project.series = [group for group in self.project.series if group.id not in series_ids]
        self.project.prune_series_memberships()
        for pattern_id in pattern_ids:
            self.profile_states.pop(pattern_id, None)
            self.analysis_preview_paths.pop(pattern_id, None)
            self.observed_pattern_colors.pop(pattern_id, None)
        if phase_ids:
            structure_ids = {phase.structure_id for phase in phases if phase.structure_id}
            self.project.structures = [
                structure for structure in self.project.structures
                if structure.phase_id not in phase_ids and structure.id not in structure_ids
            ]
            for pattern in self.project.patterns:
                pattern.linked_phase_ids = [phase_id for phase_id in pattern.linked_phase_ids if phase_id not in phase_ids]

            def keep_candidate(candidate):
                return not (self._candidate_source(candidate) == "USER" and candidate.get("Entry") in phase_ids)

            self.match_candidates = [candidate for candidate in self.match_candidates if keep_candidate(candidate)]
            for state in self.profile_states.values():
                candidates = state.get("candidates")
                if isinstance(candidates, list):
                    state["candidates"] = [candidate for candidate in candidates if keep_candidate(candidate)]
            records = getattr(self.project.finder_state, "project_cif_profiles", None)
            if isinstance(records, dict):
                for phase_id in phase_ids:
                    records.pop(phase_id, None)
            self._invalidate_match_profile_cache()
        else:
            for pattern_id in pattern_ids:
                self._invalidate_match_profile_cache(pattern_id)

        self.project.touch()
        current = self.tree.current_object()
        blocked = self.tree.blockSignals(True)
        try:
            self.tree.set_project(self.project)
            if current is not None and current not in selected:
                self.tree.select_object(*current)
        finally:
            self.tree.blockSignals(blocked)
        if patterns or phases:
            self._refresh_project_phase_candidates()
        self._on_project_tree_selection_changed()
        self._update_match_table()
        self.project_changed.emit()

    def _refresh_project_phase_candidates(self) -> None:
        if not hasattr(self, "candidate_table"):
            return
        rows = [
            ["USER", self._project_phase_user_entry(phase), phase.formula, phase.name, "", "loaded structure"]
            for phase in self.project.phases
        ]
        if not rows:
            rows = [["", "", "", "No phases yet", "", ""]]
        self._set_candidate_rows(rows)

    def _on_project_tree_selection_changed(self) -> None:
        if not hasattr(self, "match_plot"):
            return
        if hasattr(self, "_ensure_active_instrument_profile"):
            self._ensure_active_instrument_profile()
        if hasattr(self, "_refresh_instrument_profile_selector"):
            self._refresh_instrument_profile_selector()
        if hasattr(self, "_activate_current_profile_state"):
            self._activate_current_profile_state()
        self._clear_probability_caches()
        view_range = self._plot_view_range() if self.show_all_selected_patterns else None
        display_signature = getattr(self, '_plot_display_signature', None)
        try:
            self._refresh_observed_pattern_plot()
            if hasattr(self, "_update_compound_card_sample"):
                self._update_compound_card_sample()
            displayed_patterns = self._patterns_to_display() if self.show_all_selected_patterns else [self._active_pattern()]
            has_profile_candidates = any(self._profile_candidates_for_pattern(pattern) for pattern in displayed_patterns if pattern is not None)
            if has_profile_candidates:
                self._recalculate_match_profile()
            elif self.active_overlay_entry_id:
                candidate = self._selected_candidate_row()
                if candidate is not None:
                    self.active_overlay_entry_id = None
                    self._calculate_candidate_overlay(candidate, show_errors=False)
        finally:
            if self.show_all_selected_patterns and display_signature != getattr(self, '_plot_display_signature', None):
                self._reset_match_plot_view()
            else:
                self._restore_plot_view_range(view_range)
            if hasattr(self, "_update_profile_view_context"):
                self._update_profile_view_context()
