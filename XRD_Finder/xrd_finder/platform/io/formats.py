"""An application chooses its own project file. A suffix is only a dialog filter."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from ..core.app_paths import Profile


@dataclass(frozen=True)
class ProjectVersion:
    number: int
    saved: str

    @property
    def label(self):
        if not self.saved:
            return f"№ {self.number}"
        local = datetime.fromisoformat(self.saved).astimezone()
        return f"№ {self.number}   ·   {local:%Y-%m-%d  %H:%M:%S}"


class SectionFormat(Protocol):
    """For small formats. Return a generation token and compare it on replacement."""
    def load(self, path: Path, app_id: str, *, revision=None) -> tuple[dict, object]: ...
    def save(self, path: Path, app_id: str, sections: dict, *, token=None) -> object: ...
    def history(self, path: Path) -> tuple[ProjectVersion, ...]: ...


class DocumentFormat(Protocol):
    """For native, package and directory formats with direct access to the Core journal."""
    def open_document(self, profile: Profile, path: Path, *, revision=None): ...
    def save_document(self, path: Path, document, *, token=None) -> object: ...
    def history(self, path: Path) -> tuple[ProjectVersion, ...]: ...


@dataclass(frozen=True)
class CoreProjectFormat:
    """Optional portable file adapter. Applications can reuse or replace any operation."""
    app_id: str

    def open_document(self, profile, path, *, revision=None):
        from ..core.document_history import DocumentHistory
        if profile.app_id != self.app_id:
            raise ValueError("Check the application ID.")
        try:
            doc = DocumentHistory(profile, file=path)
        except KeyError as exc:
            raise ValueError("Проект предназначен для другого приложения.") from exc
        try:
            if revision is not None:
                doc.move("restore", number=revision)
            return doc
        except BaseException:
            doc.close()
            raise

    def save_document(self, path, document, *, token=None):
        if document.app_id != self.app_id:
            raise ValueError("Check the application ID.")
        return document.export(path, token)

    def history(self, path):
        from ..core.scientific_core_runtime import require_scientific_core
        require_scientific_core()
        from scientific_core.sdk import Application
        with Application.open_project_file(path) as project:
            rows = project.history_window(self.app_id, limit=100)["entries"]
        return tuple(ProjectVersion(row["revision"].number, _command_time(row["command_id"]))
                     for row in reversed(rows))


def _command_time(command):
    from datetime import timezone
    try:
        return datetime.strptime(command.split("-", 1)[0], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return ""

