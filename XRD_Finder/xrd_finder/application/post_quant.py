"""Independent structural check of a free-intensity Le Bail solution."""
from dataclasses import replace
import numpy as np

from xrd_finder.core.structure import CellParameters
from xrd_finder.finder import FinderService
from xrd_finder.services.le_bail import _continued_peak_profile


def structural_check(inputs, baseline, extracted, measured=None):
    """Use only the refined geometry and profile shape, never extracted areas."""
    candidates = []
    for item, phase in zip(inputs.candidates, extracted.candidates, strict=True):
        if phase.entry_id != item.entry_id:
            raise ValueError("Phase order changed during refinement.")
        cell = CellParameters(**{k: phase.estimated_cell[k] for k in ("a","b","c","alpha","beta","gamma")})
        shape = None if item.uses_size_model else _continued_peak_profile(phase, None)
        candidates.append(replace(item, initial_cell=cell, effective_profile=shape))
    fixed = replace(inputs, candidates=candidates, fixed_zero_shift=extracted.global_zero_shift,
                    refine_scan_zero=False, refine_sample_broadening=False)
    structural = FinderService().run(fixed, prepared_observed=measured)
    if structural.candidate_failures or [c.entry_id for c in structural.candidates] != [c.entry_id for c in candidates]:
        raise ValueError("Could not regenerate all structural profiles.")
    y = np.asarray(extracted.pattern_y)
    norm = max(np.linalg.norm(y-np.asarray(extracted.background)),1.e-15)
    def discrepancy(result):
        return float(100*np.linalg.norm(y-result.calculated_total)/norm)
    diagnostics = dict(initial=discrepancy(baseline), extracted=discrepancy(extracted),
                       structural=discrepancy(structural))
    return structural, diagnostics


def update_quantities(result, structural, errors):
    # Keep extraction, residual and phase markers together. Only the second,
    # absolute CIF model supplies mass estimates.
    for phase, fitted in zip(result.candidates, structural.candidates, strict=True):
        phase.quantity_percent = fitted.quantity_percent
        if fitted.sample_broadening.get("profile_model") == "scherrer":
            phase.sample_broadening = fitted.sample_broadening
    result.quantification_error = structural.quantification_error
    note = result.position_refinement["le_bail"]
    note["discrepancy_percent"] = errors
    warning = "Structural agreement worsened. Check fractions. " if errors["structural"] > errors["initial"] else ""
    note["quant_message"] = (warning + "Relative residuals, initial / Le Bail / structural = "
        + " / ".join(f"{errors[k]:.3g}%" for k in ("initial","extracted","structural"))
        + (". Fractions unavailable. " + result.quantification_error
           if result.quantification_error else ". Fractions from structural fit."))


def refinement_report(note):
    """Persist solver evidence independently of the subsequent structural check."""
    fields = ("status", "native_status", "intensity_status", "stopped", "cycles", "requested_cycles",
              "total_cycles", "evaluations", "initial_rwp_percent", "rwp_percent")
    report = {key: note[key] for key in fields if key in note}
    if note.get("stopped") and note["status"] == "applied":
        reason = {"time_limit": "Time limit reached", "calculation_error": "Calculation interrupted"}
        message = reason.get(note["stopped"], str(note["stopped"]))
        message += ". Best completed fit retained, convergence not confirmed."
        if "rwp_percent" in note and "initial_rwp_percent" in note:
            message += f' Rwp {note["rwp_percent"]:.2f}% (was {note["initial_rwp_percent"]:.2f}%).'
    else:
        message = note.get("solver_message") or note.get("message", "")
    report["message"] = message
    return report
