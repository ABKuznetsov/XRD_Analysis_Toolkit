"""Partial edits of a selected record, independent of any desktop toolkit."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DraftUpdate:
    """Local field dependencies evaluated without submitting a project action."""
    updates: dict[str, str] = field(default_factory=dict)
    hidden: set[str] = field(default_factory=set)
    notes: dict[str, str] = field(default_factory=dict)
    defaults: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RecordEditor:
    pages: tuple[tuple[str, str], ...]
    selectors: tuple[str, ...] = ()
    section: str | tuple[str, ...] = ""
    submit_selection: bool = False
    axis_field: str = ""
    diagram: bool = False
    hidden: tuple[str, ...] = ()


class RecordForm:
    """An editor sends only changed values. Never round untouched scientific data."""

    def __init__(self, action, records, initial=None):
        self.action = action
        self.records = records
        self.axis = action.editor.axis_field
        self.point = None
        self.preview_axis = None
        self.drawing = None
        self.draft = None
        self.library = None
        self.pages = []
        pages = dict(action.editor.pages)
        for field in action.parameters:
            if field.id in action.editor.selectors or field.id in action.editor.hidden:
                continue
            if field.id in pages:
                self.pages.append((pages[field.id], []))
            if not self.pages:
                raise ValueError(f"{action.id} · не задана вкладка для поля {field.id}")
            self.pages[-1][1].append(field)
        if not records:
            raise ValueError("Нет записей для редактирования.")
        self.initial_index = next((i for i, r in enumerate(records)
                                   if all(r["values"].get(k) == initial[k] for k in action.editor.selectors
                                          if initial and k in initial)), 0)

    def align(self, target):
        return float(self.records[0]["values"][self.axis]) + self.point - float(target)

    def values(self, index):
        return self.field_values(self.records[index]["values"])

    def field_values(self, record):
        return {p.id: str(record.get(p.id, p.default)) for _, fields in self.pages for p in fields}

    def baseline(self, index):
        return self.library.baseline() if self.library else self.values(index)

    def changes(self, index, values):
        result = self.edits(index, values)
        if self.library:
            result.update(self.library.selection())
        return result if self.action.editor.submit_selection or result.keys() - set(self.action.editor.selectors) else None

    def edits(self, index, values):
        from .desktop import parse_value
        original = self.baseline(index)
        update = self.draft(original, values, None) if self.draft else DraftUpdate()
        # A preset can change the baseline without changing every record in a batch.
        original.update(update.defaults)
        current = self.records[index]["values"]
        result = {k: current[k] for k in self.action.editor.selectors}
        for _, fields in self.pages:
            for field in fields:
                key = field.id
                if key not in update.hidden and values[key] != original[key]:
                    try:
                        result[key] = field.normalize(parse_value(field, values[key]))
                    except (ValueError, TypeError) as exc:
                        raise ValueError(f"{field.label} · {exc}") from exc
        return result
