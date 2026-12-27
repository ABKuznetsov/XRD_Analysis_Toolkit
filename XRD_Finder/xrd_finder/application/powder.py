"""Empirical powder patterns, without inventing structures or mass fractions."""
from hashlib import sha256
import json
import math
from pathlib import Path
import numpy as np

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.services.cache_paths import default_data_root
from xrd_finder.finder.reference_lines import ReferenceLineSet
from xrd_finder.services.match_pdf2_service import MatchPdf2Service, file_revision
from .analysis import instrument, observed
from .projects import selected


def index_dir():
    return default_data_root() / "pdf2_cache"


def fingerprint(directory):
    stamps = []
    for name in ("summary.dat", "pdf2.dat"):
        path = directory / name
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"В папке PDF-2 отсутствует или пуст файл {name}.")
        stat = path.stat()
        stamps.append((str(path.resolve()), stat.st_size, file_revision(stat)))
    return sha256(json.dumps(stamps).encode()).hexdigest()


def _search_records(row):
    # Manual lists are already observations. They have no sampled profile.
    if row["metadata"].get("peak_list"):
        return None
    from .analysis import scoring_records
    records = scoring_records(row) if row["metadata"].get("measured_lines") else observed(row).records
    if not records:
        raise ValueError("Не обнаружены пики для поиска.")
    return records


def search(state, params):
    from xrd_finder.platform.component_store import atomic
    from .library import cancelled, candidates, elements
    root = Path(params["directory"]).resolve()
    signature = fingerprint(root)
    db = MatchPdf2Service(root, index_root=index_dir())
    required, excluded = elements(params["include"]), elements(params["exclude"])
    if set(required) & set(excluded):
        raise ValueError("Элемент одновременно требуется и исключён.")
    row = selected(state, params)
    records = None
    screen_info = None
    if not state["series"]:
        params = dict(params, ranking="catalog")
    if params["ranking"] == "Match":
        from .powder_index import search_index
        records = _search_records(row)
        rows,screen_info = search_index(db,signature,row,state,params,records,required,excluded)
    else:
        entries = db.search(params["query"], required, excluded, limit=params["limit"], cancelled=cancelled)
        rows = [["PDF2", e.entry_id, e.formula, e.name or e.chemical_name or "", "", "", "", ""] for e in entries]
    checkpoint()
    if fingerprint(root) != signature:
        raise ValueError("Файлы PDF-2 изменились во время чтения.")
    # Only an explicitly opened library is trusted. Never open paths from XPFF.
    atomic(index_dir() / "source.json", json.dumps(str(root)).encode())
    options = {k: v for k, v in params.items() if k != "directory"}
    candidates(state, row, dict(options, pdf2=signature), rows, records=records,
               label_data=db.reference_labels(r[1] for r in rows),screen_info=screen_info)


def card_data(state, row, values):
    source = index_dir() / "source.json"
    signature = state.get("filters", {}).get(row["id"], {}).get("pdf2")
    if not source.is_file() or not signature:
        raise ValueError("Откройте библиотеку через поиск PDF-2.")
    root = Path(json.loads(source.read_text(encoding="utf-8")))
    if fingerprint(root) != signature:
        raise ValueError("Библиотека PDF-2 изменилась. Повторите поиск.")
    db = MatchPdf2Service(root, index_root=index_dir(), initialize_index=False)
    offsets = db.index_root/f"lines-v1-{signature}.offsets"
    code = db._card_code(values[1])
    if len(code)==6 and offsets.is_file() and offsets.stat().st_size==8000000:
        start = int(np.memmap(offsets,mode="r",dtype=np.int64)[int(code)])-1
        if start>=0:
            with db.pdf2_path.open("rb") as stream:
                stream.seek(start)
                tag = stream.read(8).decode("ascii")
            if tag[1:7]==code:
                db._card_offsets = {code:(start,tag)}
    peaks = db.diffraction_peaks(values[1], limit=None)
    details = db.card_details(values[1])
    if fingerprint(root) != signature:
        raise ValueError("Библиотека PDF-2 изменилась. Повторите поиск.")
    return peaks, details


def pdf_reference(state, row, values):
    peaks, details = card_data(state, row, values)
    records = [[p.d_spacing, p.intensity, int(p.h or 0), int(p.k or 0), int(p.l or 0)] for p in peaks]
    return pattern_reference("PDF2", values[1], values[3], values[2], records, details)


def accept(state, row, values):
    add_pattern(row, pdf_reference(state, row, values))


