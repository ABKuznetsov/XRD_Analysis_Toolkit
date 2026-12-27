"""Starter configurations. Each application can omit any action or replace its reader."""
from dataclasses import replace
from math import fsum, sin

from . import Action, Application, ParameterSpec, Workspace, dataset, image_dataset
from .interface_model.parameters import MethodRef
from .workflow.artifacts import GridResult, TableColumn, TableResult
from .workflow.definition import PipelinePort
from .workflow.runtime import Method

PROFILES = ("blank", "spectrum", "time-series", "mapping", "image", "table", "computational", "full")


def summarize(inputs, parameters):
    source = inputs["data"]
    if isinstance(source, GridResult):
        values, unit = source.values, source.unit
    else:
        values, unit = source.series.y, source.series.y_unit
    n = parameters["digits"]
    rows = (("Минимум", min(values)), ("Максимум", max(values)), ("Среднее", fsum(values)/len(values)))
    return {"summary": TableResult((TableColumn("name", "Показатель", "text"),
                                    TableColumn("value", "Значение", "number", unit)),
                                   [(k, round(v, n)) for k, v in rows])}


def summary_method(kind):
    return Method(MethodRef("builtin", "builtin.summary." + kind, "1.0.0", None),
                  (PipelinePort("data", kind),), (PipelinePort("summary", "table"),), summarize,
                  (ParameterSpec("digits", "Знаков после запятой", "integer", 3, 0, 9, 1),),
                  cacheable=True, label="Статистика карты" if kind == "grid" else "Статистика серии",
                  description="Посчитать минимум, максимум и среднее значение.")


def compute(state, params):
    state["results"] = [{"value": params["x"] ** 2, "parameters": params}]


def mask(state, params):
    row = next(item for item in state["series"] if item["id"] == params["selection"])
    if "z" not in row:
        raise ValueError("Выберите изображение.")
    width = row["shape"][1]
    from .workspace import measurement_metadata
    info = measurement_metadata(row)
    info.update(unit="", z_label="Маска")
    binary = [int(value >= params["level"]) for value in row["z"]]
    state["series"].append(image_dataset("Маска", [binary[i:i+width] for i in range(0, len(binary), width)],
                                         parent=row["id"], level=params["level"], **info))


def example(profile):
    def load(state, params):
        if profile in ("image", "mapping"):
            rows = [[sin(i/6) * sin(j/5) for i in range(48)] for j in range(30)]
            state["series"].append(image_dataset("Поле", rows))
        elif profile == "table":
            state["series"].append(dataset("Измерения", [1, 2, 3], [4, 9, 16]))
        else:
            x = [i/10 for i in range(180)]
            count = 4 if profile == "time-series" else 2
            for i in range(count):
                state["series"].append(dataset(f"Канал {i+1}", x, [sin(t+i/3) for t in x],
                                                x_unit="s" if profile == "time-series" else ""))
    return load


def application(profile, *, app_id, title, suffix, storage=None, version="0.1.0"):
    if profile not in PROFILES:
        raise ValueError("Unknown starter profile.")
    props = dict(app_id=app_id, title=title, suffix=suffix, storage=storage, version=version)
    if profile == "blank":
        return Application(**props)
    if profile == "computational":
        return Application(**props, actions=(Action("model.run", "Вычислить", compute,
                           (ParameterSpec("x", "Аргумент", "number", 2., -1e8, 1e8, .1),),
                           "Квадрат аргумента", preview=True, reveal="results"),))
    from .workspace import create_app
    base = create_app()
    actions = tuple(replace(a, handler=example(profile)) if a.id == "data.demo" and profile != "full"
                    else a for a in base.actions)
    if profile in ("image", "full"):
        actions += (Action("image.mask", "Создать маску", mask,
                           (ParameterSpec("level", "Порог", "number", 0., -1e9, 1e9, .1),),
                           selected=True, batch=True, preview=True, input_kind="grid"),)
    kinds = ("series", "grid") if profile == "full" else ("grid",) if profile in ("image", "mapping") else ("series",)
    names = {"time-series": ("Каналы", "Время"), "mapping": ("Карты", "Столбец"),
             "image": ("Изображения", "Столбец"), "table": ("Таблицы", "Строка"),
             "spectrum": ("Кривые", "X")}
    tree, x_label = names.get(profile, ("Наборы данных", "X"))
    return replace(base, **props, workspace=Workspace(tree_title=tree, x_label=x_label,
                   y_label="Строка" if profile in ("mapping", "image") else "Y"),
                   actions=actions, methods=tuple(map(summary_method, kinds)))
