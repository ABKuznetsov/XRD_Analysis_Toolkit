"""Backend-neutral description of a plot's drawable data.

Coordinates may be borrowed read-only sequences or numerical arrays. The model
does not convert large traces to Python objects or contain any canvas objects.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

@dataclass(frozen=True, slots=True)
class LegendSample:
    kind: str
    text: str = ""


class CanvasLayer(StrEnum):
    BACKGROUND = "background"
    GRID = "grid"
    AXES = "axes"
    OBSERVED = "observed"
    PROCESSED = "processed"
    MARKERS = "markers"
    LABELS = "labels"
    PLUGIN_OVERLAY = "plugin_overlay"
    CURSOR = "cursor"
    LEGEND = "legend"


@dataclass(frozen=True, slots=True)
class CanvasItemTag:
    layer: CanvasLayer
    owner_id: str | None = None
    object_id: str | None = None
    exportable: bool = True


@dataclass(frozen=True, slots=True)
class PlotPen:
    color: str
    width: float
    style: Literal["solid", "dash", "dot"] = "solid"


@dataclass(frozen=True, slots=True)
class PlotCurve:
    x: Sequence[float]
    y: Sequence[float]
    tag: CanvasItemTag
    pen: PlotPen
    _: KW_ONLY
    name: str | None = None
    data_item: bool = False
    connect: Literal["pairs"] | None = None
    ignore_bounds: bool = False
    z: int | None = None


@dataclass(frozen=True, slots=True)
class PlotMarkers:
    x: Sequence[float]
    y: Sequence[float]
    tag: CanvasItemTag
    pen: PlotPen
    _: KW_ONLY
    symbol: Literal["o", "x", "tick"] = "o"
    size: int = 8
    brush: str | None = None
    use_cache: bool | None = None
    hoverable: bool = False
    target: str | None = None
    selected: bool = False
    ignore_bounds: bool = False
    z: int | None = None


@dataclass(frozen=True, slots=True)
class PlotLabel:
    x: float
    y: float
    text: str
    color: str
    anchor_y: float
    tag: CanvasItemTag
    selected: bool = False


PlotItem = PlotCurve | PlotMarkers | PlotLabel


@dataclass(frozen=True, slots=True)
class PlotContent:
    items: tuple[PlotItem, ...] = ()
    legend_samples: Mapping[str, tuple[LegendSample, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "legend_samples", MappingProxyType(dict(self.legend_samples)))


@dataclass(frozen=True, slots=True)
class AxisLabel:
    text: str
    units: str


@dataclass(frozen=True, slots=True)
class ObservedPlot:
    series_id: str
    title: str
    x_axis: AxisLabel
    y_axis: AxisLabel
    x_limits: tuple[float, float] | None
    content: PlotContent


def record_legend_samples(samples_by_owner: dict[str, dict[str, LegendSample]], key: str, *entries: LegendSample) -> None:
    if entries:
        samples = samples_by_owner.setdefault(key, {})
        for entry in entries:
            samples.setdefault(entry.kind, entry)


def ordered_legend_samples(samples_by_owner: Mapping[str, Mapping[str, LegendSample]]) -> dict[str, tuple[LegendSample, ...]]:
    order = ("line", "dash", "dot", "tick", "marker", "position")
    return {key: tuple(samples[kind] for kind in order if kind in samples)
            for key, samples in samples_by_owner.items()}
