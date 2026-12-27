"""Core ProjectSession owns revisions, navigation, external arrays and portable files."""
from collections.abc import MutableSequence
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import copysign, isfinite
from pathlib import Path
from struct import pack, unpack
from tempfile import mkdtemp
from uuid import uuid4
from weakref import finalize
import shutil

from .scientific_core_runtime import require_scientific_core
from .task_runtime import resource_host
from ..cancellation import checkpoint

_PAGE = 16384
_ARRAY = "$core.vector"
_TYPES = {"i64": "q", "f64": "d", "u8": "B"}


def _command_id():
    # Portable history pages expose the command ID without requiring a full journal restore.
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + uuid4().hex


class ByteColumn(bytearray):
    """An opaque byte array for the native project writer."""


class Vector(MutableSequence):
    """Pinned Core array. Read slices on demand, detach only this column on mutation."""

    def __init__(self, source, app):
        self.source, self.app = source, app
        self._changed = None
        self._page = None

    def unchanged_from(self, other):
        return (isinstance(other, Vector) and self._changed is None and other._changed is None
                and self.app is other.app and self.source.ref == other.source.ref)

    def __len__(self):
        return len(self._changed) if self._changed is not None else self.source.descriptor.shape[0]

    def _read(self, start, stop):
        if stop <= start:
            return []
        view = self.app.virtual_array([self.source], authorize=lambda key: key == self.source.ref)
        fmt = _TYPES[self.source.descriptor.dtype]
        result = []
        for i in range(start, stop, _PAGE):
            checkpoint()
            end = min(i + _PAGE, stop)
            raw = view.read((slice(i, end),)).payload
            result.extend(unpack(f"<{end-i}{fmt}", raw))
        return result

    def __iter__(self):
        if self._changed is not None:
            yield from self._changed
            return
        for start in range(0, len(self), _PAGE):
            yield from self._read(start, min(start + _PAGE, len(self)))

    def __getitem__(self, index):
        if self._changed is not None:
            return self._changed[index]
        if isinstance(index, slice):
            start, end, step = index.indices(len(self))
            return self._read(start, end) if step == 1 else [self[i] for i in range(start, end, step)]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        start = index // _PAGE * _PAGE
        if not self._page or self._page[0] != start:
            self._page = start, self._read(start, min(start + _PAGE, len(self)))
        return self._page[1][index-start]

    def _edit(self):
        if self._changed is None:
            self._changed = self[:]
            self._page = None
        return self._changed

    def __setitem__(self, index, value):
        self._edit()[index] = value

    def __delitem__(self, index):
        del self._edit()[index]

    def insert(self, index, value):
        self._edit().insert(index, value)

    def __deepcopy__(self, memo):
        return Vector(self.source, self.app) if self._changed is None else list(self._changed)


def materialize(item):
    if isinstance(item, ByteColumn):
        return list(item)
    if isinstance(item, Vector):
        return item[:]
    if isinstance(item, dict):
        return {k: materialize(v) for k, v in item.items()}
    if isinstance(item, list):
        return [materialize(v) for v in item]
    return item


def working_copy(value):
    """Clone a decoded journal tree. JSON cannot contain aliases or cycles.

    All containers are private to the action. Each vector gets its own
    copy-on-write handle, without fetching any pages of other scans.
    """
    kind = type(value)
    if kind is dict:
        return {key: working_copy(item) for key, item in value.items()}
    if kind is list:
        return list(map(working_copy, value))
    if kind is Vector:
        return value.__deepcopy__({})
    if value is None or kind in (str, int, float, bool):
        return value
    from copy import deepcopy
    return deepcopy(value)


def _column_type(value):
    if len(value) < 1024:
        return None
    kind = type(value[0])
    if kind in (float, int) and all(type(v) is kind and isfinite(v) for v in value):
        return "f64" if kind is float else "i64"
    return None


def unchanged_copy(value, previous):
    """Prove a detached action result still matches the decoded Core state.

    On any uncertainty fall back to the journal's canonical encoding and digest.
    """
    if value is previous:
        return True
    kind = type(value)
    if kind is list and type(previous) is Vector and previous._changed is None:
        # A cached Fit returns lists. Compare the exact little-endian bytes
        # against Core's logical digest without loading or compressing old pages.
        desc = previous.source.descriptor
        if len(value) != len(previous) or _column_type(value) != desc.dtype:
            return False
        digest = sha256()
        for block in DocumentHistory._blocks(value, desc.dtype):
            digest.update(block)
        return digest.hexdigest() == desc.content.fingerprint.sha256
    if kind is not type(previous):
        return False
    if kind is Vector:
        return value.unchanged_from(previous)
    if kind is list:
        return len(value) == len(previous) and all(map(unchanged_copy, value, previous))
    if kind is dict:
        return (value.keys() == previous.keys() and
                all(type(k) is str and unchanged_copy(v, previous[k]) for k, v in value.items()))
    if kind is float:
        return value == previous and (value != 0. or copysign(1., value) == copysign(1., previous))
    return kind in (str, int, bool) and value == previous


