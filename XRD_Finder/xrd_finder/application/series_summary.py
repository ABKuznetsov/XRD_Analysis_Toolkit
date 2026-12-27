"""Present the numeric series report to every Finder client."""
from xrd_finder.platform.interface_model.results import SeriesTable
from xrd_finder.platform.core.action_steps import incremental, reuse_batch
from xrd_finder.services.series_summary import MeasurementResult, phase_rows
from xrd_finder.io.analysis_summary import legacy_summary_record

from .typography import display_formula


HEADERS = ("Series", "Pattern", "Result source", "Phase name", "Source", "Database ID",
           "Est. wt.%", "Fit, %", "Explained peaks", "Total peaks", "Zero shift, °", "FWHM, °")


def _inputs(row, fit, summaries):
    """Keep only scalars needed by the table. No signal, profile or CIF reads."""
    meta = row["metadata"]
    snapshot = fit.get("snapshot") or meta.get("snapshot") or {}
    legacy = None if snapshot else legacy_summary_record(summaries, meta)
    refs = meta.get("references", ())
    names = {(r["source"], r["entry"]): r.get("display_name") or r["name"] for r in refs}
    missing = any(r.get("missing_lines") for r in refs)
    if legacy:
        status = "Legacy summary (unverified)"
    elif missing:
        status = "Missing reference lines"
    elif snapshot:
        status = "Fit result" if fit.get("snapshot") else "Saved result"
    else:
        status = "No result"
    phases = []
    for phase in snapshot.get("phases", ()):
        source, entry = phase.get("source", ""), phase.get("source_id", "")
        title = names.get((source, entry)) or phase.get("name") or phase.get("formula", "")
        phases.append((title, source, entry, None if missing else phase.get("fraction_percent")))
    if legacy:
        record, catalog = legacy
        for ref in record.get("phases") or ():
            key = ref.get("phase_id") if isinstance(ref, dict) else None
            phase = catalog.get(key) if isinstance(key, str) else None
            if phase:
                phases.append((phase.get("name") or phase.get("formula") or "",
                               phase.get("source", ""), phase.get("source_id", ""), ref.get("fraction_percent")))
    elif not phases:
        phases = [(name, source, entry, None) for (source, entry), name in names.items()]
    values = {} if missing else snapshot.get("fit") or {}
    if legacy:
        values = record.get("fit") or {}
    metrics = tuple(values.get(k) for k in ("score_percent", "explained_peaks", "total_peaks",
                                           "zero_shift_deg", "fwhm_deg"))
    return MeasurementResult(row["id"], meta.get("group", ""), row["name"], status, tuple(phases), metrics)


def series_rows(state, series=None):
    fits = state.get("fits", {})
    summaries = state.get("legacy_summaries", {})
    keys = [_inputs(row, fits.get(row["id"], {}), summaries) for row in state["series"]
            if series is None or row["metadata"].get("group", "") == series]
    if series is not None and not keys and series not in state.get("series_names", ()):
        raise ValueError(f"Unknown series: {series}")

    def assemble():
        parts = reuse_batch("xrd.summary.rows", keys, lambda indices: (phase_rows(keys[i]) for i in indices))
        return tuple(row for rows in parts for row in rows)

    return incremental("xrd.series_summary", keys, assemble, scheduled=True)


def series_summary(state, *, series=None, tr=str):
    rows = series_rows(state, series)
    return SeriesTable(tr("Series summary"), tuple(map(tr, HEADERS)),
                       tuple((*row[:2], tr(row[2]), display_formula(row[3]), *row[4:]) for row in rows))
