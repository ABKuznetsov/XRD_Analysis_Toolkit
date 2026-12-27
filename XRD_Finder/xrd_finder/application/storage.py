"""Standard XPFF for Finder 1.7.8, plus an embedded Scientific Core journal."""
from contextlib import contextmanager
from collections import OrderedDict
from pathlib import Path
import json
import os
import shutil
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from xrd_finder.platform.core.document_history import DocumentHistory, materialize
from xrd_finder.platform.io.formats import CoreProjectFormat
from xrd_finder.platform.plugins.project_storage import ProjectStorage, action_storage
from xrd_finder.core.pattern import Pattern
from xrd_finder.core.project import Project
from xrd_finder.io.project_io import save_project_manifest, _validate_portable_archive_size

from .projects import CARD_FIELDS, EXAMPLE, card_values, import_legacy, load_embedded, unpack_asset

MEMBER = "sci/project.scp"
SCORES = "sci/plot_scores.json"
SCORE_LIMIT = 16 << 20


def read_scores(path):
    """Optional display cache. The Core journal remains authoritative."""
    try:
        with ZipFile(path) as archive:
            if SCORES not in archive.namelist() or archive.getinfo(SCORES).file_size > SCORE_LIMIT:
                return {}
            data = json.loads(archive.read(SCORES))
        if not isinstance(data, dict) or data.get("version") != 1:
            return {}
        result = {}
        for key, item in data["scores"].items():
            signature, rows = item["signature"], item["rows"]
            if (isinstance(signature, str) and isinstance(rows, list)
                    and all(isinstance(r, list) and len(r) == 9 and all(isinstance(v, str) for v in r) for r in rows)):
                result[key] = dict(signature=signature, patch=dict(rows=rows, score_state="ready"))
        return result
    except (BadZipFile, KeyError, ValueError, TypeError, AttributeError, RecursionError):
        return {}


