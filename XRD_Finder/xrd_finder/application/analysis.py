"""Finder operations on detached Scientific Core data, without widget imports."""
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np

from xrd_finder.platform import dataset
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.platform.cancellation import checkpoint, current_cancel_event, report_task_progress
from xrd_finder.platform.interface_model.parameters import MethodRef
from xrd_finder.platform.io.results import encode_results, payload_record
from xrd_finder.platform.plugins.project_storage import current_storage
from xrd_finder.platform.workflow.artifacts import ScientificArtifact, TableColumn, TableResult
from xrd_finder.platform.workflow.common import ArtifactRef
from xrd_finder import __version__
from xrd_finder.finder import FinderInput, FinderCandidateInput
from xrd_finder.instrument.models import InstrumentProfile
from .projects import selected, unpack_asset
from .signal_quality import scan_quality, phase_quality


def cancelled():
    event = current_cancel_event.get()
    return event is not None and event.is_set()


def progress(message, done, total):
    checkpoint()
    report_task_progress(done, total or None, message)


def instrument(row):
    snapshot = row["metadata"].get("instrument")
    return InstrumentProfile.from_dict(snapshot) if snapshot else InstrumentProfile.default_cu_kalpha()


def arrays(row):
    if row["metadata"].get("peak_list"):
        raise ValueError("Для этой операции нужен измеренный профиль, а не список пиков.")
    x, y = np.asarray(row["x"], dtype=float), np.asarray(row["y"], dtype=float)
    if len(x) < 2 or np.any(np.diff(x) <= 0):
        raise ValueError("Требуется возрастающая шкала 2θ.")
    return x, y


def signal_key(x, y):
    digest = sha256()
    for values in (x, y):
        digest.update(np.asarray(values, dtype="<f8").tobytes())
    return digest.hexdigest()


def automatic(x, y):
    from xrd_finder.services.preprocessing_service import auto_preprocess_for_scoring
    return incremental("xrd.prepare", [__version__, signal_key(x, y)], lambda: auto_preprocess_for_scoring(x, y))


def table(columns, rows):
    return TableResult([TableColumn(*c) for c in columns], rows)


def publish(state, row, method, params, tables):
    """Keep the saved report, result export and source identity in agreement."""
    from xrd_finder.platform.io.result_file import result_identity
    digest = sha256()
    for key in ("x", "y"):
        digest.update(np.asarray(row[key], dtype="<f8").tobytes())
    meta = row["metadata"]
    refs = meta.get("references", [])
    if not state["series"]:
        refs = [r["asset"] for r in refs]
    digest.update(json.dumps([instrument(row).calculation_payload(), refs,
                              meta.get("corrected", False)], sort_keys=True).encode())
    run_id = uuid4().hex
    controls = {k: v for k, v in params.items() if k != "selection"}
    if method in {"search", "score", "weak_gain", "profile_score"}:
        from .ranking import ACTIVE, SIGNATURE
        controls.update(ranking_preset=ACTIVE.name, ranking_sha256=SIGNATURE)
    outputs = [ScientificArtifact(ArtifactRef("table", uuid4().hex), title,
               MethodRef("builtin", "builtin.xrd." + method, __version__, None), data,
               parameters=controls, source_id=row["id"], input_digest=digest.hexdigest(),
               run_id=run_id, output_name=key) for key, title, data in tables]
    report = dict(source=row["name"], source_id=row["id"], method=method, parameters=controls,
                  result_sha256=result_identity(outputs).sha256)
    report.update({a.title: payload_record(a.payload) for a in outputs})
    previous = state.get("results", [])
    if previous and previous[-1] == report:
        return
    state.setdefault("results", []).append(report)
    state.setdefault("method_runs", []).append(encode_results(outputs))