def _json(item):
    return json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _object_bytes(fields):
    """Canonical JSON object from already encoded values, identical to _json."""
    return b"{" + b",".join(_json(k) + b":" + fields[k] for k in sorted(fields)) + b"}"


class DocumentHistory:
    """One dedicated journal per open document. Keep it on disk only for crash recovery."""

    def __init__(self, profile, *, file=None, resume=None):
        self.plot_cache = {}
        # Only the last successfully published revision. Neither this decoded
        # baseline nor the bytes are exposed to handlers, exports or callers.
        self._parts = {}
        self._baseline = {}
        require_scientific_core()
        from scientific_core.sdk import Application
        self.app_id = profile.app_id
        self.directory = resume or Path(mkdtemp(prefix="working-", dir=profile.directory("cache", create=True)))
        self.keep = [bool(resume)]
        stack = ExitStack()
        stack.callback(self._dispose, self.directory, self.keep)
        self.close = finalize(self, stack.close)
        self.token = None
        try:
            target = self.directory / "journal"
            if resume is None:
                if file is None:
                    # An empty portable seed gives the new session an embedded Core chunk store.
                    file = self.directory / "seed.scp"
                    with Application() as app:
                        app.store.create(self.app_id)
                        with app.create_journal(self.directory / "seed") as log:
                            log.save_project_file(file)
                else:
                    with Application.open_project_file(file) as package:
                        self.token = package.info()["file_id"]
                Application.restore_project_file(file, target, expected_id=self.token)
            self.journal = stack.enter_context(Application.open_journal(
                target, embedded=True, history_host=resource_host()))
            self.app = self.journal.app
            # Keep Core's machine wake subscription for this document. The
            # journal owns the group, each task still acquires its own grant.
            self.task_group = self.app.resources(resource_host())
            self.session = stack.enter_context(self.journal.project(self.app_id))
            self.digest = None
            if self.session.current().revision.number:
                entry, self._parts = self._entry()
                self.digest = entry["digest"]
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _dispose(directory, keep):
        if not keep[0]:
            shutil.rmtree(directory, ignore_errors=True)

    def _entry(self, at=None):
        revision = self.session.read("document", at=at)
        if revision.snapshot.schema.type_id != "platform.document":
            raise ValueError("Unexpected project document.")
        data = json.loads(revision.snapshot.payload)
        sections = data["sections"]
        if not isinstance(sections, dict) or _ARRAY in sections:
            raise ValueError("Invalid project sections.")
        parts = {k: _json(sections[k]) for k in sorted(sections)}
        if sha256(_object_bytes(parts)).hexdigest() != data["digest"]:
            raise ValueError("Invalid project metadata.")
        return data, parts

    def _source(self, key):
        from scientific_core import RevisionId, RevisionRef
        ref = RevisionRef(self.session.object_id("array"), RevisionId(key))
        source = self.app.array_source(ref)
        desc = source.descriptor
        if (len(desc.shape) != 1 or desc.dtype not in _TYPES or desc.byte_order != "little"
                or key != desc.dtype + "-" + desc.content.fingerprint.sha256):
            raise ValueError("Invalid array declaration.")
        return source

    def _decode(self, value):
        if isinstance(value, dict):
            if _ARRAY in value:
                if set(value) != {_ARRAY}:
                    raise ValueError("Invalid vector reference.")
                return Vector(self._source(value[_ARRAY]), self.app)
            return {k: self._decode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._decode(v) for v in value]
        return value

    def state(self):
        entry, _ = self._entry()
        return self._decode(entry["sections"])

    def committed_state(self, *, previous=None):
        """Create a session snapshot detached from handlers and the journal cache.

        Only Session may pass its private read-only snapshot after publication.
        No caller may pass an action result here. Open and history navigation
        always start with new containers and vector handles.
        """
        state = {}
        for key, raw in self._parts.items():
            if key not in self._baseline:
                self._baseline[key] = self._decode(json.loads(raw))
            elif previous is not None and key in previous and unchanged_copy(previous[key], self._baseline[key]):
                state[key] = previous[key]
                continue
            state[key] = working_copy(self._baseline[key])
        return state

    def _encode(self, value, arrays):
        if value is None or type(value) in (str, int, float, bool):
            return value
        if isinstance(value, ByteColumn):
            if not value:
                return []
            blocks = (bytes(value[i:i+_PAGE]) for i in range(0, len(value), _PAGE))
            manifest = self.journal.array_store().write(blocks, codec="zlib")
            key = "u8-" + manifest.logical.fingerprint.sha256
            arrays[key] = "u8", len(value), manifest
            return {_ARRAY: key}
        if isinstance(value, Vector):
            if value.app is self.app and value._changed is None:
                return {_ARRAY: value.source.ref.revision_id.value}
            value = value[:]
        if isinstance(value, list):
            dtype = _column_type(value)
            if dtype is not None:
                manifest = self.journal.array_store().write(self._blocks(value, dtype), codec="zlib")
                key = dtype + "-" + manifest.logical.fingerprint.sha256
                arrays[key] = dtype, len(value), manifest
                return {_ARRAY: key}
            return [self._encode(v, arrays) for v in value]
        if isinstance(value, dict):
            if _ARRAY in value or any(type(k) is not str for k in value):
                raise ValueError("Invalid project field name.")
            return {k: self._encode(v, arrays) for k, v in value.items()}
        raise ValueError("Use JSON-compatible fields or Core vectors.")

    @staticmethod
    def _blocks(values, dtype):
        for i in range(0, len(values), _PAGE):
            checkpoint()
            block = values[i:i + _PAGE]
            yield pack(f"<{len(block)}{_TYPES[dtype]}", *block)

    def record(self, state, kind):
        from scientific_core import ExternalSnapshot, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
        from scientific_core.data import ArrayDescriptor
        from scientific_core.project import ProjectChange

        if not isinstance(state, dict) or _ARRAY in state or any(type(k) is not str for k in state):
            raise ValueError("Invalid project sections.")
        arrays, parts, baseline = {}, {}, {}
        for key in sorted(state):
            value = state[key]
            if key in self._baseline and unchanged_copy(value, self._baseline[key]):
                parts[key] = self._parts[key]
                baseline[key] = self._baseline[key]
            else:
                parts[key] = _json(self._encode(value, arrays))
        sections = _object_bytes(parts)
        digest = sha256(sections).hexdigest()
        if digest == self.digest:
            return False
        revisions = []
        for key, (dtype, length, manifest) in arrays.items():
            ref = RevisionRef(self.session.object_id("array"), RevisionId(key))
            try:
                self.app.store.revisions.get(ref)
            except KeyError:
                desc = ArrayDescriptor(manifest.logical, (length,), dtype, 1 if dtype == "u8" else 8, byte_order="little")
                self.journal.stage_array(ref, desc, manifest)
                revisions.append(ObjectRevision(ref, ExternalSnapshot(SchemaRef("platform.array", 1), desc.content)))
        head = RevisionRef(self.session.object_id("document"), RevisionId(uuid4().hex))
        payload = _object_bytes(dict(digest=_json(digest), sections=sections, kind=_json(kind),
                                     saved=_json(datetime.now(timezone.utc).isoformat())))
        revisions.append(ObjectRevision(head, Snapshot(SchemaRef("platform.document", 1), payload)))
        change = ProjectChange(self.session.current().revision, (head,), revisions=tuple(revisions))
        self.session.apply(_command_id(), change)
        self.digest = digest
        self._parts, self._baseline = parts, baseline
        return True

    def available(self, direction):
        return bool(self.session.status()[direction])

    def move(self, direction, *, number=None, validate=None):
        current = self.session.current().revision
        target = self.session.status()[direction] if number is None else number
        if type(target) is not int or not 1 <= target <= current.number:
            raise ValueError("Unknown project revision.")
        revision = replace(current, number=target)
        entry, parts = self._entry(revision)
        if validate:
            validate(self._decode(entry["sections"]))
        if number is None:
            getattr(self.session, direction)(_command_id(), current)
        else:
            self.session.restore(_command_id(), current, revision)
        self.digest = entry["digest"]
        self._parts, self._baseline = parts, {}

    def export(self, target, token=None):
        return self.journal.save_project_file(target, replace_id=token)["file_id"]
