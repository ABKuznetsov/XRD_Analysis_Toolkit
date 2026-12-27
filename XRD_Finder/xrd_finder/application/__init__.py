"""One application contract for every Finder frontend."""
from functools import wraps
import os

# The wheel entry point also imports NumPy here, before a frontend is selected.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from xrd_finder.platform import (Action, Application, ChoiceParameter, DirectoryParameter, FileParameter,
                          ParameterSpec, TextParameter, Workspace)
from xrd_finder.platform.interface_model.learning import Step
from xrd_finder.platform.interface_model.plot_controls import PlotControls
from xrd_finder.platform.plugins import ACTION, Contribution, Plugin, PluginRegistry
from xrd_finder import __version__
from . import alignment, analysis, library, projects, instruments, structures, powder, phases, entry_card
from xrd_finder.platform.interface_model.record_editor import RecordEditor
from .storage import FinderFormat
from .ranking import ACTIVE as ranking
from .presentation import present, presentation_inputs
from .series_summary import series_summary
from .signal_preview import preview_description, preview_plot
from .captions import LEGACY_LABELS
from .interface import interface

from . import series, reference_view, online

APP_ID = "xrd-phase-finder"
ITEM_SECTIONS = ("fits", "calibrations", "peak_positions", "peak_quality", "overlays", "entry_cards",
                 "filters", "candidates", "candidate_labels", "profile_ranking")


def choice(key, label, *values):
    return ChoiceParameter(key, label, values, values[0])


def number(key, label, default, low, high, step=0.01):
    return ParameterSpec(key, label, "number", default, low, high, step)


def integer(key, label, default, high):
    return ParameterSpec(key, label, "integer", default, 1, high, 1)


def text(key, label):
    return TextParameter(key, label, required=False)


def edit(handler, *, report=None):
    @wraps(handler)
    def apply(state, params):
        if params.get("selection") is None and not state["series"]:
            return reference_view.edit(state, params, handler, report)
        row = projects.selected(state, params)
        def inputs():
            meta = row["metadata"]
            return (analysis.instrument(row).calculation_key(), meta.get("angle_calibration_deg", 0.),
                    tuple((r["asset"], r.get("size")) for r in meta.get("references", ())))

        def wavelengths():
            return tuple(c.wavelength_angstrom for c in analysis.instrument(row).radiation.components)
        old_waves = wavelengths()
        before = inputs()
        old_refs = list(row["metadata"].get("references", ()))
        handler(state, params)
        after = inputs()
        restored = handler is projects.restore
        changed_signal = restored or before[:2] != after[:2]
        if restored or after != before:
            state.get("entry_cards", {}).pop(row["id"], None)
            if before[2] != after[2] and handler is not structures.modify:
                phases.archive_removed(row, old_refs)
            previous = state.get("fits", {}).pop(row["id"], None)
            if not after[2]:
                state.get("profile_ranking", {}).pop(row["id"], None)
            row["metadata"].pop("snapshot", None)
            row["metadata"].pop("saved_annotations", None)
            row["metadata"].pop("marker_preview", None)
            alignment.invalidate(row["metadata"], reset_display=restored)
            if changed_signal:
                row["metadata"].pop("measured_lines", None)
                if handler != instruments.standard:
                    state.get("calibrations", {}).pop(row["id"], None)
                state.get("overlays", {}).pop(row["id"], None)
                state.get("peak_positions", {}).pop(row["id"], None)
                state.get("peak_quality", {}).pop(row["id"], None)
                if row["id"] in state.get("candidates", {}) or row["metadata"].get("xpff"):
                    key = row["id"]
                    options = state.get("filters", {}).get(key, {})
                    cards = state.get("candidates", {}).get(key, state.get("catalogs", {}).get(row["metadata"].get("xpff"), []))
                    # Resolution-only changes preserve a local catalogue but invalidate its scores.
                    keep = (options.get("ranking") == "catalog" or
                            (not restored and old_waves == wavelengths() and before[1] == after[1])) and not (
                        options.get("marked") or options.get("pdf2"))
                    state.setdefault("candidates", {})[key] = [
                        [*c[:5], "", "", c[7]] for c in cards] if keep else []
            if after[2] and not powder.missing_notice(row["metadata"]["references"]) and (
                             restored or previous or before[2] != after[2] or
                             (changed_signal and row["metadata"].get("xpff"))) and not row["metadata"].get("peak_list"):
                # Recalculate in this action, so undo restores references, curves and fractions together.
                last = previous or {}
                mode = last.get("requested_mode", last.get("mode"))
                le_bail = mode == "Le Bail" and all("lines" not in r for r in row["metadata"]["references"])
                analysis.fit(state, dict(selection=row["id"], mode="Le Bail" if le_bail else "Структурный",
                                         cycles=last.get("cycles", 20),
                                         broadening=(previous or {}).get("broadening", "on")))
            elif not row["metadata"].get("peak_list"):
                library.without_fit(state, row, changed_signal)
        if report:
            report(state, params)
    return apply