def process(state, params):
    from xrd_finder.services.preprocessing_service import smooth_observed_curve, estimate_background
    from xrd_finder.services.signal_sampling import pattern_window
    from .alignment import invalidate
    row = selected(state, params)
    x, y = pattern_window(*arrays(row), low=params["low"], high=params["high"])
    x = x - params["shift"]
    if params["smoothing"] != "off":
        y = incremental("xrd.smooth", [signal_key(x, y), params["smoothing"], params["window"]],
                        lambda: smooth_observed_curve(y, params["smoothing"], params["window"]))
    checkpoint()
    meta = deepcopy(row["metadata"])
    meta.pop("snapshot", None)
    meta.pop("saved_annotations", None)
    meta.pop("marker_preview", None)
    invalidate(meta, reset_display=True)
    meta.pop("measured_lines", None)
    meta.pop("uncalibrated_x", None)
    meta.update(processed=True, parent=row["id"], processing={k: v for k, v in params.items() if k != "selection"})
    if params["background"] != "off":
        bg = incremental("xrd.background", [signal_key(x, y), params["background"]],
                         lambda: estimate_background(x, y, method=params["background"]))
        meta.update(corrected=True, background=bg.tolist())
        y = y - bg
    else:
        meta.pop("background", None)
    meta["quality"] = scan_quality(y)
    state["series"].append(dataset(row["name"] + " · обработка", x.tolist(), y.tolist(), **meta))


def observed(row):
    from xrd_finder.services.observed_search_preparation import ObservedSearchInput, prepare_observed_search
    x, y = arrays(row)
    corrected = row["metadata"].get("corrected", False)
    auto = not row["metadata"].get("processed")
    profile = instrument(row)
    def calculate():
        inputs = ObservedSearchInput(np.column_stack((x, y)), auto, corrected, profile,
                                     preprocessing=automatic(x, y) if auto else None)
        return prepare_observed_search(inputs, cancelled=cancelled, progress=progress)
    return incremental("xrd.peaks", [__version__, signal_key(x, y), auto, corrected, profile.calculation_payload()],
                       calculate, scheduled=True)


def peak_key(row):
    from .reference_batches import key_for
    meta = row["metadata"]
    return key_for("measured-v1", __version__, signal_key(row["x"], row["y"]),
                   bool(meta.get("processed")), bool(meta.get("corrected")),
                   instrument(row).calculation_payload()).hex()


def save_measurements(row, records):
    # Persist the integrated areas, widths and local evidence used by both
    # rankers. An XPFF assignment only contains a height, not this record.
    from xrd_finder.services.peak_matching import ObservedLineRecord
    if records and all(isinstance(r, ObservedLineRecord) for r in records):
        row["metadata"]["measured_lines"] = dict(key=peak_key(row), records=[asdict(r) for r in records])


def scoring_records(row):
    from xrd_finder.services.peak_matching import ObservedLineRecord
    saved = row["metadata"].get("measured_lines")
    if saved and saved.get("key") == peak_key(row):
        return [ObservedLineRecord(**r) for r in saved["records"]]
    return observed(row).records


def peaks(state, params):
    row = selected(state, params)
    measured = observed(row)
    record_peaks(state, row, measured.records)
    publish(state, row, "peaks", params, [("peaks", "Пики", peak_table(measured.records))])


def record_peaks(state, row, records):
    save_measurements(row, records)
    state.setdefault("peak_positions", {})[row["id"]] = [p.two_theta for p in records]
    state.setdefault("peak_quality", {})[row["id"]] = sorted([
        [float(p.two_theta), float(p.fwhm), float(p.local_snr), float(p.area_snr)] for p in records])


def snr_report(state, params):
    row = selected(state, params)
    records = scoring_records(row)
    record_peaks(state, row, records)
    meta = row["metadata"]
    if "quality" not in meta:
        meta["quality"] = scan_quality(row["y"])
    info = meta["quality"] or {}
    summary = table([("scan", "Измерение", "text"), ("noise", "σ шума", "number"),
                     ("snr", "SNR max", "number"), ("peaks", "Пиков", "number")],
                    [(row["name"][:512], info.get("sigma"), info.get("snr"), len(records))])
    tables = [("scan", "Сигнал", summary)]
    fit = state.get("fits", {}).get(row["id"])
    if fit:
        phase_snr = table([("name", "Фаза", "text"), ("snr", "SNR фазы", "number")],
                          [(p["name"][:512], p.get("snr")) for p in fit["phases"]])
        tables.append(("phases", "Фазы", phase_snr))
    publish(state, row, "snr", dict(params, fit=fit["report"] if fit else ""),
            [*tables, ("peaks", "Пики", peak_table(records))])


def peak_table(records):
    return table([("angle", "2θ", "number", "°"), ("height", "Высота", "number"),
                  ("area", "Площадь", "number"), ("width", "FWHM", "number", "°"),
                  ("snr", "SNR высоты", "number"), ("area_snr", "SNR площади", "number")],
                 [(p.two_theta, p.height, p.area, p.fwhm, p.local_snr, p.area_snr) for p in records])


