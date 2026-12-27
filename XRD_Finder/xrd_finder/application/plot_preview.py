"""Detached scoring of the current scan. Viewing a project never runs Fit."""
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
import sqlite3

from xrd_finder.platform.core.document_history import materialize, ByteColumn, unchanged_copy
from xrd_finder.platform.plugins.project_storage import action_storage
from . import analysis, library
from .presentation import candidate_rows
from .reference_batches import key_for


@dataclass(frozen=True)
class ScorePreview:
    signature: str
    calculate: Callable
    inputs_match: Callable

    def __call__(self):
        return self.calculate()


def _score(local, entry):
    row, = local["series"]
    try:
        with action_storage(local, entry):
            library.refresh_scores(local, {"selection": row["id"]}, display_only=True)
        return dict(rows=candidate_rows(row, local)[1], score_state="ready")
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        return dict(score_state="Unavailable", notice=str(exc))


def _sources(state, row):
    """Owner-only references to immutable inputs. Comparing vectors never reads their pages."""
    key, meta = row["id"], row["metadata"]
    archive = meta.get("xpff")
    keys = ("peak_list", "instrument", "processed", "corrected", "references",
            "saved_annotations", "snapshot", "measured_lines", "zero_shift_auto_deg")
    return dict(id=key, x=row["x"], y=row["y"], metadata={k:meta[k] for k in keys if k in meta},
                cards=state.get("candidates", {}).get(key, state.get("catalogs", {}).get(archive, [])),
                options=state.get("filters", {}).get(key, {}),
                labels=state.get("candidate_labels", {}).get(key, state.get("catalog_labels", {}).get(archive, {})),
                fit=state.get("fits", {}).get(key), ranked=key in state.get("profile_ranking", {}))


def _revisions():
    return [library.database_revision(path / "index.sqlite") for path in dict.fromkeys(library.library_paths())]


def prepare_candidate(state, row, entry, candidate):
    """Preview reference sticks, without fitting or copying the measured trace."""
    from . import powder, reference_view
    index, source, code = candidate
    row = row if row is not None else reference_view.context(state)
    key, meta = row["id"], row["metadata"]
    # Resolve exactly the same source order as the explicit card/accept actions.
    _, values = library.candidate(dict(state, series=[row]), dict(selection=key, number=index + 1))
    if tuple(values[:2]) != (source, code):
        return
    options = state.get("filters", {}).get(key, {})
    archive = meta.get("xpff")
    asset_key = source + ":" + code
    asset = state.get("structures", {}).get(archive, {}).get(asset_key)
    fit = state.get("fits", {}).get(key)
    from .alignment import refined_zero
    zero = refined_zero(meta, fit)
    if key == reference_view.KEY:
        bounds = reference_view.LOW, reference_view.HIGH
    elif meta.get("peak_list"):
        bounds = .001, 125.
    else:
        bounds = max(.001, min(row["x"]) - zero), min(179.999, max(row["x"]) - zero)
    if bounds[0] >= bounds[1]:
        return
    values = materialize(values)
    scan = dict(id=key, metadata=materialize({k: meta[k] for k in ("xpff", "instrument") if k in meta}))
    local = dict(filters={key: {k: options[k] for k in ("library", "pdf2") if k in options}})
    if asset:
        saved = state["plugin_data"][entry.plugin_id]["assets"][asset]
        local["structures"] = {archive: {asset_key: asset}}
        local["plugin_data"] = {entry.plugin_id: {"assets": {
            asset: dict(info=materialize(saved["info"]), bytes=ByteColumn(saved["bytes"][:]))}}}
    accepted = {r["asset"] for r in meta.get("references", ())}

    def calculate():
        if source == "PDF2":
            # Read only from the local library explicitly opened by the user.
            ref = powder.pdf_reference(local, scan, values)
            if ref["asset"] in accepted:
                return
            sticks = reference_view.calculate(scan, ref, bounds=bounds)
        else:
            with action_storage(local, entry), library.candidate_file(local, scan, values) as path:
                digest = asset or sha256(path.read_bytes()).hexdigest() + ".cif"
                if digest in accepted:
                    return
                sticks = reference_view.calculate(scan, {"asset": digest}, path, bounds=bounds)
        name = values[3] or values[2] or values[1]
        if key == reference_view.KEY:
            return dict(name=name, color="#1a73e8", preview=True, **reference_view.display(sticks, False))
        return dict(sticks, name=name, x=[v + zero for v in sticks["x"]])
    return calculate


def prepare(state, row, active, entry, *, candidate=None, legacy_preview=None):
    if candidate is not None and active:
        if row and legacy_preview and "marker_preview" not in row["metadata"]:
            from .alignment import preview_for
            preview = preview_for(row, state, legacy_preview)
            if preview:
                # The detached preview must not modify the stored measurement.
                row = dict(row, metadata=dict(row["metadata"], marker_preview=preview))
        return prepare_candidate(state, row, entry, candidate)
    if not active or row["metadata"].get("peak_list") or len(row["x"]) < 2:
        return
    key, meta = row["id"], row["metadata"]
    source = _sources(state, row)
    options = source["options"]
    if options.get("source") and not options.get("online_ready"):
        return
    if options.get("marked") or options.get("pdf2") or source["ranked"]:
        return
    cards = source["cards"]
    refs = meta.get("references", ())
    if not cards or (any(c[5] for c in cards) and (not refs or any(c[6] for c in cards))):
        return
    revisions = _revisions()
    if not any(revisions):
        return "Unavailable", None
    def inputs_match(current, scan):
        return (scan is not None and unchanged_copy(source, _sources(current, scan))
                and revisions == _revisions())

    labels = source["labels"]
    row = materialize(dict(id=key, name=row.get("name", ""), x=row["x"], y=row["y"],
                           metadata=source["metadata"]))
    local = dict(series=[row], candidates={key:materialize(cards)}, filters={key:materialize(options)},
                 candidate_labels={key:materialize(labels)})
    fit = source["fit"]
    if fit:
        # Gain needs the accepted lines, not the full refinement report.
        local["fits"] = {key:materialize({k:fit[k] for k in ("fwhm", "phases", "total", "background")})}
    elif refs and not library.saved_gain(row):
        assets = state.get("plugin_data", {}).get(entry.plugin_id, {}).get("assets", {})
        wanted = {r["asset"] for r in refs if "lines" not in r}
        local["plugin_data"] = {entry.plugin_id: {"assets": {
            name: dict(info=materialize(asset["info"]), bytes=ByteColumn(asset["bytes"][:]))
            for name, asset in assets.items() if name in wanted}}}
    meta = row["metadata"]
    signature = key_for(library.SIGNATURE, revisions, analysis.peak_key(row), local["candidates"],
                        local["filters"], local["candidate_labels"], meta.get("references"),
                        meta.get("saved_annotations"), meta.get("snapshot"), meta.get("measured_lines"),
                        local.get("fits")).hex()
    return "Match / Gain", ScorePreview(signature, partial(_score, local, entry), inputs_match)
