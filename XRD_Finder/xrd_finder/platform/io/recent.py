"""Per-product local history. Entries are never part of a settings transfer."""
import json
from pathlib import Path
from ..component_store import atomic, file_lock


class RecentProjects:
    limit = 12

    def __init__(self, profile):
        self.path = profile.directory("settings") / "recent.json"

    def read(self):
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(rows, list):
                return tuple(dict.fromkeys(row for row in rows if isinstance(row, str)
                                           and "\0" not in row and Path(row).is_absolute()))[:self.limit]
        except (OSError, ValueError, RecursionError):
            pass
        return ()

    def _write(self, change):
        with file_lock(self.path.with_suffix(".lock")):
            atomic(self.path, json.dumps(change(self.read())[:self.limit]).encode())

    def remember(self, path):
        name = str(Path(path).expanduser().absolute())
        self._write(lambda rows: [name, *(p for p in rows if p != name)])

    def forget(self, path):
        name = str(Path(path).expanduser().absolute())
        self._write(lambda rows: [p for p in rows if p != name])

    def clear(self):
        self._write(lambda rows: [])

