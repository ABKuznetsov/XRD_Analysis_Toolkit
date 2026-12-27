"""Versioned project storage. Each save publishes one immutable root in a Core-managed transaction."""

from __future__ import annotations

from contextlib import closing, contextmanager
from .formats import ProjectVersion
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.scientific_core_runtime import require_scientific_core
from tempfile import NamedTemporaryFile
import os

VERSION = 1
APP_ID = int.from_bytes(b"SCIP", "big")
MAX_ASSET = 64 << 20
MAX_TOTAL = 256 << 20
MAX_ITEMS = 10_000
_HEX = re.compile("[0-9a-f]{64}")
_SCHEMA = (
    "CREATE TABLE objects (digest TEXT PRIMARY KEY NOT NULL, payload BLOB NOT NULL)",
    "CREATE TABLE versions (id INTEGER PRIMARY KEY, saved TEXT NOT NULL, token TEXT NOT NULL, "
    "root TEXT NOT NULL REFERENCES objects(digest))",
)
_READS = {
    "schema": "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name",
    "head": "SELECT token FROM versions ORDER BY id DESC LIMIT 1",
    "current": "SELECT id, saved, token, root FROM versions ORDER BY id DESC LIMIT 1",
    "version": "SELECT id, saved, token, root FROM versions WHERE id=?",
    "history": "SELECT id, saved, token, root FROM versions ORDER BY id DESC LIMIT ?",
    "object": "SELECT payload FROM objects WHERE digest=?",
    "present": "SELECT 1 FROM objects WHERE digest=?",
}
_WRITES = {
    "put": "INSERT INTO objects(digest,payload) VALUES(?,?)",
    "publish": "INSERT INTO versions(saved,token,root) VALUES(?,?,?)",
}
_RECOVERY = {"settle": f"PRAGMA user_version={VERSION}"}


def initialize(path: Path):
    # SQLiteProvider opens existing databases only. Keep schema provisioning
    # confined to an unpublished empty file on the destination filesystem.
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute(f"PRAGMA application_id={APP_ID}")
            db.execute(f"PRAGMA user_version={VERSION}")
            for sql in _SCHEMA:
                db.execute(sql)
    except sqlite3.Error as exc:
        raise OSError("Could not initialize the project.") from exc


def _rows(tx, name, args=(), *, size=4096):
    for batch in tx.batches(name, args, batch_rows=1, row_bytes=size):
        yield from batch


def _one(tx, name, args=(), *, size=4096):
    rows = list(_rows(tx, name, args, size=size))
    if len(rows) != 1:
        raise ValueError(f"Missing project {name}.")
    return rows[0]


@contextmanager
def _transaction(path, *, write=False):
    require_scientific_core()
    from scientific_core.contracts.families import ExtensionDescriptor
    from scientific_core.data import DATA_ACCESS, DataAccessError, GenerationConflict, SQLiteProvider
    from scientific_core.sdk import Application

    with path.open("rb") as stream:
        header = stream.read(100)
    if (header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01"
            or int.from_bytes(header[68:72], "big") != APP_ID):
        raise ValueError("This is not a single-file project.")
    if int.from_bytes(header[60:64], "big") != VERSION:
        raise ValueError("Unsupported project version.")
    # SQLite may have to roll back a hot journal before the first read.
    journal = Path(str(path) + "-journal")
    recover = journal.is_file()
    writes = dict(_WRITES) if write else {}
    if recover:
        writes.update(_RECOVERY)
    descriptor = ExtensionDescriptor(DATA_ACCESS, "platform", "project", "v1", ("read", "write", "snapshot"))
    provider = SQLiteProvider(path, reads=_READS, writes=writes, max_value_bytes=MAX_ASSET + 4096)
    try:
        with Application() as app:
            source = app.data_source(descriptor, provider, authorize=lambda name, mode:
                                     name in _READS if mode == "read" else name in writes)
            if recover:
                # A crash before page spill can leave a cold journal that a
                # read alone ignores. Let SQLite retire it under its writer
                # lock without creating a project revision or deleting files.
                with source.transaction(write=True) as tx:
                    _validate_schema(tx)
                    if journal.is_file():
                        tx.write("settle", [()])
            with source.transaction(write=write) as tx:
                _validate_schema(tx)
                yield tx
                checkpoint()
    except GenerationConflict as exc:
        raise ValueError("Project changed on disk. Reopen it or save a copy.") from exc
    except DataAccessError as exc:
        raise OSError("Cannot access the project. Check file integrity, permissions and disk space.") from exc


