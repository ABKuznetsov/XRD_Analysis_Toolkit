"""Public renderer contract. No widget, project or executable handler crosses the port."""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Literal, Protocol

from .standard import InterfaceSpec, FrontendCapabilities
from ..application import Event
from ..core.task_manager import TaskSnapshot


@dataclass(frozen=True, slots=True)
class ProjectTreeItem:
    id: str
    name: str
    kind: str
    size: int
    group: str = ""
    parent: str = ""


@dataclass(frozen=True, slots=True)
class FrontendView:
    revision: int
    title: str
    project_modified: bool
    project_has_path: bool
    project_tree: tuple[ProjectTreeItem, ...]
    selection: str | None
    point: int | None
    sections: tuple[tuple[str, str], ...]
    unavailable: tuple[tuple[str, str], ...]
    events: tuple[Event, ...]
    compare: bool
    grid: bool
    job: TaskSnapshot | None
    message: str
    previews: tuple[tuple[str, str], ...] = ()
    preview: str = ""
    selected_ids: tuple[str, ...] = ()
    visible_ids: tuple[str, ...] = ()
    data_revision: int = 0
    source: str | None = None
    command: str = ""
    checked_ids: tuple[str, ...] = ()
    last_task: TaskSnapshot | None = None


@dataclass(frozen=True, slots=True)
class FrontendPatch:
    """Only changed view fields. A missing base means a complete resynchronization."""

    base_revision: int | None
    revision: int
    changes: tuple[tuple[str, object], ...]

    @classmethod
    def between(cls, previous: FrontendView | None, view: FrontendView) -> FrontendPatch:
        changes = tuple((f.name, getattr(view, f.name)) for f in fields(view)
                        if f.name != "revision" and (previous is None or
                                                    getattr(previous, f.name) != getattr(view, f.name)))
        return cls(previous.revision if previous else None, view.revision, changes)

    def apply(self, view: FrontendView | None) -> FrontendView:
        if self.base_revision is None:
            return FrontendView(revision=self.revision, **dict(self.changes))
        if view is None or view.revision != self.base_revision:
            raise ValueError("Read the updated view and try again.")
        return replace(view, revision=self.revision, **dict(self.changes))

    def affects(self, *names: str) -> bool:
        return self.base_revision is None or any(name in names for name, _ in self.changes)


@dataclass(frozen=True, slots=True)
class FrontendCommand:
    action_id: str
    view_revision: int
    parameters: dict | None = None
    source: str | None = None
    background: bool = False
    preview: bool = False
    targets: tuple[str, ...] | None = None
    capabilities: FrontendCapabilities = FrontendCapabilities()
    job_id: str | None = None


@dataclass(frozen=True, slots=True)
class FrontendCommandReceipt:
    status: Literal["accepted", "rejected", "stale"]
    job: str | None = None
    message: str = ""


class FrontendHost(Protocol):
    maintenance: object
    guide: object
    settings: object
    recent: object
    preferences: object
    def tasks(self) -> tuple: ...
    def methods(self) -> list: ...
    def help_topics(self) -> dict: ...
    def describe_interface(self, capabilities: FrontendCapabilities = FrontendCapabilities()) -> InterfaceSpec: ...
    def read_view(self, after_revision: int | None = None) -> FrontendView | None: ...
    def read_patch(self, after_revision: int | None = None) -> FrontendPatch | None: ...
    def read_records(self, action_id): ...
    def read_section(self, name): ...
    def read_run(self, index=-1, *, workflow=False): ...
    def series_summary(self, series=None): ...
    def preview_plot(self): ...
    def read_data(self, key: str, *, start=0, stop=None) -> dict: ...
    def read_traces(self, keys, *, width, start=0, stop=None, masks=(), log=False, full=False): ...
    def settings_path(self, name): ...
    def history(self) -> tuple: ...
    def submit(self, command: FrontendCommand) -> FrontendCommandReceipt: ...
    def mark_ready(self, ask_recovery=None) -> None: ...
    def discard_draft(self) -> None: ...


class FrontendProvider(Protocol):
    def run(self, host: FrontendHost) -> int: ...
