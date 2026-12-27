"""Frozen assisted search. Keep this preset and its 1.8.0 reference tables together."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from xrd_finder.finder.gain_policy import DEFAULT_GAIN_POLICY
from xrd_finder.finder.fingerprint_matching import MATCH_REFERENCE_LINE_LIMIT


@dataclass(frozen=True, slots=True)
class Ranking:
    name: str
    probes: int
    required: int
    anchor_limit: int
    budget_min: int
    budget_max: int
    sparse_divisor: int
    residual_divisor: int
    profile_divisor: int
    detailed_lines: int
    d_shifts: tuple[float, ...]
    min_contrast: float
    min_weight: float
    min_groups: int
    profile_per_gain: int
    default_tolerance: float
    default_limit: int

    def snapshot(self):
        return dict(ranking=asdict(self), gain=asdict(DEFAULT_GAIN_POLICY),
                    match_reference_lines=MATCH_REFERENCE_LINE_LIMIT)


ASSISTED_180 = Ranking(
    name="assisted-1.8.0", probes=10, required=3, anchor_limit=80,
    budget_min=96, budget_max=1024, sparse_divisor=10, residual_divisor=2, profile_divisor=2,
    detailed_lines=32, d_shifts=(0., -.0015, .0015, -.003, .003, -.005, .005),
    min_contrast=.75, min_weight=.05, min_groups=2, profile_per_gain=2,
    default_tolerance=.35, default_limit=50,
)
ACTIVE = ASSISTED_180
SIGNATURE = sha256(json.dumps(ACTIVE.snapshot(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
