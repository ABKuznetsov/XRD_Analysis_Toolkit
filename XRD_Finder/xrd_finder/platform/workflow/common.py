"""Shared data and compute context for workflow steps."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol, TypeAlias

from ..interface_model.parameters import Scalar


Parameters: TypeAlias = Mapping[str, Scalar]
"""Named scalar parameters; the host passes a detached, read-only mapping."""


def freeze_parameters(values: Parameters) -> Parameters:
    """Make a read-only copy of a validated scalar mapping."""
    return MappingProxyType(dict(values))


class ComputeContext(Protocol):
    """Cooperative progress/cancellation only; no project or GUI access."""

    def is_cancelled(self) -> bool: ...

    def report_progress(self, completed: int, total: int | None = None, message: str = "") -> None:
        """Report units of work done; total=None denotes indeterminate progress."""
        ...


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """Opaque handle to a typed artifact, resolved only by its host."""

    kind: str
    id: str