def measure(state, params):
    from xrd_finder.services.peak_characterization import characterize_peak
    from xrd_finder.services.peak_matching import instrument_fwhm_at, radiation_satellites_at
    row = selected(state, params)
    p, seed = instrument(row), params["angle"]
    x, y = arrays(row)
    result = incremental("xrd.measure", [__version__, signal_key(x, y), seed, p.calculation_payload()],
        lambda: characterize_peak(x, y, seed, wavelength=p.radiation.components[0].wavelength_angstrom,
            instrument_fwhm=instrument_fwhm_at(p, seed), satellite_offsets_weights=radiation_satellites_at(p, seed)))
    fit = result.fit
    data = table([("angle", "2θ", "number", "°"), ("spacing", "d", "number", "Å"),
                  ("area", "Площадь", "number"), ("width", "FWHM", "number", "°"), ("snr", "SNR высоты", "number"), ("quality", "Оценка", "text")],
                 [(fit.two_theta if fit else result.maximum_position, result.d_spacing,
                   fit.area if fit else None, fit.fwhm_observed if fit else None,
                   fit.height / result.noise_sigma if fit and result.noise_sigma > 0 else None,
                   " ".join((result.status, *result.warnings)))])
    publish(state, row, "measure", params, [("peak", "Параметры пика", data)])


@dataclass(frozen=True, slots=True)
class PowderLines:
    structure: object
    data: object

    def __deepcopy__(self, memo):
        # CRiStMa's read-only spectra contain mapping proxies. Only the Finder
        # structure and HKL peaks are mutable and must be detached for refinement.
        peaks = deepcopy(self.data.peaks, memo)
        native = replace(self.data.cristma_lines, peaks=peaks)
        return PowderLines(deepcopy(self.structure, memo), replace(self.data, peaks=peaks, cristma_lines=native))


def prepare_fit(x, y, candidates, profile, *, processed=False, corrected=False, broadening=True):
    """One set of preprocessing and fitting defaults for projects and direct CLI runs."""
    if not processed:
        y = automatic(x, y).y
    inputs = FinderInput(
        "", candidates, observed_x=x.tolist(), observed_y=y.tolist(),
        wavelength=profile.radiation.components[0].wavelength_angstrom,
        include_kalpha2=profile.radiation.mode == "kalpha_doublet",
        fwhm=profile.resolution.constant_fwhm_deg if profile.resolution.model == "constant_fwhm" else None,
        instrument_profile=profile,
        quantification_complete=all(c.reference_lines is None for c in candidates),
        subtract_background=not corrected, refine_sample_broadening=broadening,
    )
    return y, inputs


def _resolve_alignment(result, meta, signature, controls, decision):
    """Keep operator approval distinct from the numerical uncertainty diagnostic."""
    diagnostics = result.position_refinement
    if diagnostics.get("requires_confirmation"):
        zero = float(result.global_zero_shift)
        sigma = float(diagnostics.get("zero_sigma_deg", 0.))
        if not np.isfinite([zero, sigma]).all() or sigma < 0 or decision is False:
            raise ValueError("Invalid scan zero proposal.")
        if decision is True:
            diagnostics = dict(diagnostics, requires_confirmation=False, user_decision="continue")
        elif abs(zero) <= .5:
            diagnostics = dict(diagnostics, requires_confirmation=False,
                               acceptance="automatic_small_correction", user_decision="automatic_small_correction")
        else:
            meta["alignment_proposal"] = dict(source="fit", signature=signature, params=controls,
                                              zero=zero, sigma=sigma)
            return None
    elif diagnostics.get("position_rejected"):
        diagnostics = dict(diagnostics, user_decision="reject")
    return replace(result, position_refinement=diagnostics)


