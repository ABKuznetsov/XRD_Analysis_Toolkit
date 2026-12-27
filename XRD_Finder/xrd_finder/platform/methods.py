"""Adapt typed single-input workflow methods to forms, previews and batch operations."""
from dataclasses import asdict, replace

from .application import Action
from .io.results import encode_results, payload_record
from .plugins.permissions import TRUSTED_PYTHON
from .workflow.artifacts import GridResult, SeriesResult
from .workflow.definition import PipelineBinding, PipelineDefinition, PipelineInput, PipelineStep, StepOutput
from .workflow.runtime import PipelineRuntime
from .workflow.workspace import selected_input
from .workspace import dataset, image_dataset


def describe_method(method):
    return dict(identity=asdict(method.identity), slot=method.slot,
                inputs=[asdict(p) for p in method.inputs], outputs=[asdict(p) for p in method.outputs],
                parameters=[asdict(p) for p in method.parameters], cacheable=method.cacheable,
                units=dict(method.units), label=method.label, description=method.description)


def allowed(entry, permissions, scopes):
    release = entry.release
    if release is None:
        return True
    return permissions.allowed(release, TRUSTED_PYTHON) and all(
        permissions.allowed_for(release, entry.contribution.id, name)
        for name in set(scopes) | set(entry.requested_access))


def catalog(app, permissions):
    methods = list(app.methods)
    entries = {}
    for entry in app.plugins.contributions("method"):
        method = entry.contribution.implementation
        if entry.release:
            method = replace(method, identity=replace(method.identity, digest=entry.release.digest))
        methods.append(method)
        entries[method.identity] = entry

    def authorize(method):
        entry = entries.get(method.identity)
        if entry is None:
            return method.identity.digest is None
        return allowed(entry, permissions, ("project.read", "project.write", "ui.action.invoke"))

    runtime = PipelineRuntime(methods, authorize=authorize)
    return tuple(methods), runtime, authorize


def method_action(method, runtime, section):
    port, = method.inputs
    ident = method.identity.contribution_id
    label = method.label or ident

    def apply(state, params):
        row = next(item for item in state[section] if item["id"] == params["selection"])
        controls = {p.id: params[p.id] for p in method.parameters}
        step = PipelineStep("compute", method.slot, method.identity, controls,
                            (PipelineBinding(port.name, PipelineInput(port.name)),), method.outputs)
        exports = tuple(PipelineBinding(p.name, StepOutput("compute", p.name)) for p in method.outputs)
        recipe = PipelineDefinition(ident, label, method.inputs, (step,), exports)
        outcome = runtime.run(recipe, {port.name: selected_input(row)}, source_ids={port.name: row["id"]})
        report = {"source": row["name"], "method": label, "parameters": controls}
        for name, value in outcome.outputs().items():
            if isinstance(value, SeriesResult):
                v = value.series
                item = dataset(name, v.x, v.y, x_unit=v.x_unit, y_unit=v.y_unit, parent=row["id"])
            elif isinstance(value, GridResult):
                n = value.columns
                item = image_dataset(name, [value.values[i:i+n] for i in range(0, len(value.values), n)],
                                     parent=row["id"], unit=value.unit)
            else:
                report[name] = payload_record(value)
                continue
            state[section].append(item)
            report[name] = {"id": item["id"], "size": len(item["x"])}
        from .io.result_file import result_identity
        report["result_sha256"] = result_identity(outcome.artifacts).sha256
        state.setdefault("method_runs", []).append(encode_results(outcome.artifacts))
        state.setdefault("results", []).append(report)

    return Action(ident, label, apply, method.parameters, description=method.description,
                  selected=True, reveal="results", batch=True, preview=True, input_kind=port.artifact_kind)
