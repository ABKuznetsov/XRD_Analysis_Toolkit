"""Lossless XPFF attachments and editable Sci Platform measurements."""
from hashlib import sha256
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from xrd_finder.platform import dataset
from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.plugins.project_storage import BLOCK_BYTES, current_storage
from xrd_finder.platform.workspace import import_folder
from xrd_finder.io.xy_loader import load_xy

EXTENSIONS = ("xy", "xye", "txt", "dat", "csv", "tsv", "asc")
EXAMPLE = Path(__file__).resolve().parents[1] / "examples/XRD_Phase_Finder_example.xpff"


def selected(state, params):
    if params.get("selection") is None and not state["series"]:
        from .reference_view import context
        return state.setdefault("reference_view", context(state))
    return next(row for row in state["series"] if row["id"] == params["selection"])


def reorder(state, params):
    rows = state["series"]
    direction = params["direction"]
    target = params.get("target")
    series = params.get("series")
    if series:
        names = list(dict.fromkeys([*state.get("series_names", ()),
                                   *(r["metadata"]["group"] for r in rows if r["metadata"].get("group"))]))
        if series not in names:
            raise ValueError("Unknown series.")
        if direction in ("before", "after"):
            if target == series:
                return
            names.remove(series)
            names.insert(names.index(target) + (direction == "after"), series)
        else:
            pos = names.index(series)
            dest = pos + (-1 if direction == "up" else 1)
            if not 0 <= dest < len(names):
                return
            names[pos], names[dest] = names[dest], names[pos]
        state["series_names"] = names
        order = {name: i for i, name in enumerate(names)}
        rows.sort(key=lambda r: order.get(r["metadata"].get("group"), len(names)))
        return
    active = selected(state, params)
    if direction in ("before", "after"):
        dest = next((r for r in rows if r["id"] == target), None)
        if dest is None:
            raise ValueError("Unknown pattern.")
        if active is not dest:
            rows.remove(active)
            active["metadata"]["group"] = dest["metadata"].get("group", "")
            rows.insert(rows.index(dest) + (direction == "after"), active)
        return
    group = active["metadata"].get("group")
    indices = [i for i, r in enumerate(rows) if r["metadata"].get("group") == group]
    source = next(i for i in indices if rows[i] is active)
    k = indices.index(source) + (-1 if params["direction"] == "up" else 1)
    if 0 <= k < len(indices):
        target = indices[k]
        rows[source], rows[target] = rows[target], rows[source]


def scan(name, data, **metadata):
    from .signal_quality import scan_quality
    if not metadata.get("peak_list") and metadata.get("active", True):
        metadata["quality"] = scan_quality(data[:, 1])
    return dataset(name, data[:, 0].tolist(), data[:, 1].tolist(),
                   x_label="2θ", x_unit="°", y_label="Интенсивность", **metadata)


def read_file(path):
    path = Path(path)
    return [scan(path.stem, load_xy(path), source=path.name)]


def import_scan(state, params):
    add_scans(state, read_file(params["path"]), params)


def add_scans(state, rows, params):
    from .instruments import edit_profile
    for row in rows:
        state["series"].append(row)
        if params.get("target", "Cu") != "Cu" or params.get("spectrum", "Kα₁ + Kα₂") != "Kα₁ + Kα₂":
            edit_profile(state, dict(selection=row["id"], target=params["target"], mode=params["spectrum"]))


def import_scans(state, params):
    add_scans(state, import_folder(params["directory"], reader=read_file,
                           extensions=EXTENSIONS, existing=[r["name"] for r in state["series"]]), params)


def attach(path, kind):
    store = current_storage()
    with Path(path).open("rb") as stream:
        digest = sha256()
        while block := stream.read(BLOCK_BYTES):
            checkpoint()
            digest.update(block)
        name = f"{digest.hexdigest()}.{kind}"
        if name not in {a.name for a in store.list()}:
            stream.seek(0)
            info = store.put(name, iter(lambda: stream.read(BLOCK_BYTES), b""),
                             format_id="xrd." + kind, schema_version=1)
            if info.sha256 != digest.hexdigest():
                raise ValueError("Файл изменился во время импорта.")
    return name


