"""One application contract shared by scripts, the CLI and desktop frontends."""

from collections import deque
from collections.abc import Callable
from .interface_model.record_editor import RecordEditor
from dataclasses import dataclass, field
from copy import deepcopy
from .core.document_history import DocumentHistory, materialize, unchanged_copy, working_copy
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .interface_model.standard import Interface
    from .workspace import Workspace
    from .io.formats import DocumentFormat, SectionFormat
    from .component_updates import Distribution
    from .interface_model.learning import Step

from .cancellation import checkpoint
from .core.app_paths import Profile, validate_id
from .core.task_runtime import run_core_task
from .interface_model.parameters import ChoiceParameter, DirectoryParameter, FileParameter, ParameterSpec, TextParameter, normalize_parameters
from .plugins import ACTION, PluginRegistry
from .plugins.permissions import PermissionStore, TRUSTED_PYTHON, is_valid_contribution_id


def _always_available(state):
    return ""


def _no_validation(state):
    pass


@dataclass(frozen=True)
class Action:
    id: str
    label: str
    handler: Callable[[dict, dict], None]
    parameters: tuple[ParameterSpec | ChoiceParameter | FileParameter | DirectoryParameter | TextParameter, ...] = ()
    description: str = ""
    unavailable: Callable[[dict], str] = _always_available

    selected: bool = False
    placement: str = "panel"
    point: bool = False
    reveal: str = ""
    batch: bool = False
    preview: bool = False
    input_kind: str = ""
    group: str = ""
    editor: RecordEditor | None = None
    optional_selection: bool = False
    confirmation: Callable | None = None

    def __post_init__(self):
        if not is_valid_contribution_id(self.id) or not self.label or not callable(self.handler):
            raise ValueError(f"Invalid action {self.id!r}")
        if self.input_kind not in ("", "series", "grid") or self.input_kind and not (self.selected or self.point or self.optional_selection):
            raise ValueError("Declare the input kind on an action with a selected dataset.")
        if self.placement not in {"import", "example", "toolbar", "panel", "catalog"}:
            raise ValueError("Unknown placement.")
        if any(p.id in ("selection", "point") for p in self.parameters):
            raise ValueError("Reserved parameter ID.")
        if len(set(p.id for p in self.parameters)) != len(self.parameters):
            raise ValueError("Duplicate parameter ID.")


@dataclass(frozen=True)
class Application:
    app_id: str = "sci-platform"
    title: str = "Sci Platform"
    version: str = "0.4.0"
    actions: tuple[Action, ...] = ()
    initial: Callable[[], dict] = dict
    validate: Callable[[dict], None] = _no_validation
    suffix: str = ".scp"
    storage: "DocumentFormat | SectionFormat | None" = None
    workspace: "Workspace | None" = None
    topics: dict[str, tuple[str, str]] = field(default_factory=dict)
    lessons: tuple["Step", ...] = ()
    distribution: "Distribution | None" = None
    plugins: PluginRegistry = field(default_factory=PluginRegistry)
    languages: dict[str, dict[str, str]] = field(default_factory=dict)
    default_language: str = "ru"
    legacy_labels: dict[str, str] = field(default_factory=dict)
    # Only these parameters may have profile-wide defaults.
    preference_fields: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    methods: tuple = ()
    previews: dict[str, Callable] = field(default_factory=dict)
    present: Callable | None = None
    interface: "Interface | None" = None
    preferred_selection: Callable | None = None
    editor_records: Callable | None = None
    item_sections: tuple[str, ...] = ()  # per-dataset maps owned by document history
    item_unavailable: Callable[[str, dict, dict], str] | None = None
    editor_diagram: Callable | None = None
    empty_workspace: Callable | None = None
    prepare_plot: Callable | None = None
    present_comparison: Callable | None = None
    localized_presentation: bool = False  # present callbacks accept a UI-only tr keyword
    editor_drafts: dict[str, Callable] = field(default_factory=dict)
    editor_libraries: dict[str, Callable] = field(default_factory=dict)
    # Optional projection of the committed inputs used by one rendered row.
    presentation_inputs: Callable | None = None
    series_summary: Callable | None = None
    preview_plot: Callable | None = None
    preview_description: Callable | None = None

    def __post_init__(self):
        validate_id(self.app_id)
        if not self.title or not self.version or not self.suffix.startswith(".") or not self.suffix[1:].isalnum():
            raise ValueError("Invalid application metadata.")


@dataclass(frozen=True)
class Event:
    kind: str
    revision: int
    action_id: str = ""