def command(key, label, handler, *parameters, group='Phases', description="", batch=False,
            preview=False, selected=True, reveal="", editor=None, placement="panel"):
    confirmation = instruments.preview_changes if key in {"zero", "align", "instrument", "profile", "wavelength", "copy_instrument"} else None
    optional = key in reference_view.ACTIONS
    return Action("xrd." + key, label, handler, parameters, description, selected=selected and not optional,
                  optional_selection=optional, batch=batch, placement=placement,
                  confirmation=confirmation, preview=preview or confirmation is not None, input_kind="series" if selected else "", reveal=reveal, group=group, editor=editor)


def actions():
    cif = FileParameter("path", 'Select CIF', ("cif",))
    directory = DirectoryParameter("directory", 'Save a copy in')
    tube = (ChoiceParameter("target", "Tube target", instruments.available_tube_targets(), "Cu"),
            choice("spectrum", "Radiation", "Kα₁ + Kα₂", "Kα₁"))
    limit = integer("limit", 'Candidate limit', ranking.default_limit, 500)
    peak = integer("peak", "Peak number", 1, 1000000)
    project_phase = integer("number", "Project phase number", 1, 1000000)
    project_picker = RecordEditor((), ("number",), section="project_phases", submit_selection=True)
    coords = (number("angle", "2θ, °", 20., .0001, 125., .0001),
              number("intensity", "Relative intensity, %", 100., 0., 100.))
    return (
        Action("data.import", 'Import pattern…', projects.import_scan,
               (FileParameter("path", 'Open pattern', projects.EXTENSIONS), *tube),
               'First two columns contain 2θ and intensity.', placement="import"),
        Action("data.folder", 'Import folder…', projects.import_scans,
               (DirectoryParameter("directory", 'Pattern folder'), *tube), placement="import"),
        Action("data.demo", 'Example', projects.example, description='BaSiO₃, Ca₂Al₂SiO₇ and CaMoO₄.', placement="example"),
        Action("xrd.note", "Notes", series.note,
               (text("series", "Series name"), text("target", "Target"),
                TextParameter("text", "Notes", required=False, limit=16384, multiline=True)),
               placement="catalog", optional_selection=True, group="Data"),
        command("new_series", "Add series…", series.add, TextParameter("name", "Series name", limit=160, scientific_label=True),
                selected=False, group="Data"),
        command("copy_series", "Copy to series…", series.copy_pattern,
                TextParameter("name", "Series name", limit=160, scientific_label=True), group="Data", batch=True),
        command("copy_instrument", "Copy instrument settings…", series.transfer,
                integer("source", "Source pattern", 1, 1000000), choice("scope", "Destination", "pattern", "series", "project"),
                editor=RecordEditor((("scope", "Destination"),), ("source",), section="series", submit_selection=True),
                group="Instrument", description="Copy the source instrument to the active pattern, its series or the project. Keep each zero correction."),
        command("order", 'Pattern order', projects.reorder,
                choice("direction", 'Direction', "up", "down", "before", "after"),
                text("series", "Series name"), text("target", "Target"), group='Data'),
        command("cif", 'Add CIF…', edit(projects.add_cif), cif, batch=True,
                description='Add one or more structures to a pattern.'),
        command("reference", 'Add reference peaks…', edit(powder.import_pattern),
                FileParameter("path", 'Reference lines', ("cif", *projects.EXTENSIONS)),
                choice("scale", 'First column', "d", "2θ"), group='Phases',
                description='d and I or 2θ and I at current wavelength, or powder CIF. Qualitative only.'),
        command("fit", 'Calculate phases', analysis.fit,
                choice("mode", 'Method', "Структурный", "Le Bail"), integer("cycles", 'Le Bail iterations', 20, 100), choice("broadening", 'Sample broadening', "on", "off", "size"),
                description='Recalculate fractions from CIF intensities after each refinement.',
                batch=True, preview=True, reveal="results"),
        command("size", "Crystallite size…", edit(structures.set_size), structures.PHASE,
                choice("model", "Size model", "inherit", "fixed", "refine"),
                number("size_nm", "Crystallite size, nm", 100., 2., 100000., 1.),
                number("microstrain", "Microstrain (Δd/d)", 0., 0., .05, .0001),
                editor=RecordEditor((("model", "Sample broadening"),), ("number",)), group="Structure",
                description="Enter a fixed size or a starting value. Microstrain stays fixed."),
        command("cell", 'Edit cell…', edit(structures.modify), *structures.CELL_FIELDS, group='Structure',
                editor=structures.CELL_EDITOR, description='Save changes to a copy of the selected phase CIF.'),
        command("atom", 'Edit atom site…', edit(structures.modify), *structures.ATOM_FIELDS,
                group='Structure', editor=structures.ATOM_EDITOR,
                description='Edit one site. Blank fields are missing from the structure.'),
        command("save_cif", 'Export CIF…', structures.save_cif, structures.PHASE,
                TextParameter("name", 'File name', "structure.cif"), directory, group='Structure'),
        command("rename_phase", "Rename phase…", projects.appearance, structures.PHASE,
                TextParameter("display_name", "Phase name", limit=256, scientific_label=True), group='Phases'),
        command("phase_color", "Change color…", projects.appearance, structures.PHASE,
                TextParameter("color", "Color (#RRGGBB)", "#d93025"), group='Phases'),
        command("overlay", "Calculate pattern overlay", library.overlay, integer("number", "Candidate number", 1, 1000000),group='Phases'),
        command("card", "Open entry card", entry_card.inspect, integer("number", "Candidate number", 1, 1000000),
                reveal="entry_cards", description="Inspect a local structure and overlay without accepting the phase."),
        command("clear_overlay", "Clear candidate overlay", library.clear_overlay, group='Phases'),
        command("export_candidate", "Export candidate CIF…", library.export_candidate,
                integer("number", "Candidate number", 1, 1000000), TextParameter("name", "File name", "candidate.cif"),
                directory, group='Phases'),
        command("simulate_all", "Profiles for all phases", edit(reference_view.toggle_all), placement="catalog"),
        command("total_profile", "Total profile", edit(reference_view.toggle_total), placement="catalog"),
        command("simulate", "Calculated profile", edit(reference_view.toggle), structures.PHASE, placement="catalog",
                description="Switch this reference between sticks and an instrument-broadened profile."),
        command("remove", 'Remove phase', edit(projects.remove_cif), integer("number", 'Phase number', 1, 9999)),
        command("clear", 'Clear working set', edit(projects.clear_cif)),
        command("replace", "Replace a working phase…", edit(phases.replace_candidate),
                integer("number", "Candidate number", 1, 1000000), integer("replace", "Phase to replace", 1, 9999)),
        command("restore_phase", "Restore removed phase…", edit(phases.restore), structures.PHASE,
                editor=RecordEditor((), ("number",), submit_selection=True),
                description="Insert a removed phase at its original position and refit the working set."),
        command("project_cif", "Import CIF into project…", phases.add_file, cif, selected=False),
        command("project_add", "Add candidate CIF to project", phases.add_candidate,
                integer("number", "Candidate number", 1, 1000000)),
        command("project_keep", "Keep phase in project", phases.keep_selected, structures.PHASE),
        command("project_use", "Use project phase…", edit(phases.use), project_phase,
                ParameterSpec("replace", "Phase to replace (0 to add)", "integer", 0, 0, 9999, 1),
                editor=RecordEditor((("replace", "Working set"),), ("number",),
                                    section="project_phases", submit_selection=True),
                description="Choose a project CIF to add or replace a phase in the active pattern."),
        command("project_remove", "Remove CIF from project…", phases.forget, project_phase, editor=project_picker,
                description="Working sets keep their own copies. Undo restores the project entry."),
        command("search", 'Search database', library.search, text("query", 'Formula or name'),
                text("include", 'Required elements'), text("exclude", 'Excluded elements'),
                choice("material", 'Compounds', "Все", "Неорганика", "Органика"),
                choice("reference_kind", 'Reference type', "all", "CIF", "profile"),
                TextParameter("marked", 'Marked sample indices (1-based)', required=False, limit=16384),
                choice("composition", 'Composition', "any", "strict"), choice("ranking", 'Search', "Match", "catalog"),
                choice("library", 'Library', "auto", "platform", "installed"), limit, number("tolerance", '2θ tolerance, °', ranking.default_tolerance, 0.001, 5.), group='Search', batch=True, reveal="candidates",
                description='Separate elements by spaces. Gain is available after fitting.'),
        command("weak_gain", "Compare weak phases (experimental)", library.weak_scores,
                choice("sensitivity", "Sensitivity", "strict", "sensitive"),
                choice("peak_shape", "Peak profile", "fitted", "primary", "independent", "narrow"),
                group="Search", reveal="candidates", batch=True,
                description="Rank candidates by residual reduction. You choose which phases to add."),
        command("profile_score", "Profile Match and Gain (experimental)", library.profile_scores,
                group="Search", reveal="candidates", batch=True,
                description="Rerank local candidates. Gain shows weighted residual reduction for supported phases."),
        command("score", "Update Match and Gain", library.refresh_scores, group="Search", reveal="candidates", batch=True),
        command("accept", 'Add candidate', edit(library.accept), integer("number", 'Candidate number', 1, 1000000),
                choice("download", 'Download missing CIF', "no", "yes"), group='Search'),
        command("pdf2", 'Search PDF-2…', powder.search,
                DirectoryParameter("directory", 'Directory with summary.dat and pdf2.dat'),
                text("query", 'Formula, name or ID'), text("include", 'Required elements'),
                text("exclude", 'Excluded elements'), choice("ranking", 'Search', "catalog", "Match"),
                number("tolerance", "2θ tolerance, °", ranking.default_tolerance, .001, 5.), limit, group='Libraries', reveal="candidates",
                description='Local Match library. Adding a card embeds reference peaks in the project.'),
        command("online", 'Online search', online.search, choice("source", 'Source', *online.SOURCES),
                TextParameter("query", 'Query'), limit, choice("refresh", "Refresh online results", "no", "yes"),
                group="Libraries", reveal="candidates",
                description="Reuse the same query for five minutes or refresh it now."),
        command("prepare_online", "Prepare online cards…", online.prepare,
                integer("number", "First candidate number", 1, 1000000),
                integer("count", "Number of cards", 1, 100), group="Libraries", reveal="candidates",
                description="Download missing structures and calculate reflections without accepting phases."),
        command("index", 'Add CIF folder…', library.index, DirectoryParameter("directory", 'CIF folder'),
                group='Libraries', selected=False, description='Import into the local library. Cancelling keeps completed entries.'),
        command("download_cod", "Download COD…", library.download_cod,
                choice("confirm", "Download 77,812 inorganic structures", "cancel", "download"),
                group="Libraries", selected=False, description="Cancelling keeps prepared cards."),
        command("load_library", 'Import library…', library.import_library,
                FileParameter("path", 'Finder library', ("xpflib", "json")), group='Libraries', selected=False),
        command("save_library", 'Export library…', library.export_library,
                DirectoryParameter("directory", 'New library directory'),
                choice("library", 'Library', "auto", "platform", "installed"),
                choice("format", 'Aspect', "xpflib", "json"), group='Libraries', selected=False),
        command("peaks", 'Find peaks', analysis.peaks, group='Processing', reveal="results", batch=True),
        command("restore", "Restore original pattern", edit(projects.restore), group="Processing"),
        command("snr", 'SNR report', analysis.snr_report, group='Processing', reveal="results", batch=True,
                description='Scan noise and SNR, peak height and area SNR, and phase SNR after fitting.'),
        command("measure", 'Measure peak', analysis.measure, number("angle", '2θ position, °', 28.5, 0, 180),
                group='Processing', reveal="results"),
        command("process", 'Process a copy', analysis.process,
                choice("background", 'Background subtraction', "auto", "off", "auto_with_broad", "polynomial",
                       "arpls", "asls", "snip", "rolling_ball", "exponential_2", "exponential_2_with_broad"),
                choice("smoothing", 'Smoothing', "off", "savgol", "moving", "gaussian"),
                ParameterSpec("window", 'Window, points', "integer", 7, 3, 501, 2, odd_only=True),
                number("low", 'Start 2θ, °', 0., -180, 180), number("high", 'End 2θ, °', 180., 0, 360),
                number("shift", 'Subtract 2θ shift, °', 0., -10, 10),
                group='Processing', batch=True, preview=True),
        command("peak_profile", "Instrument peak profiles…", edit(instruments.select_peak_profile, report=instruments.report_peak_profile),
                TextParameter("profile", "Profile", instruments.CURRENT),
                editor=RecordEditor((), ("profile",), submit_selection=True),
                group="Instrument", batch=True, reveal="results", preview=True,
                description="Inspect the current resolution or apply a saved profile to the selected patterns."),
        command("profile", 'Instrument settings…', edit(instruments.edit_profile), *instruments.parameters(),
                editor=instruments.EDITOR, group='Instrument', batch=True,
                description='The target defines Kα wavelengths. Batch edits only apply changed fields.'),
        command("save_instrument", 'Export profile…', instruments.save_profile,
                TextParameter("name", 'File name', "instrument.json"), directory, group='Instrument'),
        command("display_zero", "Display zero…", alignment.display,
                choice("enabled", "Correct zero", "off", "on"),
                number("visual", "Visual correction, °", 0., -180, 180, .01), group="Instrument",
                editor=RecordEditor((("enabled", "Display zero"),), section=("fits", "plugin_data")),
                description="Shift the displayed measurement only. The refined zero also shifts calculated profiles."),
        command("resolve_alignment", "Confirm peak alignment", alignment.resolve,
                choice("decision", "Decision", "reject", "accept"), text("signature", "Alignment signature"),
                group="Instrument"),
        command("zero", 'Zero correction…', edit(projects.zero_shift), number("correction", 'Subtract from 2θ, °', 0., -125, 125, .01),
                group='Instrument', batch=True, editor=RecordEditor((("correction", 'Correction'),), axis_field="correction"),
                description="Positive values move measured peaks left. Display zero is paused during preview. Select a point on the plot before opening to align it."),
        command("align", "Align a measured line…", edit(projects.align_line),
                number("observed", "Observed 2θ, °", 20., -125, 305, .001),
                number("reference", "Reference 2θ, °", 20., 0., 180., .001), group="Instrument"),
        command("instrument", 'Load profile…', edit(projects.set_instrument),
                FileParameter("path", 'Instrument profile', ("json",)), group='Instrument', batch=True),
        command("wavelength", 'Set wavelength', edit(instruments.set_wavelength),
                number("wavelength", 'Monochromatic radiation, Å', 1.54056, 0.001, 10., 0.00001),
                group='Instrument', batch=True, description='New patterns default to Cu Kα₁ and Kα₂.'),
        command("calibrate", 'Calibrate with standard…', edit(instruments.standard), cif,
                choice("apply", 'Apply to instrument', "no", "yes"), group='Instrument',
                description='Review residual and diagnostics first. Only a reliable calibration can be applied.', reveal="results", preview=True),
        command("export_candidates", "Export candidate list…", library.export_candidates,
                directory, TextParameter("name", "File name", "xrd_candidates.csv"),
                ParameterSpec("sort_column", "Sort column (negative for descending)", "integer", 0, -9, 9, 1),
                group="Database"),
        command("metadata", 'Edit metadata', projects.metadata, TextParameter("sample", "Sample", required=False, scientific_label=True),
                text("sample_datetime", "Measurement date/time (ISO 8601)"),
                TextParameter("notes", "Notes", required=False, limit=16384, multiline=True), group='Data', editor=RecordEditor((("sample", 'Details'),))),
        command("manual", 'Create peak list', projects.manual, TextParameter("name", 'Name', 'Peaks', scientific_label=True),
                TextParameter("peaks", '2θ and I pairs separated by semicolons', limit=16384), selected=False, group='Peaks'),
        Action("xrd.add_peak", "Add manual peak…", projects.change_peak, coords,
               "Start a new list or update the intensity at an existing angle.", group="Peaks", optional_selection=True),
        command("edit_peak", "Edit manual peak…", projects.change_peak, peak, *coords,
                group="Peaks", editor=RecordEditor((("angle", "Manual peak"),), ("peak",))),
        command("delete_peak", "Remove manual peak…", projects.delete_peak, peak, group="Peaks"),
        command("merge", 'Merge XPFF patterns…', projects.import_project,
                FileParameter("path", 'Finder project', ("xpff",)), group='Data', selected=False),
    )