def unpack_asset(store, name, path):
    info = next((a for a in store.list() if a.name == name), None)
    if not info:
        raise ValueError("В проекте отсутствует вложение Finder.")
    digest = sha256()
    with path.open("xb") as stream:
        for offset in range(0, info.size, BLOCK_BYTES):
            checkpoint()
            block = store.read(name, offset, min(BLOCK_BYTES, info.size - offset))
            stream.write(block)
            digest.update(block)
    if digest.hexdigest() != info.sha256:
        raise ValueError("Повреждено вложение Finder.")
    return path


def load_embedded(path):
    # The legacy reader also accepts loose projects. Only follow archive members
    # here, never a local path included in a third-party project manifest.
    from xrd_finder.io.project_io import _load_portable_project
    return _load_portable_project(path, extraction_root=path.parent / "extracted", embedded_only=True)


def reference(path, label="", card=None, *, parsed=None):
    from dataclasses import asdict
    from xrd_finder.io.cif_loader import create_phase_from_cif
    # The same embedded CIF may appear in every scan. Only the parser output
    # and content id are shared. Build fresh editable atom and cell data below.
    if parsed is not None and path in parsed:
        phase, structure, asset = parsed[path]
    else:
        phase, structure = create_phase_from_cif(path)
        asset = attach(path, "cif")
        if parsed is not None:
            parsed[path] = phase, structure, asset
    card = card or {}
    return dict(asset=asset, name=label or phase.formula or phase.name or Path(path).stem,
                formula=phase.formula, group=phase.space_group, cell=asdict(structure.cell),
                **({"symmetry_recovery": deepcopy(structure.metadata["symmetry_recovery"])}
                   if structure.metadata.get("symmetry_recovery") else {}),
                atoms=[asdict(a) for a in structure.atoms], source=card.get("Source") or "USER",
                entry=card.get("Entry") or asset.split(".")[0], iic=card.get("I/Ic", ""),
                color=card.get("_Color", ""), display_name=card.get("_DisplayName", ""), local=bool(card.get("_LocalAppearance")))


CARD_FIELDS = ("Source", "Entry", "Formula", "Phase", "Sp. gr.", "Match (%)", "Gain (%)", "I/Ic")


def card_values(card):
    return [str(card[k]) if card.get(k) is not None else "" for k in CARD_FIELDS]


def import_project(state, params):
    from .merge import merge_xpff
    merge_xpff(state, Path(params["path"]))


def import_legacy(state, params):
    path = Path(params["path"])
    asset = attach(path, "xpff")
    with TemporaryDirectory() as tmp:
        project = load_embedded(unpack_asset(current_storage(), asset, Path(tmp) / "copy.xpff"))
        import_patterns(state, project, asset, path.name)


