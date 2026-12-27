"""One editor binding for both tree clients. The target is captured before typing."""
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class NoteView:
    series: str
    target: str
    title: str
    text: str


class TreeNotes:
    def __init__(self, desktop):
        self.desktop = desktop
        self.current = None
        self.writing = False

    def sync(self):
        desktop = self.desktop
        panel = getattr(desktop.view, "note_editor", None)
        if panel is None or self.writing:
            return
        model = desktop.view.catalog.model.work
        view = desktop.current
        scans = desktop.host.read_tree_notes()
        sections = dict(view.sections)
        ids = json.loads(sections.get("series_ids", "{}"))
        notes = json.loads(sections.get("series_notes", "{}"))
        parents = {name: notes.get(key, "") for name, key in ids.items()}
        group = model.selected_series(view)
        row = next((r for r in view.project_tree if r.id == view.selection), None)
        if group is not None:
            current = NoteView(group, ids.get(group, ""), group, parents.get(group, ""))
        elif row:
            current = NoteView("", row.id, row.name, scans.get(row.id, ""))
        else:
            current = None
        changed = current != self.current
        self.current = current
        panel.update_note(current, changed, bool(view.job))
        panel.mark({k for k, v in parents.items() if v.strip()},
                   {k for k, v in scans.items() if v.strip()})

    def flush(self):
        desktop = self.desktop
        item = self.current
        if not item or self.writing:
            return True
        value = desktop.view.note_editor.value()
        if value == item.text:
            return True
        self.writing = True
        try:
            receipt = desktop.client.send("action:"+desktop.workbench.note_action,
                dict(series=item.series, target=item.target, text=value), source="catalog")
            if not desktop._report(receipt):
                return False
            self.current = None
        finally:
            self.writing = False
        return True
