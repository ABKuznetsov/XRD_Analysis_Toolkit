"""Named XPFF collections. Each pattern owns its phases, profile and results."""
from copy import deepcopy
from uuid import uuid4

from xrd_finder.platform.cancellation import checkpoint
from . import instruments, projects


def add(state, params):
    name = params["name"].strip()
    if not name or name in state.get("series_names", ()) or any(
            row["metadata"].get("group") == name for row in state["series"]):
        raise ValueError("Choose a new series name.")
    state.setdefault("series_names", []).append(name)
    state.setdefault("series_ids", {})[name] = "series_" + uuid4().hex


def note(state, params):
    """IDs own notes. Moving or renaming a scan never transfers its text."""
    name, target, text = params["series"], params["target"], params["text"]
    if name:
        if name not in state.get("series_names", ()) and not any(
                r["metadata"].get("group") == name for r in state["series"]):
            raise ValueError("Select an existing series.")
        ids = state.setdefault("series_ids", {})
        if name not in ids:
            ids[name] = "series_" + uuid4().hex
        if target and target != ids[name]:
            raise ValueError("The selected series has changed.")
        notes = state.setdefault("series_notes", {})
        if text:
            notes[ids[name]] = text
        else:
            notes.pop(ids[name], None)
        return
    key = target or params.get("selection")
    row = next((r for r in state["series"] if r["id"] == key), None)
    if row is None:
        raise ValueError("Select a pattern.")
    row["metadata"]["notes"] = text


def copy_pattern(state, params):
    from . import ITEM_SECTIONS
    source = projects.selected(state, params)
    name = params["name"].strip()
    if not name:
        raise ValueError("Enter a series name.")
    names = {r["name"] for r in state["series"] if r["metadata"].get("group") == name}
    if not names and name not in state.get("series_names", ()):
        add(state, params)
    row = deepcopy(source)
    row["id"] = uuid4().hex
    meta = row["metadata"]
    meta.update(group=name, active=False, parent=source["id"])
    for ref in meta.get("references", ()):
        ref["local"] = True
    index = 1
    while row["name"] in names:
        suffix = "copy" if index == 1 else f"copy {index}"
        row["name"] = f'{source["name"]} ({suffix})'
        index += 1
    for section in ITEM_SECTIONS:
        values = state.get(section, {})
        if source["id"] in values:
            values[row["id"]] = deepcopy(values[source["id"]])
    state["series"].append(row)


def transfer(state, params):
    """The selected scan is the destination. Never infer a zero shift from the donor."""
    from . import edit
    from .analysis import instrument
    rows = state["series"]
    if not 1 <= params["source"] <= len(rows):
        raise ValueError("Choose a source pattern.")
    source = rows[params["source"] - 1]
    target = projects.selected(state, params)
    group = target["metadata"].get("group")
    scope = params.get("scope", "pattern")
    if scope == "series" and not group:
        raise ValueError("Select a pattern in a series.")
    profile = instrument(source)

    @edit
    def apply(state, args):
        row = projects.selected(state, args)
        instruments.apply_profile(row, profile)

    for row in rows:
        checkpoint()
        if row is source or (scope == "pattern" and row is not target):
            continue
        if scope == "series" and row["metadata"].get("group") != group:
            continue
        if instrument(row) != profile:
            apply(state, dict(selection=row["id"]))
