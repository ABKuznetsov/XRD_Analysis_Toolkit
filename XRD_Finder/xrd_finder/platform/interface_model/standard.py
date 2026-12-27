"""Immutable logical controls and bindings shared by all clients."""
from .record_editor import RecordEditor
from dataclasses import dataclass
import re

from .parameters import ChoiceParameter, DirectoryParameter, FileParameter, ParameterSpec, TextParameter
from ..workspace import Workspace
from .catalog_view import Catalog
from ..plugins.presentation import PanelDescriptor


@dataclass(frozen=True, slots=True)
class FrontendCapabilities:
    canvas: bool = True
    file_picker: bool = True
    text_prompt: bool = True
    tables: bool = True


@dataclass(frozen=True, slots=True)
class ActionDescriptor:
    id: str
    label: str
    description: str
    parameters: tuple[ParameterSpec | ChoiceParameter | FileParameter | DirectoryParameter | TextParameter, ...]
    selected: bool
    point: bool
    placement: str
    reveal: str = ""
    batch: bool = False
    preview: bool = False
    input_kind: str = ""
    group: str = ""
    shortcut: str = ""
    editor: RecordEditor | None = None
    confirm_preview: bool = False


@dataclass(frozen=True, slots=True)
class Control:
    id: str
    label: str
    shortcut: str = ""
    menu: str = "project"
    toolbar: bool = True


COMMANDS = (
    Control("new", 'New', "Ctrl+N"),
    Control("open", 'Open…', "Ctrl+O"),
    Control("save", 'Save', "Ctrl+S"),
    Control("save_as", 'Save as…', "Ctrl+Shift+S", toolbar=False),
    Control("history", 'Revision history…', toolbar=False),
    Control("undo", 'Undo', "Ctrl+Z", "edit"),
    Control("redo", 'Redo', "Ctrl+Shift+Z", "edit"),
)


# Project edits have a menu entry and a second binding on the selected object.
PROJECT_EDITS = (
    Control("group", 'Move to series…', menu="edit", toolbar=False),
    Control("duplicate", 'Duplicate', menu="edit", toolbar=False),
    Control("sort", 'Sort by name', menu="edit", toolbar=False),
    Control("rename", 'Rename…', "F2", "edit", False),
    Control("delete", 'Delete pattern', "Delete", "edit", False),
)


@dataclass(frozen=True, slots=True)
class ActionMenu:
    """An application menu references registered action IDs in display order."""

    id: str
    label: str
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Interface:
    """Общее описание программы. Здесь нет виджетов и обработчиков.

    Пример параметра Application для действия calculate с reveal="report".

        interface=Interface(
            menus=(ActionMenu("analysis", "Анализ", ("calculate",)),),
            panels=(PanelDescriptor("summary", "Итог", "report"),),
        )

    Остальные действия попадут в стандартное меню. Workspace задаёт размеры
    и оси, Action задаёт поля, размещение, доступность и обработчик. Панель
    получает содержимое указанного раздела из текущего снимка документа.
    """

    menus: tuple[ActionMenu, ...] = ()
    panels: tuple[PanelDescriptor, ...] = ()
    catalog: Catalog | None = None
    shortcuts: tuple[tuple[str, str], ...] = ()
    icon: str = ""

    def __post_init__(self):
        reserved = {"project", "edit", "actions", "parameters", "properties", "events",
                    "workbench", "workspace", "inspector", "plot", "table", "text", "center",
                    "document", "menus", "toolbar", "jobs"}
        assigned = set()
        for item in (*self.menus, *self.panels):
            if (not re.fullmatch(r"[a-z][a-z0-9_.-]*", item.id) or item.id.startswith("menu.")
                    or item.id in reserved or not item.label.strip()):
                raise ValueError(f"Invalid or duplicate interface ID: {item.id}")
            reserved.add(item.id)
        for menu in self.menus:
            if not menu.actions or len(set(menu.actions)) != len(menu.actions) or assigned.intersection(menu.actions):
                raise ValueError(f"Declare each action in one menu: {menu.id}")
            assigned.update(menu.actions)
        for panel in self.panels:
            if not panel.section.strip():
                raise ValueError("A panel needs a project section.")


@dataclass(frozen=True, slots=True)
class Menu:
    id: str
    label: str


