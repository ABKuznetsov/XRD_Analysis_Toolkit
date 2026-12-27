"""Access existing local and explicitly requested online phase sources."""
import os
import sqlite3
import numpy as np
from functools import lru_cache
from contextlib import contextmanager
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.app_paths import sci_runtime_root
from .elements import CELLS
from .ranking import SIGNATURE, ACTIVE as policy
from .analysis import cancelled, instrument, observed, progress, publish, table, scoring_records, save_measurements
from .projects import add_cif, selected, unpack_asset
from xrd_finder.platform.plugins.project_storage import current_storage


def library_paths():
    from xrd_finder.services.cache_paths import default_phase_cache_root
    apps = sci_runtime_root() / "apps"
    original = apps / "xrd_phase_finder/data/cod_cache"
    preview = apps / "xrd-phase-finder/data/cod_cache"
    if os.environ.get("XRD_FINDER_DATA_DIR") or not (preview / "index.sqlite").is_file():
        preview = default_phase_cache_root()
    return preview, original


def has_cards(root):
    index = root / "index.sqlite"
    if not index.is_file():
        return False
    from contextlib import closing
    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT 1 FROM phases LIMIT 1").fetchone() is not None


def cache(location="auto", *, write=False):
    from xrd_finder.services.local_phase_cache import LocalPhaseCache
    preview, original = library_paths()
    # Both reads and imports use the same physical catalog. The older "platform"
    # selector can still open a separate database made by a preview build.
    root = preview
    if location == "installed" or (location == "auto" and not os.getenv("XRD_FINDER_DATA_DIR")
                                    and preview != original and has_cards(original)):
        root = original
    if write:
        return LocalPhaseCache(root)
    if not (root / "index.sqlite").is_file():
        raise ValueError("Add a CIF folder from the Database menu.")
    return LocalPhaseCache.read_only(root)


def index(state, params):
    db = cache(write=True)
    root = Path(params["directory"])
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".cif" and not p.is_symlink())
    if not files:
        raise ValueError("В папке нет CIF.")
    for i, path in enumerate(files):
        progress(path.name, i, len(files))
        db.add_user_cif(path)
    state["library"] = dict(imported=len(files), indexed=db.peak_indexed_count())
    library_changed(state)


def library_changed(state):
    """A local import can change both cached lines and the set of available cards."""
    for row in state["series"]:
        key = row["id"]
        filters = state.get("filters", {}).get(key, {})
        if filters.get("pdf2") or filters.get("source"):
            continue
        if key in state.get("candidates", {}) or row["metadata"].get("xpff"):
            state.setdefault("candidate_labels", {})[key] = {}
            invalidate_scores(state, row, discard=filters.get("ranking") == "Match")
            state.get("overlays", {}).pop(key, None)


def elements(text):
    symbols = [s for s in re.split(r"[,\s]+", text.strip()) if s]
    if set(symbols) - {key for key, _, _ in CELLS}:
        raise ValueError("Перечислите элементы через пробел, например Ca Mo O.")
    return symbols


def score_batch(calculate, items):
    from xrd_finder.platform.core.task_runtime import map_calculations
    return map_calculations(calculate, items, block_size=4, memory_bytes=16 << 20)


def marked_points(row, text):
    if not text.strip():
        points = list(zip(row["x"], row["y"], strict=True))
    else:
        ids = sorted({int(s)-1 for s in re.split(r"[,;\s]+", text.strip())})
        if not ids or ids[0] < 0 or ids[-1] >= len(row["x"]):
            raise ValueError("Проверьте номера точек на дифрактограмме.")
        points = [(row["x"][i], row["y"][i]) for i in ids]
    if row.get("metadata", {}).get("peak_list"):
        points = [(x, y) for x, y in points if y > 0]
        if not points:
            raise ValueError("Select a peak with positive intensity.")
    return points


def marked_query(row, text, wave, tolerance, **filters):
    from xrd_finder.services.selected_peak_search import SelectedPeakQuery
    points = marked_points(row, text)
    highest = max(v for _, v in points)
    weights = tuple(max(0., v) / highest * 100 for _, v in points) if highest > 0 else None
    return SelectedPeakQuery(tuple(x for x, _ in points), wave, tolerance,
                             selected_intensities=weights, **filters)


def export_candidates(state, params):
    from xrd_finder.platform.interface_model.catalog_workbench import row_order
    from xrd_finder.io.candidate_export import write_candidate_csv
    from .presentation import candidate_rows
    from .projects import export_copy
    from .typography import phase_name
    cards, display = candidate_rows(selected(state, params), state)
    column = params["sort_column"]
    indices = row_order(display, abs(column)-1, column < 0) if column else range(len(cards))
    headers = ("Source", "Database ID", "Formula", "Phase name", "Sp. group",
               "Match score (%)", "Gain (%)", "I/Ic", "Labels")

    def records():
        for i in indices:
            checkpoint()
            card = cards[i]
            scores = [str(value).strip().lstrip("←→").strip() for value in card[5:7]]
            yield [*card[:3], phase_name(card[3]), card[4], *scores, card[7], display[i][2]]

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "candidates.csv"
        write_candidate_csv(path, headers, records())
        export_copy(path, params, ".csv")