def import_patterns(state, project, asset, source):
    from xrd_finder.io.analysis_summary import legacy_summary_index
    from xrd_finder.services.observed_patterns import observed_pattern_data
    import numpy as np
    state.setdefault("archives", []).append(asset)
    finder = project.finder_state
    legacy = legacy_summary_index(project)
    if legacy:
        state.setdefault("legacy_summaries", {})[asset] = legacy
    from .phases import import_project_phases
    import_project_phases(state, project, asset)
    for group in project.series:
        if group.name not in state.setdefault("series_names", []):
            state["series_names"].append(group.name)
        ids = state.setdefault("series_ids", {})
        if group.name not in ids:
            from uuid import uuid4
            ids[group.name] = group.id if group.id and group.id not in ids.values() else "series_" + uuid4().hex
        if group.notes:
            state.setdefault("series_notes", {}).setdefault(ids[group.name], group.notes)

    cards = [card_values(c) for c in finder.candidate_rows]
    scored = any(r[5] or r[6] for r in cards)
    if cards:
        # 1.7.8 saves a single candidate table for the active pattern.
        # The card catalog can be shared across scans, its scores cannot.
        state.setdefault("catalogs", {})[asset] = unscored(cards) if scored else cards
        labels = {r[0] + ":" + r[1]: str(c.get("Labels") or c.get("Label"))
                  for r, c in zip(cards, finder.candidate_rows) if c.get("Labels") or c.get("Label")}
        if labels:
            state.setdefault("catalog_labels", {})[asset] = labels
    available = {key: attach(path, "cif") for key, path in finder.candidate_cif_paths.items()
                 if path and Path(path).is_file()}
    state.setdefault("structures", {})[asset] = available
    order = {k:i for i,k in enumerate(finder.pattern_display_order_ids)}
    parsed = {}
    for pattern in sorted(project.patterns, key=lambda p: order.get(p.id, len(order))):
        checkpoint()
        manual = pattern.input_kind == "peak_list"
        data = np.asarray(pattern.peak_points, dtype=float) if manual else observed_pattern_data(pattern)
        if data is None or data.ndim != 2 or not len(data) or data.shape[1] < 2:
            raise ValueError(f"Нет данных для {pattern.name}.")
        if not manual and pattern.crop_ranges:
            ranges = []
            for item in pattern.crop_ranges:
                try:
                    lo, hi = map(float, item[:2])
                except (TypeError, ValueError):
                    continue
                if np.isfinite(lo) and np.isfinite(hi) and lo < hi:
                    ranges.append((lo, hi))
            if ranges:
                mask = np.zeros(len(data), dtype=bool)
                for lo, hi in ranges:
                    mask |= (data[:, 0] >= lo) & (data[:, 0] <= hi)
                data = data[mask]
                if len(data) < 2:
                    raise ValueError(f"Недостаточно точек в диапазоне {pattern.name}.")
        profile = finder.profile_states.get(pattern.id, {})
        candidates = profile.get("candidates", [])
        if not candidates and pattern.id == finder.current_object_id:
            candidates = finder.match_candidates
        refs = {}
        for candidate in candidates:
            key = f"{candidate.get('Source')}:{candidate.get('Entry')}"
            cif = finder.candidate_cif_paths.get(key)
            if cif:
                ref = reference(cif, candidate.get("Phase") or candidate.get("Formula") or key, candidate, parsed=parsed)
                refs[ref["asset"]] = ref
            elif candidate.get("Source") == "PDF2" and candidate.get("Entry"):
                from .powder import unresolved_card
                ref = unresolved_card(candidate)
                refs[ref["asset"]] = ref
        for phase in project.phases:
            if phase.source_path and phase.id in pattern.linked_phase_ids:
                ref = reference(phase.source_path, phase.name, parsed=parsed)
                refs.setdefault(ref["asset"], ref)
        series = project.series_for_object("pattern", pattern.id)
        group = series.name if series else project.name
        state["series"].append(scan(pattern.name, data, source=source, group=group, initial_group=group,
            xpff=asset, pattern_id=pattern.id, instrument=pattern.instrument_profile,
            angle_calibration_deg=pattern.angle_calibration_deg, active=pattern.id == finder.current_object_id, snapshot=profile.get("result_snapshot", {}),
            notes=pattern.notes, sample=pattern.metadata.get("sample_id", ""),
            sample_datetime=pattern.metadata.get("sample_datetime") or "",
            checked=pattern.id in finder.checked_pattern_ids,
            reference_kind=("all" if finder.structural_data_checked == finder.reference_patterns_checked else
                            "CIF" if finder.structural_data_checked else "profile"),
            filters=finder.element_states, query=finder.search_text,
            material=("Все" if finder.inorganics_checked == finder.organics_checked else
                      "Органика" if finder.organics_checked else "Неорганика"),
            references=list(refs.values()), initial_refs=list(refs), peak_list=manual,
            cropped=bool(pattern.crop_ranges), processed=bool(pattern.processed_points),
            corrected=bool(pattern.processed_points and pattern.processed_background_removed)))
        if scored and pattern.id == finder.current_object_id:
            state.setdefault("candidates", {})[state["series"][-1]["id"]] = cards
        if not manual:
            from .alignment import import_display
            import_display(state["series"][-1]["metadata"], profile)
        if not manual and refs:
            from .phase_markers import pending_preview, saved_annotations
            marks = saved_annotations(profile, list(refs.values()), data, bool(pattern.processed_points))
            if marks:
                state["series"][-1]["metadata"]["saved_annotations"] = marks
            elif profile.get("result_snapshot"):
                # An empty dict also records that we checked this legacy source.
                state["series"][-1]["metadata"]["marker_preview"] = pending_preview(
                    profile, list(refs.values()), data, bool(pattern.processed_points))


