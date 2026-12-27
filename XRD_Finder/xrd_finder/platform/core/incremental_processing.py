"""Document-local reusable computations, keyed and scheduled by Scientific Core."""
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4
from weakref import finalize

from ..cancellation import checkpoint, current_runtime_checkpoint, current_cancel_event
from .scientific_core_runtime import CORE_VERSION, require_scientific_core


_PROJECT = "application.processing"


def _fingerprint(data: bytes):
    from scientific_core import ContentFingerprint

    return ContentFingerprint("raw-bytes-v1", sha256(data).hexdigest())


class IncrementalSteps:
    """Core owns lookup, lineage and publication. Only accepted refs expose Python values."""

    def __init__(self):
        require_scientific_core()
        from scientific_core import SchemaRef
        from scientific_core.contracts import OperationContract, Port
        from scientific_core.plugins import Extension
        from scientific_core.provenance import MethodIdentity
        from scientific_core.registry import Capability
        from scientific_core.release import Release
        from scientific_core.schema import SchemaDescriptor
        from scientific_core.sdk import Application
        from scientific_core.workflow.incremental import IncrementalWorkflow

        self.results = {}
        self.inputs = {}
        self.size = 0
        self.pending = None
        self.app = app = Application()
        app.store.create(_PROJECT)
        self.value = SchemaRef("application.processing.value", 1)
        self.params = SchemaRef("application.processing.parameters", 1)
        # Input snapshots identify the exact float64 signal. Output snapshots are
        # opaque handles to detached, immutable results held only for this journal.
        app.schemas.register(SchemaDescriptor(self.value, "Signal digest or result handle", "binary"))
        app.schemas.register_validator(self.value, lambda s: len(s.payload) in (16, 32))
        app.schemas.register(SchemaDescriptor(self.params, "Native processing parameters", "json"))
        app.schemas.register_validator(self.params, lambda s: isinstance(json.loads(s.payload), dict))
        contract = OperationContract(_PROJECT, 1, (Port("input", self.value),), (Port("result", self.value),),
                                     parameters=self.params)
        app.contracts.register(contract)
        code = Path(__file__).read_bytes()
        self.release = Release("builtin", "1.0.0", _fingerprint(code))
        identity = MethodIdentity(_PROJECT, "builtin.compute", "1.0.0", _fingerprint(code))
        cap = Capability(self.release.provider_id, identity, contract.ref)
        from weakref import WeakMethod
        callback = WeakMethod(self._calculate)
        app.plugins.install(Extension(self.release, ((cap, lambda *args: callback()(*args)),)), code)
        app.permissions.grant(self.release, "execute", contract.ref)
        self.selection = app.plugins.select(cap)
        self.flow = IncrementalWorkflow(app, _PROJECT, "native", trust_history=False)
        self.close = finalize(self, app.close)

    def _input(self, digest):
        from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, Snapshot
        from scientific_core.project import ProjectChange

        if digest not in self.inputs:
            ref = RevisionRef(ObjectId("s" + uuid4().hex), RevisionId("1"))
            revision = ObjectRevision(ref, Snapshot(self.value, bytes.fromhex(digest)))
            project = self.app.store.current(_PROJECT)
            self.app.commands.apply(uuid4().hex, ProjectChange(project.revision, revisions=(revision,)))
            self.app.permissions.grant(self.release, "read", ref)
            self.inputs[digest] = ref
        return self.inputs[digest]

    def _calculate(self, inputs, parameters):
        from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, Snapshot
        from scientific_core.runtime.context import current_execution

        (_, source), = inputs
        expected, options, calculate = self.pending
        if source.ref != expected or parameters != options:
            raise ValueError("The processing request changed before execution.")
        token = current_runtime_checkpoint.set(current_execution().checkpoint)
        try:
            checkpoint()
            result = calculate()
            checkpoint()
        finally:
            current_runtime_checkpoint.reset(token)
        handle = uuid4()
        ref = RevisionRef(ObjectId("r" + handle.hex), RevisionId("1"))
        revision = ObjectRevision(ref, Snapshot(self.value, handle.bytes), (source.ref,))
        self.results[ref] = result
        return (("result", revision),)

    def run(self, slot, digest, calculate):
        from scientific_core import Snapshot
        from scientific_core.provenance import Binding
        from scientific_core.workflow.incremental import Calculation

        source = self._input(digest)
        options = Snapshot(self.params, json.dumps({"key": digest}).encode())
        operation = Calculation(slot, self.selection, (Binding("input", source),), options,
                                _fingerprint(CORE_VERSION.encode()))
        self.pending = source, options, calculate
        event = current_cancel_event.get()
        try:
            outcome = self.flow.run((operation,), cancelled=event.is_set if event else None)
        finally:
            self.pending = None
        binding, = outcome.outputs[slot]
        if outcome.executed:
            self.app.permissions.grant(self.release, "read", binding.ref)
        return self.results[binding.ref], bool(outcome.reused)