def local_rows(db, entries):
    from xrd_finder.services.candidate_rows import CandidateRowFormatter, normalize_candidate_row
    from .typography import phase_name
    rows = [normalize_candidate_row(card) for card in CandidateRowFormatter(db).cache_rows(entries)]
    for card, entry in zip(rows, entries, strict=True):
        card[3] = phase_name(entry.name)
    return rows


def search(state, params, *, after_fit=False):
    from xrd_finder.platform.core.action_steps import incremental
    from .reference_batches import key_for, references
    progress("Searching database", 0, None)
    db = cache(params["library"])
    row = selected(state, params)
    if not state["series"]:
        params = dict(params, ranking="catalog", marked="")
    profile = instrument(row)
    wave = profile.radiation.components[0].wavelength_angstrom
    organic = {"Все": None, "Органика": True, "Неорганика": False}[params["material"]]
    options = dict(text=params["query"], organic=organic, elements=elements(params["include"]),
                   excluded_elements=elements(params["exclude"]), limit=params["limit"],
                   strict=params["composition"] == "strict", cancelled=cancelled, summary_only=True)
    if params["composition"] == "strict":
        if not options["elements"]:
            raise ValueError("Укажите обязательные элементы для точного состава.")
        options["excluded_elements"] = [s for s, _, _ in CELLS if s not in options["elements"]]
    if set(options["elements"]) & set(options["excluded_elements"]):
        raise ValueError("Элемент одновременно требуется и исключён.")
    from contextlib import closing
    from xrd_finder.services.source_registry import is_structure_source
    kind = params["reference_kind"]
    if kind != "all":
        with closing(db._connect()) as conn:
            options["sources"] = [s for s, in conn.execute("select distinct source from phases")
                                  if is_structure_source(s) == (kind == "CIF")]
        if not options["sources"]:
            return candidates(state, row, params, [])
    records = None
    screen_info = None
    if params["ranking"] == "catalog":
        # A chemical lookup can be shared across scans. Only reuse the
        # unscored table, never Match/Gain or the accepted phases.
        criteria = {k:v for k,v in options.items() if k != "cancelled"}
        rows = incremental("xrd.catalog", [database_revision(db.index_path), criteria],
                           lambda: local_rows(db, db.search(**options)), scheduled=True)
        return candidates(state, row, params, rows)
    else:
        if row["metadata"].get("peak_list") or params["marked"]:
            from xrd_finder.services.local_phase_cache import DERIVED_CACHE_VERSION
            from xrd_finder.services.selected_peak_search import search_selected_peaks
            with closing(db._connect()) as conn:
                sources = tuple(r[0] for r in conn.execute("select distinct source from phases"))
            query = marked_query(row, params["marked"], wave, params["tolerance"],
                sources=tuple(options.get("sources", sources)),
                required_elements=tuple(options["elements"]), excluded_elements=tuple(options["excluded_elements"]),
                allow_inorganic=organic is not True, allow_organic=organic is not False)
            from dataclasses import asdict
            revision, _ = scoring_inputs(row, db, profile)
            found = incremental("xrd.marked", [revision, DERIVED_CACHE_VERSION, asdict(query)],
                lambda: search_selected_peaks(db.index_path, query, derived_version=DERIVED_CACHE_VERSION,
                                              progress=progress, cancelled=cancelled), scheduled=True)
            checkpoint()
            matches = [e for e in found.candidates if params["query"].casefold() in
                       f"{e.formula} {e.name} {e.entry_id}".casefold()][:params["limit"]]
            rows = local_rows(db, matches)
            for item, entry in zip(rows, matches):
                item[5] = f"{entry.match.coverage_percent:.1f}%"
            return candidates(state, row, params, rows)
        else:
            records = scoring_records(row)
        if not records:
            raise ValueError("Не обнаружены пики для поиска.")
        from .peak_screen import cif_candidates
        from xrd_finder.services.calculated_pattern_service import CU_KA1_WAVELENGTH
        revision = database_revision(db.index_path)
        # Truncated/non-Cu scans may miss *all* stored Cu anchors. Use the
        # complete d-spacing index when its cached window cannot cover them.
        cu_window = (abs(wave-CU_KA1_WAVELENGTH)<.001 and min(row["x"])<=15. and max(row["x"])>=55.
                     and any(5.-params["tolerance"] <= p.two_theta <= 60.+params["tolerance"] for p in records))
        if cu_window:
            entries,screen_info = cif_candidates(db,options,row,records,wave,params["tolerance"],
                                                 state.get("fits",{}).get(row["id"]),revision)
        else:
            positions = [p.two_theta for p in records]
            query = dict(options, limit=max(96, 2*options["limit"]))
            query_key = [revision, positions, wave, params["tolerance"],
                         {k:v for k,v in query.items() if k != "cancelled"}]
            entries = incremental("xrd.d_spacing", query_key, lambda: db.search_by_peaks(
                positions, wavelength=wave, tolerance_two_theta=params["tolerance"], **query), scheduled=True)
    rows = local_rows(db, entries)
    if records and rows:
        angles = min(row["x"]), max(row["x"])
        revision, inputs = scoring_inputs(row, db, profile)
        pattern_key = key_for(*inputs)
        with references(db, profile, angles, revision, scoring=True) as loader:
            fitted = state.get("fits", {}).get(row["id"])
            if screen_info is None:
                from .peak_screen import screen_spacings
                indices, screen_info = screen_spacings(loader, rows, row, fitted, positions,
                                                       params["tolerance"], params["limit"], cancelled)
                rows = [rows[i] for i in indices]
            rows = search_scores(row, rows, records, wave, loader, pattern_key, fitted or saved_gain(row),
                                 params["limit"], params["tolerance"])[1]
    if after_fit:
        key = row["id"]
        state.setdefault("candidates",{})[key] = rows
        state.setdefault("candidate_labels",{})[key] = reference_labels(
            db.reference_label_store.get_many((r[0],r[1]) for r in rows))
        return
    candidates(state, row, params, rows, records=records,screen_info=screen_info)