class Session:
    """Single-owner document. Handlers work on detached copies, never the active state."""

    def __init__(self, app: Application, *, root=None):
        from .io.formats import CoreProjectFormat
        self.app = app
        self.storage = app.storage if app.storage is not None else CoreProjectFormat(app.app_id)
        self.profile = Profile.for_app(app.app_id, root)
        self.permissions = PermissionStore(self.profile.directory("plugins"))
        self.revision = 0
        self.events = deque(maxlen=256)
        from .methods import catalog, method_action
        self.methods, self.runtime, self._authorize = catalog(app, self.permissions)
        self._method_actions = [(m, method_action(m, self.runtime, app.workspace.section))
                                for m in self.methods if app.workspace and len(m.inputs) == 1
                                and m.inputs[0].artifact_kind in ("series", "grid")]
        from .workflow.workspace import pipeline_action
        self._recipe = (pipeline_action(self.runtime, section=app.workspace.section)
                        if app.workspace and self.methods and not any(a.id == "workflow.run" for a in app.actions)
                        else None)
        from .core.action_steps import ActionSteps
        self.steps = ActionSteps()
        self.report_steps = ActionSteps(budget=8 << 20)
        self.document = None
        self._configured = {}
        if app.preference_fields:
            from .settings import Settings, configure_actions
            settings = Settings(self.profile, app.default_language)
            self._configured = configure_actions(self.actions, app.preference_fields, settings.read().defaults)
        self.new()

    @property
    def actions(self):
        actions = {a.id: a for a in self.app.actions}
        if len(actions) != len(self.app.actions):
            raise ValueError("Duplicate application action.")
        if self._recipe is not None:
            actions[self._recipe.id] = self._recipe
        for method, action in self._method_actions:
            if self._authorize(method):
                if action.id in actions:
                    raise ValueError(f"Duplicate method {action.id}.")
                actions[action.id] = action
        for entry in self.app.plugins.contributions(ACTION):
            action = entry.contribution.implementation
            if entry.release is not None:
                if not self.permissions.allowed(entry.release, TRUSTED_PYTHON):
                    continue
                scopes = {"ui.action.invoke", "project.read", "project.write", *entry.requested_access}
                if not all(self.permissions.allowed_for(entry.release, action.id, scope) for scope in scopes):
                    continue
            if action.id in actions:
                raise ValueError(f"Duplicate action {action.id}.")
            actions[action.id] = action
        return actions

    def parameters(self, action):
        # Only descriptors change. Plugin authorization and storage use the registered action.
        configured = self._configured.get(action.id)
        return configured[1] if configured and configured[0] is action else action.parameters

    @property
    def state(self):
        return materialize(self._state)

    @property
    def dirty(self):
        return self._saved != self._data

    @property
    def can_undo(self):
        return self.document.available("undo")

    @property
    def can_redo(self):
        return self.document.available("redo")

    def _notify(self, kind, action_id=""):
        self.revision += 1
        self.events.append(Event(kind, self.revision, action_id))

    def _validate(self, state):
        if not isinstance(state, dict) or not all(isinstance(k, str) and k for k in state):
            raise ValueError("Expected named project sections.")
        if self.app.validate is not _no_validation:
            self.app.validate(deepcopy(state))
        if self.app.workspace:
            from .workspace import validate_series
            key = self.app.workspace.section
            validate_series(state.get(key), previous=getattr(self, "_state", {}).get(key, ()))

    def _sync_selection(self, *, reset=False):
        if not self.app.workspace:
            self.selection = self.point = None
            return
        sizes = {item["id"]: len(item["x"]) for item in self._state[self.app.workspace.section]}
        if reset or self.selection not in sizes:
            preferred = self.app.preferred_selection(self._state) if self.app.preferred_selection else None
            self.selection = preferred if preferred in sizes else next(reversed(sizes), None)
            self.point = 0 if self.selection else None
        else:
            self.point = min(self.point, sizes[self.selection] - 1)

    def select(self, key):
        if not self.app.workspace or not any(row["id"] == key for row in self._state[self.app.workspace.section]):
            raise KeyError(key)
        if key != self.selection:
            self.selection = key
            self.point = 0
            self._notify("selection")

    def edit_selected(self, *, name=None, remove=False):
        if self.selection is None:
            raise ValueError("Выберите набор данных.")
        state = deepcopy(self._state)
        items = state[self.app.workspace.section]
        row = next(item for item in items if item["id"] == self.selection)
        if remove:
            items.remove(row)
            for section in self.app.item_sections:
                state.get(section, {}).pop(row["id"], None)
        else:
            row["name"] = name.strip()
        self._validate(state)
        self._apply(state, "remove" if remove else "rename")

    def organize(self, operation, *, ids=None, name=""):
        from uuid import uuid4
        if not self.app.workspace:
            raise ValueError("У программы нет дерева наборов.")
        state = deepcopy(self._state)
        rows = state[self.app.workspace.section]
        selected = (self.selection,) if ids is None else tuple(ids)
        targets = [row for row in rows if row["id"] in selected]
        if not targets or len(targets) != len(selected):
            raise ValueError("Проверьте выбранные наборы.")
        if operation == "duplicate":
            for source in targets:
                row = deepcopy(source)
                row.update(id=uuid4().hex, name=source["name"] + " (копия)")
                row.setdefault("metadata", {})["parent"] = source["id"]
                for section in self.app.item_sections:
                    mapping = state.get(section, {})
                    if source["id"] in mapping:
                        mapping[row["id"]] = deepcopy(mapping[source["id"]])
                rows.append(row)
        elif operation == "group":
            if not isinstance(name, str) or len(name) > 160:
                raise ValueError("Проверьте имя группы.")
            for row in targets:
                row.setdefault("metadata", {})["group"] = name.strip()
        elif operation == "sort":
            rows.sort(key=lambda row: row["name"].casefold())
        else:
            raise ValueError("Неизвестная операция.")
        self._validate(state)
        self._apply(state, operation)

    def _adopt(self, document, path=None, token=None, historical=False):
        try:
            state = document.committed_state()
            self._validate(state)
        except BaseException:
            document.close()
            raise
        if self.document:
            self.document.keep[0] = False
            self.document.close()
        self.runtime.clear_cache()
        self.steps.clear()
        self.report_steps.clear()
        self.document = document
        self._state, self._data = state, document.digest
        self._saved = None if historical else self._data
        self.path, self._token = path, token
        self._sync_selection(reset=True)
        self._notify("open" if path else "new")

    def _reset(self, state, path=None, token=None, historical=False):
        self._validate(state)
        doc = DocumentHistory(self.profile)
        try:
            doc.record(state, "open" if path else "new")
        except BaseException:
            doc.close()
            raise
        self._adopt(doc, path, token, historical)

    def close(self):
        self.runtime.clear_cache()
        self.steps.clear()
        self.report_steps.clear()
        if self.document:
            self.document.close()

    def series_summary(self, series=None, *, tr=str):
        """Queries never create a project revision or evict scientific steps."""
        if self.app.series_summary is None:
            raise ValueError("This application has no series summary.")
        with self.report_steps.scope():
            return self.app.series_summary(self._state, series=series, tr=tr)

    def new(self):
        self._reset(self.app.initial())

    def open(self, path, *, revision=None):
        path = Path(path).resolve()
        if hasattr(self.storage, "open_document"):
            doc = self.storage.open_document(self.profile, path, revision=revision)
            self._adopt(doc, path, doc.token, revision is not None)
        else:
            state, token = self.storage.load(path, self.app.app_id, revision=revision)
            self._reset(state, path, token, revision is not None)

    def save(self, path=None):
        target = Path(path).absolute() if path else self.path
        if target is None:
            raise ValueError("A destination is required for a new project.")
        token = self._token if target == self.path else None
        if hasattr(self.storage, "save_document"):
            new_token = self.storage.save_document(target, self.document, token=token)
        else:
            new_token = self.storage.save(target, self.app.app_id, self.state, token=token)
        self.path, self._token, self._saved = target, new_token, self._data
        self._notify("save")

    def history(self):
        if not self.path:
            return ()
        return self.storage.history(self.path)

    def unavailable(self, action, *, batch=False):
        if (action.selected or action.point) and self.selection is None:
            return "Выберите набор данных."
        if (action.optional_selection and not self.selection and self.app.empty_workspace
                and self.app.item_unavailable and not batch):
            return self.app.item_unavailable(action.id, self.app.empty_workspace(self._state), self._state)
        if self.app.workspace and self.selection:
            expected = action.input_kind
            if expected:
                item = next(i for i in self._state[self.app.workspace.section] if i["id"] == self.selection)
                if expected != ("grid" if "z" in item else "series"):
                    return "Выберите карту." if expected == "grid" else "Выберите кривую."
                if self.app.item_unavailable and not batch:
                    # Trusted application hook. Like present(), it must only read the source.
                    reason = self.app.item_unavailable(action.id, item, self._state)
                    if reason:
                        return reason
        if action.unavailable is _always_available:
            return ""
        return action.unavailable(deepcopy(self._state))

    def prepare(self, action_id, values=None, *, targets=None):
        """Capture validated inputs on the owner thread. The returned callable may run off-thread."""
        action = self.actions[action_id]
        reason = self.unavailable(action, batch=targets is not None)
        if reason:
            raise ValueError(reason)
        params = normalize_parameters(self.parameters(action), {} if values is None else values)
        if action.editor:
            supplied = set(values or ()) | set(action.editor.selectors)
            params = {k: v for k, v in params.items() if k in supplied}
        if action.selected or action.point or action.optional_selection:
            params["selection"] = self.selection
        if action.point:
            params["point"] = self.point
        if targets is not None:
            if not action.batch or not self.app.workspace or not targets:
                raise ValueError("Пакетная обработка недоступна.")
            targets = tuple(targets)
            known = {row["id"] for row in self._state[self.app.workspace.section]}
            if len(set(targets)) != len(targets) or not set(targets) <= known:
                raise ValueError("Проверьте список объектов.")
            if action.input_kind:
                chosen = set(targets)
                if any(("grid" if "z" in row else "series") != action.input_kind
                       for row in self._state[self.app.workspace.section] if row["id"] in chosen):
                    raise ValueError("В пакет попали неподходящие наборы данных.")
                if self.app.item_unavailable:
                    for row in self._state[self.app.workspace.section]:
                        if row["id"] in chosen:
                            reason = self.app.item_unavailable(action.id, row, self._state)
                            if reason:
                                raise ValueError(f"{row['name']} — {reason}")
        from .plugins.project_storage import action_storage
        entry = next((e for e in self.app.plugins.contributions(ACTION)
                      if e.contribution.implementation is action), None)
        before, revision = self._state, self.revision

        def calculate():
            state = working_copy(before)
            if targets is None:
                with action_storage(state, entry):
                    action.handler(state, params)
            else:
                from .cancellation import report_task_progress
                from .workflow.runtime import _step_progress, _STEP_UNITS
                for index, key in enumerate(targets):
                    checkpoint()
                    with _step_progress(index, len(targets), key):
                        with action_storage(state, entry):
                            action.handler(state, dict(params, selection=key))
                    report_task_progress((index + 1)*_STEP_UNITS, len(targets)*_STEP_UNITS, action.label)
            checkpoint()
            self._validate(state)
            return revision, action, state

        def execute():
            with self.steps.scope():
                return calculate()
        group = self.document.task_group
        return lambda: run_core_task(execute, group=group)

    def commit(self, result):
        revision, action, data = result
        checkpoint()
        if self.revision != revision or self.actions.get(action.id) is not action:
            raise ValueError("The document or action has changed. Discarding stale work.")
        # A cache hit alone cannot rule out a change in annotations or parameters.
        if self.steps.trace and all(hit for _, hit in self.steps.trace) and unchanged_copy(data, self._state):
            return
        self._apply(data, action.id)

    def _apply(self, data, action_id):
        if self.document.record(data, action_id):
            previous = set()
            if self.app.workspace:
                previous = {row["id"] for row in self._state[self.app.workspace.section]}
            self._state = self.document.committed_state(previous=self._state)
            self._data = self.document.digest
            self._sync_selection()
            if self.app.workspace:
                for row in self._state[self.app.workspace.section]:
                    if row["id"] not in previous:
                        self.selection = row["id"]
                        self.point = 0
                if self.app.preferred_selection:
                    preferred = self.app.preferred_selection(self._state)
                    if preferred and preferred not in previous:
                        self.select(preferred)
            self._notify("change", action_id)

    def run(self, action_id, values=None):
        self.commit(self.prepare(action_id, values)())

    def _move(self, direction):
        if self.document.available(direction):
            workspace = self.app.workspace
            previous = next((row for row in self._state[workspace.section]
                             if row["id"] == self.selection), None) if workspace else None
            self.document.move(direction, validate=self._validate)
            self._state, self._data = self.document.committed_state(), self.document.digest
            if previous is not None:
                rows = {r["id"]: r for r in self._state[workspace.section]}
                meta = previous.get("metadata", {})
                parent = meta.get("parent")
                if self.selection not in rows and isinstance(parent, str) and parent in rows:
                    self.selection = parent
                    endpoint = meta.get("end_index")
                    self.point = endpoint if type(endpoint) is int and endpoint >= 0 else 0
            self._sync_selection()
            self._notify(direction)

    def undo(self):
        self._move("undo")

    def redo(self):
        self._move("redo")
