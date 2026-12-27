from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field
from math import isfinite
from numbers import Integral, Real
from typing import Literal

Scalar = int | float | str | bool


def _finite_real(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must contain finite real numbers.")
    try:
        converted = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must contain finite real numbers.") from exc
    if not isfinite(converted):
        raise ValueError(f"{label} must contain finite real numbers.")
    return converted


def _vector(values: Iterable[float], label: str) -> tuple[float, ...]:
    if isinstance(values, (Mapping, Set)):
        raise ValueError(f"{label} must be an ordered one-dimensional sequence.")
    try:
        vector = tuple(_finite_real(item, label) for item in values)
    except TypeError as exc:
        raise ValueError(f"{label} must be a one-dimensional sequence.") from exc
    if not vector:
        raise ValueError(f"{label} must not be empty.")
    return vector


@dataclass(frozen=True, slots=True)
class SeriesView:
    x: tuple[float, ...]
    y: tuple[float, ...]
    x_unit: str
    y_unit: str

    def __post_init__(self) -> None:
        x = _vector(self.x, "Series x")
        y = _vector(self.y, "Series y")
        if len(x) != len(y):
            raise ValueError("Series x and y must be paired.")
        if not isinstance(self.x_unit, str) or not isinstance(self.y_unit, str):
            raise ValueError("Series units must be text.")
        object.__setattr__(self, "x", x)
        object.__setattr__(self, "y", y)


@dataclass(frozen=True, slots=True)
class MethodRef:
    plugin_id: str
    contribution_id: str
    version: str
    digest: str | None
    contract_version: int = 1


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    id: str
    label: str
    kind: str
    default: int | float
    minimum: int | float
    maximum: int | float
    step: int | float
    odd_only: bool = False

    def __post_init__(self) -> None:
        if not self.id or not self.label or self.kind not in {"integer", "number"}:
            raise ValueError("Each numeric parameter needs an ID, label and supported kind.")
        if self.odd_only and self.kind != "integer":
            raise ValueError("Only integer parameters can require odd values.")
        minimum = self._number(self.minimum)
        maximum = self._number(self.maximum)
        if minimum > maximum or self._number(self.step) <= 0:
            raise ValueError(f"{self.id}: invalid bounds or step.")
        self.normalize(self.default)

    def _number(self, value: object) -> int | float:
        number = _finite_real(value, self.id)
        if self.kind == "number":
            return number
        if not isinstance(value, Integral):
            raise ValueError(f"{self.id}: expected an integer.")
        return int(value)

    def normalize(self, value: object) -> int | float:
        number = self._number(value)
        if not self.minimum <= number <= self.maximum:
            raise ValueError(f"{self.id}: value is outside the declared range.")
        if self.odd_only and number % 2 == 0:
            raise ValueError(f"{self.id}: expected an odd integer.")
        return number


def normalize_parameters(
    specs: Iterable[ParameterSpec | ChoiceParameter | FileParameter | DirectoryParameter | TextParameter], values: Mapping[str, object],
) -> dict[str, Scalar | dict]:
    declared = tuple(specs)
    ids = {spec.id for spec in declared}
    if len(ids) != len(declared) or set(values) - ids:
        raise ValueError("Duplicate parameter definition or unknown parameter.")
    return {spec.id: spec.normalize(values.get(spec.id, spec.default)) for spec in declared}


@dataclass(frozen=True, slots=True)
class HelpTopic:
    """Local plain text for one command, panel or workspace. No handlers or URLs are opened."""

    what: str
    why: str
    how: str
    title: str = ""

    def __post_init__(self):
        for value in (self.what, self.why, self.how):
            if not isinstance(value, str) or not value.strip() or len(value) > 1600 or "\0" in value:
                raise ValueError("Help sections need 1–1600 characters of plain text.")
        if not isinstance(self.title, str) or len(self.title) > 120 or "\0" in self.title:
            raise ValueError("Invalid help title.")


@dataclass(frozen=True, slots=True)
class ChoiceParameter:
    id: str
    label: str
    choices: tuple[str, ...]
    default: str
    kind: Literal["choice"] = field(default="choice", init=False)

    def __post_init__(self):
        if (not self.id or not self.label or not isinstance(self.choices, tuple) or not 1 <= len(self.choices) <= 128
                or any(not isinstance(s, str) or not s.isprintable() or not 1 <= len(s) <= 120 for s in self.choices)
                or self.default not in self.choices or len(set(self.choices)) != len(self.choices)):
            raise ValueError("Invalid choice parameter.")

    def normalize(self, value):
        if not isinstance(value, str) or value not in self.choices:
            raise ValueError(f"{self.label} — select a listed value.")
        return value


@dataclass(frozen=True, slots=True)
class FileParameter:
    """The host lets the user pick a file. No path is supplied by the plugin."""

    id: str
    label: str
    extensions: tuple[str, ...]
    default: str = field(default="", init=False)
    kind: Literal["file"] = field(default="file", init=False)

    def __post_init__(self):
        if (not self.id or not self.label or not isinstance(self.extensions, tuple) or not 1 <= len(self.extensions) <= 32
                or any(not isinstance(s, str) or not s.isascii() or not s.isalnum() or len(s) > 16 for s in self.extensions)):
            raise ValueError("Invalid file parameter.")

    @property
    def pattern(self):
        return " ".join("*." + s for s in self.extensions)

    def normalize(self, value):
        if (not isinstance(value, str) or not value.isprintable() or len(value) > 4096
                or not value.lower().endswith(tuple("." + s.lower() for s in self.extensions))):
            raise ValueError(self.label)
        return value


@dataclass(frozen=True, slots=True)
class DirectoryParameter:
    id: str
    label: str
    default: str = field(default="", init=False)
    kind: Literal["directory"] = field(default="directory", init=False)

    def __post_init__(self):
        if not self.id or not self.label:
            raise ValueError("Invalid directory parameter.")

    def normalize(self, value):
        from pathlib import Path
        if not isinstance(value, str) or not value.isprintable() or not value or not Path(value).is_dir():
            raise ValueError(f"{self.label} · выберите существующую папку.")
        return value


@dataclass(frozen=True, slots=True)
class TableParameter(FileParameter):
    """Clients may pass just the path for auto-detection or a full import plan."""
    kind: Literal["table"] = field(default="table", init=False)

    def normalize(self, value):
        if isinstance(value, str):
            return FileParameter.normalize(self, value)
        from ..data_tools import ImportPlan
        if not isinstance(value, dict):
            raise ValueError(self.label)
        FileParameter.normalize(self, value.get("path"))
        return ImportPlan.from_options(value).options()



@dataclass(frozen=True, slots=True)
class TextParameter:
    """Short single-line user input for labels, annotations or search."""
    id: str
    label: str
    default: str = ""
    limit: int = 1024
    required: bool = True
    scientific_label: bool = False
    multiline: bool = False
    kind: Literal["text"] = field(default="text", init=False)

    def __post_init__(self):
        if not self.id or not self.label or type(self.limit) is not int or not 1 <= self.limit <= 16384:
            raise ValueError("Invalid text field.")
        if self.default:
            self.normalize(self.default)

    def normalize(self, value):
        if self.multiline and isinstance(value, str):
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            if len(value) <= self.limit and "\0" not in value and (value.strip() or not self.required):
                return value
            raise ValueError(f"{self.label} · до {self.limit} символов.")
        if (not isinstance(value, str) or not value.isprintable() or len(value) > self.limit
                or (self.required and not value.strip())):
            raise ValueError(f"{self.label} · проверьте текст (до {self.limit} символов).")
        return value.strip()
