"""Bindings and presentation state for a searchable catalog with a selection."""
from dataclasses import dataclass
from .catalog_workbench import Workbench, WorkbenchModel


@dataclass(frozen=True, slots=True)
class Catalog:
    title: str
    results_title: str
    selected_title: str
    detail_title: str
    cells: tuple[tuple[str, int, int], ...]
    columns: tuple[str, ...]
    selected_columns: tuple[str, ...]
    search: str
    accept: str
    remove: str
    tools: tuple[tuple[str, str], ...]
    selection_tools: tuple[tuple[str, str], ...]
    quick_groups: tuple[tuple[str, str], ...]
    search_fields: tuple[str, ...] = ("query", "include", "exclude")
    number_field: str = "number"
    choice_fields: tuple[str, ...] = ()
    lookup_defaults: tuple[tuple[str, str], ...] = ()
    column_widths: tuple[int, ...] = ()
    selected_widths: tuple[int, ...] = ()

    workbench: Workbench | None = None

    @property
    def actions(self):
        extra = (self.workbench.order, self.workbench.instrument) if self.workbench else ()
        if self.workbench:
            extra += tuple(k for k,_,_ in (*self.workbench.phase_menu, *self.workbench.reference_menu, *self.workbench.candidate_menu))
            extra += self.workbench.point_actions or ()
            extra += self.workbench.project_menu
            if self.workbench.note_action:
                extra += (self.workbench.note_action,)
            if self.workbench.series_action:
                extra += (self.workbench.series_action,)
            if self.workbench.restore:
                extra += (self.workbench.restore,)
        return (self.search, self.accept, self.remove, *extra, *(k for k, _ in self.tools + self.selection_tools))


class CatalogModel:
    colors = {"required": "#315f92", "optional": "#0f8a75", "excluded": "#9b1b59"}
    legend = "Синий — обязательный · зелёный — любой · розовый — исключён"
    tip = "Левая кнопка — обязателен, правая — исключён. Повторный щелчок снимает условие."

    def __init__(self, desktop):
        self.desktop = desktop
        self.filters = {}
        self.token = None
        self.data = {}
        self.work = None
        self.retranslate()
        self.work = WorkbenchModel(self) if self.spec.workbench else None

    def retranslate(self):
        desktop = self.desktop
        self.spec = desktop.spec.catalog
        if self.spec.workbench:
            self.tip = desktop.host.text("Left-click to require an element. Right-click to exclude it. Click again to clear.")
        if self.work:
            self.work.spec = self.spec.workbench
            self.work.labels = dict(self.work.spec.labels)
        self.actions = {a.id: a for a in desktop.spec.actions_for("catalog")}
        self.choices = tuple(p for p in self.actions[self.spec.search].parameters
                             if p.id in self.spec.choice_fields and p.kind == "choice")

    def update(self, item):
        self.data = item.get("presentation", {}).get("catalog", {})
        token = (self.data.get("origin", item.get("id")), self.data.get("filters"),
                 self.data.get("query"), self.data.get("options"))
        if self.token != token:
            self.token = token
            self.filters = dict(self.data.get("filters", {}))
            return True
        return False

    def toggle(self, symbol, exclude=False):
        target = "excluded" if exclude else "required"
        self.filters[symbol] = "optional" if self.filters.get(symbol) == target else target

    def color(self, symbol):
        return self.colors.get(self.filters.get(symbol), self.colors["optional"])

    def others(self):
        return "optional" if any(v == "excluded" for v in self.filters.values()) else "excluded"

    def toggle_others(self):
        target = self.others()
        for symbol, _, _ in self.spec.cells:
            if self.filters.get(symbol) != "required":
                self.filters[symbol] = target

    def search_values(self, query):
        def symbols(value):
            return " ".join(k for k, v in self.filters.items() if v == value)
        return dict(zip(self.spec.search_fields, (query, symbols("required"), symbols("excluded"))))

    def trigger(self, key, *, index=None, query="", options=None, lookup=False, **overrides):
        action = self.actions[key]
        params = {p.id: p.default for p in action.parameters if p.kind not in ("file", "directory", "table")}
        if key == self.spec.search:
            params.update(self.search_values(query))
            params.update(options or {})
            if lookup and not (self.work and self.work.marking):
                params.update(self.spec.lookup_defaults)
        if key in (self.spec.accept, self.spec.remove):
            if index is None or index < 0:
                return
            if self.work and key == self.spec.accept:
                index = self.work.source_index(index)
                if index is None:
                    return
            if key == self.spec.accept and self.data.get("online") and not self.data["has_cif"][index]:
                # The shared action form asks before fetching a missing structure.
                params.pop("download", None)
            params[self.spec.number_field] = index + 1
        self.desktop.start(action, {**params, **overrides}, source="catalog")