def visible_candidates(row,rows,limit,sparse,fitted,loader,pattern_key):
    """Reuse the detailed order on re-display. Numeric Match and Gain stay unchanged."""
    from xrd_finder.platform.core.action_steps import incremental
    from .analysis import signal_key
    from .peak_screen import keep_rows
    from .reference_batches import References
    from .weak_screen import profile_order
    if not fitted or "total" not in fitted or len(rows)<2 or row["metadata"].get("peak_list"):
        return keep_rows(rows,limit,sparse)
    zero = fitted["snapshot"]["fit"].get("zero_shift_deg")
    dependencies = [SIGNATURE,gain_signature(row,fitted,pattern_key).hex(),zero,
                    signal_key(fitted["background"],fitted["total"]),
                    [(r[0],r[1],sparse.get(tuple(r[:2]))) for r in rows]]

    def calculate():
        if isinstance(loader,References):
            lines = loader.read(rows,cancelled)
        else:
            lines = [loader(card) for card in rows]
        return profile_order(rows,lines,row,fitted,sparse)

    priority = incremental("xrd.profile_order",dependencies,calculate,scheduled=True)
    return keep_rows(rows,limit,sparse,priority=priority)


def match_rows(row, rows, records, wave, loader, *, signature=None, sparse=None, tolerance=.35):
    from xrd_finder.services.auto_search_ranker import rank_candidate_rows
    angles = min(row["x"]), max(row["x"])
    uncertain = {}
    def pass_scores(refine, calculate, indices, items):
        from xrd_finder.platform.core.action_steps import reuse_batch
        from .reference_batches import identity
        results = reuse_batch(("xrd.match", signature, refine), [identity(rows[i]) for i in indices],
                           lambda missing: score_batch(calculate, [items[i] for i in missing]))

        if sparse is not None and not refine:
            for i, lines, (score, error) in zip(indices, items, results, strict=True):
                if not score and not error:
                    uncertain[tuple(rows[i][:2])] = lines
        return results

    ranked = rank_candidate_rows(rows, records, wavelength=wave, reference_peak_loader=loader,
                                  map_cards=pass_scores if signature else None,
                                  two_theta_range=angles, progress=progress, cancelled=cancelled, map_scores=score_batch)
    rows = ranked.rows
    for card in rows:
        if not card[5] and (card[0].strip().upper(), card[1].strip()) in ranked.scored_keys:
            card[5] = "0%"
    if uncertain:
        from .peak_screen import screen, strongest
        keys = [tuple(card[:2]) for card in rows if card[5]=="0%" and tuple(card[:2]) in uncertain]
        if keys:
            grid = np.array([strongest(uncertain[key]) for key in keys])
            checks = screen(grid, [r.two_theta for r in records], tolerance)
            for key, (score, hits, required) in zip(keys, checks, strict=True):
                if required < policy.required and score > 0:
                    sparse[key] = int(hits)
        from .peak_screen import label_sparse
        label_sparse(rows, sparse)
    return rows


def rank_rows(state, row, rows, records, wave, loader):
    rows = match_rows(row, rows, records, wave, loader)
    fitted = state.get("fits", {}).get(row["id"])
    if fitted:
        fill_gain(row, rows, records, loader, fitted)
    return rows


