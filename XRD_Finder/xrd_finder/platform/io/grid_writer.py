"""Portable calibrated grids built through the Scientific Core SDK."""
from itertools import pairwise
from math import isfinite, prod
from struct import pack

from xrd_finder.platform.core.scientific_core_runtime import require_scientific_core
from hashlib import sha256

BLOCK_SIZE = 64 << 20

require_scientific_core()
from scientific_core import ExternalSnapshot, ObjectRevision, RevisionId, RevisionRef, SchemaRef
from scientific_core.data import ArrayCatalog, ArrayDescriptor, ArraySource, GridSpec
from scientific_core.sdk import Application
from scientific_core.transport.chunks import ChunkResolver, ChunkStore


class Writer:
    def __init__(self, journal, store, catalog):
        self.journal, self.store, self.catalog = journal, store, catalog
        self.refs = {}
        self.owners = {}
        self.rows = []

    def add(self, name, blocks, shape, dtype, width, semantics=None, grid=None):
        if name in self.refs:
            return self.refs[name]
        ref = RevisionRef(self.journal.app.store.object_id(name), RevisionId("1"))
        manifest = self.store.write(blocks)
        desc = ArrayDescriptor(manifest.logical, shape, dtype, width, byte_order="little")
        if self.catalog is None:
            self.journal.stage_array(ref, desc, manifest, semantics=semantics, grid=grid)
        else:
            owner = self.owners.setdefault(manifest.logical, ChunkResolver(self.store, [manifest]))
            self.catalog.add(ArraySource(ref, owner, desc, semantics=semantics, grid=grid))
        snapshot = ExternalSnapshot(SchemaRef("grid.array", 1), manifest.logical)
        self.rows.append(ObjectRevision(ref, snapshot))
        self.refs[name] = ref
        return ref

    def grid(self, name, blocks, dtype, labels, vectors, *, missing=None, sigma=None, unknown=None):
        """One layout for series, maps and volume acquisitions, C order."""
        if dtype not in ("f32", "f64") or len(labels.axes) != len(vectors):
            raise ValueError("Invalid grid dimensions or precision.")
        shape = tuple(len(v) for v in vectors)
        coords = []
        for axis, vector in zip(labels.axes, vectors):
            if (not len(vector) or not all(map(isfinite, vector)) or
                    any((b - a) * axis.direction <= 0 for a, b in pairwise(map(float, vector)))):
                raise ValueError("Invalid grid coordinate order.")
            raw = pack(f"<{len(vector)}d", *vector)
            coords.append(self.add("axis-" + sha256(raw).hexdigest(), (raw,), (len(vector),), "f64", 8))

        def auxiliary(role, values, mask=True):
            if values is None:
                return None
            if len(values) != prod(shape):
                raise ValueError("Grid auxiliary shape mismatch.")
            if mask:
                raw = bytes(values)
                if len(raw) != len(values) or any(v > 1 for v in raw):
                    raise ValueError("Grid masks must contain bytes 0 or 1.")
            else:
                if not all(isfinite(x) and x >= 0 for x in values):
                    raise ValueError("Invalid grid uncertainty.")
                raw = pack(f"<{len(values)}d", *values)
            parts = (raw[i:i+BLOCK_SIZE] for i in range(0, len(raw), BLOCK_SIZE))
            return self.add(role + "-" + name, parts, shape, "u8" if mask else "f64", 1 if mask else 8)

        grid = GridSpec(tuple(coords), missing=auxiliary("mask", missing),
                        uncertainty=auxiliary("sigma", sigma, False), unknown=auxiliary("unknown", unknown))
        return self.add(name, blocks, shape, dtype, int(dtype[1:]) // 8, labels, grid)


def new_writer(stack, root):
    catalog = ArrayCatalog()
    app = stack.enter_context(Application(resolver=catalog))
    app.store.create("grid")
    blocks = ChunkStore(root / "blocks", max_block=BLOCK_SIZE, max_total=1 << 44)
    journal = stack.enter_context(app.create_journal(root / "journal"))
    return Writer(journal, blocks, catalog)
