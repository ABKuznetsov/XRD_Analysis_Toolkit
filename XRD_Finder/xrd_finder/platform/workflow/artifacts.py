"""Portable, typed scientific results and append-ordered provenance.

These are detached data records. They neither resolve project objects nor
load a method's code. A recorded input series is provenance, not a live
pointer, and may refer to a measurement absent from the current project.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field
from itertools import islice
from math import isfinite
from numbers import Integral, Real
import re
from types import MappingProxyType
from typing import TypeAlias, TypeVar

from ..interface_model.parameters import MethodRef, Scalar, SeriesView
from .common import ArtifactRef, Parameters, freeze_parameters


MAX_SCIENTIFIC_ARTIFACTS = 128
MAX_SERIES_POINTS = 32_768
MAX_TABLE_COLUMNS = 32
MAX_TABLE_ROWS = 2_048
MAX_TABLE_CELLS = 16_384
MAX_PARAMETERS = 32
MAX_TEXT_CELL_CHARS = 512
MAX_DIAGNOSTIC_WARNINGS = 16
MAX_DIAGNOSTIC_TEXT_CHARS = 512
MAX_ARTIFACT_INPUT_BINDINGS = 8
MAX_ARTIFACT_RUN_OUTPUTS = 8
_LABEL_LIMIT = 256
_UNIT_LIMIT = 128
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_PORT_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_PLUGIN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_CONTRIBUTION_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[a-zA-Z0-9-]{1,30}|(?:a|b|rc)[0-9]{1,6})?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COLUMN_KINDS = {"number", "text", "boolean"}
_T = TypeVar("_T")


def _bounded_tuple(items: Iterable[_T], limit: int, label: str) -> tuple[_T, ...]:
    if isinstance(items, (str, bytes, bytearray, Mapping, Set)):
        raise ValueError(f"{label} must be an ordered sequence.")
    try:
        result = tuple(islice(iter(items), limit + 1))
    except TypeError as exc:
        raise ValueError(f"{label} must be an ordered sequence.") from exc
    if len(result) > limit:
        raise ValueError(f"{label} must contain at most {limit} items.")
    return result


def _text(value: object, limit: int, label: str, *, required: bool = False) -> str:
    if type(value) is not str or len(value) > limit or (required and not value.strip()) or "\0" in value:
        raise ValueError(f"{label} must be valid text up to {limit} characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} must be valid Unicode text.") from exc
    return value


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not isfinite(number):
        raise ValueError(f"{label} must be a finite number.")
    return number


def _optional_number(value: object, label: str, *, lower: float | None = None, upper: float | None = None) -> float | None:
    if value is None:
        return None
    number = _number(value, label)
    if (lower is not None and number < lower) or (upper is not None and number > upper):
        raise ValueError(f"{label} is outside the permitted range.")
    return number


@dataclass(frozen=True, slots=True)
class SeriesResult:
    series: SeriesView

    def __post_init__(self) -> None:
        if type(self.series) is not SeriesView or len(self.series.x) > MAX_SERIES_POINTS:
            raise ValueError(f"A series result needs a series of at most {MAX_SERIES_POINTS} paired points.")
        _text(self.series.x_unit, _UNIT_LIMIT, "Series x unit")
        _text(self.series.y_unit, _UNIT_LIMIT, "Series y unit")


@dataclass(frozen=True, slots=True)
class ScalarResult:
    """One measured value; uncertainty uses the same unit and may be absent."""

    value: float
    unit: str
    uncertainty: float | None = None

    def __post_init__(self) -> None:
        _text(self.unit, _UNIT_LIMIT, "Scalar unit")
        object.__setattr__(self, "value", _number(self.value, "Scalar value"))
        object.__setattr__(self, "uncertainty", _optional_number(self.uncertainty, "Scalar uncertainty", lower=0))


@dataclass(frozen=True, slots=True)
class TableColumn:
    key: str
    label: str
    kind: str
    unit: str = ""

    def __post_init__(self) -> None:
        if type(self.key) is not str or not _KEY.fullmatch(self.key):
            raise ValueError("Table columns need a valid key.")
        if type(self.kind) is not str or self.kind not in _COLUMN_KINDS:
            raise ValueError("Table column kind must be number, text or boolean.")
        _text(self.label, _LABEL_LIMIT, "Column label", required=True)
        _text(self.unit, _UNIT_LIMIT, "Column unit")


TableCell: TypeAlias = Scalar | None


def _table_cell(value: object, column: TableColumn) -> TableCell:
    if value is None:
        return None
    if column.kind == "number":
        number = _number(value, f"Column {column.key}")
        return int(value) if isinstance(value, Integral) else number
    if column.kind == "text":
        return _text(value, MAX_TEXT_CELL_CHARS, f"Column {column.key}")
    if type(value) is not bool:
        raise ValueError(f"Column {column.key} must contain booleans or missing values.")
    return value


@dataclass(frozen=True, slots=True)
class TableResult:
    columns: tuple[TableColumn, ...]
    rows: tuple[tuple[TableCell, ...], ...]

    def __post_init__(self) -> None:
        columns = _bounded_tuple(self.columns, MAX_TABLE_COLUMNS, "Table columns")
        if not columns or any(type(column) is not TableColumn for column in columns):
            raise ValueError("A table result needs at least one typed column.")
        if len({column.key for column in columns}) != len(columns):
            raise ValueError("Table column keys must be unique.")
        row_limit = min(MAX_TABLE_ROWS, MAX_TABLE_CELLS // len(columns))
        rows = []
        for row in _bounded_tuple(self.rows, row_limit, "Table rows"):
            values = _bounded_tuple(row, len(columns), "Table row")
            if len(values) != len(columns):
                raise ValueError("Table rows must contain one value per column.")
            rows.append(tuple(_table_cell(value, column) for value, column in zip(values, columns, strict=True)))
        object.__setattr__(self, "columns", columns)
        object.__setattr__(self, "rows", tuple(rows))


@dataclass(frozen=True, slots=True)
class GridResult:
    rows: int
    columns: int
    values: tuple[float, ...]
    unit: str = ""

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.rows, self.columns)):
            raise ValueError("Invalid grid shape.")
        values = _bounded_tuple(self.values, 1_048_576, "Grid values")
        if len(values) != self.rows * self.columns:
            raise ValueError("Grid shape and values disagree.")
        _text(self.unit, _UNIT_LIMIT, "Grid unit")
        object.__setattr__(self, "values", tuple(_number(v, "Grid value") for v in values))


ArtifactPayload: TypeAlias = SeriesResult | ScalarResult | TableResult | GridResult
_PAYLOAD_KINDS = {SeriesResult: "series", ScalarResult: "scalar", TableResult: "table", GridResult: "grid"}
ARTIFACT_KINDS = frozenset(_PAYLOAD_KINDS.values())


def artifact_kind(payload: ArtifactPayload) -> str:
    """Resolve only canonical typed outputs, never opaque plugin bytes."""
    try:
        return _PAYLOAD_KINDS[type(payload)]
    except KeyError as exc:
        raise ValueError("Expected a standard scientific result.") from exc


def _check_ref(ref: object) -> None:
    if (type(ref) is not ArtifactRef or type(ref.id) is not str or not _KEY.fullmatch(ref.id)
            or type(ref.kind) is not str or ref.kind not in ARTIFACT_KINDS):
        raise ValueError("A scientific artifact reference needs a supported kind and an opaque ID.")


def _check_method(method: MethodRef) -> None:
    if type(method) is not MethodRef or any(
        type(value) is not str or not pattern.fullmatch(value) for value, pattern in (
            (method.plugin_id, _PLUGIN_ID), (method.contribution_id, _CONTRIBUTION_ID), (method.version, _VERSION),
        )
    ) or type(method.contract_version) is not int or method.contract_version < 1:
        raise ValueError("A scientific artifact requires an exact method identity and contract version.")
    if not method.contribution_id.startswith(method.plugin_id + "."):
        raise ValueError("A method must use its provider namespace.")
    if method.plugin_id == "builtin":
        if method.digest is not None:
            raise ValueError("A bundled method does not pin a plugin digest.")
    elif type(method.digest) is not str or not _SHA256.fullmatch(method.digest):
        raise ValueError("An external method must pin its release digest.")


def validate_artifact_parameters(parameters: object) -> Parameters:
    """Validate named finite scalars and return a detached, read-only mapping."""
    if not isinstance(parameters, Mapping) or len(parameters) > MAX_PARAMETERS:
        raise ValueError(f"Artifact provenance needs at most {MAX_PARAMETERS} named scalar parameters.")
    values = {}
    for key, value in parameters.items():
        if type(key) is not str or not _KEY.fullmatch(key) or type(value) not in (str, bool, int, float):
            raise ValueError("Artifact parameters must be named scalar values.")
        if type(value) is str:
            _text(value, MAX_TEXT_CELL_CHARS, "Artifact parameter value")
        elif type(value) is not bool:
            _number(value, "Artifact parameter value")
        values[key] = value
    return freeze_parameters(values)


@dataclass(frozen=True, slots=True)
class ArtifactDiagnostics:
    """Optional backend information and bounded plain-text warnings."""

    backend: str | None = None
    backend_version: str | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.backend is not None:
            _text(self.backend, MAX_DIAGNOSTIC_TEXT_CHARS, "Artifact backend", required=True)
        if self.backend_version is not None:
            _text(self.backend_version, MAX_DIAGNOSTIC_TEXT_CHARS, "Artifact backend version", required=True)
        warnings = _bounded_tuple(self.warnings, MAX_DIAGNOSTIC_WARNINGS, "Artifact warnings")
        object.__setattr__(self, "warnings", tuple(
            _text(warning, MAX_DIAGNOSTIC_TEXT_CHARS, "Artifact warning", required=True) for warning in warnings
        ))


@dataclass(frozen=True, slots=True)
class ScientificArtifact:
    """Saved data and provenance, optionally one named output of a shared run."""

    ref: ArtifactRef
    title: str
    method: MethodRef
    payload: ArtifactPayload
    inputs: tuple[ArtifactRef, ...] = ()
    parameters: Parameters = field(default_factory=dict)
    source_id: str | None = None
    input_digest: str | None = None
    effective_parameters: Parameters = field(default_factory=dict)
    diagnostics: ArtifactDiagnostics | None = None
    input_bindings: Mapping[str, ArtifactRef] = field(default_factory=dict)
    run_id: str | None = None
    output_name: str | None = None

    def __post_init__(self) -> None:
        _check_ref(self.ref)
        if self.ref.kind != artifact_kind(self.payload):
            raise ValueError("The artifact kind does not match its result payload.")
        _text(self.title, _LABEL_LIMIT, "Artifact title", required=True)
        _check_method(self.method)
        if (self.run_id is None) != (self.output_name is None):
            raise ValueError("Scientific artifact run_id and output_name must be supplied together.")
        if self.run_id is not None and (type(self.run_id) is not str or _KEY.fullmatch(self.run_id) is None):
            raise ValueError("A scientific artifact run ID must be an opaque identifier.")
        if self.output_name is not None and (type(self.output_name) is not str or _PORT_NAME.fullmatch(self.output_name) is None):
            raise ValueError("A scientific artifact output name must be a lowercase identifier up to 48 characters.")
        inputs = _bounded_tuple(self.inputs, MAX_SCIENTIFIC_ARTIFACTS, "Artifact inputs")
        for ref in inputs:
            _check_ref(ref)
        if not isinstance(self.input_bindings, Mapping) or len(self.input_bindings) > MAX_ARTIFACT_INPUT_BINDINGS:
            raise ValueError(f"Scientific artifact input bindings need at most {MAX_ARTIFACT_INPUT_BINDINGS} named roles.")
        bindings = dict(self.input_bindings)
        for name, ref in bindings.items():
            if type(name) is not str or _PORT_NAME.fullmatch(name) is None:
                raise ValueError("Scientific artifact input binding names must be lowercase identifiers up to 48 characters.")
            _check_ref(ref)
        if bindings:
            dependencies = set(inputs)
            if len(dependencies) != len(inputs) or set(bindings.values()) != dependencies:
                raise ValueError("Named input bindings must exactly match the unique artifact dependencies.")
        source, digest = self.source_id, self.input_digest
        if (source is not None or digest is not None) and (
            type(source) is not str or not _KEY.fullmatch(source)
            or type(digest) is not str or not _SHA256.fullmatch(digest)
        ):
            raise ValueError("Source series provenance requires both an opaque series ID and a SHA-256 input digest.")
        diagnostics = self.diagnostics
        if diagnostics is not None:
            if type(diagnostics) is not ArtifactDiagnostics:
                raise ValueError("Scientific artifact diagnostics must be typed ArtifactDiagnostics.")
            if diagnostics.backend is None and diagnostics.backend_version is None and not diagnostics.warnings:
                object.__setattr__(self, "diagnostics", None)
        object.__setattr__(self, "inputs", inputs)
        object.__setattr__(self, "input_bindings", MappingProxyType(bindings))
        object.__setattr__(self, "parameters", validate_artifact_parameters(self.parameters))
        object.__setattr__(self, "effective_parameters", validate_artifact_parameters(self.effective_parameters))

    def __deepcopy__(self, _memo: dict[int, object]) -> ScientificArtifact:
        return self


def _run_provenance(artifact: ScientificArtifact) -> tuple[object, ...]:
    def typed_parameters(parameters: Parameters) -> dict:
        # In Python True == 1 == 1.0; those values are not interchangeable
        # as saved parameters. Preserve even the sign of a floating zero.
        return {key: (type(value), value.hex() if type(value) is float else value) for key, value in parameters.items()}

    return (
        artifact.method, artifact.inputs, artifact.input_bindings, typed_parameters(artifact.parameters),
        typed_parameters(artifact.effective_parameters), artifact.diagnostics, artifact.source_id, artifact.input_digest,
    )


def validate_artifacts(artifacts: Iterable[ScientificArtifact]) -> tuple[ScientificArtifact, ...]:
    """Check dependencies and shared run provenance without consulting project state."""
    ordered = _bounded_tuple(artifacts, MAX_SCIENTIFIC_ARTIFACTS, "Scientific artifacts")
    earlier: dict[str, ArtifactRef] = {}
    runs: dict[str, tuple[tuple[object, ...], set[str]]] = {}
    for artifact in ordered:
        if type(artifact) is not ScientificArtifact:
            raise ValueError("Results must be scientific artifacts.")
        if artifact.ref.id in earlier:
            raise ValueError("Scientific artifact IDs must be unique.")
        if any(earlier.get(item.id) != item for item in artifact.inputs):
            raise ValueError("Scientific artifact inputs must reference earlier results with the exact ID and kind.")
        if artifact.run_id is not None:
            assert artifact.output_name is not None
            provenance = _run_provenance(artifact)
            first_provenance, names = runs.setdefault(artifact.run_id, (provenance, set()))
            if artifact.output_name in names:
                raise ValueError("A scientific artifact run must have unique output names.")
            if len(names) >= MAX_ARTIFACT_RUN_OUTPUTS:
                raise ValueError(f"A scientific artifact run may have at most {MAX_ARTIFACT_RUN_OUTPUTS} outputs.")
            if provenance != first_provenance:
                raise ValueError("Scientific artifacts from the same run must share the same provenance.")
            names.add(artifact.output_name)
        earlier[artifact.ref.id] = artifact.ref
    return ordered
