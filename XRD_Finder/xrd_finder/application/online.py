"""Read a small online result list, then prepare only explicitly requested structures."""
from collections import OrderedDict
from concurrent.futures import CancelledError
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic

from xrd_finder.platform.cancellation import checkpoint, current_cancel_event, JobCancelled
from xrd_finder.platform.core.action_steps import document_cache
from xrd_finder.platform.core.task_runtime import drive_queue, map_calculations
from . import library
from .analysis import progress
from .projects import selected

SOURCES = ("COD", "MP", "OQMD", "AFLOW")
MAX_AGE = 300
MAX_BYTES = 8 << 20


def require_network(name):
    from xrd_finder.services.network import ensure_online_allowed
    from xrd_finder.platform.plugins.online_catalog import _offline
    ensure_online_allowed(name)
    if _offline():
        raise ValueError(f"{name} is unavailable in offline mode.")


def request(name, operation):
    """Let Core lend the CPU while we wait for the remote service."""
    require_network(name)
    checkpoint()
    stop = Event()
    parent = current_cancel_event.get()

    def call():
        token = current_cancel_event.set(parent or stop)
        try:
            return operation()
        finally:
            current_cancel_event.reset(token)
    try:
        data = drive_queue(call, stop)
    except CancelledError as exc:
        raise JobCancelled() from exc
    checkpoint()
    return data


@document_cache(maxsize=1)
def recent():
    # A session-local, bounded cache. Neither API credentials nor provider URLs
    # are serialized into the document, its history or a saved project.
    return OrderedDict()


def identity(options):
    name = options["source"]
    config = None
    if name == "COD":
        from xrd_finder.services.cod_mirrors import cod_mirror_bases
        config = cod_mirror_bases()
    if name == "MP":
        key = os.getenv("MP_API_KEY") or os.getenv("MAPI_KEY") or ""
        config = sha256(key.encode()).digest()
    return name, options["query"].strip(), options["limit"], config


def lookup(options):
    key = identity(options)
    store = recent()
    if key in store:
        expires, _, entries = store[key]
        if monotonic() < expires:
            store.move_to_end(key)
            return entries
        del store[key]
    return None


def entry_id(source, entry):
    return str(entry.cod_id if source == "COD" else entry.material_id if source == "MP" else entry.entry_id)


def mp_labels(entry):
    from xrd_finder.services.reference_labels import mp_reference_labels
    return mp_reference_labels({"theoretical": getattr(entry, "theoretical", None),
                                "database_IDs": getattr(entry, "database_ids", {})})


def local_details(cards):
    """Read readiness, labels and I/Ic in batches. Never load atomic coordinates here."""
    from xrd_finder.services.candidate_rows import CandidateRowFormatter
    try:
        db = library.cache()
    except ValueError:
        return [], [], {}
    keys = [tuple(card[:2]) for card in cards]
    states = db.preparation_states(keys)
    ready = [code for (_, code), info in states.items() if info.ready]
    files = [code for (_, code), info in states.items() if info.cif_path and Path(info.cif_path).is_file()]
    info = db.iic_entries(keys)
    formatter = CandidateRowFormatter(db)
    for card, key in zip(cards, keys):
        item = info.get(key)
        if item and key in states and states[key].ready:
            card[7] = formatter.display_iic(item.iic, item.derived_version, item.iic_method)
    return ready, files, db.reference_label_store.get_many(keys)


