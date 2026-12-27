"""Reusable numeric workspace. The project owns series, the session owns selection."""
from dataclasses import dataclass
import csv
from itertools import islice, chain
from math import cos, isfinite, sin
from pathlib import Path
from uuid import uuid4

from .application import Action, Application
from .interface_model.plot_controls import PlotControls
from .cancellation import checkpoint, report_task_progress
from .interface_model.parameters import DirectoryParameter, TableParameter, ParameterSpec
from .io.scientific_folder_import import collect_scientific_folder_groups, unique_series_name
from .io.xy_table import detect_delimiter
from .regions import region_actions
from .core.document_history import Vector

TABLE_EXTENSIONS = ("csv", "tsv", "txt", "xy", "dat", "asc", "xlsx")


@dataclass(frozen=True)
class Workspace:
    """Describe two coordinate columns, with optional custom labels and units."""
    x_label: str = "X"
    y_label: str = "Y"
    tree_title: str = "Наборы данных"
    table_title: str = "Точки"
    section: str = "series"
    sizes: tuple[int, int, int] = (210, 760, 300)
    center_sizes: tuple[int, int] = (500, 230)
    inspector_title: str = "Параметры"
    plot_controls: PlotControls | None = None


def column_labels(spec, row):
    """Use one set of measurement labels in the chart, table and exported columns."""
    meta = row.get("metadata", {})
    def label(key, fallback, unit_key):
        name = str(meta.get(key) or fallback)
        unit = meta.get(unit_key)
        return f"{name} ({unit})" if unit else name
    names = [label("x_label", spec.x_label, "x_unit"), label("y_label", spec.y_label, "y_unit")]
    if "z" in row:
        names.append(label("z_label", "Значение", "unit"))
    return names


def measurement_metadata(row):
    fields = ("x_label", "y_label", "z_label", "x_unit", "y_unit", "unit",
              "pixel_origin", "pixel_size", "space_unit", "group")
    return {k: v for k, v in row.get("metadata", {}).items() if k in fields}


def dataset(name, x, y, **metadata):
    return {"id": uuid4().hex, "name": name, "x": list(x), "y": list(y), "metadata": metadata}


def image_dataset(name, matrix, **metadata):
    """Row-major image with a value at each integer (column, row) position."""
    rows, cols = len(matrix), len(matrix[0]) if matrix else 0
    if not cols or any(len(row) != cols for row in matrix):
        raise ValueError("Нужна прямоугольная матрица.")
    item = dataset(name, list(range(cols)) * rows, (r for r in range(rows) for _ in range(cols)), **metadata)
    item.update(shape=[rows, cols], z=[value for row in matrix for value in row])
    return item


def validate_series(items, *, previous=()):
    trusted = {row["id"]: row for row in previous}
    if not isinstance(items, list):
        raise ValueError("Ожидается список наборов данных.")
    ids = set()
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
                or item["id"] in ids or not isinstance(item.get("name"), str) or not item["name"].strip()
                or not isinstance(item.get("metadata", {}), dict)):
            raise ValueError("У набора должны быть имя и уникальный идентификатор.")
        ids.add(item["id"])
        x, y = item.get("x"), item.get("y")
        if not isinstance(x, (list, Vector)) or not isinstance(y, (list, Vector)) or not x or len(x) != len(y):
            raise ValueError("Столбцы X и Y должны иметь одинаковую ненулевую длину.")
        old = trusted.get(item["id"], {})
        same = {key for key in ("x", "y", "z") if isinstance(item.get(key), Vector)
                and item[key].unchanged_from(old.get(key))}
        axes = ["x", "y"]
        if "z" in item or "shape" in item:
            shape, z = item.get("shape"), item.get("z")
            if (not isinstance(shape, list) or len(shape) != 2 or not all(type(v) is int and v > 0 for v in shape)
                    or not isinstance(z, (list, Vector)) or len(z) != len(x) or shape[0] * shape[1] != len(z)
                    or (not ({"x", "y"} <= same and shape == old.get("shape"))
                        and any(xx != i % shape[1] or yy != i // shape[1]
                                for i, (xx, yy) in enumerate(zip(x, y))))):
                raise ValueError("Неверные размеры или координаты карты.")
            axes.append("z")
        for key in axes:
            if key not in same and not all(type(v) in (float, int) and isfinite(v) for v in item[key]):
                raise ValueError("Нужны конечные числовые координаты.")


def _table_rows(path, encoding="utf-8-sig", delimiter=None):
    if path.suffix.casefold() == ".xlsx":
        from .io.workbook import worksheet_rows
        yield from worksheet_rows(path)
        return
    with path.open(encoding=encoding, newline="") as stream:
        lines = ((n, line) for n, line in enumerate(stream, 1)
                 if line.strip() and not line.lstrip().startswith(("#", "//", "$$")))
        sample = list(islice(lines, 64))
        if delimiter is None:
            delimiter = detect_delimiter([line.rstrip("\r\n") for _, line in sample])
        for n, line in chain(sample, lines):
            if line.strip(' "\r\n').lower() in ("sep=,", "sep=;", "sep=\t"):
                continue
            row = next(csv.reader([line], delimiter=delimiter, strict=True)) if delimiter else line.split()
            yield n, row