def unscored(cards):
    return [[*row[:5], "", "", *row[7:]] for row in cards]


def example(state, params):
    import_project(state, {"path": EXAMPLE})


def add_cif(state, params):
    ref = reference(Path(params["path"]), card=params.get("card"))
    refs = selected(state, params)["metadata"].setdefault("references", [])
    if not any(r["asset"] == ref["asset"] for r in refs):
        refs.append(ref)


def appearance(state, params):
    import re
    refs = selected(state, params)["metadata"].get("references", ())
    if not 1 <= params["number"] <= len(refs):
        raise ValueError("Select a phase.")
    source = refs[params["number"]-1]
    field = "color" if "color" in params else "display_name"
    value = params[field].strip()
    if field == "color" and not re.fullmatch("#[a-fA-F0-9]{6}", value):
        raise ValueError("Expected #RRGGBB.")
    if not value:
        raise ValueError("Enter a phase name.")
    for row in state["series"] or [selected(state, params)]:
        for ref in row["metadata"].get("references", []):
            if ref is source or (not source.get("local") and not ref.get("local")
                    and (ref["source"],ref["entry"],ref["asset"]) == (source["source"],source["entry"],source["asset"])):
                ref[field] = value


def clear_cif(state, params):
    selected(state, params)["metadata"]["references"] = []


def set_instrument(state, params):
    from xrd_finder.instrument.profile_io import load_instrument_profile
    from .instruments import apply_profile
    apply_profile(selected(state, params), load_instrument_profile(params["path"]))


def remove_cif(state, params):
    refs = selected(state, params)["metadata"].get("references", [])
    if not 1 <= params["number"] <= len(refs):
        raise ValueError("Укажите номер из списка выбранных фаз.")
    refs.pop(params["number"] - 1)


def metadata(state, params):
    from datetime import datetime
    stamp = params.get("sample_datetime")
    if stamp:
        try:
            if len(stamp) < 16 or stamp[10] not in "T ":
                raise ValueError
            datetime.fromisoformat(stamp)
        except ValueError:
            raise ValueError("Enter a date and time such as 2026-12-01T14:30.") from None
    selected(state, params)["metadata"].update({k: params[k] for k in ("sample", "sample_datetime", "notes") if k in params})


def change_peak(state, params):
    row = selected(state, params) if params.get("selection") else None
    if row is None or not row["metadata"].get("peak_list"):
        from .analysis import instrument
        import numpy as np
        profile = {"instrument": instrument(row).to_dict()} if row else {}
        state["series"].append(scan("Manual peaks", np.array([[round(params["angle"], 4),
            round(params["intensity"], 2)]]), peak_list=True, **profile))
        return
    points = list(zip(row["x"], row["y"], strict=True))
    if "peak" in params:
        index = params["peak"] - 1
        if not 0 <= index < len(points):
            raise ValueError("Select a peak from the list.")
        if not {"angle", "intensity"}.intersection(params):
            return
        old_angle, old_height = points.pop(index)
    angle = round(params["angle"], 4) if "angle" in params else old_angle
    height = round(params["intensity"], 2) if "intensity" in params else old_height
    points = [(a, h) for a, h in points if a != angle]
    points.append((angle, height))
    _replace_peaks(state, row, sorted(points))


def delete_peak(state, params):
    row = selected(state, params)
    points = list(zip(row["x"], row["y"], strict=True))
    if not 1 <= params["peak"] <= len(points):
        raise ValueError("Select a peak from the list.")
    points.pop(params["peak"] - 1)
    _replace_peaks(state, row, points)


