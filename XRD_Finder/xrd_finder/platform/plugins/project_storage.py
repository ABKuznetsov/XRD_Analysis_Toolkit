"""Private data and typed outputs belonging to one active plugin contribution."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from uuid import uuid4

from ..cancellation import checkpoint
from ..core.document_history import ByteColumn
from ..interface_model.parameters import MethodRef
from ..io.results import decode_results, encode_results
from ..workflow.artifacts import ScientificArtifact, artifact_kind
from ..workflow.common import ArtifactRef

BLOCK_BYTES = 1 << 20
_active = ContextVar("plugin_storage", default=None)


def current_storage():
    handle = _active.get()
    if handle is None:
        raise PermissionError("No active plugin action.")
    return handle


@contextmanager
def action_storage(state, entry):
    if entry is None:
        yield
        return
    handle = ProjectStorage(state, entry)
    token = _active.set(handle)
    try:
        yield
    finally:
        handle.state = None
        _active.reset(token)


@dataclass(frozen=True)
class ProjectAsset:
    name: str
    format_id: str
    schema_version: int
    plugin_version: str
    metadata_json: str
    size: int
    sha256: str

    @property
    def metadata(self):
        return json.loads(self.metadata_json)


class ProjectStorage:
    def __init__(self, state, entry):
        self.state = state
        self.entry = entry

    def _namespace(self, write=False):
        if self.state is None:
            raise PermissionError("The plugin action has ended.")
        if write:
            return self.state.setdefault("plugin_data", {}).setdefault(self.entry.plugin_id, {})
        return self.state.get("plugin_data", {}).get(self.entry.plugin_id, {})

    def list(self):
        return tuple(ProjectAsset(**a["info"]) for a in self._namespace().get("assets", {}).values())

    def read(self, name, offset, size):
        if type(size) is not int or type(offset) is not int or offset < 0 or not 0 <= size <= BLOCK_BYTES:
            raise ValueError("Invalid asset window.")
        asset = self._namespace()["assets"][name]
        return bytes(asset["bytes"][offset:offset+size])

    def put(self, name, blocks, *, format_id, schema_version, metadata=None):
        if (not re.fullmatch(r"[\w][\w .+-]{0,199}", name)
                or not re.fullmatch("[a-z0-9][a-z0-9._-]{0,119}", format_id)
                or type(schema_version) is not int or schema_version < 1):
            raise ValueError("Invalid asset descriptor.")
        if metadata is not None and type(metadata) is not dict:
            raise ValueError("Expected a metadata object.")
        meta = json.dumps(metadata or {}, sort_keys=True, allow_nan=False)
        if len(meta) > 65536:
            raise ValueError("Oversized metadata.")
        data = ByteColumn()
        for block in blocks:
            checkpoint()
            if type(block) is not bytes or len(block) > BLOCK_BYTES:
                raise ValueError("Supply byte blocks up to 1 MiB.")
            data.extend(block)
        info = ProjectAsset(name, format_id, schema_version, self.entry.plugin_version, meta,
                            len(data), sha256(data).hexdigest())
        self._namespace(True).setdefault("assets", {})[name] = dict(info=asdict(info), bytes=data)
        return info

    def put_json(self, name, value, *, schema_version=1):
        """Private XPFF settings or results, scoped to the current plugin id."""
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
        return self.put(name, (data[i:i+BLOCK_BYTES] for i in range(0, len(data), BLOCK_BYTES)),
                        format_id="plugin.json", schema_version=schema_version)

    def get_json(self, name, default=None, *, schema_version=1):
        """Return a detached value. Migrations must explicitly read the old schema."""
        asset = self._namespace().get("assets", {}).get(name)
        if asset is None:
            return default
        info = ProjectAsset(**asset["info"])
        if info.format_id != "plugin.json" or info.schema_version != schema_version:
            raise ValueError("Incompatible plugin data format or schema.")
        data = bytearray()
        for i in range(0, info.size, BLOCK_BYTES):
            checkpoint()
            data.extend(self.read(name, i, min(BLOCK_BYTES, info.size-i)))
        if len(data) != info.size or sha256(data).hexdigest() != info.sha256:
            raise ValueError("Damaged plugin data.")
        return json.loads(data)

    def remove(self, name):
        del self._namespace(True)["assets"][name]

    def publish(self, title, payload, *, inputs=(), parameters=None):
        entry = self.entry
        if entry.release and "project.publish" not in entry.requested_access:
            raise PermissionError("project.publish")
        ref = ArtifactRef(artifact_kind(payload), uuid4().hex)
        method = (MethodRef(entry.plugin_id, entry.contribution.id, entry.plugin_version, entry.release.digest)
                  if entry.release else MethodRef("builtin", "builtin." + entry.contribution.id,
                                                   entry.plugin_version, None))
        results = self._namespace(True)
        previous = decode_results(results.get("results", []))
        item = ScientificArtifact(ref, title, method, payload, inputs=tuple(inputs), parameters=parameters or {})
        results["results"] = encode_results((*previous, item))
        return ref