@dataclass(frozen=True, slots=True)
class InterfaceSpec:
    app_id: str
    title: str
    version: str
    suffix: str
    workspace: Workspace | None
    actions: tuple[ActionDescriptor, ...]
    commands: tuple[Control, ...]
    panes: tuple[str, ...]
    tabs: tuple[str, ...]
    bindings: tuple[tuple[str, tuple[str, ...]], ...]
    capabilities: FrontendCapabilities
    panels: tuple[PanelDescriptor, ...] = ()
    menus: tuple[Menu, ...] = ()

    catalog: Catalog | None = None
    icon: str = ""

    @property
    def groups(self):
        return tuple(dict.fromkeys(action.group for action in self.actions if action.group))

    def keys(self, source):
        return dict(self.bindings).get(source, ())

    def accepts(self, source, command):
        return command in self.keys(source)

    def commands_for(self, source):
        commands = {c.id: c for c in self.commands}
        return tuple(commands[key] for key in self.keys(source) if key in commands)

    def actions_for(self, source):
        actions = {"action:" + a.id: a for a in self.actions}
        return tuple(actions[key] for key in self.keys(source) if key in actions)

    def source_for(self, key):
        """Default logical source for a command without a native widget."""
        return next((source for source, keys in self.bindings if key in keys), None)


# Compatibility for existing providers.
DesktopInterfaceSpec = InterfaceSpec


def describe(app, actions, capabilities, panels=()):
    interface = app.interface or Interface()
    panels = (*interface.panels, *panels)
    if len({panel.id for panel in panels}) != len(panels):
        raise ValueError("Duplicate application and plugin panel ID.")
    descriptors = tuple(ActionDescriptor(a.id, a.label, a.description, a.parameters, a.selected,
                                         a.point, a.placement, a.reveal, a.batch, a.preview, a.input_kind, a.group, dict(interface.shortcuts).get(a.id, ""), a.editor, a.confirmation is not None) for a in actions.values()
                        if capabilities.file_picker or not any(p.kind in ("file", "directory", "table") for p in a.parameters))
    commands = tuple(c for c in COMMANDS if capabilities.file_picker or c.id not in {"open", "save_as"})
    if app.series_summary and capabilities.tables:
        commands += (Control("series_summary", "Series summary…", toolbar=False),)
    edits = tuple(c for c in PROJECT_EDITS if app.workspace and
                  (capabilities.text_prompt or c.id not in {"rename", "group"}))
    commands += edits
    menus = [Menu("menu.project", "File"), Menu("menu.edit", 'Edit'), Menu("menu.actions", 'Actions')]
    routes = {
        "toolbar": [c.id for c in commands if c.toolbar],
        "menu.project": [c.id for c in commands if c.menu == "project"],
        "menu.edit": [c.id for c in commands if c.menu == "edit"],
        "parameters": [],
        "menu.actions": [],
        "jobs": ["cancel", "accept_preview", "discard_preview"],
    }
    panes = ("document", "inspector")
    tabs = ("parameters", "events")
    if app.workspace:
        detail = "table" if capabilities.tables else "text"
        panes = ("project", "plot", detail, "inspector") if capabilities.canvas else ("project", detail, "inspector")
        tabs = ("parameters", "properties", "events")
        routes["project"] = ["select", "select_many", *(c.id for c in edits)]
        routes[detail] = ["point"] + (["export_csv"] if capabilities.file_picker else [])
        if capabilities.canvas:
            routes["plot"] = ["point", "compare", "grid"]
    available = {action.id for action in descriptors}
    assigned = set()
    for menu in interface.menus:
        missing = set(menu.actions) - actions.keys()
        if missing:
            raise ValueError(f"Unknown action in {menu.id}: {sorted(missing)}")
        source = "menu." + menu.id
        entries = ["action:" + key for key in menu.actions if key in available]
        if entries:
            menus.append(Menu(source, menu.label))
            routes[source] = entries
        assigned.update(menu.actions)
    for action in descriptors:
        key = "action:" + action.id
        if action.placement == "catalog":
            if not interface.catalog or action.id not in interface.catalog.actions:
                raise ValueError(f"No catalog binding for {action.id}")
            continue
        if action.id not in assigned:
            routes["menu.actions"].append(key)
        routes["parameters" if action.placement == "panel" else "toolbar"].append(key)
    if interface.catalog:
        catalog = interface.catalog
        routes["catalog"] = ["action:" + key for key in dict.fromkeys(catalog.actions) if key in available]
        tabs = ("catalog", "parameters", "properties") if catalog.workbench else ("catalog", *tabs)
    return InterfaceSpec(
        app.app_id, app.title, app.version, app.suffix, app.workspace, descriptors,
        commands, panes, tabs + tuple(p.id for p in panels),
        tuple((k, tuple(v)) for k, v in routes.items()), capabilities, panels, tuple(menus), interface.catalog, interface.icon,
    )
