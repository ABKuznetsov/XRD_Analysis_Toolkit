"""Non-destructive editing of a single embedded CIF using CRiStMa source spans."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import math
import numpy as np

from xrd_finder.platform import ParameterSpec
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.platform.interface_model.record_editor import RecordEditor
from xrd_finder.platform.plugins.project_storage import current_storage
from xrd_finder import __version__
from .projects import export_copy, reference, selected, unpack_asset

CELL = {"a": "_cell_length_a", "b": "_cell_length_b", "c": "_cell_length_c",
        "alpha": "_cell_angle_alpha", "beta": "_cell_angle_beta", "gamma": "_cell_angle_gamma"}
SITE = {"x": "_atom_site_fract_x", "y": "_atom_site_fract_y", "z": "_atom_site_fract_z",
        "occupancy": "_atom_site_occupancy", "biso": "_atom_site_B_iso_or_equiv", "uiso": "_atom_site_U_iso_or_equiv"}
CELL_EDITOR = RecordEditor((("a", "Cell parameters"),), ("number",), diagram=True)
ATOM_EDITOR = RecordEditor((("x", "Atom site"),), ("number", "site"), diagram=True)
PHASE = ParameterSpec("number", "Phase number", "integer", 1, 1, 9999, 1)
CELL_FIELDS = (PHASE, *(ParameterSpec(k, k + ", Å", "number", 1., 1e-8, 1e6, .001) for k in "abc"),
               *(ParameterSpec(k, label + ", °", "number", 90., 1e-8, 179.999999, .01)
                 for k, label in zip(("alpha", "beta", "gamma"), "αβγ")))
ATOM_FIELDS = (PHASE, ParameterSpec("site", "Site", "integer", 1, 1, 1000000, 1),
               *(ParameterSpec(k, k, "number", 0., -1e4, 1e4, .0001) for k in "xyz"),
               ParameterSpec("occupancy", "Occupancy", "number", 1., 0., 1., .01),
               ParameterSpec("biso", "B iso, Å²", "number", 0., 0., 1e5, .001),
               ParameterSpec("uiso", "U iso, Å²", "number", 0., 0., 1e5, .001))


def records(action, row):
    records = []
    for i, ref in enumerate(row["metadata"].get("references", ()), 1):
        if "lines" in ref:
            continue
        name = f"{i}. {ref['name']}"
        if action == "xrd.size":
            records.append(dict(label=name, values=dict(number=i, **ref.get("size", {}))))
        elif action == "xrd.cell":
            records.append(dict(label=name, values=dict(number=i, **{k: ref["cell"][k] for k in CELL})))
        elif action == "xrd.atom":
            for j, site in enumerate(ref["atoms"], 1):
                fields = {k: "" if site.get(k) is None else site[k] for k in SITE}
                records.append(dict(label=f"{name} · {j}. {site['label']}", values=dict(number=i, site=j, **fields)))
    return records


def phase(row, params):
    refs = row["metadata"].get("references", ())
    if params["number"] > len(refs):
        raise ValueError("Укажите номер из списка выбранных фаз.")
    ref = refs[params["number"] - 1]
    if "lines" in ref:
        raise ValueError("Для этой операции выберите структуру с CIF.")
    return ref


def set_size(state, params):
    ref = phase(selected(state, params), params)
    model = dict(ref.get("size", {}))
    model.update({k: params[k] for k in ("model", "size_nm", "microstrain") if k in params})
    if model.get("model") == "inherit":
        ref.pop("size", None)
        return
    model.setdefault("model", "fixed")
    model.setdefault("size_nm", 100.)
    model.setdefault("microstrain", 0.)
    ref["size"] = model


def render(path, changes, label):
    import cristma
    from cristma.io.cif.document import SourceEdit, replace_scalar
    from cristma.io.cif.writer import write_cif_document
    from xrd_finder.io.cif_loader import _cell_volume, _float_or_none
    from xrd_finder.services.cristma_powder_adapter import CristmaPowderAdapter

    doc = cristma.read(path, format="cif").document
    if len(doc.blocks) != 1:
        raise ValueError("Для редактирования нужен CIF с одной структурой.")
    block = doc.blocks[0]
    if label is None:
        for key, value in changes.items():
            doc = replace_scalar(doc, block.name, CELL[key], str(value))
        values = [changes.get(k, _float_or_none(block.scalar(tag).value)) for k, tag in CELL.items()]
        volume = _cell_volume(*values)
        if not volume or not math.isfinite(volume):
            raise ValueError("Указанные параметры не образуют ячейку.")
        if block.scalar("_cell_volume"):
            doc = replace_scalar(doc, block.name, "_cell_volume", f"{volume:.12g}")
    else:
        matches = [(loop, values) for loop in block.loops_with_tag("_atom_site_label")
                   for values in loop.row_tokens if values[loop.column_index("_atom_site_label")].value == label]
        if len(matches) != 1:
            raise ValueError("В CIF нет однозначной метки этой позиции.")
        loop, values = matches[0]
        edits = []
        for key, value in changes.items():
            col = loop.column_index(SITE[key])
            if col is None:
                raise ValueError(f"В CIF отсутствует столбец {SITE[key]}.")
            span = values[col].span
            edits.append(SourceEdit(span.start.offset, span.end.offset, str(value)))
        doc = replace(doc, edits=tuple(edits))
    text = write_cif_document(doc)
    check = path.with_name("check.cif")
    check.write_text(text, encoding="utf-8")
    crystal, _ = CristmaPowderAdapter._structure_and_setting(check)
    if label is None:
        metric = crystal.cell.metric
        for op in crystal.space_group.operations:
            rotation = np.asarray(op.rotation, dtype=float)
            if not np.allclose(rotation.T @ metric @ rotation, metric, rtol=1e-5, atol=1e-6):
                raise ValueError("Параметры ячейки несовместимы с симметрией этой фазы.")
    return text


def modify(state, params):
    row = selected(state, params)
    ref = phase(row, params)
    label = None
    if "site" in params:
        if params["site"] > len(ref["atoms"]):
            raise ValueError("Нет такой позиции атома.")
        original = ref["atoms"][params["site"] - 1]
        label = original["label"]
    else:
        original = ref["cell"]
    changes = {k: params[k] for k in (SITE if label is not None else CELL)
               if k in params and params[k] != original.get(k)}
    if not changes:
        return
    with TemporaryDirectory() as tmp:
        path = unpack_asset(current_storage(), ref["asset"], Path(tmp) / "original.cif")
        text = incremental("xrd.structure", [__version__, ref["asset"], label, changes],
                           lambda: render(path, changes, label))
        draft = Path(tmp) / "edited.cif"
        draft.write_text(text, encoding="utf-8")
        new = reference(draft, ref["name"])
    if ref.get("symmetry_recovery") and len(new["atoms"]) != len(ref["atoms"]):
        raise ValueError("Правка нарушает симметрию полной ячейки CIF. Проверьте эквивалентные позиции.")
    if any(r["asset"] == new["asset"] for r in row["metadata"]["references"]):
        raise ValueError("Эта структура уже выбрана.")
    if label is not None:
        sites = [s for s in new["atoms"] if s["label"] == label]
        if len(sites) != 1 or any(sites[0].get(k) != v for k, v in changes.items()):
            raise ValueError("CRiStMa не подтвердила изменение выбранной позиции.")
    if "size" in ref:
        new["size"] = ref["size"]
    new.update(color=ref.get("color", ""), display_name=ref.get("display_name", ""),
               local=ref.get("local", False), original=ref.get("original", ref["asset"]))
    row["metadata"]["references"][params["number"] - 1] = new


def save_cif(state, params):
    ref = phase(selected(state, params), params)
    with TemporaryDirectory() as tmp:
        path = unpack_asset(current_storage(), ref["asset"], Path(tmp) / "copy.cif")
        export_copy(path, params, ".cif")


def diagram(action, metadata):
    """Orthographic view of the asymmetric sites. Never draw inferred bonds or additional sites."""
    from itertools import product
    refs = metadata["references"]
    corners = np.array(list(product((0., 1.), repeat=3)))
    palette = {"O":"#cb4141", "Ba":"#247b72", "Si":"#cb7919", "Ge":"#4467bb",
               "Mo":"#7c4c98", "Ca":"#34835b", "Al":"#5f7389"}

    def draw(records, index, values, azimuth):
        selection = records[index]["values"]
        number = selection["number"]
        ref = refs[number-1]
        cell = values if action == "xrd.cell" else ref["cell"]
        try:
            a, b, c, alpha, beta, gamma = (float(cell[k]) for k in CELL)
            ca, cb, cg = np.cos(np.radians([alpha, beta, gamma]))
            metric = np.array([[a*a, a*b*cg, a*c*cb], [a*b*cg, b*b, b*c*ca], [a*c*cb, b*c*ca, c*c]])
            if min(a,b,c) <= 0 or not np.isfinite(metric).all():
                return [], []
            basis = np.linalg.cholesky(metric)
            phi = math.radians(azimuth)
            u, v = math.cos(phi), math.sin(phi)
            screen = basis @ np.array([[u, .5*v], [-v, .5*u], [0., -math.sqrt(.75)]])
            bounds = corners @ screen
            scale = min(390/max(np.ptp(bounds[:,0]),1e-8), 144/max(np.ptp(bounds[:,1]),1e-8))
            def point(coords):
                return tuple(map(float, (np.array(coords)-.5) @ screen * scale + [225,92]))
            edges = [(point(p),point(q)) for j,p in enumerate(corners) for q in corners[:j]
                     if np.count_nonzero(p!=q)==1]
            targets = {rec["values"].get("site"):i for i,rec in enumerate(records)
                       if rec["values"]["number"] == number}
            sites = []
            for j, site in enumerate(ref["atoms"],1):
                active = j == selection.get("site")
                data = values if active else site
                if any(data.get(k) in ("",None) for k in "xyz"):
                    continue
                xyz = [float(data[k]) % 1 for k in "xyz"]
                if np.isfinite(xyz).all():
                    sites.append((*point(xyz),site["label"],palette.get(site["element"],"#586b82"),
                                  targets.get(j),active))
            return edges, sorted(sites,key=lambda site: site[-1])
        except (ValueError,TypeError,np.linalg.LinAlgError,OverflowError):
            return [], []
    return draw
