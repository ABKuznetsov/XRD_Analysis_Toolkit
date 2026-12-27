"""Filter by original row number, then render the same selection to CSV or clipboard text."""
import csv
from io import StringIO
from pathlib import Path
from ..cancellation import checkpoint


def matching_rows(rows, query=""):
    term = query.strip().casefold()
    return [i for i, row in enumerate(rows)
            if not term or term in "  ".join(str(v) for v in row if v is not None).casefold()]


def _cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_table(stream, headers, rows, *, indices=None, delimiter=","):
    """Keep row order, quote delimiters and protect spreadsheet cells containing text."""
    if delimiter not in (",", ";", "\t"):
        raise ValueError("Unsupported table delimiter.")
    writer = csv.writer(stream, delimiter=delimiter, lineterminator="\r\n")
    writer.writerow([_cell(v) for v in headers])

    def selected():
        for i in indices:
            if type(i) is not int or not 0 <= i < len(rows):
                raise ValueError("Invalid row index.")
            yield rows[i]

    for n, row in enumerate(rows if indices is None else selected()):
        if n % 2048 == 0:
            checkpoint()
        if len(row) != len(headers):
            raise ValueError("Incorrect column count.")
        writer.writerow([_cell(v) for v in row])


def clipboard_text(headers, rows, indices=None):
    stream = StringIO(newline="")
    write_table(stream, headers, rows, indices=indices, delimiter="\t")
    return stream.getvalue().removesuffix("\r\n")


def export_table(path, headers, rows, *, indices=None, delimiter=","):
    path = Path(path)
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        try:
            write_table(stream, headers, rows, indices=indices, delimiter=delimiter)
        except BaseException:
            stream.close()
            path.unlink(missing_ok=True)
            raise

