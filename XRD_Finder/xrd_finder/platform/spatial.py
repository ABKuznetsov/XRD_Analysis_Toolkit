"""Spatial selections in row-major images. Integer coordinates denote cell centers."""
from math import ceil, floor, fsum, hypot, isfinite

from .cancellation import checkpoint
from .interface_model.map_view import drag_box


def calibration(row):
    meta = row.get("metadata", {})
    dx, dy = meta.get("pixel_size", (1, 1))
    unit = meta.get("space_unit", "px")
    if (not all(type(v) in (float, int) and isfinite(v) and v > 0 for v in (dx, dy))
            or not isinstance(unit, str) or not unit):
        raise ValueError("Проверьте размер пикселя и единицы расстояния.")
    return dx, dy, unit


def _points(row, first, last):
    if "z" not in row:
        raise ValueError("Выберите карту.")
    height, width = row["shape"]
    if any(type(i) is not int or not 0 <= i < height*width for i in (first, last)):
        raise ValueError("Точка вне карты.")
    return (first % width, first // width), (last % width, last // width)


def crop_layers(layers, first, last):
    """Use one selection for registered layers on an identical pixel grid."""
    from .workspace import image_dataset, measurement_metadata
    layers = tuple(layers)
    if not layers:
        return []
    ref = layers[0]
    left, top, right, bottom = drag_box(*_points(ref, first, last))
    pitch = calibration(ref)
    origin = tuple(ref.get("metadata", {}).get("pixel_origin", (0, 0)))
    width = ref["shape"][1]
    result = []
    for layer in layers:
        meta = layer.get("metadata", {})
        if ("z" not in layer or ref["shape"] != layer["shape"] or calibration(layer) != pitch
                or tuple(meta.get("pixel_origin", (0, 0))) != origin):
            raise ValueError("Для общего фрагмента нужны совмещённые слои с одной сеткой.")
        rows = []
        for y in range(top, bottom):
            checkpoint()
            rows.append(layer["z"][y*width+left:y*width+right])
        info = measurement_metadata(layer)
        info.pop("pixel_origin", None)
        result.append(image_dataset(layer["name"] + " · фрагмент", rows, **info, parent=layer["id"],
                                    pixel_origin=[origin[0]+left, origin[1]+top], box=[left, top, right, bottom]))
    return result


def line_profile(row, first, last, *, width=1):
    """Sample a strip perpendicular to the segment in pixel space, averaging in-bounds values."""
    from .workspace import dataset
    (x0, y0), (x1, y1) = _points(row, first, last)
    if first == last or type(width) is not int or not 1 <= width <= 101 or not width % 2:
        raise ValueError("Выберите две разные точки и нечётную ширину от 1 до 101.")
    h, w = row["shape"]
    dx, dy, unit = calibration(row)
    u, v = x1-x0, y1-y0
    length = hypot(u, v)
    distance = hypot(dx*u, dy*v)
    z = row["z"]

    def interpolate(x, y):
        col, line = floor(x), floor(y)
        a, b = x-col, y-line
        offset = line*w + col
        next_col = int(col+1 < w)
        next_line = w if line+1 < h else 0
        def value(i):
            return z[i]*(1-a) + z[i+next_col]*a
        return value(offset)*(1-b) + value(offset+next_line)*b

    n = ceil(length)
    half = width // 2
    values = []
    for i in range(n+1):
        checkpoint()
        x, y = x0+u*i/n, y0+v*i/n
        samples = []
        for j in range(-half, half+1):
            px, py = x-j*v/length, y+j*u/length
            if 0 <= px <= w-1 and 0 <= py <= h-1:
                samples.append(interpolate(px, py))
        values.append(fsum(samples)/len(samples))
    return dataset(row["name"] + " · профиль", (i/n*distance for i in range(n+1)), values,
                   parent=row["id"], first=first, end_index=last, width=width, x_label="Расстояние",
                   y_label=row.get("metadata", {}).get("z_label", "Значение"), x_unit=unit,
                   y_unit=row.get("metadata", {}).get("unit", ""))
