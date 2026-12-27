"""Per-user publication settings shared by both desktop renderers."""

from dataclasses import asdict
import json

from ..component_store import atomic
from .options import PlotExportFormat, PlotExportOptions


EXPORT_DEFAULT = PlotExportOptions(PlotExportFormat.SVG, 160., 100., dpi=300)


def read_publication_preferences(profile) -> tuple[PlotExportOptions | None, str]:
    path = profile.directory("settings") / "figure-export.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        options = PlotExportOptions(**data["options"])
        directory = data.get("directory", "")
        return options, directory if isinstance(directory, str) else ""
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None, ""


def save_publication_preferences(profile, options: PlotExportOptions, directory) -> None:
    path = profile.directory("settings") / "figure-export.json"
    data = {"options": asdict(options), "directory": str(directory)}
    atomic(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))