def editor_records(action, row, section=(), *, legacy_preview=None):
    meta = row["metadata"]
    if action in ("xrd.project_use", "xrd.project_remove"):
        return phases.records(section)
    if action == "xrd.restore_phase":
        return phases.records(entry["ref"] for entry in meta.get("removed_phases", ()))
    if action == "xrd.copy_instrument":
        return [dict(label=f"{i}. {item['metadata'].get('group', '')} · {item['name']}",
                     values=dict(source=i)) for i, item in enumerate(section, 1)]
    if action == "xrd.profile":
        return instruments.records(row)
    if action == "xrd.peak_profile":
        return [dict(label=instruments.CURRENT, static_label=True, values=dict(profile=instruments.CURRENT)),
                *(dict(label=name, values=dict(profile=name)) for name in instruments.saved_profiles())]
    if action == "xrd.metadata":
        return [dict(label=row["name"], values={k: meta.get(k, "") for k in ("sample", "sample_datetime", "notes")})]
    if action == "xrd.edit_peak":
        return [dict(label=f"{i}.  {x:.4f}°   {y:.2f}%", values=dict(peak=i, angle=x, intensity=y))
                for i, (x, y) in enumerate(zip(row["x"], row["y"], strict=True), 1)]
    if action == "xrd.display_zero":
        state = section or {}
        preview = alignment.preview_for(row, state, legacy_preview)
        refined = alignment.refined_zero(meta, state.get("fits", {}).get(row["id"]), preview)
        return [dict(label=f"{row['name']}  ·  Δ2θ {refined:+.3f}°",
                     values=dict(enabled="on" if meta.get("correct_zero") else "off",
                                 visual=meta.get("zero_shift_visual_deg", 0.)))]
    if action == "xrd.zero":
        return [dict(label=row["name"], values=dict(correction=meta.get("angle_calibration_deg", 0.)))]
    return structures.records(action, row)