def search(state, params):
    name = params["source"]
    require_network(name)
    query = params["query"].strip()
    if not query:
        raise ValueError("Enter a database query.")
    key = identity(params)
    entries = lookup(params) if params.get("refresh") != "yes" else None
    if entries is None:
        progress(f"{name} · Searching", 0, None)
        service = library.online_service(name)
        entries = request(name, lambda: service.search_text(query, limit=params["limit"]))
        entries = tuple(entries[:params["limit"]])
        # OQMD can supply full structures with its search results. Keep the
        # hints only in this short-lived copy of the ordered provider response.
        size = sum(512 + len(repr(entry).encode()) for entry in entries)
        store = recent()
        store.pop(key, None)
        if entries and size <= MAX_BYTES:
            while len(store) >= 12 or sum(item[1] for item in store.values()) + size > MAX_BYTES:
                store.popitem(last=False)
            store[key] = monotonic() + MAX_AGE, size, entries
    else:
        progress(f"{name} · Cached search", len(entries), len(entries))
    cards = [[name, entry_id(name, e), e.formula, e.name or getattr(e, "mineral", ""),
              e.spacegroup, "", "", ""] for e in entries]
    ready, files, labels = local_details(cards)
    if name == "MP":
        labels.update({("MP", entry_id(name, e)): mp_labels(e) for e in entries})
    row = selected(state, params)
    library.candidates(state, row, params, cards, label_data=labels)
    state["filters"][row["id"]].update(online_ready=ready, online_files=files)


def download(service, name, cards, hints, folder):
    """One ZIP/summary call for a selected COD/MP range. Single cards stay single."""
    ids = list(cards)
    progress(f"{name} · Downloading CIF", 0, len(ids))
    if name in ("COD", "MP") and len(ids) > 1:
        result = request(name, lambda: service.download_cifs(
            ids, folder, cancelled=library.cancelled, progress=progress))
        return result.paths, dict(result.errors)
    paths, errors = {}, {}
    consecutive_failures = 0
    for pos, code in enumerate(ids):
        checkpoint()
        if consecutive_failures >= 2:
            errors.update({key:"Retry after connection failures" for key in ids[pos:]})
            break
        options = {}
        if name in ("AFLOW", "OQMD"):
            options = dict(url_hint=getattr(hints.get(code), "url_hint", ""), formula_hint=cards[code][2])
        try:
            # Two provider IDs may share a sanitized filename. Never let one
            # entry reuse another entry's just-downloaded CIF.
            target = folder / str(pos)
            target.mkdir()
            path = request(name, lambda: service.download_cif(code, target, **options))
            paths[code] = path
            consecutive_failures = 0
        except (OSError, ValueError, RuntimeError) as exc:
            errors[code] = str(exc)
            consecutive_failures += 1
        progress(f"{name} · Downloading CIF", pos+1, len(ids))
    return paths, errors


