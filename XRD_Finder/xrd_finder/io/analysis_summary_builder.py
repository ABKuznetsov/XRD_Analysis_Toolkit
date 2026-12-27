"""Build the public XPFF analysis summary from saved per-pattern results."""

from __future__ import annotations

from collections.abc import Collection
from copy import deepcopy
from dataclasses import asdict
import hashlib
from pathlib import Path
from typing import Any
import uuid

from xrd_finder.core.base import utc_now
from xrd_finder.core.project import Project
from xrd_finder.io.analysis_summary import finalize_analysis_summary


def result_snapshot(
    result: Any,
    candidate_by_key: dict[str, dict[str, str]],
    *,
    fit_score_percent: float,
    explained_peaks: int,
    total_peaks: int,
) -> dict[str, Any]:
    """Serialize one already calculated Finder result without recomputing it."""
    phases = []
    for candidate_result in getattr(result, "candidates", []) or []:
        candidate = candidate_by_key.get(str(getattr(candidate_result, "entry_id", "")))
        if not isinstance(candidate, dict):
            continue
        source = str(candidate.get("Source", "") or candidate.get("Qual.", "") or "").strip().upper()
        source_id = str(candidate.get("Entry", "") or "").strip()
        phase_record = {
                "phase_id": _stable_phase_id({
                    "source": source,
                    "source_id": source_id,
                    "formula": str(candidate.get("Formula", "") or ""),
                    "name": str(candidate.get("_DisplayName", "") or candidate.get("Phase", "") or ""),
                }),
                "name": str(
                    candidate.get("_DisplayName", "")
                    or candidate.get("Phase", "")
                    or candidate.get("Name", "")
                    or source_id
                ),
                "formula": str(candidate.get("Formula", "") or ""),
                "source": source,
                "source_id": source_id,
                "fraction_percent": _nullable_finite_float(
                    getattr(candidate_result, "quantity_percent", None)
                ),
            }
        structure_sha256 = _candidate_structure_sha256(candidate)
        if structure_sha256:
            phase_record["structure_sha256"] = structure_sha256
        estimated_cell = _estimated_cell_payload(
            getattr(candidate_result, "estimated_cell", None)
        )
        if estimated_cell:
            phase_record["estimated_starting_cell"] = estimated_cell
            phase_record["cell_fit"] = {
                "method": "indexed_peak_least_squares",
                "is_estimate": True,
                "indexed_peaks": max(
                    0, int(getattr(candidate_result, "cell_fit_peaks", 0) or 0)
                ),
                "initial_rms_deg": _nullable_finite_float(
                    getattr(candidate_result, "cell_fit_initial_rms_deg", None)
                ),
                "rms_deg": _nullable_finite_float(
                    getattr(candidate_result, "cell_fit_rms_deg", None)
                ),
            }
        profile_values = _profile_starting_values(candidate_result)
        if profile_values:
            phase_record["profile_starting_values"] = profile_values
        phases.append(phase_record)

    unknown_peaks = []
    for peak in getattr(result, "observed_peaks", []) or []:
        if getattr(peak, "assignments", None):
            continue
        two_theta = _nullable_finite_float(getattr(peak, "two_theta", None))
        intensity = _nullable_finite_float(getattr(peak, "intensity", None))
        if two_theta is None:
            continue
        unknown_peaks.append(
            {
                "two_theta": two_theta,
                "intensity": intensity,
                "significance": None,
            }
        )

    fit_record = {
        "score_percent": float(fit_score_percent),
        "explained_peaks": int(explained_peaks),
        "total_peaks": int(total_peaks),
        "unknown_peak_count": len(unknown_peaks),
    }
    for key, attribute in (
        ("zero_shift_deg", "global_zero_shift"),
        ("fwhm_deg", "fwhm"),
        ("pseudo_voigt_eta", "profile_eta"),
    ):
        number = _nullable_finite_float(getattr(result, attribute, None))
        if number is not None:
            fit_record[key] = number

    return {
        "phases": phases,
        "quantification": {
            "method": "hill_howard_absolute_profiles",
            "is_estimate": True,
            **({'unavailable_reason': result.quantification_error}
               if getattr(result, 'quantification_error', '') else {}),
        },
        "fit": fit_record,
        "unknown_peaks": unknown_peaks,
        "preview_path": None,
        **({'candidate_failures': [asdict(failure) for failure in result.candidate_failures]}
           if getattr(result, 'candidate_failures', []) else {}),
    }