def search_scores(row, rows, records, wave, loader, pattern_key, fitted, limit, tolerance, *, powder_sparse=None):
    """Core publishes complete stages. Card batches remain reusable across different lists."""
    from xrd_finder.platform.core.action_steps import incremental
    from .reference_batches import key_for
    kind = "pdf2" if powder_sparse is not None else "full"
    pattern_key = key_for(SIGNATURE, kind, pattern_key.hex(), wave)
    match_key = [pattern_key.hex(), rows, tolerance]

    def match():
        sparse = {} if powder_sparse is None else None
        ranked = match_rows(row, [list(c) for c in rows], records, wave, loader,
                            signature=(kind, pattern_key), sparse=sparse, tolerance=tolerance)
        return ranked, sparse

    ranked, sparse = incremental("xrd.search_match", match_key, match, scheduled=True)
    if powder_sparse is not None:
        sparse = powder_sparse
    if fitted and ranked:
        signature = gain_signature(row, fitted, pattern_key)

        def gain():
            work = [list(c) for c in ranked]
            fill_gain(row, work, records, loader, fitted, signature=signature)
            return [c[6] for c in work]

        scores = incremental("xrd.search_gain", [signature.hex(), [r[:2] for r in ranked]],
                             gain, scheduled=True)
        for card, value in zip(ranked, scores, strict=True):
            card[6] = value
    shown = visible_candidates(row, ranked, limit, sparse, fitted, loader, pattern_key)
    return ranked, shown


