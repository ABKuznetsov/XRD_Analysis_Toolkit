"""Validate a complete recipe before invoking any application-supplied method."""
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from threading import RLock
from types import MappingProxyType
from typing import Iterator
from uuid import uuid4

from ..cancellation import checkpoint, current_task_progress, report_task_progress
from ..interface_model.parameters import ChoiceParameter, ParameterSpec, normalize_parameters
from ..io.workflow_recipe import encode_workflow_recipe, decode_workflow_recipe
from .artifacts import (
    ARTIFACT_KINDS, ArtifactPayload, ScientificArtifact,
    _check_method, artifact_kind, validate_artifacts, validate_artifact_parameters,
)
from .common import ArtifactRef
from .definition import (
    ArtifactBinding, MethodRef, PipelineBinding, PipelineDefinition, PipelineInput,
    PipelinePort, PipelineRunResult, StepOutput,
)

_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_STEP_UNITS = 1000


@contextmanager
def _step_progress(finished: int, step_count: int, step_id: str) -> Iterator[None]:
    observer = current_task_progress.get()
    if observer is None:
        yield
        return

    start = finished * _STEP_UNITS
    overall_total = step_count * _STEP_UNITS
    last_units, last_message = 0, step_id
    report_task_progress(start, overall_total, step_id)

    def forward(completed: int, total: int | None, message: str) -> None:
        nonlocal last_units, last_message
        # An unknown local total does not undo measured progress. Keep the final
        # unit for the host, which still has to accept and record the step's result.
        units = min(_STEP_UNITS - 1, completed * _STEP_UNITS // total) if total else 0
        units = max(last_units, units)
        detail = f"{step_id}: {message}" if message else step_id
        if (units, detail) != (last_units, last_message):
            last_units, last_message = units, detail
            observer(start + units, overall_total, detail)

    token = current_task_progress.set(forward)
    try:
        yield
    finally:
        current_task_progress.reset(token)


def _named(items) -> dict:
    pairs = tuple(items)
    if any(not isinstance(name, str) or not _NAME.fullmatch(name) for name, _ in pairs):
        raise ValueError("Pipeline ports require a stable lowercase name.")
    result = dict(pairs)
    if len(result) != len(pairs) or len(result) > 8:
        raise ValueError("Pipeline ports must have unique names (up to eight).")
    return result


def _ports(ports: tuple[PipelinePort, ...]) -> dict[str, str]:
    if not isinstance(ports, tuple) or len(ports) > 8 or any(not isinstance(port, PipelinePort) for port in ports):
        raise ValueError("A pipeline requires typed port declarations.")
    result = _named((port.name, port.artifact_kind) for port in ports)
    if any(not isinstance(kind, str) or kind not in ARTIFACT_KINDS for kind in result.values()):
        raise ValueError("Unsupported scientific artifact type.")
    return result


def _named_sources(bindings: tuple[PipelineBinding, ...]) -> dict[str, PipelineInput | StepOutput]:
    if (not isinstance(bindings, tuple) or len(bindings) > 8
            or any(not isinstance(item, PipelineBinding) for item in bindings)):
        raise ValueError("A pipeline requires typed input and output bindings.")
    sources = _named((item.name, item.source) for item in bindings)
    if any(not isinstance(source, (PipelineInput, StepOutput))
           or not isinstance(source.name, str) or not _NAME.fullmatch(source.name)
           or (isinstance(source, StepOutput)
               and (not isinstance(source.step_id, str) or not _NAME.fullmatch(source.step_id)))
           for source in sources.values()):
        raise ValueError("Invalid pipeline binding source.")
    return sources


@dataclass(frozen=True, slots=True)
class Method:
    """Only trusted, explicitly supplied implementations can run a recipe."""

    identity: MethodRef
    inputs: tuple[PipelinePort, ...]
    outputs: tuple[PipelinePort, ...]
    calculate: Callable
    parameters: tuple[ParameterSpec | ChoiceParameter, ...] = ()
    slot: str = "analysis"
    cacheable: bool = False
    label: str = ""
    description: str = ""
    units: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class PipelineOutcome:
    result: PipelineRunResult
    artifacts: tuple[ScientificArtifact, ...]
    reused_steps: tuple[str, ...]

    def outputs(self):
        values = {a.ref: a.payload for a in self.artifacts}
        return {item.name: values[item.artifact] for item in self.result.outputs}


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(payload):
    from ..io.results import payload_record
    return sha256(_encode((artifact_kind(payload), payload_record(payload)))).hexdigest()


class PipelineRuntime:
    """One bounded cache per runtime. Only successfully completed runs populate it."""

    def __init__(self, methods, *, authorize=None, max_bytes=16 << 20):
        self._methods = {}
        self._authorize = authorize
        for method in methods:
            _check_method(method.identity)
            key = method.slot, method.identity
            if key in self._methods or not _ports(method.outputs) or not callable(method.calculate):
                raise ValueError("Invalid or duplicate method.")
            ports = _ports(method.inputs)
            if set(dict(method.units)) - ports.keys():
                raise ValueError("Unit constraint refers to an unknown input.")
            if any(type(p) not in (ParameterSpec, ChoiceParameter) for p in method.parameters):
                raise ValueError("Recipes only accept numeric and enumerated controls.")
            normalize_parameters(method.parameters, {})
            self._methods[key] = method
        self._core = None
        self._limit = max(0, max_bytes)
        self._lock = RLock()

    def _check_access(self, method):
        if method.identity.digest and self._authorize is None:
            raise PermissionError("External methods need an application authorization check.")
        if self._authorize and not self._authorize(method):
            raise PermissionError(method.identity.contribution_id)

    def _plan(self, definition):
        # Apply the same structural checks to Python and JSON callers.
        recipe = decode_workflow_recipe(encode_workflow_recipe(definition))
        kinds = {PipelineInput(p.name): p.artifact_kind for p in recipe.inputs}
        prepared = []
        for step in recipe.steps:
            method = self._methods.get((step.slot, step.method))
            if method is None:
                raise ValueError(f"{step.id}: unknown method, release or slot.")
            self._check_access(method)
            incoming = {name: kinds[src] for name, src in _named_sources(step.inputs).items()}
            if incoming != _ports(method.inputs) or _ports(step.outputs) != _ports(method.outputs):
                raise ValueError(f"{step.id}: incompatible ports.")
            params = validate_artifact_parameters(normalize_parameters(method.parameters, step.parameters))
            prepared.append((step, method, params))
            for port in step.outputs:
                kinds[StepOutput(step.id, port.name)] = port.artifact_kind
        return recipe, prepared

    def clear_cache(self):
        with self._lock:
            if self._core is not None:
                self._core.close()
                self._core = None

    def _evaluate(self, step, method, key, calculate):
        from ..io.results import payload_record
        from ..core.incremental_processing import IncrementalSteps
        if not method.cacheable or not self._limit:
            return calculate(), False
        with self._lock:
            if self._core and (len(self._core.results) >= 96 or self._core.size >= self._limit):
                self.clear_cache()
            if self._core is None:
                self._core = IncrementalSteps()
            outputs, reused = self._core.run(step.id, key.hex(), calculate)
            if not reused:
                self._core.size += sum(len(_encode(payload_record(v))) for v in outputs.values())
                if self._core.size > self._limit:
                    self.clear_cache()
            return outputs, reused

    def run(self, definition: PipelineDefinition, inputs: Mapping[str, ArtifactPayload], *, source_ids=None):
        with self._lock:
            try:
                return self._run(definition, inputs, source_ids=source_ids)
            except BaseException:
                self.clear_cache()
                raise

    def _run(self, definition, inputs, *, source_ids):
        """Run pure functions on immutable values. The caller publishes one complete outcome."""
        checkpoint()
        recipe, plan = self._plan(definition)
        if {k: artifact_kind(v) for k, v in inputs.items()} != _ports(recipe.inputs):
            raise ValueError("Unexpected pipeline inputs.")
        source_ids = source_ids or {}
        if set(source_ids) - inputs.keys():
            raise ValueError("Unknown input source.")
        values, digests = {}, {}
        for name, payload in inputs.items():
            ref = ArtifactRef(artifact_kind(payload), uuid4().hex)
            digests[ref] = _digest(payload)
            values[PipelineInput(name)] = ScientificArtifact(
                ref, name, MethodRef("builtin", "builtin.input", "1.0.0", None), payload,
                source_id=source_ids.get(name), input_digest=digests[ref] if name in source_ids else None)
        reused = []
        for i, (step, method, params) in enumerate(plan):
            checkpoint()
            self._check_access(method)
            bound = {b.name: values[b.source] for b in step.inputs}
            for name, unit in method.units:
                value = bound[name].payload
                actual = value.series.y_unit if hasattr(value, "series") else getattr(value, "unit", None)
                if actual != unit:
                    raise ValueError(f"{name} · требуется единица {unit}.")
            refs = {k: a.ref for k, a in bound.items()}
            key = sha256(_encode([step.slot, asdict(step.method), dict(params),
                                  {k: digests[r] for k, r in refs.items()}])).digest()
            with _step_progress(i, len(plan), step.id):
                def calculate():
                    arguments = MappingProxyType({k: a.payload for k, a in bound.items()})
                    result = dict(method.calculate(arguments, params))
                    if {k: artifact_kind(v) for k, v in result.items()} != _ports(method.outputs):
                        raise ValueError(f"{step.id}: invalid output values.")
                    return result

                outputs, was_reused = self._evaluate(step, method, key, calculate)
                if was_reused:
                    reused.append(step.id)
                checkpoint()
                run_id = uuid4().hex
                for port in step.outputs:
                    payload = outputs[port.name]
                    ref = ArtifactRef(port.artifact_kind, uuid4().hex)
                    digests[ref] = _digest(payload)
                    values[StepOutput(step.id, port.name)] = ScientificArtifact(
                        ref, f"{step.id} · {port.name}", step.method, payload,
                        inputs=tuple(dict.fromkeys(refs.values())), input_bindings=refs,
                        parameters=step.parameters, effective_parameters=params,
                        run_id=run_id, output_name=port.name)
            report_task_progress((i + 1) * _STEP_UNITS, len(plan) * _STEP_UNITS, step.id)
        artifacts = validate_artifacts(values.values())
        exports = tuple(ArtifactBinding(b.name, values[b.source].ref) for b in recipe.outputs)
        for _, method, _ in plan:
            self._check_access(method)
        checkpoint()
        return PipelineOutcome(PipelineRunResult(exports), artifacts, tuple(reused))