def _imported_pattern(pattern, entry, catalog):
    """Rebind a merged public result without conflating same-ID phases."""
    record, source = entry
    row = deepcopy(record)
    row.update(pattern_id=pattern.id, title=pattern.name, preview_path=None)
    references = []
    for ref in row.get("phases") or ():
        key = ref.get("phase_id") if isinstance(ref, dict) else None
        if not isinstance(key, str) or key not in source:
            continue
        phase = deepcopy(source[key])
        while key in catalog and catalog[key] != phase:
            key = "phase_" + uuid.uuid5(uuid.NAMESPACE_URL, key + repr(sorted(phase.items()))).hex
            phase["phase_id"] = key
        ref["phase_id"] = key
        catalog.setdefault(key, phase)
        references.append(ref)
    row["phases"] = references
    return row


def build_analysis_summary(
    project: Project,
    producer_version: str,
    *,
    generated_at: str | None = None,
    revision_id: str | None = None,
    invalidated_ids: Collection[str] = (),
    imported_results: dict[str, tuple[dict, dict]] | None = None,
) -> dict[str, Any]:
    """Reconcile snapshots with live legacy results, without running a calculation."""
    existing = deepcopy(project.analysis_summary) if isinstance(project.analysis_summary, dict) else {}
    phase_catalog: dict[str, dict[str, Any]] = {}
    patterns: list[dict[str, Any]] = []
    pattern_by_id = {pattern.id: pattern for pattern in project.patterns}
    profile_states = project.finder_state.profile_states or {}
    sample_refs = project.finder_state.pattern_sample_refs or {}
    preview_paths = project.finder_state.analysis_preview_paths or {}

    # Some 1.7 projects contain only the public result for part or all of a
    # series. A missing snapshot after an input edit must not revive that fit.
    legacy = {row["pattern_id"]: row for row in existing.get("patterns") or ()
              if isinstance(row, dict) and isinstance(row.get("pattern_id"), str)}
    legacy_phases = set()
    used_snapshot = False
    title_changed = False
    for pattern_id in sorted(pattern_by_id):
        state = profile_states.get(pattern_id, {})
        snapshot = state.get("result_snapshot") if isinstance(state, dict) else None
        if not isinstance(snapshot, dict) or not snapshot:
            row = legacy.get(pattern_id)
            if row is not None and pattern_id not in invalidated_ids:
                if "title" in row and row["title"] != pattern_by_id[pattern_id].name:
                    title_changed = True
                    row["title"] = pattern_by_id[pattern_id].name
                patterns.append(row)
                legacy_phases.update(phase["phase_id"] for phase in row.get("phases") or ()
                                     if isinstance(phase, dict) and isinstance(phase.get("phase_id"), str))
            continue
        used_snapshot = True
        phase_references = []
        for phase in snapshot.get("phases", []) or []:
            if not isinstance(phase, dict):
                continue
            phase_id = str(phase.get("phase_id", "") or _stable_phase_id(phase))
            catalog_entry = {
                "phase_id": phase_id,
                "name": str(phase.get("name", "") or ""),
                "formula": str(phase.get("formula", "") or ""),
                "source": str(phase.get("source", "") or ""),
                "source_id": str(phase.get("source_id", "") or ""),
            }
            structure_sha256 = str(phase.get("structure_sha256", "") or "")
            if structure_sha256:
                catalog_entry["structure_sha256"] = structure_sha256
            phase_catalog.setdefault(phase_id, catalog_entry)
            fraction = phase.get("fraction_percent")
            phase_reference = {
                "phase_id": phase_id,
                "fraction_percent": None if fraction is None else float(fraction),
            }
            estimated_cell = phase.get("estimated_starting_cell")
            if isinstance(estimated_cell, dict) and estimated_cell:
                phase_reference["estimated_starting_cell"] = deepcopy(estimated_cell)
            cell_fit = phase.get("cell_fit")
            if isinstance(cell_fit, dict) and cell_fit:
                phase_reference["cell_fit"] = deepcopy(cell_fit)
            profile_values = phase.get("profile_starting_values")
            if isinstance(profile_values, dict) and profile_values:
                phase_reference["profile_starting_values"] = deepcopy(profile_values)
            phase_references.append(phase_reference)

        sample_ref = sample_refs.get(pattern_id)
        pattern = pattern_by_id[pattern_id]
        patterns.append(
            {
                "pattern_id": pattern_id,
                "title": pattern.name,
                "sample_ref": deepcopy(sample_ref) if isinstance(sample_ref, dict) else None,
                "measurement": _measurement_payload(pattern),
                "phases": phase_references,
                "quantification": deepcopy(
                    snapshot.get(
                        "quantification",
                        {"method": "profile_scale_cell_mass", "is_estimate": True},
                    )
                ),
                "fit": deepcopy(snapshot.get("fit", {})),
                **({'candidate_failures': deepcopy(snapshot['candidate_failures'])}
                   if snapshot.get('candidate_failures') else {}),
                "unknown_peaks": deepcopy(snapshot.get("unknown_peaks", [])),
                "preview_path": preview_paths.get(pattern_id) or snapshot.get("preview_path"),
            }
        )

    if not patterns and not imported_results:
        # Older unstructured metadata has no pattern references to reconcile.
        return {} if "patterns" in existing else existing
    if not imported_results and not used_snapshot and not title_changed and len(patterns) == len(existing["patterns"]):
        # Preserve provenance, extensions and original row order.
        return finalize_analysis_summary(existing)

    for phase in existing.get("phase_catalog") or ():
        if isinstance(phase, dict) and isinstance(phase.get("phase_id"), str) and phase["phase_id"] in legacy_phases:
            phase_catalog.setdefault(phase["phase_id"], phase)

    if imported_results:
        occupied = {row["pattern_id"] for row in patterns}
        for key, entry in imported_results.items():
            if key in pattern_by_id and key not in occupied and key not in invalidated_ids:
                patterns.append(_imported_pattern(pattern_by_id[key], entry, phase_catalog))
        patterns.sort(key=lambda row: row["pattern_id"])
        if not patterns:
            return {}

    analysis_id = str(existing.get("analysis_id", "") or f"ANL-{uuid.uuid4()}")
    candidate = {
        "schema_version": 1,
        "analysis_id": analysis_id,
        "revision_id": revision_id or f"REV-{uuid.uuid4()}",
        "generated_at": generated_at or utc_now(),
        "producer": {
            "application": "XRD Phase Finder",
            "version": str(producer_version),
        },
        "phase_catalog": list(phase_catalog.values()),
        "patterns": patterns,
    }
    finalized = finalize_analysis_summary(candidate)
    if existing.get("result_sha256") == finalized["result_sha256"]:
        finalized["revision_id"] = str(existing.get("revision_id", "") or finalized["revision_id"])
        finalized["generated_at"] = str(existing.get("generated_at", "") or finalized["generated_at"])
    return finalized