def write_scores(archive, document, state):
    keys = {r["id"] for r in state["series"]}
    scores = {k: dict(signature=v["signature"], rows=v["patch"]["rows"])
              for k,v in document.plot_cache.items() if k in keys}
    if scores:
        data = json.dumps(dict(version=1, scores=scores), ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(data) <= SCORE_LIMIT:
            from zipfile import ZIP_DEFLATED
            archive.writestr(SCORES, data, compress_type=ZIP_DEFLATED)



def generation(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@contextmanager
def journal_file(path):
    with TemporaryDirectory() as tmp:
        target = Path(tmp) / "project.scp"
        with ZipFile(path) as archive:
            _validate_portable_archive_size(archive)
            if MEMBER not in archive.namelist():
                yield None
                return
            with archive.open(MEMBER) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out)
        yield target


def legacy_view(state, store, folder, title):
    """Reuse the original project, including profiles and non-tabular metadata."""
    from xrd_finder.io.analysis_summary_builder import build_analysis_summary
    from xrd_finder.io.analysis_summary import legacy_summary_record
    from xrd_finder import __version__
    from xrd_finder.core.series import SeriesAnalysis
    import numpy as np
    primary = next(iter(state.get("archives", [])), None)
    if primary:
        project = load_embedded(unpack_asset(store, primary, folder / "base.xpff"))
    else:
        project = Project(name=title)
    finder = project.finder_state
    originals = {p.id: p for p in project.patterns}
    invalidated_ids = set()
    summaries = state.get("legacy_summaries", {})
    historical_ids = summaries.get(primary, {}).get("patterns", {})
    imported_results = {}
    # A 1.7.8 group stores its membership order separately from the tree order.
    # Preserve it until the user actually changes the order or the membership.
    old_order = dict.fromkeys([*finder.pattern_display_order_ids, *originals])
    old_index = {key: i for i, key in enumerate(old_order)}
    old_groups = {g.id: sorted(g.pattern_ids, key=old_index.__getitem__) for g in project.series}
    project.patterns = []
    from .phases import write_project_phases
    removed_phases = write_project_phases(state, project, store, folder, primary)
    changed = bool(removed_phases or state.get("project_phases"))
    # A legacy archive may have been merged into a document with a
    # same-named series. Keep the original memberships on the renamed group.
    names = {key: name for name, key in state.get("series_ids", {}).items()}
    for group in project.series:
        if group.id in names and names[group.id] != group.name:
            group.name = names[group.id]
            changed = True
    for name in state.get("series_names", ()):
        if not any(group.name == name for group in project.series):
            group = SeriesAnalysis.create(name, kind="collection")
            group.id = state.get("series_ids", {}).get(name, group.id)
            project.series.append(group)
            changed = True
    linked_assets = {ref["project_id"]: ref["asset"] for ref in state.get("project_phases", ())
                     if ref.get("project_id") and ref.get("archive") == primary}
    paths = {}
    for i, row in enumerate(state["series"]):
        meta = materialize(row.get("metadata", {}))
        pattern = None
        if meta.get("xpff") == primary and not meta.get("parent"):
            pattern = originals.pop(meta.get("pattern_id"), None)
        new = pattern is None
        if new:
            pattern = Pattern.create(row["name"])
            points = np.column_stack((row["x"], row["y"]))
            if meta.get("peak_list"):
                pattern.input_kind = "peak_list"
                pattern.peak_points = points.tolist()
            else:
                source = folder / f"scan-{i}.xy"
                np.savetxt(source, points, fmt="%.17g")
                pattern.source_path = str(source)
                if meta.get("corrected"):
                    pattern.processed_points = points.tolist()
                    pattern.processed_background_removed = True
        restored = not new and meta.get("restored")
        if restored:
            pattern.processed_points.clear()
            pattern.processed_label = ""
            pattern.processed_background_removed = False
            pattern.estimated_background_points.clear()
            pattern.estimated_background_with_halo_points.clear()
            pattern.crop_ranges.clear()
            pattern.preprocessing_history.clear()
            pattern.angle_calibration_deg = 0.
        # A stale legacy link would resurrect a removed working phase on import.
        assets = {ref["asset"] for ref in meta.get("references", ())}
        pattern.linked_phase_ids = [k for k in pattern.linked_phase_ids if k not in removed_phases
                                    and (k not in linked_assets or linked_assets[k] in assets)]
        correction = meta.get("angle_calibration_deg", 0.)
        shifted = pattern.angle_calibration_deg != correction
        if new:
            pattern.angle_calibration_deg = correction
        elif shifted:
            from xrd_finder.services.manual_angle_calibration import apply_manual_angle_calibration
            from xrd_finder.services.observed_patterns import observed_pattern_data
            apply_manual_angle_calibration(pattern, observed_pattern_data(pattern), correction)
        peaks_changed = False
        if not new and meta.get("peak_list"):
            points = [[a, h] for a, h in zip(row["x"], row["y"], strict=True)]
            peaks_changed = pattern.peak_points != points
            pattern.peak_points = points
        fit = state.get("fits", {}).get(row["id"])
        lost_snapshot = (not new and "snapshot" not in meta and
                         (pattern.id in historical_ids or
                          bool(finder.profile_states.get(pattern.id, {}).get("result_snapshot"))))
        edited = (new or restored or shifted or peaks_changed or fit is not None or
                  lost_snapshot or
                  pattern.instrument_profile != meta.get("instrument", {}) or
                  meta.get("initial_refs", []) != [ref["asset"] for ref in meta.get("references", [])])
        if pattern.name != row["name"] or pattern.notes != meta.get("notes", pattern.notes):
            changed = True
        pattern.name = row["name"]
        if "notes" in meta:
            pattern.notes = meta["notes"]
        for field, key in (("sample", "sample_id"), ("sample_datetime", "sample_datetime")):
            if field in meta and meta[field] != pattern.metadata.get(key, ""):
                changed = True
                if meta[field]:
                    pattern.metadata[key] = meta[field]
                else:
                    pattern.metadata.pop(key, None)
        if meta.get("instrument"):
            pattern.instrument_profile = meta["instrument"]
            pattern.wavelength = pattern.instrument_profile["radiation"]["components"][0]["wavelength_angstrom"]
        project.patterns.append(pattern)
        name = meta.get("group", "")
        if name != meta.get("initial_group", "") or (new and name and (name != project.name or name in state.get("series_names", ()))):
            group = next((g for g in project.series if g.name == name), None)
            if name and group is None:
                group = SeriesAnalysis.create(name)
                project.series.append(group)
            project.assign_object_to_series("pattern", pattern.id, group.id if group else None)
            changed = True
        if not edited:
            if "correct_zero" in meta or "zero_shift_visual_deg" in meta or meta.get("accepted_alignment"):
                profile = finder.profile_states.setdefault(pattern.id, {})
                _write_display(profile, meta, fit)
                if meta.get("accepted_alignment"):
                    changed = True
            # A color or label edit must not discard the original assignments,
            # phase parameters, zero correction or calculated profile.
            refs = {(r["source"],r["entry"]):r for r in meta.get("references", ())}
            profile = finder.profile_states.get(pattern.id, {})
            groups = [profile.get("candidates", [])]
            if finder.current_object_id == pattern.id:
                groups.append(finder.match_candidates)
            for group in groups:
                for card in group:
                    ref = refs.get((card.get("Source"), card.get("Entry")))
                    if ref:
                        for field, attr, default in (("_Color","color",""), ("_DisplayName","display_name",""),
                                                     ("_LocalAppearance","local",False)):
                            if card.get(field, default) != ref.get(attr, default):
                                card[field] = ref.get(attr, default)
                                changed = True
            continue
        changed = True
        cards = []
        for ref in meta.get("references", []):
            key = ref["asset"]
            entry = ref["entry"]
            if "lines" not in ref:
                if key not in paths:
                    paths[key] = unpack_asset(store, key, folder / f"phase-{len(paths)}.cif")
                finder.candidate_cif_paths[ref["source"] + ":" + entry] = str(paths[key])
            cards.append({"_DisplayName": ref.get("display_name",""), "_Color": ref.get("color",""),
                          "_LocalAppearance": ref.get("local",False), "Source": ref["source"], "Entry": entry, "Phase": ref["name"], "I/Ic": (fit or {}).get("iics", {}).get(key, ref["iic"]),
                          "Formula": ref.get("formula", ""), "Sp. gr.": ref.get("group", "")})
        finder.profile_states[pattern.id] = {"candidates": cards}
        _write_display(finder.profile_states[pattern.id], meta, fit)
        if fit or meta.get("snapshot"):
            finder.profile_states[pattern.id]["result_snapshot"] = materialize(fit["snapshot"] if fit else meta["snapshot"])
        elif new and (legacy := legacy_summary_record(summaries, meta)):
            # A merged scan receives a new public ID. Carry only the public
            # row, never inject a reconstructed calculation into the profile.
            record, catalog = legacy
            keys = {ref["phase_id"] for ref in record.get("phases") or ()
                    if isinstance(ref, dict) and isinstance(ref.get("phase_id"), str)}
            imported_results[pattern.id] = materialize(record), {
                key: materialize(catalog[key]) for key in keys if key in catalog}
        else:
            invalidated_ids.add(pattern.id)
        finder.analysis_preview_paths.pop(pattern.id, None)
        if finder.current_object_id == pattern.id:
            finder.match_candidates = cards
            finder.match_quantities.clear()
            finder.match_alignment_scores.clear()
            finder.match_iic.clear()
            finder.match_cell_scales.clear()
            finder.match_zero_shifts.clear()
            if fit:
                finder.match_quantities.update({p["source"] + ":" + p["source_id"]: p["fraction_percent"]
                    for p in fit["snapshot"]["phases"] if p.get("fraction_percent") is not None})
    if originals:
        removed = set(originals)
        finder.checked_pattern_ids = [k for k in finder.checked_pattern_ids if k not in removed]
        finder.pattern_display_order_ids = [k for k in finder.pattern_display_order_ids if k not in removed]
        for key in removed:
            finder.profile_states.pop(key, None)
            finder.analysis_preview_paths.pop(key, None)
            finder.pattern_sample_refs.pop(key, None)
    if project.patterns and (not finder.current_object_id or finder.current_object_id in originals):
        active = project.patterns[0].id
        finder.current_object_type = "pattern"
        finder.current_object_id = active
        finder.checked_pattern_ids = [active]
        finder.match_candidates = finder.profile_states.get(active, {}).get("candidates", [])
        for card in finder.candidate_rows:
            card["Match (%)"] = card["Gain (%)"] = ""
    finder.pattern_display_order_ids = [p.id for p in project.patterns]
    # Finder 1.7 has one visible search. The embedded journal retains all scans.
    for row, pattern in zip(state["series"], project.patterns, strict=True):
        if pattern.id != finder.current_object_id:
            continue
        if row["id"] in state.get("candidates", {}):
            entries = state["candidates"][row["id"]]
            options = state.get("filters", {}).get(row["id"], {})
            if (not options and row["id"] not in state.get("candidate_labels", {})
                    and entries == [card_values(card) for card in finder.candidate_rows]):
                # Preserve 1.7.8-only fields and selection on an untouched table.
                break
            finder.candidate_rows = [dict(zip(CARD_FIELDS, values, strict=True)) for values in entries]
            finder.candidate_current_row = 0 if entries else -1
            finder.search_text = options.get("query", finder.search_text)
            archive = row["metadata"].get("xpff")
            labels = state.get("candidate_labels", {}).get(row["id"], state.get("catalog_labels", {}).get(archive, {}))
            for card in finder.candidate_rows:
                label = labels.get(card["Source"] + ":" + card["Entry"])
                if label:
                    card["Labels"] = label
            if "include" in options:
                from .library import elements
                finder.selected_elements = elements(options["include"])
                finder.selected_element_order = list(finder.selected_elements)
                finder.element_states = {s: "required" for s in finder.selected_elements}
                finder.element_states.update({s: "excluded" for s in elements(options["exclude"])})
                finder.exclude_all_other_elements = options.get("composition") == "strict"
                finder.inorganics_checked = options.get("material") != "Органика"
                finder.organics_checked = options.get("material") != "Неорганика"
            changed = True
        break
    if not project.patterns and finder.current_object_type == "pattern":
        finder.current_object_id = ""
        finder.match_candidates = []
        finder.match_quantities.clear()
    project.prune_series_memberships()
    series_order = {name: i for i, name in enumerate(state.get("series_names", ()))}
    ids = state.get("series_ids", {})
    notes = state.get("series_notes", {})
    for group in project.series:
        key = ids.get(group.name)
        if key and group.notes != notes.get(key, ""):
            group.notes = notes.get(key, "")
            changed = True
    project.series.sort(key=lambda g: series_order.get(g.name, len(series_order)))
    pattern_order = {pattern.id: i for i, pattern in enumerate(project.patterns)}
    for group in project.series:
        displayed = sorted(group.pattern_ids, key=pattern_order.__getitem__)
        if old_groups.get(group.id) != displayed:
            group.pattern_ids = displayed
    if changed or originals:
        project.analysis_summary = build_analysis_summary(project, __version__, invalidated_ids=invalidated_ids,
                                                         imported_results=imported_results)
    return project


def _write_display(profile, meta, fit):
    for key in ("correct_zero", "zero_shift_visual_deg"):
        if key in meta:
            profile[key] = meta[key]
    if fit:
        profile["zero_shift_auto_deg"] = fit["snapshot"].get("fit", {}).get("zero_shift_deg", 0.)
    elif meta.get("accepted_alignment"):
        from xrd_finder.io.finder_result_cache import _digest
        pending = profile.get("pending_position_alignment")
        if pending and pending.get("signature") == meta["accepted_alignment"]:
            profile["calculated_result"] = profile.pop("pending_position_alignment")
            pending["result"]["position_refinement"].update(requires_confirmation=False, user_decision="continue")
            pending["result_sha256"] = _digest(pending["result"])
            profile["position_alignment_decision"] = meta["alignment_decision"]
        profile["zero_shift_auto_deg"] = meta["zero_shift_auto_deg"]
        profile["result_snapshot"] = meta["snapshot"]


class FinderFormat:
    def __init__(self, app_id, entry):
        self.core = CoreProjectFormat(app_id)
        self.entry = entry
        self._marker_sources = OrderedDict()

    @staticmethod
    def _pending_profiles(store, asset):
        """Earlier 1.8 journals omitted previews but still embed the original XPFF."""
        from xrd_finder.io.project_io import PORTABLE_MANIFEST_NAME
        try:
            with TemporaryDirectory() as tmp:
                path = unpack_asset(store, asset, Path(tmp) / "original.xpff")
                with ZipFile(path) as archive:
                    _validate_portable_archive_size(archive)
                    manifest = json.loads(archive.read(PORTABLE_MANIFEST_NAME))
            profiles = manifest["finder_state"]["profile_states"]
            return {key: dict(result_snapshot=p.get("result_snapshot"),
                              position_alignment_decision=p.get("position_alignment_decision"),
                              pending_position_alignment=p["pending_position_alignment"])
                    for key, p in profiles.items() if isinstance(p, dict) and p.get("pending_position_alignment")}
        except (BadZipFile, OSError, KeyError, ValueError, TypeError, AttributeError, RecursionError):
            return {}

    def marker_preview(self, row, state):
        """Resolve missing display data lazily without modifying the Core revision."""
        import numpy as np
        from .analysis import signal_key
        from .phase_markers import pending_preview
        meta = row["metadata"]
        asset, key = meta.get("xpff"), meta.get("pattern_id")
        if not asset or not key or meta.get("parent") or meta.get("restored"):
            return {}
        if asset not in self._marker_sources:
            self._marker_sources[asset] = self._pending_profiles(ProjectStorage(state, self.entry), asset)
            if len(self._marker_sources) > 2:
                self._marker_sources.popitem(last=False)
        self._marker_sources.move_to_end(asset)
        profile = self._marker_sources[asset].get(key)
        if not profile or profile["result_snapshot"] != materialize(meta["snapshot"]):
            return {}
        refs = meta["references"]
        signature = (signal_key(row["x"], row["y"]), bool(meta.get("processed")),
                     tuple((r["asset"], r["source"], r["entry"]) for r in refs))
        if profile.get("validated") != signature:
            data = np.column_stack((row["x"], row["y"]))
            profile["preview"] = pending_preview(profile, refs, data, meta.get("processed"))
            profile["validated"] = signature
        return profile["preview"]

    def open_document(self, profile, path, *, revision=None):
        token = generation(path)
        with journal_file(path) as journal:
            if journal:
                document = self.core.open_document(profile, journal, revision=revision)
            else:
                if revision is not None:
                    raise ValueError("Этот файл не содержит журнала версий.")
                state = {"series": []}
                from xrd_finder.platform.core.task_runtime import run_core_task
                def restore():
                    with action_storage(state, self.entry):
                        import_legacy(state, {"path": path})
                run_core_task(restore)
                document = DocumentHistory(profile)
                try:
                    document.record(state, "open")
                except BaseException:
                    document.close()
                    raise
        if journal and revision is None:
            document.plot_cache = read_scores(path)
        document.token = token
        return document

    def save_document(self, path, document, *, token=None):
        if path.resolve() == EXAMPLE.resolve():
            raise ValueError("Сохраните пример под другим именем.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as tmp:
            root = Path(tmp)
            state = document.state()
            project = legacy_view(state, ProjectStorage(state, self.entry), root, path.stem)
            package = root / "export.xpff"
            save_project_manifest(project, package)
            journal = root / "project.scp"
            self.core.save_document(journal, document)
            with ZipFile(package, "a") as archive:
                archive.write(journal, MEMBER)
                write_scores(archive, document, state)
                _validate_portable_archive_size(archive)
            if token is not None and (not path.exists() or generation(path) != token):
                raise ValueError("Файл изменён вне программы. Сохраните проект под другим именем.")
            os.replace(package, path)
        return generation(path)

    def history(self, path):
        with journal_file(path) as journal:
            return self.core.history(journal) if journal else ()