def fit(state, params, *, reject_alignment=False):
    from xrd_finder.finder import FinderService
    from xrd_finder.services.le_bail import refine_accepted_le_bail
    from .reference_batches import key_for
    row = selected(state, params)
    meta = row["metadata"]
    refs = meta.get("references", [])
    if not refs:
        raise ValueError("Добавьте CIF или выберите фазу из библиотеки.")
    from .powder import missing_notice
    missing = missing_notice(refs)
    if missing:
        raise ValueError(missing)
    profile = instrument(row)
    x, y = arrays(row)
    raw_key = signal_key(x, y)
    with TemporaryDirectory() as tmp:
        from xrd_finder.services.calculated_iic import CalculatedIic
        reference = CalculatedIic(Path(tmp) / "references")
        iics = {}
        candidates = []
        qualitative = any("lines" in ref for ref in refs)
        if qualitative and params["mode"] == "Le Bail":
            raise ValueError("Для Le Bail требуются CIF всех выбранных фаз.")
        for i, ref in enumerate(refs):
            if "lines" in ref:
                from .powder import line_set
                candidates.append(FinderCandidateInput(reference_lines=line_set(ref), name=ref["name"],
                    entry_id=ref["asset"].split(".")[0], source=ref["source"], formula=ref["formula"]))
                continue
            path = unpack_asset(current_storage(), ref["asset"], Path(tmp) / f"{i}.cif")
            try:
                value, _ = incremental("xrd.iic", [reference.signature, ref["asset"]], lambda: reference.calculate(path))
                if value:
                    iics[ref["asset"]] = f"~{value:.3g}"
            except (ValueError, RuntimeError, OSError):
                pass
            size = ref.get("size", {})
            refine_size = size.get("model", params["broadening"]) in ("size", "refine")
            candidates.append(FinderCandidateInput(cif_path=str(path), name=ref["name"],
                              crystallite_size_nm=size.get("size_nm"), microstrain=size.get("microstrain", 0.),
                              refine_crystallite_size=refine_size,
                              entry_id=ref["asset"].split(".")[0], source=ref["source"], formula=ref["formula"]))
        physical_widths = any(c.uses_size_model for c in candidates)
        if physical_widths and qualitative:
            raise ValueError("Crystallite sizes require CIF structures for all selected phases.")
        y, inputs = prepare_fit(x, y, candidates, profile, processed=physical_widths or row["metadata"].get("processed"),
                                corrected=row["metadata"].get("corrected"), broadening=params["broadening"] == "on")
        progress("Calculating profiles", 0, 2)
        dependencies = [__version__, signal_key(x, y), profile.calculation_payload(),
                        inputs.subtract_background, inputs.refine_sample_broadening,
                        [(c.crystallite_size_nm, c.microstrain, c.refine_crystallite_size) for c in candidates],
                        [[r["asset"], r["source"], r["entry"], r["name"], r["formula"]] for r in refs]]
        # A decision belongs to this measurement and requested refinement. Its
        # signature is independent of the answer, unlike the Core result key.
        controls = {k: params[k] for k in ("mode", "cycles", "broadening")}
        signature = key_for("fit-alignment-v1", row["id"], raw_key, dependencies, controls).hex()
        saved = meta.get("alignment_decision", {})
        decision = saved.get("accepted") if saved.get("signature") == signature else None
        if reject_alignment:
            decision = False
        inputs = replace(inputs, allow_uncertain_zero=decision is not False)
        dependencies.append(inputs.allow_uncertain_zero)
        service = FinderService()
        observed_key = [__version__, dependencies[1], inputs.smoothing_window, inputs.subtract_background,
                        inputs.fwhm, inputs.background_x, inputs.background_y]
        measured = incremental("xrd.observed", observed_key, lambda: service.observed_processor.prepare(inputs))
        context, _ = service.calculation_context(inputs, measured)
        lines = {}
        for candidate, ref in zip(candidates, refs, strict=True):
            if candidate.reference_lines is not None:
                if not service.profile_calculator.peaks_from_reference_lines(candidate.reference_lines, context,
                                                                            instrument_profile=profile):
                    raise ValueError(f"{ref['name']} · в измеренном диапазоне нет линий эталона.")
                continue
            path = candidate.cif_path
            # Initial powder lines depend on CIF, angular range and instrument.
            # Cell refinements and the common zero still belong to the joint fit.
            line_key = [__version__, ref["asset"], context.sticks_key[:3], profile.radiation.calculation_payload(),
                        profile.geometry.calculation_payload()]
            prepared = incremental("xrd.lines", line_key,
                lambda: PowderLines(*service.profile_calculator.line_calculator.candidate_structure_and_lines(
                    path, context=context, use_lp=True, instrument_profile=profile)))
            structure, data = prepared.structure, prepared.data
            # Refresh phase details on refit of a pre-recovery Core journal.
            recovery = structure.metadata.get("symmetry_recovery")
            if recovery and recovery != ref.get("symmetry_recovery"):
                ref.update(symmetry_recovery=recovery, atoms=[asdict(a) for a in structure.atoms])
            structure.source_path = path
            lines[path] = structure, replace(data, fingerprint=(ref["asset"], *context.sticks_key),
                cristma_lines=replace(data.cristma_lines, source_path=str(Path(path).resolve())))
        result = incremental("xrd.fit", dependencies,
            lambda: service.run(inputs, prepared_observed=measured, prepared_lines=lines))
        if result.candidate_failures or len(result.candidates) != len(refs):
            raise ValueError("Ошибка расчёта CIF. " + " ".join(f.message for f in result.candidate_failures))
        result = _resolve_alignment(result, meta, signature, controls, decision)
        if result is None:
            return
        progress("Refining profiles", 1, 2)
        if params["mode"] == "Le Bail":
            baseline = result
            def refine():
                refined = refine_accepted_le_bail(inputs, baseline, cancelled=cancelled,
                                                  max_cycles=params["cycles"], timeout_seconds=120.)
                status = refined.position_refinement.get("le_bail", {})
                if status.get("status") not in {"applied", "no_improvement"}:
                    raise ValueError(status.get("message", "Уточнение Le Bail не выполнено."))
                return refined
            result = incremental("xrd.lebail", [dependencies, params["cycles"]], refine)
            checkpoint()
            if result.position_refinement["le_bail"]["status"] == "applied":
                from .post_quant import structural_check, update_quantities
                progress("Checking structural intensities", 2, 3)
                def check():
                    try:
                        return structural_check(inputs, baseline, result, measured)
                    except ValueError as exc:
                        return None, str(exc)
                structural, errors = incremental("xrd.post_quant", [dependencies, params["cycles"],
                    result.global_zero_shift, [(c.estimated_cell,c.sample_broadening) for c in result.candidates]], check)
                if structural is None:
                    for c in result.candidates:
                        c.quantity_percent = None
                    result.quantification_error = errors
                    result.position_refinement["le_bail"]["quant_message"] = "Fractions unavailable. " + errors
                else:
                    update_quantities(result, structural, errors)
    refinement = result.position_refinement.get("le_bail", {})
    applied = refinement.get("status") == "applied"
    residual = y - np.asarray(result.calculated_total)
    from .phase_markers import display_peaks
    final_key = [dependencies, params["cycles"] if applied else None]
    raw_y = np.asarray(row["y"], dtype=float)
    markers = incremental("xrd.markers", [final_key, raw_key],
                          lambda: display_peaks(x, raw_y, y, result, with_styles=True))
    snr = phase_quality(x, residual, result, final_key)
    from xrd_finder.finder.quantification import unit_cell_volume
    from xrd_finder.core.structure import CellParameters
    for c in result.candidates:
        if c.estimated_cell:
            c.estimated_cell["volume"] = unit_cell_volume(CellParameters(**c.estimated_cell))
    profiles = table([("name", "Фаза", "text"), ("match", "Совпадение", "number", "%"),
                      ("matched", "Совпало", "number"), ("total", "Линий", "number"),
                      ("delta", "Δ2θ", "number", "°"), ("mass", "Доля", "number", "%"),
                      ("width", "FWHM", "number", "°"), ("size_nm", "Crystallite size", "number", "nm"),
                      ("strain", "Microstrain", "number"), ("size_status", "Size fit", "text"), ("snr", "SNR фазы", "number")],
                     [(c.name, 100*c.score, c.matched_peaks, c.total_peaks, c.mean_delta_two_theta,
                       c.quantity_percent, c.fwhm, c.sample_broadening.get("crystallite_size_nm"),
                       c.sample_broadening.get("microstrain"), c.sample_broadening.get("status", "")
                       if c.sample_broadening.get("profile_model")=="scherrer" else "", value) for c, value in zip(result.candidates, snr, strict=True)])
    assignments = table([("angle", "2θ", "number", "°"), ("intensity", "I", "number"),
                         ("width", "FWHM", "number", "°"), ("hkl", "Фаза и hkl", "text")],
                        [(p.two_theta, p.intensity, p.fwhm,
                          ", ".join(f"{a.phase_name} {a.hkl}" for a in p.assignments)[:512])
                         for p in result.observed_peaks])
    # Do not expose a scratch filename such as 0.cif in place of the actual card.
    for index, ref in enumerate(refs):
        prefix = f"{index}.cif:"
        if result.quantification_error and result.quantification_error.startswith(prefix):
            result.quantification_error = f"{ref['source']} {ref['entry']} · " + result.quantification_error[len(prefix):].strip()
            break
    recovery_notes = [f"{r['source']} {r['entry']} · {r['symmetry_recovery']}"
                      for r in refs if r.get("symmetry_recovery")]
    notice = result.quantification_error or " / ".join(recovery_notes)
    if refinement:
        from .post_quant import refinement_report
        solver = refinement_report(refinement)
        notice = " ".join(filter(None, (solver["message"], refinement.get("quant_message")))) or notice
    stats = table([("zero", "Сдвиг нуля", "number", "°"), ("width", "FWHM", "number", "°"),
                   ("notice", "Примечание", "text")],
                  [(result.global_zero_shift, result.fwhm, notice[:512])])
    publish(state, row, "fit", params, [("peaks", "Индексация", assignments), ("stats", "Профиль", stats),
                                         ("phases", "Фазы", profiles)])
    from xrd_finder.io.analysis_summary_builder import result_snapshot
    from xrd_finder.services.profile_quality import corrected_profile_fit_quality
    score = corrected_profile_fit_quality(
        y - np.asarray(result.background), np.asarray(result.calculated_total) - np.asarray(result.background))
    cards = {r["asset"].split(".")[0]: {"Source": r["source"], "Entry": r["entry"],
             "Phase": r["name"], "Formula": r["formula"]} for r in refs}
    snapshot = result_snapshot(result, cards, fit_score_percent=score,
        explained_peaks=sum(bool(p.assignments) for p in result.observed_peaks), total_peaks=len(result.observed_peaks))
    if recovery_notes:
        snapshot["symmetry_recovery"] = recovery_notes
    if refinement:
        snapshot["le_bail"] = solver
        if refinement.get("quant_message"):
            snapshot["quantification"]["message"] = refinement["quant_message"]
    if applied:
        for phase in snapshot["phases"]:
            phase["cell_fit"] = {"method": "le_bail", "is_estimate": True}
        snapshot["quantification"]["geometry"] = "le_bail"
        if "discrepancy_percent" in refinement:
            snapshot["quantification"]["discrepancy_percent"] = refinement["discrepancy_percent"]
    if row["id"] in state.get("calibrations", {}):
        state["calibrations"][row["id"]]["visible"] = False
    state.get("entry_cards", {}).pop(row["id"], None)
    meta.pop("alignment_proposal", None)
    meta.pop("marker_preview", None)
    if reject_alignment:
        # A legacy XPFF proposal carries its own signature. Remember the refusal
        # for the equivalent native fit so a repeat does not ask a second time.
        meta["alignment_decision"] = dict(signature=signature, accepted=False)
    state.setdefault("fits", {})[row["id"]] = dict(
        requested_mode=params["mode"], cycles=params["cycles"],
        position_refinement={k: result.position_refinement[k] for k in (
            "zero_confirmed", "requires_confirmation", "zero_sigma_deg", "position_rejected",
            "acceptance", "user_decision") if k in result.position_refinement},
        iics=iics, snapshot=snapshot, broadening=params["broadening"], notice=notice, total=result.calculated_total, fwhm=float(result.fwhm), background=result.background,
        residual=residual.tolist(), unknown=[float(p.two_theta) for p in result.observed_peaks if not p.assignments],
        phases=[dict(name=c.name, key=c.entry_id, markers=marks, marker_styles=styles, snr=value, match=c.score*100, matched=c.matched_peaks, count=c.total_peaks, y=c.profile, positions=c.peak_two_theta, intensities=c.peak_intensity,
                     h=c.peak_h, k=c.peak_k, l=c.peak_l, cell=c.estimated_cell, fwhm=c.fwhm,
                     sample_broadening=c.sample_broadening) for c, value, (marks, styles) in zip(result.candidates, snr, markers, strict=True)],
        mode="Le Bail" if applied else "Качественный" if qualitative else "Структурный", report=state["results"][-1]["result_sha256"])
    from .library import scores_after_fit
    scores_after_fit(state, params)
    progress("Ready", 2, 2)