def _measurement_payload(pattern: Any) -> dict[str, Any]:
    """Return the saved measurement context needed to reuse Finder estimates."""
    payload: dict[str, Any] = {
        "x_unit": str(getattr(pattern, "x_unit", "") or ""),
        "y_unit": str(getattr(pattern, "y_unit", "") or ""),
    }
    instrument_profile = getattr(pattern, "instrument_profile", None)
    if isinstance(instrument_profile, dict) and instrument_profile:
        payload["instrument_profile"] = deepcopy(instrument_profile)

    wavelength = _positive_finite_float(getattr(pattern, "wavelength", None))
    if wavelength is None and isinstance(instrument_profile, dict):
        radiation = instrument_profile.get("radiation")
        components = radiation.get("components") if isinstance(radiation, dict) else None
        if isinstance(components, list) and components and isinstance(components[0], dict):
            wavelength = _positive_finite_float(
                components[0].get("wavelength_angstrom")
            )
    if wavelength is not None:
        payload["wavelength_angstrom"] = wavelength
    return payload


def _stable_phase_id(phase: dict[str, Any]) -> str:
    source = str(phase.get("source", "") or "").strip().upper()
    source_id = str(phase.get("source_id", "") or "").strip()
    if source_id:
        identity = f"xrd-phase:{source}:{source_id}"
    else:
        formula = str(phase.get("formula", "") or "").strip()
        name = str(phase.get("name", "") or "").strip()
        identity = f"xrd-phase:{source}:{formula}:{name}"
    return f"PHASE-{uuid.uuid5(uuid.NAMESPACE_URL, identity)}"


def _nullable_finite_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _positive_finite_float(value: Any) -> float | None:
    number = _nullable_finite_float(value)
    return number if number is not None and number > 0.0 else None


def _estimated_cell_payload(value: Any) -> dict[str, float]:
    if not isinstance(value, dict):
        return {}
    payload = {}
    for key in ("a", "b", "c", "alpha", "beta", "gamma", "volume"):
        number = _nullable_finite_float(value.get(key))
        if number is not None:
            payload[key] = number
    return payload


def _profile_starting_values(candidate_result: Any) -> dict[str, float]:
    payload = {}
    fwhm = _nullable_finite_float(getattr(candidate_result, "fwhm", None))
    eta = _nullable_finite_float(getattr(candidate_result, "profile_eta", None))
    if fwhm is not None and fwhm > 0.0:
        payload["fwhm_deg"] = fwhm
    if eta is not None and 0.0 <= eta <= 1.0:
        payload["pseudo_voigt_eta"] = eta
    return payload


def _candidate_structure_sha256(candidate: dict[str, Any]) -> str:
    raw_path = str(candidate.get("_CifPath", "") or "").strip()
    if not raw_path:
        return ""
    path = Path(raw_path)
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()
