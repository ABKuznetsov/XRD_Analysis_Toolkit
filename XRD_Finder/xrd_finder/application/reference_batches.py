"""Bounded document-local reuse for the independent parts of candidate ranking."""
from contextlib import contextmanager
from hashlib import sha256
from heapq import nlargest
import json
from concurrent.futures import CancelledError
import sqlite3

from xrd_finder.platform.cancellation import JobCancelled

from xrd_finder.platform.core.action_steps import reuse_batch
from xrd_finder.finder.fingerprint_matching import MATCH_REFERENCE_LINE_LIMIT
from xrd_finder.services.auto_search_ranker import create_local_reference_peak_loader
from xrd_finder.services.reference_batch_reader import REFERENCE_BATCH_SIZE


def key_for(*parts):
    return sha256(json.dumps(parts, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).digest()


def identity(card):
    return card[0].strip().upper(), card[1].strip()


class References:
    def __init__(self, source, namespace, compact, *, projected=False):
        self.source = source
        self.namespace = namespace
        self.compact = compact
        # Two float objects, a slotted pair and its tuple slot. Full profile
        # rendering still uses HKLPeak with all structural fields.
        self.bytes_per_peak = 128 if projected else 512
        self.ready = {}

    def prepare_batch(self, rows, *, cancelled=None):
        def read(indices):
            batch = [rows[i] for i in indices]
            self.source.prepare_batch(batch, cancelled=cancelled)
            values = []
            for card in batch:
                try:
                    values.append(tuple(self.source(card)))
                except (sqlite3.DatabaseError, CancelledError, JobCancelled):
                    raise
                except (ValueError, TypeError, ArithmeticError) as exc:
                    # Report a malformed card to the ranker in __call__, without
                    # retaining a traceback (and its live SQLite frame) in memory.
                    values.append(f"{type(exc).__name__}: {exc}")
            return values

        keys = [identity(card) for card in rows]
        peaks = reuse_batch(self.namespace, keys, read, size=lambda p: 64+self.bytes_per_peak*len(p))
        self.ready = dict(zip(keys, peaks, strict=True))

    def __call__(self, card):
        peaks = self.ready[identity(card)]
        if isinstance(peaks, str):
            raise ValueError(peaks)
        if self.compact:
            # Stable ties follow the full reader's (angle, h, k, l) ordering.
            return nlargest(MATCH_REFERENCE_LINE_LIMIT, peaks, key=lambda p:p.intensity)
        return peaks

    def read(self, rows, cancelled):
        result = []
        for i in range(0, len(rows), REFERENCE_BATCH_SIZE):
            group = rows[i:i+REFERENCE_BATCH_SIZE]
            self.prepare_batch(group, cancelled=cancelled)
            result.extend(self(card) for card in group)
        return result


@contextmanager
def references(db, profile, angles, revision, *, compact=False, quick_only=False, scoring=False):
    wave = profile.radiation.components[0].wavelength_angstrom
    namespace = key_for("xrd.references", revision, profile.calculation_payload(), angles, quick_only, scoring)
    with create_local_reference_peak_loader(db.root, None, wave, instrument_profile=profile,
            prepared_only=True, match_only=quick_only, scoring_lines=scoring and not quick_only,
            two_theta_range=angles) as source:
        yield References(source, namespace, compact and not quick_only, projected=scoring or quick_only)