def import_table(path, *, progress=True):
    """Preserve row order and duplicate coordinates across all numeric columns."""
    path = Path(path)
    header, columns = None, []
    for n, row in _table_rows(path):
        if n % 1000 == 0:
            checkpoint()
            if progress:
                report_task_progress(n, None, f"Прочитано строк · {n}")
        if len(row) < 2 or (columns and len(columns) != len(row)):
            raise ValueError(f"Проверьте число столбцов в строке {n}.")
        if not columns:
            columns = [[] for _ in row]
        try:
            values = [float(cell.strip().replace(",", ".")) for cell in row]
        except ValueError:
            if header is not None or columns[0] or not any(cell.strip() for cell in row):
                raise ValueError(f"Ожидается число в строке {n}.") from None
            try:
                float(row[0].strip().replace(",", "."))
            except ValueError:
                header = row
                continue
            raise ValueError(f"Пропущено или некорректно число в строке {n}.") from None
        for col, value in zip(columns, values, strict=True):
            col.append(value)
    if not columns or not columns[0]:
        raise ValueError("В таблице нет числовых строк.")
    result = []
    for i, column in enumerate(columns[1:], 1):
        name = header[i].strip() if header else ""
        name = name or (path.stem if len(columns) == 2 else f"{path.stem} · {i}")
        result.append(dataset(name, columns[0], column, source=path.name))
    validate_series(result)
    return result


def demo(state, params):
    state["series"].append(image_dataset("Карта", [
        [round(sin(i / 5) * cos(j / 4), 4) for i in range(48)] for j in range(28)
    ], source="Пример"))
    x = [i / 10 for i in range(121)]
    for name, func in (("Серия A", sin), ("Серия B", cos)):
        state["series"].append(dataset(name, x, (round(func(v), 6) for v in x), source="Пример"))


def load_table(state, params):
    from .data_tools import ImportPlan
    path = params["path"]
    state["series"].extend(ImportPlan.from_options(path).load() if isinstance(path, dict) else import_table(path))


def import_folder(directory, *, reader=import_table, extensions=TABLE_EXTENSIONS, existing=()):
    """Group files by first-level folder and stage the entire batch before publication."""
    root = Path(directory)
    groups = collect_scientific_folder_groups(root, extensions)
    total = sum(len(group.paths) for group in groups)
    if not total:
        raise ValueError("В папке нет поддерживаемых файлов.")
    occupied = list(existing)
    staged = []
    completed = 0
    for group in groups:
        for path in group.paths:
            checkpoint()
            relative = path.relative_to(root).as_posix()
            try:
                items = reader(path, progress=False) if reader is import_table else reader(path)
                for item in items:
                    item["name"] = unique_series_name(item["name"], occupied)
                    occupied.append(item["name"])
                    item.setdefault("metadata", {}).update(group=group.name, relative_path=relative)
                    staged.append(item)
            except (OSError, ValueError, csv.Error) as exc:
                raise ValueError(f"{relative} · {exc}") from exc
            completed += 1
            report_task_progress(completed, total, relative)
    validate_series(staged)
    return staged


def load_folder(state, params):
    state["series"].extend(import_folder(params["directory"], existing=[r["name"] for r in state["series"]]))


def transform(state, params):
    original = next(row for row in state["series"] if row["id"] == params["selection"])
    info = measurement_metadata(original)
    if "z" in original:
        rows, cols = original["shape"]
        values = [v * params["factor"] + params["offset"] for v in original["z"]]
        state["series"].append(image_dataset(original["name"] + " · копия",
                               [values[i:i+cols] for i in range(0, rows*cols, cols)], parent=original["id"],
                               factor=params["factor"], offset=params["offset"], **info))
        return
    y = [v * params["factor"] + params["offset"] for v in original["y"]]
    state["series"].append(dataset(original["name"] + " · копия", original["x"], y,
                                   parent=original["id"], factor=params["factor"], offset=params["offset"], **info))


def create_app():
    from .profiles import summary_method
    return Application(
        methods=(summary_method("series"), summary_method("grid")),
        workspace=Workspace(), initial=lambda: {"series": []},
        actions=(
            Action("data.import", "Импорт таблицы", load_table,
                   (TableParameter("path", "Открыть таблицу", TABLE_EXTENSIONS),),
                   "Первый столбец задаёт X, остальные содержат значения Y.", placement="import"),
            Action("data.folder", "Импорт папки", load_folder,
                   (DirectoryParameter("directory", "Папка с таблицами"),),
                   "Прочитать таблицы из папки и подпапок одним действием.", placement="import"),
            Action("data.demo", "Открыть пример", demo, description="Добавить две серии и карту.",
                   placement="example"),
            Action("data.transform", "Создать копию", transform, (
                ParameterSpec("factor", "Множитель", "number", 1., -1e9, 1e9, 0.1),
                ParameterSpec("offset", "Смещение", "number", 0., -1e9, 1e9, 0.1)),
                "Умножить значения и прибавить смещение. Исходный набор сохранится.",
                selected=True, batch=True, preview=True),
            *region_actions(),
        ),
    )
