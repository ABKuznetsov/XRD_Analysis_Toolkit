from __future__ import annotations

from pathlib import Path
import csv

import numpy as np


def load_xy(path: str | Path) -> np.ndarray:
    rows: list[list[float]] = []
    lines = Path(path).read_text(encoding="utf-8-sig", errors="ignore").splitlines()
    # Plain instrument exports often have a single nonnumeric header. Keep
    # the tolerant parser for CSV, irregular rows and mixed delimiters.
    if lines and len(lines) > 16:
        start = 0 if len(_parse_numeric_columns(lines[0])) >= 2 else 1
        if all(not any(c in line for c in ",;\t") for line in lines[start:]):
            try:
                data = np.loadtxt(lines[start:], comments=None, ndmin=2)
            except ValueError:
                pass
            else:
                if data.shape[1] >= 2:
                    return ordered_xy_scan(data)
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith(("#", "!", "//")):
            continue

        values = _parse_numeric_columns(raw_line)
        if len(values) >= 2:
            rows.append(values)

    if not rows:
        raise ValueError("No numeric XRD rows found")

    width = min(len(row) for row in rows)
    return ordered_xy_scan(np.array([row[:width] for row in rows], dtype=float))


def ordered_xy_scan(data: np.ndarray) -> np.ndarray:
    """Return finite measurements on a strictly increasing two-theta grid."""
    valid = np.isfinite(data[:, 0]) & np.isfinite(data[:, 1])
    if not valid.all():
        data = data[valid]
    if len(data) < 2:
        raise ValueError("An XRD scan needs at least two distinct finite angles with intensities.")

    angles = data[:, 0]
    if np.all(angles[1:] > angles[:-1]):
        return data
    if np.all(angles[1:] < angles[:-1]):
        return data[::-1].copy()

    data = data[np.argsort(angles, kind="stable")]
    angles = data[:, 0]
    starts = np.r_[0, np.flatnonzero(angles[1:] != angles[:-1]) + 1]
    if len(starts) < 2:
        raise ValueError("An XRD scan needs at least two distinct finite angles with intensities.")
    if len(starts) == len(data):
        return data

    # Repeated measurements at exactly the same angle contribute their mean
    # intensity. Preserve any extra columns from the first measurement.
    counts = np.diff(np.r_[starts, len(data)])
    combined = data[starts]
    combined[:, 1] = np.add.reduceat(data[:, 1] / np.repeat(counts, counts), starts)
    return combined


def _parse_numeric_columns(line: str) -> list[float]:
    if ";" in line:
        delimiter = ';'
    elif "\t" in line.strip():
        delimiter = '\t'
    elif ',' in line:
        delimiter = ','
        parts = line.split()
        if len(parts) >= 2 and all(not (part.startswith(",") or part.endswith(",")) for part in parts[:2]):
            try:
                # Whitespace-separated decimal-comma data remain supported.
                float(parts[0].replace(',', '.'))
                float(parts[1].replace(',', '.'))
            except ValueError:
                pass
            else:
                delimiter = None
    else:
        delimiter = None
    tokens = (next(csv.reader([line], delimiter=delimiter, skipinitialspace=True))
              if delimiter is not None else line.split())

    values: list[float] = []
    for token in tokens:
        token = token.strip()
        if not token:
            break
        try:
            values.append(float(token if delimiter == ',' else token.replace(',', '.')))
        except ValueError:
            break
    return values