def _validate_schema(tx):
    if tuple(row[0] for row in _rows(tx, "schema")) != _SCHEMA:
        raise ValueError("Unexpected project database schema.")


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(data):
    return sha256(data).hexdigest()


def _check_key(key):
    if not isinstance(key, str) or not _HEX.fullmatch(key):
        raise ValueError("Invalid project object identifier.")
    return key


def _read_object(tx, key, limit):
    checkpoint()
    (payload,) = _one(tx, "object", (_check_key(key),), size=limit)
    if type(payload) is not bytes or len(payload) > limit or _digest(payload) != key:
        raise ValueError("Corrupt project object.")
    return payload


class _Writer:
    def __init__(self, tx, existing):
        self.tx = tx
        self.existing = existing
        self.seen = set()
        self.total = 0

    def put(self, payload):
        checkpoint()
        if not 0 < len(payload) <= MAX_ASSET:
            raise ValueError("Invalid or oversized project object.")
        key = _digest(payload)
        if key not in self.seen:
            if self.existing is None or not any(_rows(self.tx, "present", (key,))):
                self.tx.write("put", [(key, payload)])
            self.seen.add(key)
        return key


def _version(tx, number=None):
    if number is None:
        row = _one(tx, "current")
    else:
        if type(number) is not int or not 1 <= number <= 2**63 - 1:
            raise ValueError("Invalid project version.")
        row = _one(tx, "version", (number,))
    return row


def history(path, limit=100):
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("Invalid version limit.")
    with _transaction(Path(path)) as tx:
        return tuple(ProjectVersion(n, stamp) for n, stamp, _, _ in _rows(tx, "history", (limit,)))


def publish(tx, root):
    token = uuid4().hex
    tx.write("publish", [(datetime.now(timezone.utc).isoformat(), token, root)])
    return token


def _index(tx, app_id, revision):
    root = _version(tx, revision)[3]
    index = json.loads(_read_object(tx, root, 4 << 20))
    if not isinstance(index, dict) or index.get("application") != app_id:
        raise ValueError("This project belongs to a different application.")
    keys = index.get("sections")
    if not isinstance(keys, dict) or len(keys) > MAX_ITEMS:
        raise ValueError("Invalid section index.")
    for key in keys.values():
        _check_key(key)
    return keys


def read_section(path, app_id, name, *, revision=None):
    """Fetch one top-level value without decoding unrelated arrays or results."""
    with _transaction(Path(path)) as tx:
        key = _index(tx, app_id, revision)[name]
        return json.loads(_read_object(tx, key, MAX_ASSET))


def load(path, app_id, *, revision=None):
    with _transaction(Path(path)) as tx:
        sections = {}
        remaining = MAX_TOTAL
        for name, key in _index(tx, app_id, revision).items():
            payload = _read_object(tx, key, min(MAX_ASSET, remaining))
            remaining -= len(payload)
            sections[name] = json.loads(payload)
        return sections, tx.generation("head")


def _store(path, app_id, sections, token):
    if len(sections) > MAX_ITEMS:
        raise ValueError("Too many sections.")
    with _transaction(path, write=True) as tx:
        if token is not None:
            tx.generation("head", expected=token)
            _index(tx, app_id, None)
        writer = _Writer(tx, path if token is not None else None)
        keys = {}
        for name, value in sections.items():
            if not isinstance(name, str) or not name:
                raise ValueError("Expected a non-empty section name.")
            payload = _json(value)
            writer.total += len(payload)
            if writer.total > MAX_TOTAL:
                raise ValueError("Project exceeds the total data budget.")
            keys[name] = writer.put(payload)
        index = _json({"application": app_id, "sections": keys})
        if len(index) > 4 << 20:
            raise ValueError("Project index is too large.")
        root = writer.put(index)
        if token is not None and _version(tx)[3] == root:
            return token
        return publish(tx, root)


def save(path, app_id, sections, *, token=None):
    """Publish a new standalone file or commit against a known generation."""
    path = Path(path)
    if token is not None:
        return _store(path, app_id, sections, token)
    if os.path.lexists(path):
        raise FileExistsError(f"Choose a new file name. {path} already exists.")
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        initialize(temp)
        result = _store(temp, app_id, sections, None)
        if os.name == "nt":
            temp.rename(path)
        else:
            os.link(temp, path)
        return result
    finally:
        temp.unlink(missing_ok=True)
