"""Bridge a single-input recipe to an ordinary application action."""
from dataclasses import asdict
import json

from ..application import Action
from ..interface_model.parameters import FileParameter, SeriesView
from ..io.results import decode_results, encode_results, payload_record
from ..io.workflow_recipe import encode_workflow_recipe, read_workflow_recipe
from .artifacts import GridResult, SeriesResult


def selected_input(row):
    meta = row.get("metadata", {})
    if "z" in row:
        return GridResult(*row["shape"], row["z"], meta.get("unit", ""))
    return SeriesResult(SeriesView(row["x"], row["y"], meta.get("x_unit", ""), meta.get("y_unit", "")))


def pipeline_action(runtime, definition=None, *, action_id="workflow.run", label="Выполнить сценарий",
                    section="series", results="workflow_results"):
    """Provide a fixed recipe or ask for one JSON file when invoking the action."""
    def run(state, params):
        recipe = definition if definition is not None else read_workflow_recipe(params["path"])
        if len(recipe.inputs) != 1:
            raise ValueError("Для выбранного набора нужен сценарий с одним входом.")
        row = next(item for item in state[section] if item["id"] == params["selection"])
        name = recipe.inputs[0].name
        outcome = runtime.run(recipe, {name: selected_input(row)}, source_ids={name: row["id"]})
        from ..io.result_file import result_identity
        state[results] = {
            "result_sha256": result_identity(outcome.artifacts).sha256,
            "recipe": json.loads(encode_workflow_recipe(recipe)),
            "records": encode_results(outcome.artifacts),
            "outputs": {b.name: asdict(b.artifact) for b in outcome.result.outputs},
            "reused": list(outcome.reused_steps),
        }

    parameters = () if definition is not None else (FileParameter("path", "Сценарий", ("json",)),)
    return Action(action_id, label, run, parameters, selected=True, placement="toolbar", reveal=results,
                  description="Выполнить проверенные шаги и сохранить результаты вместе с исходными данными.")


def result_summary(record):
    """Project only the final outputs for a compact preview of the saved run."""
    items = {a.ref.id: a for a in decode_results(record["records"])}
    result = {}
    for name, ref in record["outputs"].items():
        item = items[ref["id"]]
        if asdict(item.ref) != ref:
            raise ValueError("Invalid output reference.")
        payload = item.payload
        if isinstance(payload, SeriesResult):
            result[name] = {"points": len(payload.series.x)}
        elif isinstance(payload, GridResult):
            result[name] = {"rows": payload.rows, "columns": payload.columns}
        else:
            result[name] = payload_record(payload)
    return result
