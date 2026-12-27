"""Stable Finder releases. Network access is separate from plugin repositories."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
from time import time

from xrd_finder import HOST_VERSION, __version__
from .component_store import BASE, LIMIT, Pin, atomic
from .component_version import is_prerelease, version_key
from .plugins.github_catalog import online
from .plugins.online_catalog import _open_https, _unique_pairs

APP_ID = "xrd-phase-finder"
REPO = "https://github.com/ABKuznetsov/XRD_Analysis_Toolkit"
INDEX = "https://raw.githubusercontent.com/ABKuznetsov/XRD_Analysis_Toolkit/main/toolkit/updates/"
TARGETS = {"darwin": ("macos", ".pkg"), "win32": ("windows", ".exe"), "linux": ("linux", ".deb")}


@dataclass(frozen=True)
class Offer:
    kind: str
    version: str
    name: str
    url: str
    sha256: str
    size_bytes: int
    summary: str


def _manifest(name):
    online()
    url = INDEX + name + ".json"
    try:
        with _open_https(url) as response:
            if response.geturl() != url:
                raise ValueError("Unexpected update source.")
            raw = response.read((2 << 20) + 1)
    except OSError as exc:
        if getattr(exc.__cause__, "code", None) == 404:
            raise OSError("The Finder release catalog has not been published yet.") from exc
        raise
    if len(raw) > 2 << 20:
        raise ValueError("Oversized update catalog.")
    obj = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(obj, dict) or obj.get("app_id") != APP_ID or obj.get("manifest_version") != 1:
        raise ValueError("Invalid Finder update catalog.")
    return obj


def _offer(row, kind, suffix):
    name, version = row["name"], row["version"]
    version_key(version)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,155}", name) or not name.endswith(suffix):
        raise ValueError("Invalid release filename.")
    url = f"{REPO}/releases/download/v{version}/{name}"
    size, digest = row["size_bytes"], row["sha256"]
    if row["url"] != url or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Unexpected release origin or digest.")
    if type(size) is not int or not 0 < size <= LIMIT.get(kind, 1024 << 20):
        raise ValueError("Invalid release size.")
    if kind == "shell" and Pin(kind, version, digest).name != name:
        raise ValueError("Incompatible Finder wheel.")
    return Offer(kind, version, name, url, digest, size, str(row.get("summary", ""))[:1800])


def native_offer(data, system, machine, flavor, minimum):
    if data.get("channel") != "stable" or system not in TARGETS:
        raise ValueError("No compatible stable installer.")
    target, suffix = TARGETS[system]
    arch = {"aarch64":"arm64", "amd64":"x86_64", "x64":"x86_64"}.get(machine.lower(), machine.lower())
    choices = []
    for row in data["assets"]:
        if (row.get("type") != "installer" or row.get("platform") != target
                or row.get("arch") not in (arch, "universal")
                or row.get("flavor") not in (flavor, "Full")):
            continue
        item = _offer(row, "installer", suffix)
        if is_prerelease(item.version):
            continue
        if version_key(item.version) >= version_key(minimum) and version_key(item.version) > version_key(HOST_VERSION):
            choices.append((version_key(item.version), row.get("flavor") == flavor, item))
    if not choices:
        raise ValueError("No compatible installer published for this computer.")
    return max(choices, key=lambda x: x[:2])[2]


class ProgramUpdates:
    def __init__(self, store):
        self.store = store
        self.stamp = store.root / "finder-check.json"

    def due(self):
        if not os.environ.get("XRD_FINDER_INSTALL_FLAVOR"):
            return False
        try:
            online()
        except OSError:
            return False
        try:
            data = json.loads(self.stamp.read_bytes())
            return data["version"] != __version__ or not 0 <= time() - data["time"] < 86400
        except (KeyError, TypeError, OSError, ValueError):
            return True

    def check(self):
        data = _manifest("layers")
        if data.get("channel", "stable") != "stable":
            return None
        row = data["shell"]
        if is_prerelease(row["version"]):
            return None
        state = self.store.state()
        selected = state.get("shell", {}).get("selected") or {}
        current = max(map(version_key, (HOST_VERSION, __version__, selected.get("version", HOST_VERSION))))
        if version_key(row["version"]) <= current:
            return None
        minimum = row["minimum_host"]
        if sys.platform == "darwin":
            minimum = row.get("minimum_host_macos", minimum)
        core = state.get("core", {}).get("selected") or {}
        # ComponentStore.launch ignores overrides older than the bundled Core.
        core_version = max(version_key(BASE["core"]), version_key(core.get("version", BASE["core"])))
        if (row.get("installer_bridge") or row["host_api"] != 1 or row["sdk_api"] != 1
                or version_key(HOST_VERSION) < version_key(minimum)
                or core_version < version_key(row["minimum_core"])):
            return native_offer(_manifest(APP_ID), sys.platform, platform.machine(),
                                os.environ.get("XRD_FINDER_INSTALL_FLAVOR", "Full"), minimum)
        return _offer(row, "shell", ".whl")

    def install(self, item):
        online()
        if item.kind not in ("shell", "installer"):
            raise ValueError("Unknown update type.")
        suffix = ".whl" if item.kind == "shell" else TARGETS[sys.platform][1]
        _offer(vars(item), item.kind, suffix)
        if item.kind == "shell":
            Pin("shell", item.version, item.sha256)
        folder = self.store.root / "downloads"
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            path = Path(tmp) / item.name
            digest = sha256()
            remaining = item.size_bytes
            with _open_https(item.url) as response, path.open("xb") as out:
                while block := response.read(min(1 << 20, remaining + 1)):
                    remaining -= len(block)
                    if remaining < 0:
                        raise ValueError("Oversized update.")
                    out.write(block)
                    digest.update(block)
            if remaining or digest.hexdigest() != item.sha256:
                raise ValueError("Finder update size or SHA-256 mismatch.")
            if item.kind == "shell":
                self.store.change("shell", "install", source=path, version=item.version, digest=item.sha256)
                return
            target = folder / item.name
            os.replace(path, target)
            if sys.platform == "win32":
                os.startfile(str(target))
            else:
                subprocess.run(["/usr/bin/open" if sys.platform == "darwin" else "xdg-open", str(target)], check=True)

    def rollback(self):
        self.store.change("shell", "rollback")
