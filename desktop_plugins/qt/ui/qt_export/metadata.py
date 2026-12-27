from __future__ import annotations

import hashlib
import re
import unicodedata
from xrd_finder.platform.plot_model import CanvasItemTag, CanvasLayer


CANVAS_LAYER_ORDER = tuple(CanvasLayer)


def tag_canvas_item(
    item,
    *,
    layer: CanvasLayer | str,
    owner_id: str | None = None,
    object_id: str | None = None,
    exportable: bool = True,
):
    normalized_layer = layer if isinstance(layer, CanvasLayer) else CanvasLayer(str(layer))
    tag = CanvasItemTag(
        layer=normalized_layer,
        owner_id=None if owner_id is None else str(owner_id),
        object_id=None if object_id is None else str(object_id),
        exportable=bool(exportable),
    )
    item._sci_export_tag = tag
    item._sci_layer = normalized_layer.value
    item._sci_owner_id = tag.owner_id
    if type(item).__module__.startswith("pyqtgraph.") and normalized_layer in (CanvasLayer.OBSERVED, CanvasLayer.PROCESSED,
                             CanvasLayer.BACKGROUND):
        # Shared registration point for data items created by the optional Qt renderer.
        from .screen_curves import register_curve

        register_curve(item)
    return item


def canvas_item_tag(item) -> CanvasItemTag | None:
    tag = getattr(item, "_sci_export_tag", None)
    return tag if isinstance(tag, CanvasItemTag) else None


def stable_svg_id(*parts: str) -> str:
    identity = "\x1f".join(str(part) for part in parts)
    normalized = unicodedata.normalize("NFKD", identity).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    if not slug or not slug[0].isalpha():
        slug = f"item-{slug}" if slug else "item"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:10]
    return f"{slug[:52]}-{digest}"
