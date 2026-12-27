"""Immutable per-user releases. Switch one pointer only after a successful probe."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from .component_version import version_key
from .core.scientific_core_runtime import BUNDLED_VERSION

from xrd_finder import HOST_ROOT, HOST_VERSION

PARTS = {"shell": "xrd_phase_finder", "core": "scientific_core"}
BASE = {"shell": HOST_VERSION, "core": BUNDLED_VERSION}
LIMIT = {"shell": 24 << 20, "core": 8 << 20}


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@dataclass(frozen=True)
class Pin:
    part: str
    version: str
    digest: str

    def __post_init__(self):
        if self.part not in PARTS or not isinstance(self.digest, str) or not re.fullmatch("[0-9a-f]{64}", self.digest):
            raise ValueError("Invalid release pin")
        version_key(self.version)

    @property
    def name(self):
        project = PARTS[self.part]
        return f"{project}-{self.version}-py3-none-any.whl"

def _members(archive, pin):
    package = "xrd_finder"
    seen = set()
    members = archive.infolist()
    if len(members) > 4000 or sum(i.file_size for i in members) > 96 << 20:
        raise ValueError("Oversized component")
    for item in members:
        name = item.filename
        if name.startswith(f"{PARTS[pin.part]}-{pin.version}.dist-info/"):
            continue
        if (not re.fullmatch(package + r"/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_@.-]+\.(?:py|svg|txt|whl|json|png|ico|ids|cif|xpff)", name)
                or item.orig_filename != name or name.casefold() in seen):
            raise ValueError(f"Unexpected component file {name}")
        seen.add(name.casefold())
        yield name, archive.read(item)
    if f"{package}/__init__.py" not in seen:
        raise ValueError("Component entry point missing.")


class ComponentStore:
    """Independent Finder and SDK pins, with a bundled fallback for each application."""

    def __init__(self, profile):
        self.root = profile.directory("components")
        self.path = self.root / "active.json"

    def state(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or set(data) - PARTS.keys():
            raise ValueError("Invalid component state")
        for part, values in data.items():
            for field in ("selected", "previous"):
                if values.get(field) and Pin(**values[field]).part != part:
                    raise ValueError("Component mismatch")
        return data

    def _folder(self, pin):
        path = self.root / pin.digest
        if path.resolve() != path:
            raise ValueError("Invalid component folder")
        return path

    def _verify(self, pin, *, prepare=False):
        folder = self._folder(pin)
        path = folder / pin.name
        if (path.is_symlink() or path.stat().st_size > LIMIT[pin.part]
                or sha256(path.read_bytes()).hexdigest() != pin.digest):
            raise ValueError("Component checksum mismatch")
        with ZipFile(path) as archive:
            metadata = f"{PARTS[pin.part]}-{pin.version}.dist-info/METADATA"
            if metadata not in archive.namelist():
                raise ValueError("Component name or version mismatch")
        if pin.part == "core":
            return path
        source = folder / "source"
        with ZipFile(path) as archive:
            members = dict(_members(archive, pin))
        if prepare and not source.exists():
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                tree = Path(temp) / "tree"
                for name, payload in members.items():
                    target = tree / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(payload)
                tree.rename(source)
        if source.is_symlink() or not source.is_dir():
            raise ValueError("Invalid component folder")
        for item in source.rglob("*"):
            if item.is_symlink() or (item.is_file() and item.relative_to(source).as_posix() not in members):
                raise ValueError("Unexpected shell file")
        if any((source / name).read_bytes() != body for name, body in members.items()):
            raise ValueError("Modified component")
        return source

    def launch(self, data=None):
        data = self.state() if data is None else data
        root = HOST_ROOT
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("SCI_PLATFORM_CORE_PIN", None)
        for part in PARTS:
            raw = data.get(part, {}).get("selected")
            if raw:
                pin = Pin(**raw)
                if version_key(pin.version) <= version_key(BASE[part]):
                    continue
                path = self._verify(pin)
                if part == "core":
                    env["SCI_PLATFORM_CORE_PIN"] = json.dumps([str(path), pin.version, pin.digest])
                else:
                    root = path
        return str(root), env

    def change(self, part, action, *, source=None, version=None, digest=None):
        if part not in PARTS:
            raise ValueError("Unknown component.")
        with file_lock(self.root / "change.lock"):
            data = self.state()
            entry = data.get(part, {})
            old = entry.get("selected")
            if action == "install":
                if source is None:
                    raise ValueError("Missing component file.")
                pin = Pin(part, version, digest)
                if version_key(pin.version) <= max(version_key(BASE[part]), version_key(old["version"] if old else BASE[part])):
                    raise ValueError("The requested component is not newer.")
                with Path(source).open("rb") as stream:
                    payload = stream.read(LIMIT[part] + 1)
                if len(payload) > LIMIT[part] or sha256(payload).hexdigest() != pin.digest:
                    raise ValueError("Component checksum mismatch")
                atomic(self._folder(pin) / pin.name, payload)
                self._verify(pin, prepare=True)
                selected = asdict(pin)
            elif action == "rollback" and "previous" in entry:
                selected = entry["previous"]
            elif action == "reset":
                selected = None
            else:
                raise ValueError("No previous component.")
            data[part] = {"selected": selected, "previous": old}
            root, env = self.launch(data)
            # Probe the exact combination before committing its pointer.
            with tempfile.TemporaryDirectory() as work:
                env.update(SCI_PLATFORM_ROOT=work, SCIENTIFIC_CORE_UARM_DIR=str(Path(work) / "budget"))
                env.update(XRD_FINDER_OFFLINE="1", XRD_FINDER_DATA_DIR=work)
                probe = """import json, sys
sys.path[:0] = json.loads(sys.argv[1])
from xrd_finder.platform import FrontendSession
from xrd_finder.application import create_app
from xrd_finder.platform.core.scientific_core_runtime import CORE_VERSION, require_scientific_core
require_scientific_core()
app = create_app()
if app.version != sys.argv[2] or CORE_VERSION != sys.argv[3]:
    raise ValueError("Incompatible release")
host = FrontendSession(app)
assert host.describe_interface().version == app.version and not host.issues
host.close()
"""
                expected = [max(BASE[k], (data.get(k, {}).get("selected") or {}).get("version", BASE[k]),
                                key=version_key) for k in ("shell", "core")]
                subprocess.run([sys.executable, "-IB", "-c", probe, json.dumps([root, *sys.path]), *expected],
                               env=env, cwd=work, timeout=60, check=True, capture_output=True)
            atomic(self.path, json.dumps(data).encode())