def _replace_peaks(state, row, points):
    if not points:
        raise ValueError("Remove the list to delete its last peak.")
    if points == list(zip(row["x"], row["y"])):
        return
    row["x"], row["y"] = map(list, zip(*points))
    row["metadata"].pop("snapshot", None)
    row["metadata"].pop("saved_annotations", None)
    row["metadata"].pop("marker_preview", None)
    row["metadata"].pop("measured_lines", None)
    key = row["id"]
    for section in ("fits", "candidate_labels", "profile_ranking", "overlays", "entry_cards", "peak_positions", "peak_quality"):
        state.get(section, {}).pop(key, None)
    state.get("filters", {}).get(key, {}).pop("marked", None)
    # An empty override also hides matches inherited from the original XPFF.
    state.setdefault("candidates", {})[key] = []


def manual(state, params):
    import numpy as np
    pairs = [part.split() for part in params["peaks"].split(";") if part.strip()]
    if not pairs or any(len(pair) != 2 for pair in pairs):
        raise ValueError("Введите пары угла и интенсивности через точку с запятой.")
    data = np.asarray(pairs, dtype=float)
    if not np.all(np.isfinite(data)) or np.any(data[:, 1] < 0):
        raise ValueError("Проверьте значения пиков.")
    state["series"].append(scan(params["name"], data[data[:, 0].argsort()], peak_list=True))


def export_copy(source, params, suffix):
    import shutil
    name = params["name"]
    if name in (".", "..") or any(c in name for c in "/\\:"):
        raise ValueError("Укажите имя файла без пути.")
    if not name.lower().endswith(suffix):
        name += suffix
    target = Path(params["directory"]) / name
    checkpoint()
    with source.open("rb") as stream, target.open("xb") as out:
        shutil.copyfileobj(stream, out)


def restore(state, params):
    """Recover the embedded raw scan, including regions outside the saved crop."""
    from xrd_finder.platform.core.action_steps import incremental
    from .signal_quality import scan_quality
    import numpy as np
    row = selected(state, params)
    meta = row["metadata"]
    if meta.get("xpff"):
        def raw():
            with TemporaryDirectory() as tmp:
                project = load_embedded(unpack_asset(current_storage(), meta["xpff"], Path(tmp) / "original.xpff"))
                pattern = next(p for p in project.patterns if p.id == meta["pattern_id"])
                if not pattern.source_path:
                    raise ValueError("This project has no embedded raw measurement.")
                return load_xy(pattern.source_path)[:, :2]
        data = incremental("xrd.original", [meta["xpff"], meta["pattern_id"]], raw, scheduled=True)
        row["x"], row["y"] = data[:, 0].tolist(), data[:, 1].tolist()
        meta["restored"] = True
    else:
        row["x"] = list(meta["uncalibrated_x"])
    meta.update(processed=False, corrected=False, cropped=False, angle_calibration_deg=0.,
                quality=scan_quality(np.asarray(row["y"])))
    for field in ("processing", "background", "uncalibrated_x"):
        meta.pop(field, None)


def align_line(state, params):
    row = selected(state, params)
    if not min(row["x"]) <= params["observed"] <= max(row["x"]):
        raise ValueError("Select a line in the measured interval.")
    correction = row["metadata"].get("angle_calibration_deg", 0.) + params["observed"] - params["reference"]
    if not -125 <= correction <= 125:
        raise ValueError("Correction outside ±125°.")
    zero_shift(state, dict(selection=row["id"], correction=correction))


def zero_shift(state, params):
    from .analysis import arrays
    from xrd_finder.platform.core.action_steps import incremental
    from xrd_finder.services.manual_angle_calibration import shifted_angle_data
    import numpy as np
    row = selected(state, params)
    meta = row["metadata"]
    previous = meta.get("angle_calibration_deg", 0.)
    correction = params.get("correction", previous)
    if previous == correction:
        return
    x, y = arrays(row)
    if "uncalibrated_x" not in meta:
        meta["uncalibrated_x"] = (x + previous).tolist()
    original = np.asarray(meta["uncalibrated_x"], dtype="<f8")
    key = [sha256(original.tobytes()).hexdigest(), correction]
    row["x"] = incremental("xrd.angle", key, lambda: shifted_angle_data(
        np.column_stack((original, y)), correction)[:, 0].tolist())
    meta["angle_calibration_deg"] = correction
    meta.update(correct_zero=False, zero_shift_visual_deg=0.)
