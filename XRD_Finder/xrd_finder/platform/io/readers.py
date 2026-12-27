"""Application-owned data readers. No registration here affects project storage."""
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from ..application import Action
from ..cancellation import checkpoint
from ..interface_model.parameters import DirectoryParameter, FileParameter
from ..plugins.permissions import is_valid_contribution_id


@dataclass(frozen=True)
class Reader:
    id: str
    extensions: tuple[str, ...]
    read: Callable
    probe: Callable = lambda path: True

    def __post_init__(self):
        FileParameter("path", "Источник", self.extensions)
        if not is_valid_contribution_id(self.id) or not callable(self.read) or not callable(self.probe):
            raise ValueError("Invalid reader.")


class ReaderRegistry:
    def __init__(self, readers):
        self.readers = tuple(readers)
        if not self.readers or len({r.id for r in self.readers}) != len(self.readers):
            raise ValueError("Specify readers with unique IDs.")
        self.extensions = tuple(dict.fromkeys(ext.lower() for r in self.readers for ext in r.extensions))

    def resolve(self, path):
        path = Path(path)
        matches = []
        for reader in self.readers:
            checkpoint()
            if path.suffix[1:].casefold() in {s.casefold() for s in reader.extensions} and reader.probe(path):
                matches.append(reader)
        if len(matches) != 1:
            raise ValueError(f"{path.name} · " + ("несколько подходящих форматов" if matches else "формат не распознан"))
        return matches[0]

    def read(self, path):
        from ..workspace import validate_series
        path = Path(path)
        reader = self.resolve(path)
        items = []
        for row in reader.read(path):
            checkpoint()
            row = dict(row)
            row["metadata"] = dict(row.get("metadata", {}), source=path.name, reader=reader.id)
            items.append(row)
        if not items:
            raise ValueError(f"{path.name} · нет данных")
        validate_series(items)
        return items

    def attach(self, app):
        from ..workspace import import_folder
        if not app.workspace:
            raise ValueError("Reader actions require a workspace.")
        section = app.workspace.section

        def load(state, args):
            state[section].extend(self.read(args["path"]))

        def folder(state, args):
            data = import_folder(args["directory"], extensions=self.extensions, reader=self.read,
                                 existing=[r["name"] for r in state[section]])
            state[section].extend(data)

        actions = (
            Action("source.open", "Импорт данных", load,
                   (FileParameter("path", "Источник", self.extensions),), placement="import",
                   description="Определить формат по содержимому и прочитать выбранный файл."),
            Action("source.folder", "Папка данных", folder,
                   (DirectoryParameter("directory", "Папка данных"),), placement="import",
                   description="Распознать файлы в папке и загрузить их одной операцией."),
        )
        return replace(app, actions=(*app.actions, *actions))
