"""Report projection shared by tables, text clients and clipboard adapters."""
from dataclasses import dataclass
import json

from ..io.tables import clipboard_text, matching_rows


@dataclass(frozen=True, slots=True)
class ResultTable:
    title: str
    headers: tuple[str, ...]
    rows: tuple[tuple, ...]

    def indices(self, query=""):
        return matching_rows(self.rows, query)

    def display(self, row, column):
        value = self.rows[row][column]
        if value is None:
            return ""
        return f"{value:.6g}" if isinstance(value, float) else str(value)

    def text(self, query=""):
        return clipboard_text(self.headers, self.rows, self.indices(query))


class SeriesTable(ResultTable):
    """Keep filtering by series and formula consistent across desktop clients."""

    def indices(self, query=""):
        def normalized(value):
            return value.casefold().translate(str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789"))

        terms = normalized(query).split()
        if not terms:
            return range(len(self.rows))
        matches = []
        for i in range(len(self.rows)):
            text = normalized(" ".join(self.display(i, column) for column in range(len(self.headers))))
            if all(word in text for word in terms):
                matches.append(i)
        return matches


def result_tables(text, tr=str):
    """Project the displayed result section. Ignore scalar results and incomplete tables."""
    try:
        records = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return ()
    if not isinstance(records, list):
        return ()
    tables = []
    for i, record in enumerate(records, 1):
        if not isinstance(record, dict):
            continue
        for key, data in record.items():
            if not isinstance(data, dict):
                continue
            columns, rows = data.get("columns"), data.get("rows")
            if not isinstance(columns, list) or not columns or not all(isinstance(c, dict) for c in columns):
                continue
            if not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == len(columns) for r in rows):
                continue
            labels = tuple(tr(str(c.get("label", ""))) + (f" ({c['unit']})" if c.get("unit") else "") for c in columns)
            title = f"{i} · {record.get('source', '')} · {record.get('method', '')} · {tr(key)}"
            tables.append(ResultTable(title, labels, tuple(map(tuple, rows))))
    return tuple(tables)
