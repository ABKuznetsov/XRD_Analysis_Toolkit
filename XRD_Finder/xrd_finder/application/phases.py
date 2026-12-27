"""Project CIFs and scan-local working sets. All edits run in the current Core revision."""
from copy import deepcopy
from pathlib import Path

from xrd_finder.platform.cancellation import checkpoint

from .projects import reference, selected, unpack_asset


def remember(state, ref):
    if "lines" in ref:
        raise ValueError("Choose a CIF structure.")
    phases = state.setdefault("project_phases", [])
    if not any(r["asset"] == ref["asset"] for r in phases):
        phases.append(deepcopy({k:v for k,v in ref.items() if k not in ("pattern","profile_visible")}))


def add_file(state, params):
    remember(state, reference(Path(params["path"])))


def add_candidate(state, params):
    from .library import candidate, candidate_file
    row, card = candidate(state, params)
    with candidate_file(state, row, card) as path:
        remember(state, reference(path, card[3] or card[2] or card[1],
                                  {"Source": card[0], "Entry": card[1], "I/Ic": card[7]}))


def keep_selected(state, params):
    from .structures import phase
    remember(state, phase(selected(state, params), params))


def project_index(state, params):
    index = params["number"] - 1
    if not 0 <= index < len(state.get("project_phases", ())):
        raise ValueError("Select a project phase.")
    return index


def forget(state, params):
    index = project_index(state, params)
    state["project_phases"].pop(index)


def set_phase(row, new, replace=0):
    refs = row["metadata"].setdefault("references", [])
    if not 0 <= replace <= len(refs):
        raise ValueError("Select a phase.")
    if any(r["asset"] == new["asset"] for r in refs):
        raise ValueError("This phase is already in the working set.")
    if replace:
        refs[replace-1] = new
    else:
        refs.append(new)


def use(state, params):
    index = project_index(state, params)
    ref = deepcopy(state["project_phases"][index])
    for key in ("project_id", "archive"):
        ref.pop(key, None)
    set_phase(selected(state, params), ref, params.get("replace", 0))


def replace_candidate(state, params):
    from .library import accept
    row = selected(state, params)
    refs = row["metadata"]["references"]
    if not 1 <= params["replace"] <= len(refs):
        raise ValueError("Select a phase.")
    count = len(refs)
    # Resolve the selected card exactly as Accept does, including PDF-2. The
    # caller publishes only the final state and performs a single joint Fit.
    accept(state, dict(params, download="no"))
    if len(refs) == count:
        raise ValueError("This phase is already in the working set.")
    refs[params["replace"]-1] = refs.pop()


def archive_removed(row, before):
    """Keep the original slot, appearance and size for explicit restoration."""
    meta = row["metadata"]
    active = {r["asset"] for r in meta.get("references", ())}
    resolved = {(r["source"], r["entry"]) for r in meta.get("references", ()) if not r.get("missing_lines")}
    removed = [(i, r) for i, r in enumerate(before) if r["asset"] not in active
               and not (r.get("missing_lines") and (r["source"], r["entry"]) in resolved)]
    if not removed and not meta.get("removed_phases"):
        return
    changed = active | {r["asset"] for _, r in removed}
    saved = [entry for entry in meta.get("removed_phases", ()) if entry["ref"]["asset"] not in changed]
    saved.extend(dict(index=i, ref=ref) for i, ref in removed)
    if saved:
        meta["removed_phases"] = saved
    else:
        meta.pop("removed_phases", None)


def restore(state, params):
    meta = selected(state, params)["metadata"]
    history = meta.get("removed_phases", ())
    if not 1 <= params["number"] <= len(history):
        raise ValueError("Select a removed phase.")
    entry = history[params["number"]-1]
    refs = meta.setdefault("references", [])
    refs.insert(min(entry["index"], len(refs)), deepcopy(entry["ref"]))


def records(refs):
    return [dict(label=f"{i}. {r.get('display_name') or r['name']} · {r['source']} {r['entry']}",
                 values=dict(number=i)) for i, r in enumerate(refs, 1)]


def import_project_phases(state, project, archive):
    for phase in project.phases:
        checkpoint()
        if not phase.source_path or not Path(phase.source_path).is_file():
            continue
        try:
            ref = reference(phase.source_path, phase.name, phase.metadata)
        except (ValueError, OSError):
            # Preserve unsupported legacy objects in the original archive.
            continue
        ref.update(project_id=phase.id, archive=archive)
        if archive == state["archives"][0]:
            state.setdefault("managed_phase_ids", []).append(phase.id)
            state.setdefault("project_phases", []).append(ref)
        else:
            remember(state, ref)


def write_project_phases(state, project, store, folder, primary):
    """Preserve legacy identities and metadata, including unmanaged objects."""
    from xrd_finder.io.cif_loader import create_phase_from_cif
    phases = state.get("project_phases", ())
    managed = set(state.get("managed_phase_ids", ()))
    kept = {p["project_id"] for p in phases if p.get("archive") == primary and p.get("project_id")}
    removed = managed - kept
    if removed:
        project.phases = [p for p in project.phases if p.id not in removed]
        project.structures = [s for s in project.structures if s.phase_id not in removed]
    for i, ref in enumerate(phases):
        checkpoint()
        if ref.get("project_id") in kept and ref.get("archive") == primary:
            continue
        path = unpack_asset(store, ref["asset"], folder / f"project-{i}.cif")
        phase, structure = create_phase_from_cif(path)
        phase.name = structure.name = ref.get("display_name") or ref["name"]
        phase.metadata.update({"Source": ref["source"], "Entry": ref["entry"], "I/Ic": ref["iic"]})
        project.phases.append(phase)
        project.structures.append(structure)
    return removed
