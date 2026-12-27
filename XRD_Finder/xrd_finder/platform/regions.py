"""Two-point selections work on either a sequence or a row-major rectangular grid."""
from math import fsum

from .application import Action
from .cancellation import checkpoint
from .interface_model.map_view import drag_box


def region_indices(row, first, last):
    if any(type(i) is not int or not 0 <= i < len(row["x"]) for i in (first, last)):
        raise ValueError("Границы области выходят за пределы данных.")
    if "shape" not in row:
        yield from range(min(first, last), max(first, last) + 1)
        return
    width = row["shape"][1]
    left, top, right, bottom = drag_box((first % width, first // width), (last % width, last // width))
    for y in range(top, bottom):
        checkpoint()
        yield from range(y * width + left, y * width + right)


def measure_region(row, first, last):
    values = row["z"] if "z" in row else row["y"]
    low = high = None
    count = 0

    def samples():
        nonlocal low, high, count
        for index in region_indices(row, first, last):
            if count % 4096 == 0:
                checkpoint()
            v = values[index]
            low = v if low is None else min(low, v)
            high = v if high is None else max(high, v)
            count += 1
            yield v

    total = fsum(samples())
    result = dict(source=row["id"], name=row["name"], first=first, last=last,
                count=count, minimum=low, maximum=high, mean=total/count)
    if "z" not in row:
        from .data_tools import integrate
        result["integral"] = integrate(row, first, last)
    return result


def region_actions(section="series"):
    from .interface_model.parameters import ParameterSpec, TextParameter
    from .intervals import Exclusion, valid_runs
    from .spatial import crop_layers, line_profile
    from .workspace import dataset, measurement_metadata

    def start(state, args):
        state["region_start"] = {"source": args["selection"], "point": args["point"]}

    def needs_anchor(state):
        return "" if "region_start" in state else "Укажите начало области."

    def endpoints(state, args):
        anchor = state["region_start"]
        if args["selection"] != anchor["source"]:
            raise ValueError("Выберите исходный набор или укажите новое начало области.")
        item = next(row for row in state[section] if row["id"] == args["selection"])
        del state["region_start"]
        return item, anchor["point"], args["point"]

    def finish(state, args):
        state.setdefault("regions", []).append(measure_region(*endpoints(state, args)))

    def fragment(item, start, stop):
        return dataset(f"{item['name']} · {start+1}–{stop}", item["x"][start:stop], item["y"][start:stop],
                       parent=item["id"], first=start, last=stop-1,
                       **measurement_metadata(item))

    def crop(state, args):
        item, first, last = endpoints(state, args)
        if "z" in item:
            state[section].extend(crop_layers((item,), first, last))
        else:
            state[section].append(fragment(item, min(first, last), max(first, last)+1))
        state[section][-1]["metadata"]["end_index"] = last

    def split(state, args):
        item, first, last = endpoints(state, args)
        mask = Exclusion(min(first, last), max(first, last))
        parts = [fragment(item, lo, hi) for lo, hi in valid_runs(0, len(item["x"]), (mask,), item["id"])]
        if not parts:
            raise ValueError("Исключение охватывает весь набор.")
        for part in parts:
            part["metadata"]["end_index"] = last
        state[section].extend(parts)

    def profile(state, args):
        state[section].append(line_profile(*endpoints(state, args), width=args["width"]))

    def note(state, args):
        from uuid import uuid4
        item = next(r for r in state[section] if r["id"] == args["selection"])
        i = args["point"]
        values = {k: item[k][i] for k in ("x", "y", "z") if k in item}
        state.setdefault("notes", []).append(dict(id=uuid4().hex, source=item["id"], name=item["name"],
                                                  index=i, values=values, text=args["text"]))

    return (
        Action("region.start", "Начало области", start, point=True,
               description="Выберите первую точку интервала, профиля или прямоугольника."),
        Action("region.finish", "Измерить область", finish, point=True, reveal="regions",
               unavailable=needs_anchor, description="Выберите вторую точку для расчёта статистики."),
        Action("region.crop", "Сохранить фрагмент", crop, point=True, preview=True, unavailable=needs_anchor,
               description="Создать отдельный набор между началом области и текущей точкой."),
        Action("region.profile", "Профиль по линии", profile,
               (ParameterSpec("width", "Ширина полосы, пикс.", "integer", 1, 1, 101, 2, odd_only=True),),
               point=True, preview=True, unavailable=needs_anchor, input_kind="grid",
               description="Провести линию от начала области до текущей ячейки и усреднить значения поперёк неё."),
        Action("region.exclude", "Исключить интервал", split, point=True, unavailable=needs_anchor, input_kind="series",
               description="Сохранить участки до и после интервала как отдельные кривые. Исходник останется в проекте."),
        Action("point.note", "Добавить заметку", note, (TextParameter("text", "Комментарий"),),
               point=True, reveal="notes", description="Привязать комментарий к текущей точке или ячейке."),
    )
