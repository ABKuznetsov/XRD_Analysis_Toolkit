from __future__ import annotations
from xrd_finder.services.source_registry import is_structure_source

from copy import deepcopy
from pathlib import Path

from xrd_finder.core.finder_state import FinderProjectState
from xrd_finder.io.cif_loader import create_phase_from_cif
from xrd_finder.io.analysis_summary_builder import build_analysis_summary
from xrd_finder.ui.element_filter import element_sort_key


class PhaseFinderProjectStateActionsMixin:
    def _saved_candidate_structure(self,candidate,pattern_id=None):
        from xrd_finder.io.structure_snapshot import restore_structure
        pattern=self._active_pattern()
        pattern_id=pattern_id or getattr(pattern,'id',None)
        record=self.profile_states.get(pattern_id,{}).get('structure_snapshots',{}).get(self._candidate_key(candidate))
        if not record:return None
        path=self._candidate_local_cif_path(candidate)
        return restore_structure(record,path)

    def _collect_project_candidate_cif_paths(self) -> dict[str, str]:
        """Resolve one readable local CIF path for every saved candidate key."""
        candidates = list(self.match_candidates)
        for profile_state in self.profile_states.values():
            if isinstance(profile_state, dict):
                candidates.extend(profile_state.get("candidates", []) or [])

        existing_paths = getattr(self.project.finder_state, "candidate_cif_paths", {}) or {}
        candidate_paths: dict[str, str] = {}
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            source = str(candidate.get("Source", "") or candidate.get("Qual.", "")).strip().upper()
            entry = str(candidate.get("Entry", "")).strip()
            if not is_structure_source(source) or not entry:
                continue
            candidate_key = self._candidate_key(candidate)
            if candidate_key in candidate_paths:
                continue

            local_path = self._candidate_local_cif_path(candidate)
            possible_paths = (local_path, existing_paths.get(candidate_key))
            for possible_path in possible_paths:
                if possible_path is None:
                    continue
                path = Path(possible_path)
                try:
                    with path.open("rb"):
                        pass
                except OSError:
                    continue
                candidate_paths[candidate_key] = str(path)
                break
            else:
                display_name = str(
                    candidate.get("_DisplayName", "")
                    or candidate.get("Phase", "")
                    or candidate.get("Candidate phase", "")
                    or candidate.get("Name", "")
                    or candidate.get("Formula", "")
                    or entry
                )
                raise ValueError(
                    f"Cannot save CIF asset for phase {display_name!r} ({source}:{entry}): "
                    "no readable local CIF is available."
                )
        return candidate_paths

    def _sync_finder_state_to_project(self, *, for_save: bool = False) -> None:
        if not hasattr(self, "candidate_table"):
            return
        if hasattr(self, "_save_active_profile_state"):
            self._save_active_profile_state()
        if for_save:
            self._upgrade_project_profile_signatures()
        current = self.tree.current_object()
        right_tab = (self.right_tabs.tabBar().tabData(self.right_tabs.currentIndex()) or self.right_tabs.tabText(self.right_tabs.currentIndex())) if self.right_tabs.count() else "Elements"
        try:
            view_range = [list(axis_range) for axis_range in self._plot_view_range()]
        except Exception:
            view_range = []
        previous = self.project.finder_state
        cif_profiles = getattr(previous, "project_cif_profiles", {})
        cif_profiles = cif_profiles if isinstance(cif_profiles, dict) else {}
        self.project.finder_state = FinderProjectState(
            checked_pattern_ids=self.tree.checked_pattern_ids(),
            pattern_display_order_ids=self.tree.pattern_ids_in_tree_order(),
            checked_phase_ids=self.tree.checked_phase_ids(),
            current_object_type=current[0] if current else "",
            current_object_id=current[1] if current else "",
            tree_expansion_state=self.tree.expansion_state(),
            show_all_selected_patterns=bool(self.show_all_selected_patterns),
            pattern_stack_offset_percent=int(self.pattern_stack_offset_percent),
            normalize_observed_patterns=bool(self.normalize_observed_patterns),
            scoring_source=getattr(self, '_scoring_source', 'Auto'),
            grid_visible=bool(self.grid_visible),
            show_hkl_labels=bool(self.show_hkl_labels),
            right_tab=right_tab,
            candidate_rows=self.candidate_table.ranking_row_values(),
            candidate_current_row=self.candidate_table.ranking_current_row(),
            match_candidates=[dict(candidate) for candidate in self.match_candidates],
            match_current_row=int(self.match_table.currentRow()),
            match_quantities={str(key): float(value) for key, value in self.match_quantities.items()},
            match_iic={str(key): float(value) for key, value in self.match_iic.items()},
            match_zero_shifts={str(key): float(value) for key, value in self.match_zero_shifts.items()},
            match_cell_scales={str(key): float(value) for key, value in self.match_cell_scales.items()},
            match_alignment_scores={str(key): str(value) for key, value in self.match_alignment_scores.items()},
            candidate_cif_paths=self._collect_project_candidate_cif_paths(),
            profile_states=deepcopy(self.profile_states),
            project_cif_profiles={phase.id: cif_profiles[phase.id] for phase in self.project.phases
                                  if phase.id in cif_profiles},
            project_cif_instrument=(self._active_instrument_profile().to_dict()
                                    if self.project.structures and not self.project.patterns else {}),
            pattern_sample_refs=deepcopy(
                getattr(self.project.finder_state, "pattern_sample_refs", {}) or {}
            ),
            analysis_preview_paths=deepcopy(
                getattr(self, "analysis_preview_paths", {}) or {}
            ),
            phase_colors={str(key): str(value) for key, value in self.phase_colors.items()},
            observed_pattern_colors={str(key): str(value) for key, value in self.observed_pattern_colors.items()},
            common_phase_legend_position=list(getattr(self.project.finder_state, 'common_phase_legend_position', []) or []),
            common_phase_legend_width=previous.common_phase_legend_width,
            multi_phase_legend_mode=self.plot_view_settings.multi_phase_legend_mode,
            multi_legend_phase_names_visible=self.plot_view_settings.multi_legend_phase_names_visible,
            plot_view_range=view_range,
            selected_elements=sorted(self.selected_elements, key=element_sort_key),
            selected_element_order=list(self.selected_element_order),
            element_states=dict(self.element_states),
            exclude_all_other_elements=bool(self.exclude_all_other_elements),
            search_text=self.search_input.text().strip() if self.search_input is not None else "",
            name_text=self.name_input.text().strip() if self.name_input is not None else "",
            formula_text=self.formula_sum_input.text().strip() if self.formula_sum_input is not None else "",
            ccdc_doi_text=self.ccdc_doi_input.text().strip() if self.ccdc_doi_input is not None else "",
            inorganics_checked=self.inorganics_checkbox.isChecked() if self.inorganics_checkbox is not None else True,
            organics_checked=self.organics_checkbox.isChecked() if self.organics_checkbox is not None else False,
            structural_data_checked=self.structural_data_checkbox.isChecked() if self.structural_data_checkbox is not None else True,
            reference_patterns_checked=self.reference_patterns_checkbox.isChecked() if self.reference_patterns_checkbox is not None else False,
            rank_by_probability_checked=self.rank_by_probability_checkbox.isChecked() if self.rank_by_probability_checkbox is not None else True,
        )
        from xrd_finder import __version__

        self.project.analysis_summary = build_analysis_summary(self.project, __version__)

    def _upgrade_project_profile_signatures(self) -> None:
        """Upgrade stored results on save, including profiles outside the current view."""
        from xrd_finder.io.finder_result_cache import upgrade_legacy_result_signature

        for pattern in self.project.patterns:
            profile = self.profile_states.get(pattern.id, {})
            candidates = profile.get('candidates')
            records = [profile.get(field) for field in ('calculated_result', 'pending_position_alignment')]
            legacy = [record for record in records if isinstance(record, dict) and 'input_signature' not in record]
            if not candidates or not legacy:
                continue
            variants = [(False, False), (True, False)]
            if self._scoring_source_for_pattern(pattern) == 'Auto':
                variants.extend([(False, True), (True, True)])
            for normalized, full_range in variants:
                key = self._finder_cache_key(pattern, candidates, portable=True,
                                             legacy_normalized=normalized, legacy_full_range=full_range)
                legacy = [record for record in legacy if not upgrade_legacy_result_signature(record, key)]
                if not legacy:
                    break

    def _restore_finder_state_from_project(self) -> None:
        state = getattr(self.project, "finder_state", None)
        if state is None:
            return
        self._project_restore_warnings: list[str] = []
        self.profile_states = deepcopy(getattr(state, "profile_states", {}) or {})
        self.analysis_preview_paths = dict(
            getattr(state, "analysis_preview_paths", {}) or {}
        )
        self.phase_colors = dict(getattr(state, "phase_colors", {}) or {})
        self.observed_pattern_colors = dict(getattr(state, "observed_pattern_colors", {}) or {})
        self.show_all_selected_patterns = False
        tree_signals_were_blocked = self.tree.blockSignals(True)
        try:
            self.tree.restore_expansion_state(getattr(state, "tree_expansion_state", {}) or {})
            self.tree.set_checked_pattern_ids(state.checked_pattern_ids)
            self.tree.set_checked_phase_ids(state.checked_phase_ids)
            if state.current_object_type and state.current_object_id:
                self.tree.select_object(state.current_object_type, state.current_object_id)
        finally:
            self.tree.blockSignals(tree_signals_were_blocked)
        self.show_all_selected_patterns = bool(state.show_all_selected_patterns)
        self.pattern_stack_offset_percent = int(state.pattern_stack_offset_percent)
        self.normalize_observed_patterns = bool(getattr(state, "normalize_observed_patterns", False))
        self._set_scoring_source_status(self._scoring_source_for_pattern(self._active_pattern()))
        self.grid_visible = bool(state.grid_visible)
        self.show_hkl_labels = bool(state.show_hkl_labels)
        self._restore_project_phase_legend_settings(state)
        control_bar = getattr(self, "finder_plot_control_bar", None)
        if control_bar is not None:
            mode = "All selected" if self.show_all_selected_patterns else "One"
            controls = (
                control_bar.pattern_display_mode,
                control_bar.pattern_offset_slider,
                control_bar.normalize_patterns_checkbox,
            )
            previous_signal_states = [control.blockSignals(True) for control in controls]
            try:
                control_bar.pattern_display_mode.setCurrentText(mode)
                control_bar.pattern_offset_slider.setValue(
                    max(0, min(150, self.pattern_stack_offset_percent))
                )
                control_bar.normalize_patterns_checkbox.setChecked(
                    self.normalize_observed_patterns
                )
            finally:
                for control, was_blocked in zip(controls, previous_signal_states):
                    control.blockSignals(was_blocked)
        self._restore_filter_state(state)
        self._restore_match_state(state)
        active = self._active_pattern()
        score_records = self.profile_states.get(getattr(active, 'id', None), {}).get('score_results')
        score_records = score_records if isinstance(score_records, dict) else {}
        if state.candidate_rows:
            from xrd_finder.io.score_cache import project_score_input_signature, restore_project_scores
            rows = self._candidate_state_rows(state.candidate_rows)
            saved_scores = {}
            for kind, column in (('match', 5), ('gain', 6)):
                record = score_records.get(kind, {})
                record = record if isinstance(record, dict) else {}
                restored = restore_project_scores(
                    record, rows,
                    input_signature=project_score_input_signature(self, kind) if record.get('input_signature') else None,
                )
                if record.get('input_signature') and restored is None:
                    for row in rows:
                        row[column] = ""
                saved_scores[kind] = restored
            saved_match, saved_gain = saved_scores['match'], saved_scores['gain']
            self._candidate_gain_auto_enabled = saved_gain is not None or any(row[6] for row in rows)
            self._set_candidate_rows(rows, skip_rank=True)
            if saved_match is not None:
                self._auto_search_ranked_rows = saved_match['rows']
                self._auto_search_scored_keys = {tuple(key) for key in saved_match.get('scored', [])}
                self.candidate_table.set_match_diagnostics(
                    {tuple(key): value for key, value in saved_match.get('failures', [])},
                    {tuple(key) for key in saved_match.get('unavailable', [])})
            if saved_gain is not None:
                self._candidate_hidden_match_by_key = saved_gain.get('hidden_matches', {})
                self._last_gain_debug = saved_gain.get('debug', '')
                self.candidate_table.set_joint_gain_diagnostics(
                    saved_gain.get('evidence', {}).get('_gain_joint_by_key', {}))
            if 0 <= state.candidate_current_row < self.candidate_table.rowCount():
                previous_block_state = self.candidate_table.blockSignals(True)
                try:
                    self.candidate_table.select_ranking_row(state.candidate_current_row)
                finally:
                    self.candidate_table.blockSignals(previous_block_state)
        self._sync_zero_shift_controls()
        for index in range(self.right_tabs.count()):
            if state.right_tab in {self.right_tabs.tabText(index),self.right_tabs.tabBar().tabData(index)}:
                self.right_tabs.setCurrentIndex(index)
                break
        self._set_grid_visible(self.grid_visible)
        self._refresh_observed_pattern_plot()
        if any(self._profile_candidates_for_pattern(pattern) for pattern in self._patterns_to_display()):
            previous_network_suppression = bool(getattr(self, "_suppress_candidate_network", False))
            self._suppress_candidate_network = True
            try:
                self._recalculate_match_profile(auto_zoom=False)
            finally:
                self._suppress_candidate_network = previous_network_suppression
        else:
            self._update_match_table()
        saved_range = getattr(state, "plot_view_range", []) or []
        valid_range = len(saved_range) == 2 and all(
            isinstance(axis_range, (list, tuple)) and len(axis_range) == 2
            for axis_range in saved_range
        )
        if valid_range:
            self._restore_plot_view_range(
                (
                    (float(saved_range[0][0]), float(saved_range[0][1])),
                    (float(saved_range[1][0]), float(saved_range[1][1])),
                )
            )
        if self._project_restore_warnings:
            show_warnings = getattr(self, "_show_project_load_warnings", None)
            if callable(show_warnings):
                show_warnings(list(self._project_restore_warnings))
        self._install_embedded_candidate_cifs(state)

    def _install_embedded_candidate_cifs(self, state: FinderProjectState) -> None:
        project = self.project
        cache = self.local_phase_cache
        pending = tuple(state.candidate_cif_paths.items())
        if not pending:
            return

        def index():
            library = cache.for_worker()
            warnings = []
            for candidate_key, path in pending:
                source, _, entry_id = candidate_key.partition(":")
                if not source or not entry_id or not Path(path).is_file():
                    continue
                try:
                    library.install_embedded_cif(path, source, entry_id)
                except Exception as exc:
                    warnings.append(
                        f"Could not index embedded CIF {source}:{entry_id} in the local library. "
                        f"The project can use its embedded copy. {exc}"
                    )
            return warnings

        def report(warnings):
            if self.project is not project:
                return
            for candidate, updated in zip(self.match_candidates, self._candidate_copy_list(self.match_candidates)):
                for field in ("I/Ic*", "_IicMethod"):
                    if field in updated:
                        candidate[field] = updated[field]
            self._update_match_table()
            if warnings:
                self._show_project_load_warnings(warnings)

        self._run_background_task(
            "Embedded CIFs", "Indexing embedded CIFs for library searches…",
            index, report, operation_name="project.index_embedded_cifs",
        )

    def _restore_filter_state(self, state: FinderProjectState) -> None:
        stored_states = dict(state.element_states)
        symbols = self._element_symbols()
        required = {
            element for element, value in stored_states.items() if value == "required"
        } | set(state.selected_elements)
        legacy_allowed = {
            element for element, value in stored_states.items() if value in {"optional", "neutral", "any"}
        }
        excluded = {
            element for element, value in stored_states.items() if value == "excluded"
        }
        if state.exclude_all_other_elements:
            excluded.update(set(symbols) - required - legacy_allowed)
        self.element_states = {
            **{element: "required" for element in required},
            **{element: "excluded" for element in excluded - required},
        }
        self.selected_elements = set(required)
        self.selected_element_order = [
            element for element in state.selected_element_order if element in self.selected_elements
        ]
        self.exclude_all_other_elements = bool(state.exclude_all_other_elements)
        if self.element_table is not None:
            for element in symbols:
                self.element_table.set_element_state(
                    element,
                    self.element_states.get(element, "neutral"),
                )
        if self.search_input is not None:
            self.search_input.setText(state.search_text)
        if self.name_input is not None:
            self.name_input.setText(state.name_text)
        if self.formula_sum_input is not None:
            self.formula_sum_input.setText(state.formula_text)
        if self.ccdc_doi_input is not None:
            self.ccdc_doi_input.setText(state.ccdc_doi_text)
        if self.inorganics_checkbox is not None:
            self.inorganics_checkbox.setChecked(state.inorganics_checked)
        if self.organics_checkbox is not None:
            self.organics_checkbox.setChecked(state.organics_checked)
        if self.structural_data_checkbox is not None:
            self.structural_data_checkbox.setChecked(state.structural_data_checked)
        if self.reference_patterns_checkbox is not None:
            self.reference_patterns_checkbox.setChecked(state.reference_patterns_checked)
        if self.rank_by_probability_checkbox is not None:
            self.rank_by_probability_checkbox.setChecked(state.rank_by_probability_checked)
        self._update_element_fields()

    def _restore_match_state(self, state: FinderProjectState) -> None:
        self.match_candidates = [dict(candidate) for candidate in state.match_candidates]
        self.match_structures.clear()
        # Quant is derived: older projects used a different scale convention.
        # Recompute from physical profiles before showing percentages.
        self.match_quantities = {}
        reference_keys = {self._candidate_key(candidate) for candidate in self.match_candidates
                          if str(candidate.get("Source", "")).upper()=="PDF2"}
        self.match_iic = {str(key):float(value) for key,value in state.match_iic.items() if str(key) in reference_keys}
        self.match_zero_shifts = {str(key): float(value) for key, value in state.match_zero_shifts.items()}
        self.match_cell_scales = {str(key): float(value) for key, value in state.match_cell_scales.items()}
        self.match_alignment_scores = {str(key): str(value) for key, value in state.match_alignment_scores.items()}
        stored_structures = self._finder_candidate_structure_overrides(
            self._active_pattern(),
            self.match_candidates,
        )
        for candidate in self.match_candidates:
            candidate_key = self._candidate_key(candidate)
            structure = None
            restore_error: Exception | None = None
            used_saved_structure = False
            try:
                local_path = self._candidate_local_cif_path(candidate)
                if local_path is None:
                    raise FileNotFoundError("no readable CIF is available")
                structure=self._saved_candidate_structure(candidate)
                if structure is None:
                    _phase, structure = create_phase_from_cif(local_path)
                phase_name = self._candidate_phase_name(candidate)
                if phase_name:
                    structure.name = phase_name
            except Exception as exc:
                restore_error = exc
                structure = None
            if structure is None:
                structure = stored_structures.get(candidate_key)
                used_saved_structure = structure is not None
            if restore_error is not None:
                source = str(candidate.get("Source", "") or candidate.get("Qual.", "") or "unknown")
                entry_id = str(candidate.get("Entry", "") or "unknown")
                display_name = str(
                    candidate.get("_DisplayName", "")
                    or candidate.get("Phase", "")
                    or candidate.get("Candidate phase", "")
                    or candidate.get("Name", "")
                    or candidate.get("Formula", "")
                    or entry_id
                )
                details = str(restore_error).strip() or type(restore_error).__name__
                if used_saved_structure:
                    warning = (
                        f"Could not restore CIF for phase {display_name!r} ({source}:{entry_id}); "
                        f"using saved structure only: {details}"
                    )
                else:
                    warning = f"Could not restore phase {display_name!r} ({source}:{entry_id}): {details}"
                self._project_restore_warnings.append(warning)
            if structure is not None:
                self.match_structures[candidate_key] = structure
        self._update_match_table()
        if 0 <= state.match_current_row < self.match_table.rowCount():
            self.match_table.selectRow(state.match_current_row)

    def _match_candidates_have_structures(self) -> bool:
        return bool(self.match_candidates) and all(
            self._candidate_key(candidate) in self.match_structures
            for candidate in self.match_candidates
        )

    def _candidate_state_rows(self, candidates: list[dict[str, str]]) -> list[list[str]]:
        rows = []
        for candidate in candidates:
            row = [
                candidate.get("Source", ""),
                candidate.get("Entry", ""),
                candidate.get("Formula", ""),
                candidate.get("Phase", ""),
                candidate.get("Space group", ""),
                candidate.get("Match (%)", ""),
                candidate.get("Gain (%)", ""),
                candidate.get("I/Ic*", ""),
            ]
            rows.append(row)
        return rows
