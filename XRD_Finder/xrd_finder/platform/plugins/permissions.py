"""Local, per-release and per-contribution authorization."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock

from xrd_finder.platform.core.release_identity import ReleaseIdentity


TRUSTED_PYTHON = "runtime.python.trusted"
_SCOPES = frozenset((TRUSTED_PYTHON,))
_CONTRIBUTION_SCOPES = frozenset((
    "project.read", "project.write", "project.publish", "ui.action.invoke",
    "ui.menu.add", "ui.panel.add", "ui.plot_layer.add", "ui.workspace.add",
    "runtime.invoke", "data.selected.read",
))
_CONTRIBUTION_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_CONTRIBUTION_LOCK = RLock()
_MAX_POLICY_BYTES = 1024 * 1024


def is_valid_contribution_id(value: object) -> bool:
    return (
        isinstance(value, str) and _CONTRIBUTION_ID.fullmatch(value) is not None
        and not value.startswith("platform.")
    )


def _read_policy(path: Path) -> dict:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Plugin permissions cannot be a symbolic link.")
    try:
        with path.open("rb") as handle:
            body = handle.read(_MAX_POLICY_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(body) > _MAX_POLICY_BYTES:
        raise ValueError("Plugin permissions file is too large.")

    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("Duplicate plugin permission entry.")
        return values

    state = json.loads(body, object_pairs_hook=unique)
    if not isinstance(state, dict):
        raise ValueError("Invalid plugin permissions file.")
    return state


def _write_policy(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".permissions-", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _encode_policy(state: dict[str, list[str]]) -> str:
    return json.dumps(state, sort_keys=True, indent=2) + "\n"


def _valid_scope(scope: object, scopes: frozenset[str]) -> bool:
    return isinstance(scope, str) and scope in scopes


class PermissionStore:
    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "permissions.json"
        self.contribution_path = Path(root) / "contribution-permissions.json"

    def _read(self) -> dict[str, list[str]]:
        state = _read_policy(self.path)
        for key, scopes in state.items():
            values = key.split(":")
            if len(values) != 3:
                raise ValueError("Invalid plugin permission identity.")
            ReleaseIdentity(*values)
            if not isinstance(scopes, list) or not all(_valid_scope(scope, _SCOPES) for scope in scopes):
                raise ValueError("Invalid plugin permissions file.")
        return state

    def _read_contributions(self) -> dict[str, list[str]]:
        state = _read_policy(self.contribution_path)
        for key, scopes in state.items():
            values = key.split(":")
            if len(values) != 4 or not is_valid_contribution_id(values[3]):
                raise ValueError("Invalid plugin contribution permission identity.")
            ReleaseIdentity(*values[:3])
            if (not isinstance(scopes, list)
                    or not all(_valid_scope(scope, _CONTRIBUTION_SCOPES) for scope in scopes)
                    or len(scopes) != len(set(scopes))):
                raise ValueError("Invalid plugin contribution permissions file.")
        return state

    def allowed(self, identity: ReleaseIdentity, scope: str) -> bool:
        if scope not in _SCOPES:
            return False
        try:
            return scope in self._read().get(identity.key, ())
        except (OSError, ValueError, RecursionError):
            return False

    def set_allowed(self, identity: ReleaseIdentity, scope: str, allowed: bool) -> None:
        if scope not in _SCOPES or type(allowed) is not bool:
            raise ValueError("Unknown permission or invalid permission decision.")
        state = self._read()
        scopes = set(state.get(identity.key, ()))
        if allowed:
            scopes.add(scope)
        else:
            scopes.discard(scope)
        if scopes:
            state[identity.key] = sorted(scopes)
        else:
            state.pop(identity.key, None)
        _write_policy(self.path, _encode_policy(state))

    def forget_plugin(self, plugin_id: str) -> None:
        """Discard this profile's grants when a plugin is uninstalled."""
        prefix = plugin_id + ":"
        with _CONTRIBUTION_LOCK:
            for path, state in ((self.path, self._read()), (self.contribution_path, self._read_contributions())):
                remaining = {key: scopes for key, scopes in state.items() if not key.startswith(prefix)}
                if remaining != state:
                    _write_policy(path, _encode_policy(remaining))

    def allowed_contributions(self, identity: ReleaseIdentity) -> frozenset[tuple[str, str]]:
        """Return the grants for exactly this release, without treating trust as a grant."""
        if not isinstance(identity, ReleaseIdentity):
            return frozenset()
        prefix = f"{identity.key}:"
        try:
            return frozenset(
                (key[len(prefix):], scope)
                for key, scopes in self._read_contributions().items() if key.startswith(prefix)
                for scope in scopes
            )
        except (OSError, ValueError, RecursionError):
            return frozenset()

    def allowed_for(self, identity: ReleaseIdentity, contribution_id: str, scope: str) -> bool:
        if not is_valid_contribution_id(contribution_id) or not _valid_scope(scope, _CONTRIBUTION_SCOPES):
            return False
        return (contribution_id, scope) in self.allowed_contributions(identity)

    def set_allowed_for(self, identity: ReleaseIdentity, contribution_id: str, scope: str, allowed: bool) -> None:
        if not is_valid_contribution_id(contribution_id) or not _valid_scope(scope, _CONTRIBUTION_SCOPES):
            raise ValueError("Unknown contribution or permission.")
        self.set_allowed_contributions(identity, {(contribution_id, scope): allowed})

    def set_allowed_contributions(
        self, identity: ReleaseIdentity, decisions: Mapping[tuple[str, str], bool],
    ) -> None:
        """Save all explicit decisions as one atomic update to the contribution policy."""
        if not isinstance(identity, ReleaseIdentity) or not isinstance(decisions, Mapping):
            raise ValueError("Invalid plugin contribution permission decisions.")
        changes = tuple(decisions.items())
        for key, allowed in changes:
            if (not isinstance(key, tuple) or len(key) != 2 or not is_valid_contribution_id(key[0])
                    or not _valid_scope(key[1], _CONTRIBUTION_SCOPES) or type(allowed) is not bool):
                raise ValueError("Unknown contribution, permission, or invalid permission decision.")
        if not changes:
            return
        with _CONTRIBUTION_LOCK:
            state = self._read_contributions()
            for (contribution_id, scope), allowed in changes:
                key = f"{identity.key}:{contribution_id}"
                scopes = set(state.get(key, ()))
                if allowed:
                    scopes.add(scope)
                else:
                    scopes.discard(scope)
                if scopes:
                    state[key] = sorted(scopes)
                else:
                    state.pop(key, None)
            encoded = _encode_policy(state)
            if len(encoded.encode("utf-8")) > _MAX_POLICY_BYTES:
                raise ValueError("Plugin permissions file is too large.")
            _write_policy(self.contribution_path, encoded)