def item_unavailable(action, row, state, *, legacy_preview=None):
    meta = row["metadata"]
    if action in ("xrd.resolve_alignment", "xrd.display_zero") and (row["id"] == reference_view.KEY or meta.get("peak_list")):
        return "Select a measured pattern."
    if action == "xrd.resolve_alignment" and not meta.get("alignment_proposal"):
        preview = alignment.preview_for(row, state, legacy_preview)
        if not preview or preview["alignment"]["automatic"]:
            return "No pending alignment."
    if action in ("xrd.simulate", "xrd.simulate_all", "xrd.total_profile"):
        if row["id"] != reference_view.KEY:
            return "Use Fit for measured patterns."
        if not meta.get("references"):
            return "Select a phase."
    if action in ("xrd.project_use", "xrd.project_remove") and not state.get("project_phases"):
        return "Add a CIF to the project first."
    if action == "xrd.restore_phase" and not meta.get("removed_phases"):
        return "No removed phases for this pattern."
    if action == "xrd.replace" and not meta.get("references"):
        return "Select a phase."
    if action == "xrd.project_keep" and not any("lines" not in r for r in meta.get("references", ())):
        return "Choose a CIF structure."
    if action == "xrd.restore":
        if meta.get("parent"):
            return "Select the original pattern in the project tree."
        if meta.get("peak_list") or not (meta.get("uncalibrated_x") or
                (meta.get("xpff") and (meta.get("processed") or meta.get("cropped") or meta.get("angle_calibration_deg")))):
            return "Original pattern selected."
    if action in ("xrd.edit_peak", "xrd.delete_peak"):
        if not meta.get("peak_list"):
            return "Select a manual peak list."
        if action == "xrd.delete_peak" and len(row["x"]) == 1:
            return "Remove the list to delete its last peak."
    if meta.get("peak_list") and action in {"xrd.fit", "xrd.weak_gain", "xrd.profile_score", "xrd.score", "xrd.overlay", "xrd.process", "xrd.measure", "xrd.snr", "xrd.peaks", "xrd.calibrate", "xrd.zero", "xrd.align"}:
        return 'Select a measured pattern.'
    if action in {"xrd.fit", "xrd.rename_phase", "xrd.phase_color", "xrd.remove", "xrd.clear", "xrd.size", "xrd.cell", "xrd.atom", "xrd.save_cif"} and not meta.get("references"):
        return 'Add a CIF or choose a phase from the library.'
    if action == "xrd.size" and (meta.get("peak_list") or any("lines" in r for r in meta.get("references", ()))):
        return "Crystallite sizes require CIF structures for all selected phases."
    if action in {"xrd.atom", "xrd.cell", "xrd.save_cif"} and all("lines" in r for r in meta.get("references", ())):
        return 'Choose a CIF structure.'
    if action == "xrd.clear_overlay" and row["id"] not in state.get("overlays", {}):
        return "No candidate overlay."
    if action == "xrd.weak_gain" and row["id"] not in state.get("fits", {}):
        return "Calculate the selected phases first."
    if action in ("xrd.score", "xrd.profile_score", "xrd.weak_gain"):
        options = state.get("filters", {}).get(row["id"], {})
        if options.get("source") and not options.get("online_ready"):
            return "Prepare a candidate CIF first."
        if options.get("marked") or options.get("pdf2"):
            return "Choose a local candidate list."
    if action == "xrd.prepare_online" and not state.get("filters", {}).get(row["id"], {}).get("source"):
        return "Run Online search first."
    if action in ("xrd.prepare_online","xrd.score","xrd.profile_score","xrd.weak_gain","xrd.accept","xrd.overlay","xrd.export_candidate","xrd.export_candidates","xrd.replace","xrd.project_add","xrd.card"):
        saved = state.get("catalogs", {}).get(meta.get("xpff"))
        if not state.get("candidates", {}).get(row["id"], saved):
            return 'Search for candidates first.'
    return ""