def fill_gain(row, rows, records, loader, fitted, *, signature=None):
    from xrd_finder.services.gain_peak_search import build_gain_peak_search_context, score_gain_peak_candidate
    angles = min(row["x"]), max(row["x"])
    selected_ids = {(r["source"].upper(), r["entry"]) for r in row["metadata"]["references"]}
    accepted = [[SimpleNamespace(two_theta=x, intensity=y)
                 for x, y in zip(p["positions"], p["intensities"])] for p in fitted["phases"]]
    context = build_gain_peak_search_context(records, accepted, base_fwhm=fitted["fwhm"],
                                             two_theta_range=angles)
    def gain(lines):
        return f"{score_gain_peak_candidate(lines, context).score:.1f}%" if lines else ""

    from xrd_finder.platform.core.action_steps import reuse_batch
    from .reference_batches import identity, References
    from xrd_finder.services.reference_batch_reader import REFERENCE_BATCH_SIZE
    # Keep SQLite snapshots at 16. Amortize Core admission over larger groups.
    chunk = min(512, max(8*REFERENCE_BATCH_SIZE, len(rows)//2))
    for start in range(0, len(rows), chunk):
        progress("Calculating Gain", start, len(rows))
        batch = rows[start:start+chunk]

        def compute(indices):
            cards = [batch[i] for i in indices]
            if isinstance(loader, References):
                lines = loader.read(cards, cancelled)
            else:
                lines = []
                for i in range(0, len(cards), REFERENCE_BATCH_SIZE):
                    checkpoint()
                    group = cards[i:i+REFERENCE_BATCH_SIZE]
                    if hasattr(loader, "prepare_batch"):
                        loader.prepare_batch(group, cancelled=cancelled)
                    lines.extend(loader(card) for card in group)
            return score_batch(gain, lines)

        scores = (reuse_batch(("xrd.gain", signature), [identity(c) for c in batch], compute)
                  if signature else compute(range(len(batch))))
        for item, score in zip(batch, scores, strict=True):
            item[6] = score if (item[0].upper(), item[1]) not in selected_ids else "0.0%"


@lru_cache(maxsize=256)
def source_label(source):
    from xrd_finder.services.reference_labels import label_info
    return label_info(source).text


def candidate_label(labels, card):
    return labels.get(card[0] + ":" + card[1]) or source_label(card[0])


def reference_labels(data):
    from xrd_finder.services.reference_labels import label_info
    return {source + ":" + entry: label_info(source, info).text for (source, entry), info in data.items()}


def database_revision(index):
    revision = []
    for path in (index, Path(str(index) + "-wal")):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        revision.append((str(path.resolve()), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    return revision


def scoring_inputs(row, db, profile):
    from xrd_finder import __version__
    from .analysis import signal_key
    revision = database_revision(db.index_path)
    meta = row["metadata"]
    return revision, [__version__, SIGNATURE, signal_key(row["x"], row["y"]), not meta.get("processed"),
                      bool(meta.get("corrected")), profile.calculation_payload(), revision]


def gain_signature(row, fitted, pattern_key):
    from .analysis import signal_key
    from .reference_batches import key_for
    phases = [(r["source"], r["entry"], r["asset"], r.get("size")) for r in row["metadata"]["references"]]
    lines = [signal_key(p["positions"], p["intensities"]) for p in fitted["phases"]]
    return key_for(pattern_key.hex(), fitted["fwhm"], phases, lines,
                   signal_key(fitted.get("background", []), fitted.get("total", [])))


def profile_scores(state, params):
    refresh_scores(state, params, experimental=True)


def weak_scores(state, params):
    if params["selection"] not in state.get("fits", {}):
        raise ValueError("Calculate the selected phases first.")
    refresh_scores(state, params, experimental=True, weak=True)


def publish_weak(state, row, params, rows, labels, ranking):
    scored = sum(c["score"] > 0 for c in ranking["checks"])
    summary = table([("status", "Status", "text"), ("checked", "Checked", "number"),
                     ("scored", "With Gain", "number")],
                    [("stopped" if ranking["stopped"] else "compare", len(ranking["checks"]), scored)])
    tables = [("candidates", "Кандидаты", candidate_table(rows, labels)), ("weak_status", "Weak Gain", summary)]
    if primary := ranking.get("primary"):
        details = table([("status","Status","text"),("groups","Peak groups","number"),
                         ("zero","Zero shift","number","°"), ("width","FWHM","number","°"),
                         ("change","Error reduction","number","%")],
                        [(primary["status"],primary["groups"],primary["zero"],primary["width"],
                          100.*primary["improvement"])])
        tables.append(("primary_profile","First phase profile",details))
    if ranking.get("peak_shape") in ("independent","narrow"):
        choices = table([("source","База","text"),("id","ID","text"),("shape","Peak profile","text"),
                         ("gain","Gain","number","%")],
                        [(rows[i][0],rows[i][1],c["shape"],c["gain"]) for i,c in enumerate(
                            sorted((c for c in ranking["checks"] if c["score"]),key=lambda c:-c["score"]))])
        tables.append(("widths","Candidate widths",choices))
    publish(state, row, "weak_gain", params, tables)


def saved_gain(row):
    """Only the accepted line lists and width are required by peak Gain."""
    saved = row["metadata"].get("saved_annotations", {})
    refs = row["metadata"].get("references", ())
    lines = saved.get("lines", {})
    if refs and lines and all(r["asset"] in lines for r in refs):
        return dict(fwhm=saved["fwhm"], phases=[lines[r["asset"]] for r in refs])


def reference_gain(row):
    """Summary-only projects can use unrefined CIF sticks without fitting data."""
    from .reference_view import calculate
    meta = row["metadata"]
    if any(ref.get("missing_lines") for ref in meta["references"]):
        return None
    info = (meta.get("snapshot") or {}).get("fit", {})
    width = info.get("fwhm_deg") or instrument(row).resolution.constant_fwhm_deg or .12
    zero = float(info.get("zero_shift_deg") or 0.)
    bounds = (max(.001, min(row["x"]) - zero), min(179.999, max(row["x"]) - zero))
    phases = []
    for ref in meta["references"]:
        sticks = calculate(row, ref, bounds=bounds)
        if not sticks["x"]:
            return None
        phases.append(dict(positions=[angle+zero for angle in sticks["x"]], intensities=sticks["intensities"]))
    return dict(fwhm=width, phases=phases)


def refresh_scores(state, params, *, after_fit=False, experimental=False, weak=False, display_only=False):
    """Refresh a saved list without changing row identity, order, filters or other scans."""
    from xrd_finder.platform.core.action_steps import incremental
    from .reference_batches import key_for, references
    row = selected(state, params)
    key, meta = row["id"], row["metadata"]
    archive = meta.get("xpff")
    state.get("entry_cards", {}).pop(key, None)
    previous = state.get("profile_ranking", {}).pop(key, None)
    cards = state.get("candidates", {}).get(key, state.get("catalogs", {}).get(archive, []))
    options = state.get("filters", {}).get(key, {})
    if options.get("source") and not options.get("online_ready"):
        if after_fit:
            return
        raise ValueError("Prepare a candidate CIF first.")
    if not cards or options.get("marked") or options.get("pdf2"):
        if after_fit:
            return
        raise ValueError("Choose a local candidate list.")
    try:
        db = cache(options.get("library", "auto"))
    except ValueError:
        if after_fit:
            invalidate_scores(state, row)
            return
        raise
    profile = instrument(row)
    wave = profile.radiation.components[0].wavelength_angstrom
    ids = [(c[0], c[1]) for c in cards]
    revision, inputs = scoring_inputs(row, db, profile)
    inputs.append(ids)
    angles = min(row["x"]), max(row["x"])
    rows = [list(card) for card in cards]
    fitted = state.get("fits", {}).get(key)
    if not fitted and meta.get("references") and not after_fit and not experimental:
        fitted = saved_gain(row) or reference_gain(row)

    pattern_key = key_for(*inputs[:-1])

    if weak:
        from .analysis import signal_key
        evidence_key = key_for("weak-contrast-3", params.get("peak_shape", "fitted"), inputs, gain_signature(row, fitted, pattern_key).hex(),
                           fitted["snapshot"]["fit"].get("zero_shift_deg"),
                           signal_key(fitted["background"], []),
                           [signal_key(p["y"], []) for p in fitted["phases"]]).hex()
        sensitivity = params.get("sensitivity", "strict")
        if previous and previous.get("evidence_key") == evidence_key:
            from .profile_search import ordered_cards, weak_ranking
            ranking = previous | weak_ranking(previous["checks"], sensitivity)
            ranking["evidence_key"] = evidence_key
            state["profile_ranking"][key] = ranking
            labels = state.get("candidate_labels", {}).get(key, {})
            if not after_fit:
                publish_weak(state, row, params, ordered_cards(rows, ranking), labels, ranking)
            return
    measured = observed(row) if experimental else None
    records = measured.records if measured is not None else scoring_records(row)
    if not records:
        if after_fit:
            invalidate_scores(state, row)
            return
        raise ValueError("No peaks detected.")

    save_measurements(row, records)

    available = set(options["online_ready"]) if options.get("source") else None

    def calculate_matches():
        with references(db, profile, angles, revision, compact=True, scoring=True,
                        quick_only=not fitted and not experimental) as loader:
            work = rows if available is None else [c for c in rows if c[1] in available]
            ranked = match_rows(row, work, records, wave, loader, signature=pattern_key,
                                sparse={}, tolerance=options.get("tolerance", .35))
        return {(r[0], r[1]): r[5] for r in ranked if r[5]}

    match_inputs = [inputs, options.get("tolerance", .35)]
    if available is not None:
        match_inputs.append(sorted(available))
    matches = incremental("xrd.match", match_inputs, calculate_matches, scheduled=True)
    gains = {}
    if fitted:
        def calculate_gain():
            # Gain compares the complete pattern, including weak and overlapping lines.
            work = [r.copy() for r in rows if tuple(r[:2]) in matches]
            with references(db, profile, angles, revision, scoring=True) as loader:
                fill_gain(row, work, records, loader, fitted, signature=gain_key)
            return {(r[0], r[1]): r[6] for r in work}

        gain_key = gain_signature(row, fitted, pattern_key)
        gains = incremental("xrd.gain", [gain_key.hex(), ids, sorted(matches)], calculate_gain, scheduled=True)
    for card, identity in zip(rows, ids):
        if not display_only or not card[5]:
            card[5] = matches.get(identity, "")
        if not display_only or not card[6]:
            card[6] = "" if card[5]=="1 peak" else gains.get(identity, "")
    labels = dict(state.get("candidate_labels", {}).get(key, state.get("catalog_labels", {}).get(archive, {})))
    labels.update(reference_labels(db.reference_label_store.get_many(ids)))
    state.setdefault("candidate_labels", {})[key] = labels
    state.setdefault("candidates", {})[key] = rows
    if experimental:
        from .profile_search import rerank
        rows = rerank(state, row, rows, db, revision, matches, gains, measured, weak=weak,
                      sensitivity=params.get("sensitivity", "strict"), peak_shape=params.get("peak_shape", "fitted"))
    if weak:
        ranking = state["profile_ranking"][key]
        ranking["evidence_key"] = evidence_key
        if not after_fit:
            publish_weak(state, row, params, rows, labels, ranking)
    elif not after_fit and not display_only:
        method = "profile_score" if experimental else "score"
        publish(state, row, method, params, [("candidates", "Кандидаты", candidate_table(rows, labels))])


def invalidate_scores(state, row, *, discard=False, gain_only=False):
    key = row["id"]
    state.get("profile_ranking", {}).pop(key, None)
    state.get("entry_cards", {}).pop(key, None)
    saved = state.get("catalogs", {}).get(row["metadata"].get("xpff"), ())
    cards = state.get("candidates", {}).get(key, saved)
    if not cards:
        return
    if not discard and not any(c[6] or (not gain_only and c[5]) for c in cards):
        return
    state.setdefault("candidates", {})[key] = [] if discard else [
        [*c[:5], c[5] if gain_only else "", "", c[7]] for c in cards]


def without_fit(state, row, changed_signal):
    """Removing the final phase also removes the residual-based candidate order."""
    key = row["id"]
    settings = state.get("filters", {}).get(key, {})
    invalidate_scores(state, row, gain_only=not changed_signal)
    if settings.get("ranking") == "Match" and not settings.get("marked"):
        scores_after_fit(state, dict(selection=key))


def scores_after_fit(state, params):
    # A missing or unreadable optional database must not invalidate a completed profile.
    key = params["selection"]
    row = selected(state, params)
    settings = state.get("filters",{}).get(key,{})
    active = state.get("profile_ranking", {}).get(key, {})
    if settings.get("marked") or (settings.get("pdf2") and settings.get("ranking") != "Match"):
        invalidate_scores(state, row, gain_only=True)
        return
    try:
        if settings.get("pdf2") and settings.get("ranking")=="Match":
            from .powder import refresh_index
            return refresh_index(state,row,settings)
        if settings.get("ranking")=="Match" and "library" in settings and not settings.get("marked"):
            state.get("profile_ranking", {}).pop(key, None)
            search(state, dict(settings,selection=key),after_fit=True)
            if not active:
                return
        if active.get("mode") == "weak":
            options = dict(selection=key, sensitivity=active["sensitivity"], peak_shape=active.get("peak_shape","fitted"))
            refresh_scores(state, options, after_fit=True, experimental=True, weak=True)
        else:
            refresh_scores(state, params, after_fit=True, experimental=bool(active))
    except (OSError, sqlite3.DatabaseError, ValueError) as exc:
        import logging
        invalidate_scores(state, row, discard=settings.get("ranking") == "Match")
        logging.getLogger(__name__).warning("Candidate database unavailable: %s", exc)


def candidate_table(rows, labels):
    from .typography import phase_name
    return table([("n", "№", "number"), ("source", "База", "text"), ("id", "ID", "text"), ("labels", "Labels", "text"),
                  ("formula", "Формула", "text"), ("phase", "Фаза", "text"), ("group", "Группа", "text"),
                  ("match", "Match", "text"), ("gain", "Gain", "text"), ("iic", "I/Ic", "text")],
                 [(i, *[str(v)[:512] for v in (*values[:2], candidate_label(labels, values), values[2],
                                       phase_name(values[3]), *values[4:])])
                  for i, values in enumerate(rows, 1)])



def candidates(state, row, params, rows, *, records=None, label_data=None, screen_info=None):
    from xrd_finder.services.candidate_rows import normalize_candidate_row
    from .typography import phase_name
    progress("Preparing candidate list", len(rows), len(rows))
    rows = [normalize_candidate_row(list(r)) for r in rows]
    for card in rows:
        card[3] = phase_name(card[3])
    if rows and "library" in params:
        store = cache(params["library"]).reference_label_store
        label_data = store.get_many((r[0],r[1]) for r in rows)
    labels = reference_labels(label_data or {})
    state.get("overlays", {}).pop(row["id"], None)
    state.get("entry_cards", {}).pop(row["id"], None)
    state.setdefault("candidate_labels", {})[row["id"]] = labels
    state.get("profile_ranking", {}).pop(row["id"], None)
    state.setdefault("filters", {})[row["id"]] = {k:v for k,v in params.items() if k != "selection"}
    state.setdefault("candidates", {})[row["id"]] = rows
    if rows and params.get("ranking") == "catalog" and "library" in params and row["id"] in state.get("fits", {}):
        scores_after_fit(state, params)
        rows = state["candidates"][row["id"]]
        labels = state["candidate_labels"][row["id"]]
    data = candidate_table(rows, labels)
    tables = []
    if screen_info:
        columns = [("total","Cards","number"), ("available","With lines","number"),
                   ("probes","Probe lines","number"), ("passing","Passed","number"), ("detailed","Detailed","number")]
        tables.append(("screen","Peak screening",table(columns,[tuple(screen_info[k] for k,_,_ in columns)])))
    if records:
        from .analysis import peak_table, record_peaks
        record_peaks(state, row, records)
        tables.append(("peaks", "Пики", peak_table(records)))
    publish(state, row, "search", params, [*tables, ("candidates", "Кандидаты", data)])


def online_service(name):
    from xrd_finder.services.cod_online_service import CodOnlineService
    from xrd_finder.services.computational_database_service import AflowService, OqmdService
    from xrd_finder.services.materials_project_service import MaterialsProjectService
    if name == "MP":
        key = os.environ.get("MP_API_KEY") or os.environ.get("MAPI_KEY")
        if not key:
            raise ValueError("Задайте MP_API_KEY в окружении для Materials Project.")
        return MaterialsProjectService(key)
    return {"COD": CodOnlineService, "AFLOW": AflowService, "OQMD": OqmdService}[name]()


def candidate(state, params):
    row = selected(state, params)
    archive = row["metadata"].get("xpff")
    rows = state.get("candidates", {}).get(row["id"], state.get("catalogs", {}).get(archive, []))
    if ranking := state.get("profile_ranking", {}).get(row["id"]):
        from .profile_search import ordered_cards
        rows = ordered_cards(rows, ranking)
    if not 1 <= params["number"] <= len(rows):
        raise ValueError("Укажите номер из последней таблицы кандидатов этой дифрактограммы.")
    values = rows[params["number"]-1]
    return row, values


class MissingStructure(ValueError):
    """Candidate metadata exists without a local CIF attachment."""


@contextmanager
def candidate_file(state, row, values, download=False):
    from xrd_finder.services.source_registry import is_structure_source
    source, entry = values[:2]
    if not is_structure_source(source):
        raise ValueError("No CIF structure for a reference pattern.")
    archive = row["metadata"].get("xpff")
    asset = state.get("structures", {}).get(archive, {}).get(source + ":" + entry)
    if asset:
        with TemporaryDirectory() as tmp:
            path = unpack_asset(current_storage(), asset, Path(tmp) / "embedded.cif")
            yield path
            return
    location = state.get("filters", {}).get(row["id"], {}).get("library", "auto")
    try:
        path = cache(location).cif_path(source, entry)
    except ValueError:
        path = None
    if path and path.is_file():
        yield path
    elif download and source in ("COD", "MP", "OQMD", "AFLOW"):
        from .online import prepare_files, update_details
        options = state.get("filters", {}).get(row["id"], {})
        paths, _ = prepare_files(source, [values], options)
        if options.get("source") == source:
            update_details(state, row)
        yield paths[entry]
    else:
        raise MissingStructure("CIF is missing locally. Enable download or add a CIF file.")


def accept(state, params):
    row, values = candidate(state, params)
    if values[0] == "PDF2":
        from .powder import accept as accept_pattern
        return accept_pattern(state, row, values)
    with candidate_file(state, row, values, params["download"] == "yes") as path:
        card = {"Source": values[0], "Entry": values[1], "I/Ic": values[7]}
        add_cif(state, dict(params, card=card, path=str(path)))


def export_candidate(state, params):
    from .projects import export_copy
    with candidate_file(state, *candidate(state, params)) as path:
        export_copy(path, params, ".cif")


def overlay(state, params):
    from hashlib import sha256
    row, values = candidate(state, params)
    with candidate_file(state, row, values) as path:
        digest = sha256(path.read_bytes()).hexdigest()
        data = calculate_overlay(row, values, path, digest)
    state.get("entry_cards", {}).pop(row["id"], None)
    state.setdefault("overlays", {})[row["id"]] = data


def calculate_overlay(row, values, path, digest):
    from .analysis import arrays, prepare_fit, signal_key
    from xrd_finder.finder import FinderCandidateInput, FinderService
    from xrd_finder import __version__
    from xrd_finder.platform.core.action_steps import incremental
    name = values[3] or values[2] or values[1]
    from . import reference_view
    if row["id"] == reference_view.KEY:
        asset = digest + ".cif"
        return dict(reference_view.calculate(row, {"asset":asset}, path), name=name, asset=asset)
    x,y = arrays(row)
    profile = instrument(row)
    meta = row["metadata"]
    ref = FinderCandidateInput(cif_path=str(path), name=name, entry_id=digest, source=values[0])
    y,inputs = prepare_fit(x,y,[ref],profile,processed=meta.get("processed"),corrected=meta.get("corrected"))
    def calculate():
        result = FinderService().run(inputs)
        if not result.candidates:
            raise ValueError("Could not calculate this candidate.")
        phase = result.candidates[0]
        return dict(y=phase.profile, x=phase.peak_two_theta, intensities=phase.peak_intensity,
                    h=phase.peak_h, k=phase.peak_k, l=phase.peak_l)
    data = incremental("xrd.overlay", [__version__, digest, signal_key(x,y), profile.calculation_payload(),
                                      inputs.subtract_background], calculate)
    return dict(data, name=name)


def clear_overlay(state, params):
    key = selected(state, params)["id"]
    state.get("overlays", {}).pop(key, None)
    state.get("entry_cards", {}).pop(key, None)


def import_library(state, params):
    from xrd_finder.services.phase_library_json import import_phase_json
    from xrd_finder.services.prepared_library_archive import import_prepared_library
    path = Path(params["path"])
    db = cache(write=True)
    if path.suffix.lower() == ".json":
        count = import_phase_json(db, path, progress=progress, cancelled=cancelled)
    else:
        count = import_prepared_library(db, path, progress=progress, cancelled=cancelled).phases
    state["library"] = dict(imported=count, indexed=db.peak_indexed_count(), source=path.name)
    library_changed(state)


def export_library(state, params):
    from contextlib import closing
    from xrd_finder.services.phase_library_json import export_phase_json
    from xrd_finder.services.prepared_library_archive import export_prepared_library
    db = cache(params["library"])
    kind = params["format"]
    folder = Path(params["directory"])
    target = folder / ("Finder." + kind)
    if target.exists():
        raise ValueError(f"{target.name} уже существует. Выберите другую папку.")
    with TemporaryDirectory(dir=folder) as temp:
        path = Path(temp) / target.name
        if kind == "json":
            with closing(db._connect()) as conn:
                sources = [r[0] for r in conn.execute("select distinct source from phases")]
            export_phase_json(db, path, sources=sources, library_name="phase_library", progress=progress, cancelled=cancelled)
        else:
            export_prepared_library(db, path, progress=progress, cancelled=cancelled)
        checkpoint()
        # Exclusive creation keeps an existing export safe even if it appeared mid-job.
        import shutil
        with path.open("rb") as source, target.open("xb") as out:
            shutil.copyfileobj(source, out)


def download_cod(state, params):
    """Use the same cancellable library operation from the guide, Database and CLI."""
    from xrd_finder.services.network import ensure_online_allowed
    from xrd_finder.services.cod_inorganic_library import prepare_inorganic_library
    from xrd_finder.platform.cancellation import current_cancel_event, JobCancelled
    from xrd_finder.platform.plugins.online_catalog import _require_online
    if params["confirm"] != "download":
        raise ValueError("Select download to prepare the COD library.")
    ensure_online_allowed("COD")
    _require_online()
    event = current_cancel_event.get()
    db = cache(write=True)

    # The downloader runs outside the Core worker's context. Capture only
    # the progress observer, never the worker's storage or CPU grant.
    from xrd_finder.platform.cancellation import current_task_progress, report_task_progress
    observer = current_task_progress.get()
    def report(row):
        if observer is not None:
            token = current_task_progress.set(observer)
            try:
                report_task_progress(row.processed, row.total,
                                     f"COD  ·  ↓ {row.downloaded}  ·  ✓ {row.prepared + row.skipped}")
            finally:
                current_task_progress.reset(token)

    result = prepare_inorganic_library(db, cancelled=event.is_set if event else cancelled, status=report)
    if result.cancelled:
        raise JobCancelled()
    if not result.prepared + result.skipped:
        raise ValueError("No COD structures were prepared. Check the connection and retry.")
    state["library"] = dict(imported=result.prepared, indexed=db.peak_indexed_count(),
                            failed=len(result.failed), source="COD")
    if result.prepared:
        library_changed(state)
