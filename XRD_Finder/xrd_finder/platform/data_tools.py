"""Table previews, calibrated data, derived curves and polygon selection."""
from dataclasses import dataclass
from itertools import islice
from math import isfinite, fsum
from pathlib import Path

from .cancellation import checkpoint
from .workspace import _table_rows, dataset


@dataclass(frozen=True)
class Unit:
    dimension: str
    scale: float = 1.
    offset: float = 0.


class UnitRegistry:
    def __init__(self):
        self.units = {"s": Unit("time"), "ms": Unit("time", .001), "min": Unit("time", 60),
                      "m": Unit("length"), "mm": Unit("length", .001), "µm": Unit("length", 1e-6),
                      "nm": Unit("length", 1e-9), "K": Unit("temperature"),
                      "°C": Unit("temperature", 1, 273.15), "%": Unit("ratio", .01), "1": Unit("ratio")}

    def add(self, name, unit):
        if (not name or name in self.units or not unit.dimension or not isfinite(unit.scale)
                or unit.scale <= 0 or not isfinite(unit.offset)):
            raise ValueError("Invalid unit.")
        self.units[name] = unit

    def convert(self, value, source, target, *, uncertainty=False):
        a, b = self.units[source], self.units[target]
        if a.dimension != b.dimension or not isfinite(value):
            raise ValueError("Несовместимые единицы или некорректное значение.")
        return (value*a.scale + (0 if uncertainty else a.offset-b.offset)) / b.scale


@dataclass(frozen=True)
class ImportPlan:
    path: Path
    encoding: str = "utf-8-sig"
    delimiter: str | None = None
    x: int = 0
    channels: tuple[int, ...] = (1,)
    header: bool = True
    x_unit: str = ""
    y_unit: str = ""

    @classmethod
    def from_options(cls, options):
        values = dict(options)
        values["path"] = Path(values["path"])
        values["channels"] = tuple(values.get("channels", (1,)))
        plan = cls(**values)
        indices = plan.x, *plan.channels
        if (plan.encoding not in ("utf-8-sig", "cp1251", "utf-16", "latin-1")
                or plan.delimiter not in (None, ",", ";", "\t", " ", "|")
                or not all(type(i) is int and 0 <= i < 16384 for i in indices)
                or len(set(indices)) != len(indices) or not plan.channels
                or type(plan.header) is not bool
                or not all(isinstance(s, str) and len(s) <= 80 and s.isprintable()
                           for s in (plan.x_unit, plan.y_unit))):
            raise ValueError("Проверьте кодировку, разделитель, колонки и единицы.")
        return plan

    def options(self):
        from dataclasses import asdict
        return dict(asdict(self), path=str(self.path), channels=list(self.channels))

    def rows(self):
        return _table_rows(Path(self.path), self.encoding, self.delimiter)

    def preview(self, limit=12):
        if not 1 <= limit <= 100:
            raise ValueError("Preview limit must be 1–100.")
        return tuple(islice(self.rows(), limit))

    def load(self):
        indices = self.x, *self.channels
        if not self.channels or min(indices) < 0 or len(set(indices)) != len(indices):
            raise ValueError("Выберите разные колонки.")
        rows = self.rows()
        labels = next(rows, (0, []))[1] if self.header else []
        columns = [[] for _ in indices]
        for n, row in rows:
            checkpoint()
            try:
                for column, key in zip(columns, indices):
                    value = float(row[key].replace(",", "."))
                    if not isfinite(value):
                        raise ValueError
                    column.append(value)
            except (ValueError, IndexError):
                raise ValueError(f"Проверьте строку {n}.") from None
        if not columns[0]:
            raise ValueError("Пустая таблица.")
        return [dataset(labels[k] if k < len(labels) and labels[k] else f"Y{k}", columns[0], values,
                        source=Path(self.path).name, column=k, x_unit=self.x_unit, y_unit=self.y_unit)
                for k, values in zip(self.channels, columns[1:])]


def inspect_values(values):
    count = missing = 0
    low = high = None
    for v in values:
        count += 1
        if v is None or not isfinite(v):
            missing += 1
        else:
            low = v if low is None else min(low, v)
            high = v if high is None else max(high, v)
    return dict(count=count, missing=missing, minimum=low, maximum=high)


def integrate(row, first, last):
    from .regions import region_indices
    if "z" in row:
        raise ValueError("Выберите кривую.")
    points = iter(region_indices(row, first, last))
    next(points)
    x, y = row["x"], row["y"]
    return fsum((x[i]-x[i-1])*(y[i]+y[i-1])/2 for i in points)


def polygon_indices(shape, vertices):
    """Integer coordinates denote pixel centers. Edges use a half-open crossing rule."""
    rows, cols = shape
    vertices = tuple(vertices)
    if len(vertices) < 3 or not all(isfinite(x) and isfinite(y) for x, y in vertices):
        raise ValueError("Specify at least three finite vertices.")
    for y in range(rows):
        checkpoint()
        crossings = sorted(a+(y-b)*(c-a)/(d-b) for (a,b),(c,d) in zip(vertices,vertices[1:]+vertices[:1])
                           if (b <= y < d or d <= y < b))
        from math import ceil
        for start, stop in zip(crossings[::2], crossings[1::2]):
            yield from range(y*cols+max(0,ceil(start)), y*cols+min(cols,ceil(stop)))
