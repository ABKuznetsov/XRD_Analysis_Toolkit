"""V1 platform plugin registration API. Loading a package is an explicit host action."""

from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, field
import re
from types import MappingProxyType
from typing import Any

from .permissions import ReleaseIdentity, is_valid_contribution_id


API_VERSION = 1
ACTION = "action"
IMPORTER_SLOT = "importer"
EXPORT_FORMAT_SLOT = "exporter"
SOURCE = "source"
_DATA_FORMAT_SLOTS = frozenset({IMPORTER_SLOT, EXPORT_FORMAT_SLOT})
_CODEC_SUFFIX = re.compile(r"\.[a-z0-9][a-z0-9_-]{0,15}")


@dataclass(frozen=True, slots=True)
class Contribution:
    slot: str
    id: str
    label: str
    implementation: Any
    options: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", MappingProxyType(dict(self.options)))


@dataclass(frozen=True, slots=True)
class Plugin:
    id: str
    version: str
    contributions: tuple[Contribution, ...]
    api_version: int = API_VERSION


@dataclass(frozen=True, slots=True)
class RegisteredContribution:
    plugin_id: str
    plugin_version: str
    contribution: Contribution
    release: ReleaseIdentity | None = None
    requested_access: tuple[str, ...] = ()


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, Plugin] = {}
        self._contributions: dict[tuple[str, str], RegisteredContribution] = {}

    def register(
        self, plugin: Plugin, *, release: ReleaseIdentity | None = None,
        requested_access: Mapping[tuple[str, str], tuple[str, ...]] | None = None,
    ) -> None:
        self._install(plugin, replace_existing=False, release=release, requested_access=requested_access)

    def with_live_release(
        self, plugin: Plugin, *, release: ReleaseIdentity | None = None,
        requested_access: Mapping[tuple[str, str], tuple[str, ...]] | None = None,
        interchangeable_slots: frozenset[str] = frozenset(),
    ) -> PluginRegistry:
        candidate = copy(self)
        candidate._install(
            plugin, replace_existing=True, release=release, requested_access=requested_access,
            interchangeable_slots=interchangeable_slots,
        )
        return candidate

    def adopt_live_release(self, candidate: PluginRegistry) -> None:
        self._contributions = candidate._contributions
        self._plugins = candidate._plugins

    def _install(
        self, plugin: Plugin, *, replace_existing: bool, release: ReleaseIdentity | None,
        requested_access: Mapping[tuple[str, str], tuple[str, ...]] | None,
        interchangeable_slots: frozenset[str] = frozenset(),
    ) -> None:
        if plugin.api_version != API_VERSION:
            raise ValueError(f"{plugin.id}: unsupported plugin API {plugin.api_version}")
        if release and (release.plugin_id, release.version) != (plugin.id, plugin.version):
            raise ValueError("Plugin identity does not match the release.")
        previous = self._plugins.get(plugin.id)
        if not plugin.id or not plugin.version or (previous is not None and not replace_existing):
            raise ValueError(f"{plugin.id}: missing version or duplicate plugin ID")
        if previous is not None:
            before = {item.slot for item in previous.contributions}
            after = {item.slot for item in plugin.contributions}
            if before != after and not (before | after) <= interchangeable_slots:
                raise ValueError(f"{plugin.id}: live updates cannot change the active plugin type")
        retained = {key: entry for key, entry in self._contributions.items() if entry.plugin_id != plugin.id}
        additions: dict[tuple[str, str], RegisteredContribution] = {}
        access = requested_access if requested_access is not None else {}
        data_suffixes = {
            (kind, entry.contribution.options["suffix"])
            for (kind, _), entry in retained.items() if kind in _DATA_FORMAT_SLOTS
        }
        for item in plugin.contributions:
            key = (item.slot, item.id)
            if not all((*key, item.label)) or key in retained or key in additions:
                raise ValueError(f"{plugin.id}: invalid or duplicate contribution {key}")
            if not is_valid_contribution_id(item.id):
                raise ValueError(f"{plugin.id}: invalid contribution ID")
            if item.slot == ACTION:
                from xrd_finder.platform.application import Action
                if not isinstance(item.implementation, Action) or item.implementation.id != item.id:
                    raise ValueError(f"{plugin.id}: invalid action")
            elif item.slot == "panel":
                from .presentation import Panel
                if not isinstance(item.implementation, Panel):
                    raise ValueError("Invalid panel descriptor.")
            elif item.slot == "method":
                from dataclasses import replace
                from ..workflow.runtime import Method, PipelineRuntime
                method = item.implementation
                if (not isinstance(method, Method) or method.identity.contribution_id != item.id
                        or method.identity.plugin_id != plugin.id or method.identity.version != plugin.version):
                    raise ValueError("Invalid method identity.")
                if release:
                    method = replace(method, identity=replace(method.identity, digest=release.digest))
                PipelineRuntime((method,))
            elif item.slot == SOURCE:
                if not all(callable(getattr(item.implementation, m, None)) for m in ("search", "fetch")):
                    raise ValueError(f"{plugin.id}: expected a source with search and fetch")
            elif item.slot in _DATA_FORMAT_SLOTS:
                suffix = item.options.get("suffix")
                if (
                    not isinstance(item.id, str) or not item.id.strip() or item.id != item.id.strip()
                    or not isinstance(item.label, str) or not item.label.strip() or not callable(item.implementation)
                    or not isinstance(suffix, str) or not _CODEC_SUFFIX.fullmatch(suffix)
                    or (item.slot, suffix) in data_suffixes
                ):
                    raise ValueError(f"{plugin.id}: invalid or duplicate data format {item.id!r}")
                data_suffixes.add((item.slot, suffix))
            additions[key] = RegisteredContribution(plugin.id, plugin.version, item, release, tuple(access.get(key, ())))
        self._contributions = retained | additions
        self._plugins = self._plugins | {plugin.id: plugin}

    def contributions(self, slot: str) -> tuple[RegisteredContribution, ...]:
        return tuple(entry for (kind, _), entry in self._contributions.items() if kind == slot)

    def resolve(self, slot: str, identifier: str) -> RegisteredContribution:
        return self._contributions[slot, identifier]

    def installed_version(self, plugin_id: str) -> str | None:
        plugin = self._plugins.get(plugin_id)
        return plugin.version if plugin is not None else None