def import_pattern(state, params):
    from xrd_finder.io.cif_powder_pattern import extract_cif_powder_peaks
    from xrd_finder.io.xy_loader import load_xy
    row = selected(state, params)
    path = Path(params["path"])
    wave = instrument(row).radiation.components[0].wavelength_angstrom
    if path.suffix.lower() == ".cif":
        peaks = extract_cif_powder_peaks(path, wavelength=wave, intensity_min=0.)
        records = [[p.d, p.intensity, p.h, p.k, p.l] for p in peaks]
    else:
        data = load_xy(path)
        positions, intensity = data[:, 0], data[:, 1]
        if params["scale"] == "2θ":
            if np.any((positions <= 0.) | (positions >= 180.)):
                raise ValueError("Углы эталона должны быть между 0 и 180°.")
            positions = wave / (2 * np.sin(np.radians(positions / 2)))
        records = [[float(d), float(i), 0, 0, 0] for d, i in zip(positions, intensity) if i > 0]
    add_pattern(row, pattern_reference("PATTERN", "", path.stem, "", records, {}))


def unresolved_card(card):
    """Legacy XPFF records the selected ID and appearance, without PDF-2 lines."""
    entry = str(card["Entry"])
    key = sha256(("PDF2:" + entry).encode()).hexdigest()
    return dict(asset=key + ".lines", source="PDF2", entry=entry, missing_lines=True,
                name=card.get("Phase") or card.get("Formula") or entry, formula=card.get("Formula") or "",
                group=card.get("Sp. gr.") or "", cell={}, atoms=[], lines=[], iic=card.get("I/Ic", ""),
                color=card.get("_Color", ""), display_name=card.get("_DisplayName", ""),
                local=bool(card.get("_LocalAppearance")))


def missing_notice(refs):
    ids = [r["entry"] for r in refs if r.get("missing_lines")]
    if ids:
        return "Missing PDF-2 lines for " + ", ".join(ids) + ". Open the PDF-2 library and add the same card again."
    return ""


def pattern_reference(source, entry, name, formula, records, details):
    if not records or any(not math.isfinite(d) or d <= 0. or not math.isfinite(i) or i <= 0.
                          for d, i, *_ in records):
        raise ValueError("Для эталона нужны положительные межплоскостные расстояния и интенсивности.")
    key = sha256(json.dumps(records, allow_nan=False).encode()).hexdigest()
    return dict(asset=key + ".lines", name=name, source=source, entry=entry or key, formula=formula,
                group=details.get("space_group", ""), cell=details.get("cell") or {}, atoms=[],
                iic="", color="", lines=records)


def add_pattern(row, resolved):
    refs = row["metadata"].setdefault("references", [])
    source, entry = resolved["source"], resolved["entry"]
    missing = next((i for i, r in enumerate(refs) if r.get("missing_lines")
                    and (r["source"], r["entry"]) == (source, entry)), None)
    if any(r["asset"] == resolved["asset"] for r in refs):
        if missing is not None:
            raise ValueError("Identical reference lines are already selected. Remove the duplicate card first.")
        return
    if missing is None:
        refs.append(resolved)
    else:
        old = refs[missing]
        refs[missing] = dict(resolved, color=old["color"], display_name=old["display_name"], local=old["local"])


def line_set(ref):
    records = ref["lines"]
    return incremental("xrd.reference", [ref["source"], ref["entry"], records], lambda:
        ReferenceLineSet.from_records(source=ref["source"], entry_id=ref["entry"], derived_version=1,
            provenance="experimental", records=(dict(d=d, intensity=i, raw_intensity=i, h=h, k=k, l=l,
                intensity_origin="empirical") for d, i, h, k, l in records)))


def refresh_index(state,row,options):
    """Reuse the explicitly opened source, never a path from an XPFF archive."""
    from .powder_index import search_index
    from .library import elements,reference_labels
    root = Path(json.loads((index_dir()/"source.json").read_text(encoding="utf-8")))
    if fingerprint(root)!=options["pdf2"]:
        raise ValueError("PDF-2 source changed. Reopen the library.")
    db = MatchPdf2Service(root,index_root=index_dir(),initialize_index=False)
    records = _search_records(row)
    rows,info = search_index(db,options["pdf2"],row,state,options,records,
                             elements(options["include"]),elements(options["exclude"]))
    if fingerprint(root)!=options["pdf2"]:
        raise ValueError("PDF-2 source changed. Reopen the library.")
    state["candidates"][row["id"]] = rows
    state["candidate_labels"][row["id"]] = reference_labels(db.reference_labels(r[1] for r in rows))
