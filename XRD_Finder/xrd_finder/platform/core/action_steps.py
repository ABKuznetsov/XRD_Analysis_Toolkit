"""Per-document incremental steps for actions with native scientific return types."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import fields, is_dataclass
from hashlib import sha256
import json
from sys import getsizeof
from threading import RLock

from xrd_finder.core.memoization import memo_store as _memos, memoized as document_cache

from .incremental_processing import IncrementalSteps
from ..cancellation import checkpoint


_active = ContextVar("action_steps", default=None)


def _bytes(value):
    if is_dataclass(value):
        return getsizeof(value) + sum(_bytes(getattr(value, f.name)) for f in fields(value))
    if isinstance(value, dict):
        return getsizeof(value) + sum(_bytes(k) + _bytes(v) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return getsizeof(value) + sum(map(_bytes, value))
    return max(getsizeof(value), getattr(value, "nbytes", 0))


class ActionSteps:
    """Only deterministic, detached results may cross this boundary. No disk cache."""
    def __init__(self, budget=96 << 20):
        self.budget = budget
        self.memos = {}
        self.partials = OrderedDict()
        self.partial_bytes = 0
        self.lock = RLock()
        self.core = None
        self.trace = []
        self._capture = None
        self._preview = {}

    def clear(self):
        with self.lock:
            self.memos.clear()
            self.partials.clear()
            self.partial_bytes = 0
            self._preview = {}
            if self.core:
                self.core.close()
                self.core = None
            self.trace = []

    @contextmanager
    def scope(self, *, preview=False):
        with self.lock:
            memo = _memos.set(self.memos)
            token = _active.set(self)
            self.trace = []
            self._capture = {} if preview else None
            self._capture_left = self.budget // 8
            try:
                yield self._capture
                checkpoint()
            except BaseException:
                # A cancelled/failed task must not seed the next action.
                if self._capture is not None:
                    self._capture.clear()
                self.clear()
                raise
            finally:
                self._capture = None
                _active.reset(token)
                _memos.reset(memo)

    def accept_preview(self, results):
        """Only the live worker can supply detached values, never a saved UI table."""
        with self.lock:
            self._preview = results

    def evaluate(self, name, digest, calculate, scheduled):
        if self.core is None:
            self.core = IncrementalSteps()
        try:
            # A workflow plugin runs in a nested context. Only the root grant
            # can lend CPU slots to a Core stream. Prepare new batches here and
            # let the workflow publish their detached result after cancellation.
            from_preview = digest in self._preview
            if from_preview:
                # Publish through the receiving Core workflow with its own inputs,
                # cancellation checks and accounting. Never share a live journal.
                prepared = self._preview.pop(digest)
                calculate = lambda: prepared
            elif scheduled and digest not in self.core.inputs:
                prepared = calculate()
                checkpoint()
                calculate = lambda: prepared
                # A nested stage may have filled the budget and closed its journal.
                if self.core is None:
                    self.core = IncrementalSteps()

            def kernel():
                token = _memos.set(self.memos)
                try:
                    return calculate()
                finally:
                    _memos.reset(token)
            result, reused = self.core.run(name, digest, kernel)
            checkpoint()
        except BaseException:
            self.clear()
            raise
        self.trace.append((name, reused or from_preview))
        cost = _bytes(result) if not reused or self._capture is not None else 0
        if self._capture is not None and cost <= self._capture_left:
            self._capture[digest] = result
            self._capture_left -= cost
        if not reused:
            self.core.size += cost
            if self.core.size >= self.budget or len(self.core.results) >= 96:
                self.core.close()
                self.core = None
        return deepcopy(result)


def incremental(name, dependencies, calculate, *, scheduled=False):
    """Key includes the method and all scientific inputs. Never cache side effects."""
    checkpoint()
    store = _active.get()
    if store is None:
        return calculate()
    payload = json.dumps([name, dependencies], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return store.evaluate(name, sha256(payload.encode()).hexdigest(), calculate, scheduled)


def reuse_batch(namespace, keys, compute, *, size=_bytes):
    """Memoize read-only components in the document, never a DB connection or a job.

    The calling action owns the document lock. Only missing indices go to compute.
    This small LRU is separate from complete, versioned Core step results.
    """
    checkpoint()
    store = _active.get()
    if store is None:
        return list(compute(list(range(len(keys)))))
    found, missing = {}, {}
    for i, key in enumerate(keys):
        identity = (namespace, key)
        if identity in store.partials:
            found[key] = store.partials[identity][0]
            store.partials.move_to_end(identity)
        else:
            missing.setdefault(key, i)
    if missing:
        values = list(compute(list(missing.values())))
        checkpoint()
        if len(values) != len(missing):
            raise ValueError("Incomplete calculation batch")
        for key, value in zip(missing, values):
            found[key] = value
            cost = 256 + size(value)
            limit = store.budget // 2
            if cost > limit:
                continue
            while store.partials and store.partial_bytes + cost > limit:
                _, (_, old) = store.partials.popitem(last=False)
                store.partial_bytes -= old
            store.partials[namespace, key] = value, cost
            store.partial_bytes += cost
    return [found[key] for key in keys]