def prepare_files(name, rows, options):
    """Write finished cards in small transactions. A retry resumes from the local index."""
    from xrd_finder.services.cod_inorganic_library import current_preparation
    from xrd_finder.services.cod_cif_store import atomic_save_cif, lock_cifs
    from xrd_finder.services.cod_bulk import _validate_cif, MAX_CIF_BYTES
    if name not in SOURCES or any(card[0] != name for card in rows):
        raise ValueError("Choose cards from a single online database.")
    cards = {card[1]: card for card in rows}
    try:
        local = library.cache()
    except ValueError:
        local = None
    keys = [(name, code) for code in cards]
    states = local.preparation_states(keys) if local else {}
    records = local.iic_entries(states) if states else {}
    paths, todo, errors = {}, {}, {}
    for code, card in cards.items():
        checkpoint()
        info = states.get((name, code))
        if info and info.cif_path and Path(info.cif_path).is_file():
            path = paths[code] = Path(info.cif_path)
            if (info.ready and path.stat().st_size <= MAX_CIF_BYTES
                    and current_preparation(path, records.get((name, code)), covered=True,
                                            calculated_iic=local.calculated_iic)):
                continue
        todo[code] = card
    if not todo:
        return paths, errors

    hints = {}
    if options.get("source") == name:
        hints = {entry_id(name, e): e for e in lookup(options) or ()}
    missing = {code:card for code, card in todo.items() if code not in paths}
    with TemporaryDirectory() as temp:
        if missing:
            require_network(name)
            fetched, errors = download(library.online_service(name), name, missing, hints, Path(temp))
            paths.update(fetched)

        db = library.cache(write=True) if paths else None

        def calculate(code):
            path = Path(paths[code])
            if not path.is_file() or not 0 < path.stat().st_size <= MAX_CIF_BYTES:
                return None, "Invalid CIF file size"
            if name == "COD":
                try:
                    _validate_cif(path.read_bytes(), code)
                except ValueError as exc:
                    return None, str(exc)
            # A separate calculation service per worker, with no concurrent writers.
            worker = db.for_worker()
            prepared = worker.prepare_cif(path, name, code, fallback=hints.get(code) if name == "COD" else None)
            if not prepared:
                return None, worker._last_reference_preparation_error
            entry, labels = prepared
            if name == "MP" and code in hints:
                labels = mp_labels(hints[code])
            return (entry, labels), ""

        keys = [code for code in todo if code in paths]
        for code in todo:
            if code not in paths:
                errors.setdefault(code, "No CIF returned")
        for start in range(0, len(keys), 8):
            block = keys[start:start+8]
            progress(f"{name} · Preparing reflections", start, len(keys))
            results = map_calculations(calculate, block, block_size=1, memory_bytes=64 << 20)
            pending = []
            for code, (prepared, error) in zip(block, results, strict=True):
                checkpoint()
                if not prepared:
                    errors[code] = error
                    paths.pop(code)
                    continue
                entry, labels = prepared
                if code in missing:
                    data = Path(entry.cif_path).read_bytes()
                    target = db.root / "online_cif" / name / (sha256(data).hexdigest() + ".cif")
                    with lock_cifs([target], check_cancelled=checkpoint):
                        if not target.exists() or target.read_bytes() != data:
                            atomic_save_cif(target, data)
                    entry.cif_path = str(target)
                    paths[code] = target
                pending.append((dict(id=code, ready=False), (entry, labels)))
            if pending:
                from xrd_finder.services.cod_inorganic_worker import store_prepared_batch
                checkpoint()
                statuses = [status for status, _ in pending]
                with closing(db._connect()) as conn:
                    store_prepared_batch(db, conn, pending)
                for status in statuses:
                    if not status["ready"]:
                        errors[status["id"]] = status.get("error") or "Could not save CIF"
                        paths.pop(status["id"])
            progress(f"{name} · Preparing reflections", start+len(block), len(keys))
    if not paths:
        code = next(iter(errors))
        raise ValueError(f"{name} {code} · {errors[code]}")
    return paths, errors


def update_details(state, row):
    key = row["id"]
    options = state["filters"][key]
    # Keep the provider's order and only recalculate this scan.
    cards = [list(c) for c in state["candidates"][key]]
    ready, files, labels = local_details(cards)
    options.update(online_ready=ready, online_files=files)
    state["candidates"][key] = cards
    state["candidate_labels"][key].update(library.reference_labels(labels))
    state.get("entry_cards", {}).pop(key, None)
    state.get("profile_ranking", {}).pop(key, None)


def prepare(state, params):
    from .presentation import candidate_rows
    row = selected(state, params)
    key = row["id"]
    options = state.get("filters", {}).get(key, {})
    if options.get("source") not in SOURCES:
        raise ValueError("Run Online search first.")
    cards, _ = candidate_rows(row, state)
    start = params["number"] - 1
    if not 0 <= start < len(cards):
        raise ValueError("Select a candidate.")
    chosen = cards[start:start+params["count"]]
    paths, errors = prepare_files(options["source"], chosen, options)
    update_details(state, row)
    if len(row["x"]) > 1 and not row["metadata"].get("peak_list"):
        library.refresh_scores(state, params, after_fit=True)
    summary = library.table([("id", "ID", "text"), ("state", "Status", "text")],
        [(c[1], "Ready" if c[1] in paths else "Failed") for c in chosen])
    progress(f"{options['source']} · Ready {len(paths)} · Failed {len(errors)}",
             len(paths) + len(errors), len(paths) + len(errors))
    library.publish(state, row, "prepare_online", params, [
        ("prepared", "CIF", summary),
        ("candidates", "Кандидаты", library.candidate_table(state["candidates"][key], state["candidate_labels"][key]))])
