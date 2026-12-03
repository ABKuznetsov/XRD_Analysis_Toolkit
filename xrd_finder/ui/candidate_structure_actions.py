from __future__ import annotations
from xrd_finder.services.source_registry import is_structure_source

from pathlib import Path

from PySide6.QtWidgets import QMessageBox

from xrd_finder.finder.context import CalculationContext
from xrd_finder.io.cif_loader import create_phase_from_cif
from xrd_finder.io.cif_powder_pattern import extract_cif_powder_peaks
from xrd_finder.services.calculated_pattern_service import radiation_lines_from_wavelength
from xrd_finder.services.local_phase_cache import DERIVED_CACHE_VERSION


class PhaseFinderCandidateStructureActionsMixin:
    def _phase_legend_label(self, candidate: dict[str, str]) -> str:
        return self._candidate_phase_name(candidate) or candidate.get("Entry", "") or "phase"

    def _selected_candidate_row(self) -> dict[str, str] | None:
        return self.candidate_table.selected_row_values()

    def _candidate_row_values(self, row: int) -> dict[str, str]:
        return self.candidate_table.row_values(row)

    def _candidate_rows(self) -> list[dict[str, str]]:
        rows = []
        for candidate in self.candidate_table.all_row_values():
            if candidate.get("Entry") and is_structure_source(self._candidate_source(candidate)):
                rows.append(candidate)
        return rows

    def _preview_candidate_row(self, row: int) -> None:
        self._candidate_preview_token = int(getattr(self, "_candidate_preview_token", 0)) + 1
        preview_token = self._candidate_preview_token
        if hasattr(self, "_clear_transient_candidate_preview"):
            self._clear_transient_candidate_preview()
        candidate = self._candidate_row_values(row)
        pattern = self._active_pattern()
        key = self._candidate_key(candidate)
        if pattern is not None and any(
            getattr(item, "_xrd_pattern_id", None) == pattern.id
            and getattr(item, "_xrd_phase_id", None) == key
            for item in self.plot_layers.get("phase_ticks", ())
        ):
            # This phase already has fitted/reference tick halves below the
            # scan. Selecting its card must not overlay a second, long stick.
            self.active_overlay_entry_id = None
            return
        if self._candidate_source(candidate) == "RRUFF" and candidate.get("Entry"):
            self._preview_rruff_reference(candidate, show_errors=False, preview_token=preview_token)
            return
        if self._candidate_source(candidate) == "PDF2" and candidate.get("Entry"):
            self._preview_pdf2_reference(candidate, show_errors=False, preview_token=preview_token)
            return
        if not is_structure_source(self._candidate_source(candidate)) or not candidate.get("Entry"):
            return
        self._with_candidate_cif_ready(
            candidate,
            "Preview structure",
            lambda ready_candidate: self._calculate_candidate_overlay(ready_candidate, show_errors=False, preview_token=preview_token),
            preview_token=preview_token,
        )

    def _candidate_source(self, candidate: dict[str, str]) -> str:
        return candidate.get("Source", "") or candidate.get("Qual.", "")

    def _candidate_phase_name(self, candidate: dict[str, str]) -> str:
        return (
            candidate.get("_DisplayName", "")
            or candidate.get("Phase", "")
            or candidate.get("Candidate phase", "")
        )

    def _candidate_cif_path(self, candidate: dict[str, str]) -> Path:
        source = self._candidate_source(candidate)
        entry_id = candidate.get("Entry", "")
        embedded_path = self._candidate_embedded_cif_path(candidate)
        if embedded_path is not None:
            return embedded_path
        from xrd_finder.services.source_registry import is_custom_source
        if (source in {"USER", "CCDC", "COREMOF"} or is_custom_source(source)) and entry_id:
            cached_path = self.local_phase_cache.cif_path(source, entry_id)
            if cached_path is not None:
                return cached_path
            if source == "USER":
                project_path = self._candidate_local_cif_path(candidate)
                if project_path is not None:
                    return project_path
            if is_custom_source(source):
                client = getattr(self.candidate_search_service, 'custom_sources', {}).get(source)
                if client is not None:
                    self._require_candidate_network_allowed(source, entry_id)
                    cif_path = client.download_cif(entry_id, self.local_phase_cache.root/(source.lower()+'_cif'))
                    if not self.local_phase_cache.index_cif(cif_path, source=source, entry_id=entry_id):
                        raise ValueError('The downloaded CIF could not be prepared as a crystal structure.')
                    return cif_path
            raise ValueError("CIF is not in the local library. Prepare this database or search its online source first.")
        if source == "COD" and entry_id:
            cached_path = self.local_phase_cache.cif_path("COD", entry_id)
            if cached_path is not None:
                return cached_path
            self._require_candidate_network_allowed(source, entry_id)
            entry = self._candidate_to_cod_entry(candidate)
            return self.local_phase_cache.download_cod_entry(entry, self.cod_online)
        if source == "MP" and entry_id:
            cached_path = self.local_phase_cache.cif_path("MP", entry_id)
            if cached_path is not None:
                return cached_path
            self._require_candidate_network_allowed(source, entry_id)
            target_dir = self.local_phase_cache.root / "materials_project_cif"
            cif_path = self.materials_project.download_cif(entry_id, target_dir)
            self.local_phase_cache.index_cif(cif_path, source="MP", entry_id=entry_id)
            return cif_path
        if source == "AFLOW" and entry_id:
            cached_path = self.local_phase_cache.cif_path("AFLOW", entry_id)
            if cached_path is not None:
                return cached_path
            self._require_candidate_network_allowed(source, entry_id)
            target_dir = self.local_phase_cache.root / "aflow_cif"
            cif_path = self.aflow.download_cif(entry_id, target_dir, url_hint=candidate.get("Notes", ""))
            self.local_phase_cache.index_cif(cif_path, source="AFLOW", entry_id=entry_id)
            return cif_path
        if source == "OQMD" and entry_id:
            cached_path = self.local_phase_cache.cif_path("OQMD", entry_id)
            if cached_path is not None:
                return cached_path
            self._require_candidate_network_allowed(source, entry_id)
            target_dir = self.local_phase_cache.root / "oqmd_cif"
            cif_path = self.oqmd.download_cif(entry_id, target_dir, url_hint=candidate.get("Notes", ""), formula_hint=candidate.get("Formula", ""))
            self.local_phase_cache.index_cif(cif_path, source="OQMD", entry_id=entry_id)
            return cif_path
        raise ValueError("Select a CIF structure card with a database entry ID.")

    def _require_candidate_network_allowed(self, source: str, entry_id: str) -> None:
        if getattr(self, "_suppress_candidate_network", False):
            raise ValueError(f"Remote CIF download is disabled during project load ({source}:{entry_id}).")

    def _candidate_needs_remote_cif(self, candidate: dict[str, str]) -> bool:
        source = self._candidate_source(candidate)
        entry_id = candidate.get("Entry", "")
        return bool(
            entry_id
            and source in {"COD", "MP", "AFLOW", "OQMD"}
            and self._candidate_embedded_cif_path(candidate) is None
            and self.local_phase_cache.cif_path(source, entry_id) is None
        )

    def _candidate_cache_is_ready(self, candidate: dict[str, str]) -> bool:
        source = self._candidate_source(candidate)
        entry_id = candidate.get("Entry", "")
        if source == "USER":
            return self._candidate_local_cif_path(candidate) is not None
        if not is_structure_source(source) or not entry_id:
            return False
        entry = self.local_phase_cache.get(source, entry_id)
        return bool(
            entry is not None
            and int(getattr(entry, "derived_version", 0) or 0) == DERIVED_CACHE_VERSION
            and self.local_phase_cache.peak_records(source, entry_id)
        )

    def _with_candidate_cif_ready(
        self, candidate: dict[str, str], title: str, on_ready, *, preview_token=None, bind_to_pattern=False
    ) -> None:
        if not self._candidate_needs_remote_cif(candidate):
            if (
                not self._candidate_cache_is_ready(candidate)
                and getattr(self, "_candidate_preparation_is_busy", lambda: False)()
            ):
                # The shared preparation queue already owns this CIF.  Starting a
                # second calculation from a row click would block the GUI and race
                # the background indexer.
                return
            try:
                self._integrate_ready_candidate_cif(candidate, refresh_rows=False)
            except Exception as exc:
                QMessageBox.warning(self, f"{title} failed", str(exc))
                return
            on_ready(candidate)
            return
        source = self._candidate_source(candidate)
        entry_id = candidate.get("Entry", "")
        project = self.project
        pattern = self._active_pattern() if bind_to_pattern else None
        search_token = getattr(self, "_candidate_search_request_token", 0)

        def current() -> bool:
            return (self.project is project
                    and getattr(self, "_candidate_search_request_token", 0) == search_token
                    and (preview_token is None or self._candidate_preview_token == preview_token)
                    and (not bind_to_pattern or self._active_pattern() is pattern))

        def success(path) -> None:
            if not current():
                return
            try:
                self._integrate_ready_candidate_cif(candidate, Path(path), refresh_rows=True)
            except Exception as exc:
                QMessageBox.warning(self, f"{title} failed", str(exc))
                return
            self._refresh_database_rows()
            if current():
                on_ready(candidate)

        def failure(message, _details) -> None:
            if current():
                QMessageBox.warning(self, f"{title} failed", message)

        self._run_background_task(
            title,
            f"Downloading {source} structure {entry_id}...",
            lambda: self.candidate_search_service.download_with_priority(
                (source, entry_id),
                lambda: self._candidate_cif_path(candidate),
            ),
            success,
            failure,
        )

    def _integrate_ready_candidate_cif(
        self,
        candidate: dict[str, str],
        cif_path: Path | str | None = None,
        *,
        refresh_rows: bool = True,
        save_to_user_library: bool = False,
    ) -> None:
        source = self._candidate_source(candidate)
        entry_id = candidate.get("Entry", "")
        if not is_structure_source(source) or not entry_id:
            return
        path = Path(cif_path) if cif_path is not None else self.local_phase_cache.cif_path(source, entry_id)
        if path is None or not path.is_file():
            return
        source_entry = self.local_phase_cache.get(source, entry_id)
        cache_is_ready = bool(
            source_entry is not None
            and int(getattr(source_entry, "derived_version", 0) or 0) == DERIVED_CACHE_VERSION
            and self.local_phase_cache.peak_records(source, entry_id)
        )
        if not cache_is_ready:
            self.local_phase_cache.index_cif(path, source=source, entry_id=entry_id)
            source_entry = self.local_phase_cache.get(source, entry_id)
        if (
            source_entry is None
            or int(getattr(source_entry, "derived_version", 0) or 0) != DERIVED_CACHE_VERSION
            or not self.local_phase_cache.peak_records(source, entry_id)
        ):
            raise ValueError(f"{source}:{entry_id} was downloaded but could not be indexed for Match/Gain.")
        if save_to_user_library:
            self.local_phase_cache.add_user_cif(path)
        if refresh_rows:
            self._refresh_candidate_rows_after_cif_integration(source, entry_id)

    def _refresh_candidate_rows_after_cif_integration(self, source: str, entry_id: str) -> None:
        table = getattr(self, "candidate_table", None)
        if table is None:
            return
        entry = self.local_phase_cache.get(source, entry_id)
        if entry is None:
            return
        prepared_rows = self.candidate_search_service.cache_rows([entry])
        if not prepared_rows:
            return
        prepared = prepared_rows[0]
        rows = []
        replaced = False
        for values in table.ranking_row_values():
            row = [
                values.get("Source", ""),
                values.get("Entry", ""),
                values.get("Formula", ""),
                values.get("Phase", ""),
                values.get("Sp. gr.", ""),
                values.get("Match (%)", ""),
                values.get("Gain (%)", ""),
                values.get("I/Ic", ""),
            ]
            if row[0] == source and row[1] == entry_id:
                row = prepared
                replaced = True
            rows.append(row)
        if not replaced:
            rows.append(prepared)
        self._set_candidate_rows(
            self.candidate_search_service.dedupe_candidate_rows(rows),
            force_rank=True,
        )





    def _add_selected_cif_to_project(self) -> None:
        candidate = self._selected_candidate_row()
        if candidate is None:
            QMessageBox.information(self, "Add CIF", "Select a structure source row first.")
            return

        def add_ready(ready_candidate) -> None:
            try:
                phase, structure = self._add_candidate_to_project(ready_candidate)
                self.tree.set_project(self.project)
                self.project_changed.emit()
                if structure is not None:
                    self._calculate_structure_overlay(structure)
                QMessageBox.information(self, "Add CIF", f"Added {phase.name} to project.")
            except Exception as exc:
                QMessageBox.warning(self, "Add CIF failed", str(exc))

        self._with_candidate_cif_ready(candidate, "Add CIF", add_ready)

    def _calculate_selected_cif_overlay(self) -> None:
        candidate = self._selected_candidate_row()
        if candidate is None:
            QMessageBox.information(self, "Calculate pattern", "Select a structure source row first.")
            return
        if self._candidate_source(candidate) == "RRUFF":
            self._preview_rruff_reference(candidate, show_errors=True)
            return
        if self._candidate_source(candidate) == "PDF2":
            self._preview_pdf2_reference(candidate, show_errors=True)
            return
        self._with_candidate_cif_ready(
            candidate,
            "Calculate pattern",
            lambda ready_candidate: self._calculate_candidate_overlay(ready_candidate, show_errors=True),
            bind_to_pattern=True,
        )

    def _download_selected_candidate_to_cache(self) -> None:
        candidate = self._selected_candidate_row()
        if candidate is None:
            QMessageBox.information(self, "Download CIF", "Select a COD or Materials Project row first.")
            return
        source = self._candidate_source(candidate)
        if source == "USER":
            QMessageBox.information(self, "Download CIF", "This CIF is already in the user phase library.")
            return
        if not is_structure_source(source) or not candidate.get("Entry"):
            QMessageBox.information(self, "Download CIF", "Only CIF-backed online rows can be saved to the user phase library.")
            return
        saved_id = candidate.get("Entry", "")

        def success(path) -> None:
            self._integrate_ready_candidate_cif(
                candidate,
                Path(path),
                refresh_rows=True,
                save_to_user_library=True,
            )
            self._refresh_database_rows()
            QMessageBox.information(self, "Download CIF", f"Saved {saved_id}:\n{path}")

        self._run_background_task(
            "Download CIF",
            f"Downloading {source} structure {saved_id}...",
            lambda: self.candidate_search_service.download_with_priority(
                (source, saved_id),
                lambda: self._candidate_cif_path(candidate),
            ),
            success,
            lambda message, _details: QMessageBox.warning(self, "Download CIF failed", message),
        )

    def _candidate_to_cod_entry(self, candidate: dict[str, str]) -> object:
        from xrd_finder.services.cod_online_service import CodEntry

        return CodEntry(
            cod_id=candidate.get("Entry", ""),
            formula=candidate.get("Formula", ""),
            name=self._candidate_phase_name(candidate),
            spacegroup="",
            source=candidate.get("Notes", ""),
        )

    def _candidate_key(self, candidate: dict[str, str]) -> str:
        return f"{self._candidate_source(candidate)}:{candidate.get('Entry', '')}"

    def _candidate_has_structure(self, candidate: dict[str, str] | None) -> bool:
        if not candidate:
            return False
        return is_structure_source(self._candidate_source(candidate)) and bool(candidate.get("Entry"))

    def _add_candidate_to_project(self, candidate: dict[str, str]):
        cif_path = self._candidate_cif_path(candidate)
        source_path = str(cif_path)
        phase_name = self._candidate_phase_name(candidate)
        for phase in self.project.phases:
            if phase.source_path == source_path:
                structure = next((item for item in self.project.structures if item.id == phase.structure_id), None)
                if phase_name:
                    phase.name = phase_name
                    if structure is not None:
                        structure.name = phase_name
                    self.project.touch()
                return phase, structure
        phase, structure = create_phase_from_cif(cif_path)
        if phase_name:
            phase.name = phase_name
            structure.name = phase_name
        if not phase.formula and candidate.get("Formula"):
            phase.formula = candidate["Formula"]
            structure.formula = candidate["Formula"]
        self.project.phases.append(phase)
        self.project.structures.append(structure)
        if hasattr(self, "_series_id_for_new_project_object"):
            series_id = self._series_id_for_new_project_object()
            if series_id:
                self.project.assign_object_to_series("phase", phase.id, series_id)
        self.project.touch()
        return phase, structure
