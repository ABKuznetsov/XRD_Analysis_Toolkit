"""Per-pattern display shifts and explicit decisions about positional refinement."""
from math import isfinite

from xrd_finder.platform.core.document_history import materialize
from .projects import selected


def import_display(meta, profile):
    for key in ("zero_shift_auto_deg", "zero_shift_visual_deg"):
        value = profile.get(key)
        if isinstance(value, (int, float)) and isfinite(value):
            meta[key] = value
    if "correct_zero" in profile:
        meta["correct_zero"] = profile["correct_zero"] is True


def invalidate(meta, *, reset_display=False):
    for key in ("zero_shift_auto_deg", "alignment_decision", "alignment_proposal", "accepted_alignment"):
        meta.pop(key, None)
    if reset_display:
        meta.update(correct_zero=False, zero_shift_visual_deg=0.)


def preview_for(row, state, legacy_preview):
    """Share one validated preview between the plot, commands and zero editor."""
    meta = row["metadata"]
    if (not meta.get("references") or not meta.get("snapshot") or meta.get("saved_annotations")
            or meta.get("peak_list") or row["id"] in state.get("fits", {})):
        return {}
    preview = meta.get("marker_preview")
    if preview is None and legacy_preview:
        return legacy_preview(row, state)
    return preview or {}


def refined_zero(meta, fit=None, preview=None):
    if fit:
        return fit["snapshot"].get("fit", {}).get("zero_shift_deg") or 0.
    proposal = (preview or meta.get("marker_preview") or {}).get("alignment", {})
    if proposal.get("automatic"):
        return proposal["zero"]
    saved = meta.get("saved_annotations", {})
    fallback = (meta.get("snapshot") or {}).get("fit", {}).get("zero_shift_deg")
    return meta.get("zero_shift_auto_deg", saved.get("zero", fallback)) or 0.


def display(state, params):
    """Only update view settings. Raw and fitted vectors stay pinned."""
    meta = selected(state, params)["metadata"]
    if "enabled" in params:
        meta["correct_zero"] = params["enabled"] == "on"
    if "visual" in params:
        meta["zero_shift_visual_deg"] = params["visual"]


def _saved_proposal(row):
    import numpy as np
    from xrd_finder.platform.plugins.project_storage import current_storage
    from .phase_markers import pending_preview
    from .storage import FinderFormat
    meta = row["metadata"]
    if meta.get("xpff") and meta.get("snapshot") and not meta.get("parent") and not meta.get("restored"):
        source = FinderFormat._pending_profiles(current_storage(), meta["xpff"])
        profile = source.get(meta["pattern_id"])
        if profile and profile["result_snapshot"] == materialize(meta["snapshot"]):
            data = np.column_stack((row["x"], row["y"]))
            preview = pending_preview(profile, meta["references"], data, meta.get("processed"))
            return profile, preview.get("alignment", {})
    return None, {}


def resolve(state, params):
    """The decision is valid only for this measurement and input signature."""
    from . import analysis
    row = selected(state, params)
    meta = row["metadata"]
    proposal = meta.get("alignment_proposal")
    profile = None
    if not proposal:
        profile, proposal = _saved_proposal(row)
    if not proposal or proposal.get("automatic") or proposal["signature"] != params.get("signature"):
        raise ValueError("No matching alignment proposal. Select the pattern again.")
    accepted = params["decision"] == "accept"
    meta["alignment_decision"] = dict(signature=proposal["signature"], accepted=accepted)
    if profile is not None and accepted:
        from .library import invalidate_scores
        _accept_saved(row, profile)
        invalidate_scores(state, row, gain_only=True)
        state.get("overlays", {}).pop(row["id"], None)
        return
    options = proposal.get("params", dict(mode="Структурный", cycles=20, broadening="on"))
    analysis.fit(state, dict(options, selection=row["id"]), reject_alignment=not accepted)
    if meta.get("alignment_proposal"):
        raise ValueError("Alignment inputs changed. Review the new calculation.")


def _accept_saved(row, profile):
    """Retain the validated solution, including refined cells, without re-fitting."""
    import numpy as np
    from xrd_finder.io.finder_result_cache import _decode_result_payload
    from xrd_finder.io.analysis_summary_builder import result_snapshot
    from xrd_finder.services.profile_quality import corrected_profile_fit_quality
    from .phase_markers import saved_annotations
    meta = row["metadata"]
    refs = meta["references"]
    record = profile["pending_position_alignment"]
    data = np.column_stack((row["x"], row["y"]))
    marks = saved_annotations(dict(profile, calculated_result=record), refs, data, meta.get("processed"))
    result = _decode_result_payload(record["result"])
    if not marks or result is None:
        raise ValueError("Invalid saved alignment.")
    cards = {r["source"] + ":" + r["entry"]: dict(Source=r["source"], Entry=r["entry"],
             Phase=r["name"], Formula=r.get("formula", "")) for r in refs}
    background = np.asarray(result.background)
    score = corrected_profile_fit_quality(
        np.asarray(result.pattern_y) - background, np.asarray(result.calculated_total) - background)
    snapshot = result_snapshot(result, cards, fit_score_percent=score,
        explained_peaks=sum(bool(p.assignments) for p in result.observed_peaks), total_peaks=len(result.observed_peaks))
    if len(snapshot["phases"]) != len(refs):
        raise ValueError("Saved phases changed.")
    for phase in snapshot["phases"]:
        ref = next(r for r in refs if (r["source"], r["entry"]) == (phase["source"], phase["source_id"]))
        phase["structure_sha256"] = ref["asset"].split(".")[0]
    meta.update(saved_annotations=marks, snapshot=snapshot, zero_shift_auto_deg=marks["zero"],
                accepted_alignment=meta["alignment_decision"]["signature"])
    meta.pop("marker_preview", None)
