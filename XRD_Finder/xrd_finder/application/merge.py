"""Append Finder measurements from one XPFF revision in one Core action."""
from uuid import uuid4

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.app_paths import Profile
from xrd_finder.platform.core.document_history import materialize
from xrd_finder.platform.io.formats import CoreProjectFormat
from xrd_finder.platform.plugins.project_storage import BLOCK_BYTES, ProjectStorage, current_storage

from . import APP_ID, ITEM_SECTIONS
from .phases import remember
from .projects import import_legacy, unscored
from .storage import journal_file


def merge_xpff(state, path):
    # A damaged or incompatible journal must fail the action, never silently
    # downgrade to the less expressive compatibility view in the same file.
    with journal_file(path) as journal:
        if journal is None:
            source = {"series": []}
            import_legacy(source, {"path": path})
            _append(state, source)
            return
        profile = Profile(APP_ID, journal.parent.resolve())
        document = CoreProjectFormat(APP_ID).open_document(profile, journal)
        try:
            source = document.state()
            _copy_assets(source)
            # Detach vectors before the temporary source document is closed.
            _append(state, source)
        finally:
            document.close()


def _copy_assets(source):
    destination = current_storage()
    storage = ProjectStorage(source, destination.entry)
    existing = {asset.name: asset for asset in destination.list()}
    available = set()
    for asset in storage.list():
        checkpoint()
        if asset.format_id not in ("xrd.cif", "xrd.xpff"):
            continue
        if asset.name != asset.sha256 + "." + asset.format_id.split(".")[1]:
            raise ValueError("Invalid Finder attachment name.")
        saved = existing.get(asset.name)
        if saved is None:
            chunks = (storage.read(asset.name, start, min(BLOCK_BYTES, asset.size - start))
                      for start in range(0, asset.size, BLOCK_BYTES))
            saved = destination.put(asset.name, chunks, format_id=asset.format_id,
                                    schema_version=asset.schema_version, metadata=asset.metadata)
        if (saved.size, saved.sha256, saved.format_id) != (asset.size, asset.sha256, asset.format_id):
            raise ValueError("Damaged Finder attachment.")
        available.add(asset.name)
    needed = set(source.get("archives", ()))
    for structures in source.get("structures", {}).values():
        needed.update(structures.values())
    for row in source["series"]:
        meta = row["metadata"]
        if meta.get("xpff"):
            needed.add(meta["xpff"])
        refs = [*meta.get("references", ()), *(r["ref"] for r in meta.get("removed_phases", ()))]
        needed.update(r["asset"] for r in refs if "lines" not in r)
    needed.update(r["asset"] for r in source.get("project_phases", ()))
    if needed - available:
        raise ValueError("Missing Finder attachment.")


def _groups(state, source):
    def names(project):
        return dict.fromkeys([*project.get("series_names", ()),
                              *(row["metadata"].get("group") for row in project["series"])])
    taken = set(names(state))
    groups = {}
    for name in names(source):
        if not name:
            continue
        target, suffix = name, 2
        while target in taken:
            target = f"{name} ({suffix})"
            suffix += 1
        taken.add(target)
        groups[name] = target
        original = source.get("series_ids", {}).get(name)
        if original or name in source.get("series_names", ()) or target != name:
            ids = state.setdefault("series_ids", {})
            key = original if original and original not in ids.values() else "series_" + uuid4().hex
            ids[target] = key
            state.setdefault("series_names", []).append(target)
            note = source.get("series_notes", {}).get(original)
            if note:
                state.setdefault("series_notes", {})[key] = note
    return groups


def _append_catalogs(state, source):
    primary = not state.get("archives")
    for asset in source.get("archives", ()):
        archives = state.setdefault("archives", [])
        if asset not in archives:
            archives.append(asset)
    for section in ("structures", "catalog_labels", "legacy_summaries"):
        for asset, data in source.get(section, {}).items():
            state.setdefault(section, {}).setdefault(asset, materialize(data))
    for asset, cards in source.get("catalogs", {}).items():
        # Older Core projects may still have the legacy active scan's scores
        # in their shared catalog. Explicit per-scan results always win.
        if any(c[5] or c[6] for c in cards):
            active = [r["id"] for r in source["series"] if r["metadata"].get("xpff") == asset
                      and r["metadata"].get("active")]
            if len(active) == 1:
                source.setdefault("candidates", {}).setdefault(active[0], cards)
            cards = unscored(cards)
        existing = state.setdefault("catalogs", {}).setdefault(asset, materialize(cards))
        if any(c[5] or c[6] for c in existing):
            # Never inherit the destination's old scored catalog either.
            for row in source["series"]:
                if row["metadata"].get("xpff") == asset:
                    source.setdefault("candidates", {}).setdefault(row["id"], cards)
    if primary and "managed_phase_ids" in source:
        state["managed_phase_ids"] = materialize(source["managed_phase_ids"])
    for phase in source.get("project_phases", ()):
        if primary and phase.get("project_id") and phase.get("archive") == state["archives"][0]:
            state.setdefault("project_phases", []).append(materialize(phase))
        else:
            remember(state, materialize({k: v for k, v in phase.items() if k not in ("project_id", "archive")}))


def _append(state, source):
    ids = {row["id"]: uuid4().hex for row in source["series"]}
    if len(ids) != len(source["series"]):
        raise ValueError("Duplicate measurement ID in XPFF.")
    groups = _groups(state, source)
    _append_catalogs(state, source)
    occupied = bool(state["series"])
    existing = {r["asset"] for row in state["series"] for r in row["metadata"].get("references", ())}
    for item in source["series"]:
        checkpoint()
        row = materialize(item)
        old = row["id"]
        row["id"] = ids[old]
        meta = row["metadata"]
        if meta.get("group"):
            meta["group"] = groups[meta["group"]]
        parent = meta.pop("parent", None)
        if parent in ids:
            meta["parent"] = ids[parent]
        if occupied:
            meta["active"] = False
            # Apply the copy-series rule when a phase already belongs to the
            # target, so editing an imported label cannot rename the original.
            for ref in meta.get("references", ()):
                if ref["asset"] in existing:
                    ref["local"] = True
        state["series"].append(row)
        for section in ITEM_SECTIONS:
            values = source.get(section, {})
            if old in values:
                state.setdefault(section, {})[row["id"]] = materialize(values[old])

    for report, run in zip(source.get("results", ()), source.get("method_runs", ()), strict=True):
        if report.get("source_id") in ids:
            checkpoint()
            result, records = materialize(report), materialize(run)
            result["source_id"] = ids[result["source_id"]]
            for record in records:
                record["source_id"] = ids[record["source_id"]]
            state.setdefault("results", []).append(result)
            state.setdefault("method_runs", []).append(records)
