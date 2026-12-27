"""Per-application, offline-first plugin lifecycle with explicit per-release approval."""
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from .package_store import inspect_package
from . import shared_packages
from .permissions import PermissionStore, TRUSTED_PYTHON, is_valid_contribution_id, _CONTRIBUTION_SCOPES
from ..component_store import file_lock, atomic
from ..core.release_identity import ReleaseIdentity
from ..runtime_compat import check_current_runtime, satisfies


class PluginStore:
    def __init__(self, profile, version):
        self.profile = profile
        self.version = version
        self.root = profile.directory("plugins")
        self.policy = PermissionStore(self.root)
        self.index = self.root / "installed.json"

    def installed(self):
        try:
            data = json.loads(self.index.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if type(data) is not dict:
            raise ValueError("Invalid plugin state.")
        for key, row in data.items():
            if type(row.get("enabled")) is not bool:
                raise ValueError("Invalid plugin activation flag.")
            for release in (row["selected"], row.get("previous")):
                if release is not None and ReleaseIdentity(**release).plugin_id != key:
                    raise ValueError("Plugin state mismatch.")
        return data

    def _path(self, identity):
        return shared_packages.archive(self.root / (identity.digest + ".zip"), identity.digest)

    def review(self, path, *, expected=None):
        preview = inspect_package(path, expected_sha256=expected)
        manifest = preview.manifest
        if manifest.get("application") != self.profile.app_id:
            raise ValueError("Plugin targets a different application.")
        if manifest.get("requires_app") and not satisfies(self.version, manifest["requires_app"]):
            raise ValueError("Incompatible application version.")
        if manifest.get("runtime") != "trusted_python" or "payload/__init__.py" not in manifest["files"]:
            raise ValueError("Expected a trusted Python entry point.")
        entries = manifest.get("contributions")
        if not isinstance(entries, list) or not entries or len(entries) > 128:
            raise ValueError("Expected plugin contributions.")
        seen = set()
        for row in entries:
            if (not isinstance(row, dict) or not is_valid_contribution_id(row.get("id"))
                    or not row["id"].startswith(preview.release.plugin_id + ".") or row["id"] in seen
                    or not is_valid_contribution_id(row.get("slot"))
                    or not isinstance(row.get("permissions"), list)
                    or not all(isinstance(p, str) and p in _CONTRIBUTION_SCOPES for p in row["permissions"])):
                raise ValueError("Invalid plugin contribution or permission.")
            if row["slot"] in ("action", "method") and not {"project.read", "project.write", "ui.action.invoke"} <= set(row["permissions"]):
                raise ValueError("Action permissions missing.")
            if row["slot"] == "panel" and not {"project.read", "ui.panel.add"} <= set(row["permissions"]):
                raise ValueError("Panel permissions missing.")
            seen.add(row["id"])
        return preview

    def _save(self, data):
        atomic(self.index, json.dumps(data, sort_keys=True).encode())

    def install(self, path, *, expected_sha256, origin=None):
        preview = self.review(path, expected=expected_sha256)
        identity = preview.release
        content = Path(path).read_bytes()
        if sha256(content).hexdigest() != identity.digest:
            raise ValueError("Plugin changed after review.")
        with file_lock(self.root / "change.lock"):
            data = self.installed()
            old = data.get(identity.plugin_id, {})
            previous = old.get("selected")
            if origin and previous and old.get("origin") and old["origin"]!=origin:
                raise ValueError("Plugin source changed.")
            if previous == asdict(identity):
                return identity
            local = self.root / (identity.digest + ".zip")
            target = shared_packages.archive(local, identity.digest, source=path)
            if target == local:
                atomic(target, content)
            elif sha256(target.read_bytes()).hexdigest() != identity.digest:
                raise ValueError("Shared plugin checksum mismatch.")
            data[identity.plugin_id] = dict(selected=asdict(identity), previous=previous, enabled=False,
                                               origin=origin or old.get("origin"), previous_origin=old.get("origin"))
            self._save(data)
        return identity

    def details(self, plugin_id):
        identity = ReleaseIdentity(**self.installed()[plugin_id]["selected"])
        return self.review(self._path(identity), expected=identity.digest)

    def change(self, plugin_id, operation, *, expected_sha256):
        with file_lock(self.root / "change.lock"):
            data = self.installed()
            row = data[plugin_id]
            identity = ReleaseIdentity(**row["selected"])
            if identity.digest != expected_sha256:
                raise ValueError("Review the current plugin version first.")
            if operation == "approve":
                manifest = self.details(plugin_id).manifest
                check_current_runtime(manifest)
                grants = {(r["id"], scope): True for r in manifest["contributions"] for scope in r["permissions"]}
                self.policy.set_allowed_contributions(identity, grants)
                self.policy.set_allowed(identity, TRUSTED_PYTHON, True)
                row["enabled"] = True
            elif operation == "disable":
                row["enabled"] = False
                self.policy.set_allowed(identity, TRUSTED_PYTHON, False)
            elif operation == "rollback" and row["previous"]:
                previous = ReleaseIdentity(**row["previous"])
                self.review(self._path(previous), expected=previous.digest)
                row["selected"], row["previous"] = row["previous"], row["selected"]
                row["origin"], row["previous_origin"] = row.get("previous_origin"), row.get("origin")
                row["enabled"] = False
                self.policy.set_allowed(identity, TRUSTED_PYTHON, False)
            elif operation == "uninstall":
                self.policy.forget_plugin(plugin_id)
                del data[plugin_id]
            else:
                raise ValueError("Unavailable plugin operation.")
            self._save(data)
            if operation == "uninstall":
                for record in (row["selected"], row["previous"]):
                    if record:
                        # Uninstall for this account only. Other users may still use the shared file.
                        (self.root / (ReleaseIdentity(**record).digest + ".zip")).unlink(missing_ok=True)

    def activate(self, registry, *, reserved=()):
        from .installed_loader import register
        errors = []
        for key, row in self.installed().items():
            if not row["enabled"]:
                continue
            try:
                preview = self.details(key)
                identity, manifest = preview.release, preview.manifest
                if not self.policy.allowed(identity, TRUSTED_PYTHON):
                    raise PermissionError("Python trust is missing.")
                for entry in manifest["contributions"]:
                    if entry["slot"] in ("action", "method") and entry["id"] in reserved:
                        raise ValueError("Duplicate application action.")
                    if any(not self.policy.allowed_for(identity, entry["id"], p) for p in entry["permissions"]):
                        raise PermissionError("Contribution permission missing.")
                check_current_runtime(manifest)
                path = self._path(identity)
                raw = path.read_bytes()
                if sha256(raw).hexdigest() != identity.digest:
                    raise ValueError("Plugin checksum mismatch.")
                with ZipFile(BytesIO(raw)) as z:
                    assets = {name: z.read(name) for name in manifest["files"]}
                register(registry, identity, manifest, assets, path)
            except Exception as exc:
                errors.append(f"{key} · {exc}")
        return tuple(errors)