def create_app():
    from functools import partial
    from .plot_preview import prepare as prepare_plot
    from xrd_finder import DESKTOP_PLUGINS
    from xrd_finder.platform.interface_model.language import language_plugin
    from xrd_finder.platform.component_updates import Distribution
    registry = PluginRegistry()
    try:
        registry.register(language_plugin(DESKTOP_PLUGINS / "ru"))
    except (OSError, ValueError, KeyError, TypeError):
        # Optional data packs must never prevent English startup.
        pass
    registry.register(Plugin("xrd", __version__, tuple(Contribution(ACTION, a.id, a.label, a) for a in actions())))
    storage = FinderFormat(APP_ID, registry.resolve(ACTION, "data.demo"))
    render = partial(present, legacy_preview=storage.marker_preview)
    return Application(app_id=APP_ID, default_language="en", legacy_labels=LEGACY_LABELS, title="XRD Phase Finder", version=__version__, suffix=".xpff",
        distribution=Distribution(repository="https://github.com/ABKuznetsov/XRD_Analysis_Toolkit",
                                  desktop=(("xrd.ru",registry.installed_version("xrd.ru") or "0.0.0"),("xrd.qt",__version__))),
        plugins=registry, storage=storage,
        preference_fields=(("instruments", "data.import", ("target", "spectrum")),
                           ("instruments", "data.folder", ("target", "spectrum")),
                           ("processing", "xrd.process", ("background", "smoothing", "window")),
                           ("processing", "xrd.fit", ("mode", "cycles", "broadening")),
                           ("processing", "xrd.search", ("limit", "tolerance"))),
        item_sections=ITEM_SECTIONS, presentation_inputs=presentation_inputs, series_summary=series_summary,
        preview_plot=preview_plot, preview_description=preview_description,
        prepare_plot=partial(prepare_plot, legacy_preview=storage.marker_preview),
        localized_presentation=True,
        present_comparison=partial(render, comparison=True),
        initial=lambda: {"series": []}, empty_workspace=reference_view.context, present=render, interface=interface(),
        item_unavailable=partial(item_unavailable, legacy_preview=storage.marker_preview),
        editor_records=partial(editor_records, legacy_preview=storage.marker_preview), editor_diagram=structures.diagram,
        editor_drafts={"xrd.profile": instruments.draft_profile},
        editor_libraries={"xrd.profile": instruments.profile_library},
        preferred_selection=lambda state: next((r["id"] for r in state["series"]
            if r["metadata"].get("active") and not r["metadata"].get("parent")), None),
        workspace=Workspace(tree_title='Project', table_title='Measurements', x_label="2θ", y_label='Intensity',
                            plot_controls=PlotControls('Normalize', 'Offset', 'Calculated', 'Markers', 'All black'),
                            inspector_title='Processing', sizes=(181, 855, 404), center_sizes=(510, 210)),
        previews={"reference_view": lambda row: [r["name"] for r in row["metadata"].get("references", ())],
                  "project_phases": lambda refs: [r["label"] for r in phases.records(refs)],
                  "overlays": lambda rows: {k:v["name"] for k,v in rows.items()},
                  "peak_quality": lambda rows: {k: len(v) for k, v in rows.items()},
                  "calibrations": lambda rows: {k: v["standard"] for k, v in rows.items()},
                  "profile_ranking": lambda rows: {k: len(v["checks"]) for k, v in rows.items()},
                  "candidate_labels": lambda rows: {k: len(v) for k, v in rows.items()},
                  "catalog_labels": lambda rows: {k: len(v) for k, v in rows.items()},
                  "catalogs": lambda rows: {k: len(v) for k, v in rows.items()},
                  "legacy_summaries": lambda rows: {k: len(v["patterns"]) for k, v in rows.items()},
                  "fits": lambda fits: {k: v["mode"] for k, v in fits.items()},
                  "candidates": lambda rows: {k: len(v) for k, v in rows.items()}},
        lessons=(Step("open", "project", 'Open example', 'Select a pattern in the tree.', "selection"),
                 Step("fit", "parameters", 'Calculate phases', 'Run Calculate phases from the Phases menu.', "xrd.fit"),
                 Step("save", "save", 'Save project', 'Save a new XPFF copy.', "saved")))
