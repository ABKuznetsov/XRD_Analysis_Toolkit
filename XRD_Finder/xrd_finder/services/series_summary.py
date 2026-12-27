"""Portable projection of per-measurement values. No storage or UI dependencies."""
from typing import NamedTuple


class MeasurementResult(NamedTuple):
    measurement_id: str
    series: str
    name: str
    provenance: str
    phases: tuple[tuple[str, str, str, float | None], ...]
    # Fit (%), explained peaks, peak count, zero shift (degrees), FWHM (degrees).
    metrics: tuple[float | None, int | None, int | None, float | None, float | None]


def phase_rows(result: MeasurementResult) -> tuple[tuple, ...]:
    """One row per phase, preserving unanalysed measurements and missing values."""
    return tuple((result.series, result.name, result.provenance, title, source, entry, amount,
                  *result.metrics)
                 for title, source, entry, amount in result.phases or (("", "", "", None),))
