"""Plain project records for typed results. Reading never imports providers."""
from dataclasses import asdict, fields

from ..interface_model.parameters import MethodRef, SeriesView
from ..workflow.artifacts import (
    ArtifactDiagnostics, GridResult, ScalarResult, ScientificArtifact, SeriesResult,
    TableColumn, TableResult, validate_artifacts, MAX_SCIENTIFIC_ARTIFACTS,
)
from ..workflow.common import ArtifactRef


def payload_record(payload):
    if type(payload) is TableResult:
        return {"columns": [asdict(c) for c in payload.columns], "rows": [list(r) for r in payload.rows]}
    if type(payload) is SeriesResult:
        view = payload.series
        return dict(x=list(view.x), y=list(view.y), x_unit=view.x_unit, y_unit=view.y_unit)
    if type(payload) is GridResult:
        return dict(rows=payload.rows, columns=payload.columns, values=list(payload.values), unit=payload.unit)
    if type(payload) is ScalarResult:
        return asdict(payload)
    raise ValueError("Unsupported result type.")


def _payload(kind, body):
    if kind == "table" and set(body) == {"columns", "rows"}:
        return TableResult((TableColumn(**c) for c in body["columns"]), body["rows"])
    if kind == "series":
        return SeriesResult(SeriesView(**body))
    if kind == "grid":
        return GridResult(**body)
    if kind == "scalar":
        return ScalarResult(**body)
    raise ValueError("Unsupported result record.")


def encode_results(artifacts):
    return [dict(ref=asdict(a.ref), title=a.title, method=asdict(a.method),
                 payload=payload_record(a.payload), inputs=[asdict(r) for r in a.inputs],
                 input_bindings={k: asdict(v) for k, v in a.input_bindings.items()},
                 parameters=dict(a.parameters), effective_parameters=dict(a.effective_parameters),
                 source_id=a.source_id, input_digest=a.input_digest,
                 diagnostics=None if not a.diagnostics else dict(
                     backend=a.diagnostics.backend, backend_version=a.diagnostics.backend_version,
                     warnings=list(a.diagnostics.warnings)),
                 run_id=a.run_id, output_name=a.output_name)
            for a in validate_artifacts(artifacts)]


def decode_results(records):
    if not isinstance(records, list) or len(records) > MAX_SCIENTIFIC_ARTIFACTS:
        raise ValueError("Invalid result list.")
    artifacts = []
    try:
        for record in records:
            if not isinstance(record, dict) or set(record) != {f.name for f in fields(ScientificArtifact)}:
                raise ValueError("Invalid result fields.")
            data = record.copy()
            ref = data["ref"] = ArtifactRef(**data["ref"])
            data["method"] = MethodRef(**data["method"])
            data["payload"] = _payload(ref.kind, data["payload"])
            data["inputs"] = tuple(ArtifactRef(**r) for r in data["inputs"])
            data["input_bindings"] = {k: ArtifactRef(**v) for k, v in data["input_bindings"].items()}
            if data["diagnostics"] is not None:
                data["diagnostics"] = ArtifactDiagnostics(**data["diagnostics"])
            artifacts.append(ScientificArtifact(**data))
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("Malformed result record.") from exc
    return validate_artifacts(artifacts)


def lineage(artifacts, result_id):
    """Return all unique ancestors and the selected output in publication order."""
    ordered = validate_artifacts(artifacts)
    needed = {result_id}
    result = []
    for item in reversed(ordered):
        if item.ref.id in needed:
            result.append(item)
            needed.update(r.id for r in item.inputs)
    if not result:
        raise KeyError(result_id)
    return tuple(reversed(result))
