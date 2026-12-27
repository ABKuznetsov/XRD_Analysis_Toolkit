from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from xrd_finder.instrument.models import InstrumentProfile
from xrd_finder.core.structure import CellParameters
from xrd_finder.finder.reference_lines import ReferenceLineSet


class PeakStatus(str, Enum):
    MATCHED = "matched"
    OVERLAPPING = "overlapping"
    UNKNOWN = "unknown"


@dataclass(slots=True)
class PeakAssignment:
    candidate_key: str
    phase_name: str
    hkl: tuple[int, int, int]
    calc_two_theta: float
    delta_two_theta: float
    intensity_ratio: float
    radiation_component_index: int = 0


@dataclass(slots=True)
class ObservedPeak:
    two_theta: float
    intensity: float
    fwhm: float
    assignments: list[PeakAssignment] = field(default_factory=list)
    status: PeakStatus = PeakStatus.UNKNOWN


@dataclass(slots=True)
class FinderCandidateInput:
    cif_path: str = ""
    entry_id: str = ""
    name: str = ""
    formula: str = ""
    source: str = ""
    structure: object | None = None
    reference_lines: ReferenceLineSet | None = None
    initial_cell: CellParameters | None = None
    # Local structure for physical Quant; cached lines still drive alignment.
    quantification_cif_path: str = ""
    crystallite_size_nm: float | None = None
    microstrain: float = 0.
    refine_crystallite_size: bool = False
    # Fixed phase-local shape for structural scales after Le Bail.
    effective_profile: object | None = None

    @property
    def uses_size_model(self):
        return self.refine_crystallite_size or self.crystallite_size_nm is not None or bool(self.microstrain)


def candidate_structure_override(
    candidate: FinderCandidateInput,
    overrides: dict[str, object],
) -> object | None:
    """Return the sample-linked structure for a finder candidate, when available."""
    structure = overrides.get(candidate.entry_id)
    if structure is not None:
        return structure
    return overrides.get(f"{str(candidate.source or '').upper()}:{candidate.entry_id}")


@dataclass(slots=True)
class FinderInput:
    pattern_path: str
    candidates: list[FinderCandidateInput]
    wavelength: float | None = None
    include_kalpha2: bool = True
    instrument_profile: InstrumentProfile | None = None
    two_theta_min: float | None = None
    two_theta_max: float | None = None
    fwhm: float | None = None
    observed_x: list[float] | None = None
    observed_y: list[float] | None = None
    background_x: list[float] | None = None
    background_y: list[float] | None = None
    subtract_background: bool = True
    smoothing_window: int = 0
    snap_peak_positions: bool = True
    quantification_complete: bool = True
    refine_sample_broadening: bool = False
    # Internal fixed-calibration option; the UI still has one search workflow.
    refine_scan_zero: bool = True
    # Only a caller that can obtain operator confirmation may offer this fit.
    allow_uncertain_zero: bool = False
    # Explicit post-refinement Quant: retain the supplied initial cells and zero.
    fixed_zero_shift: float | None = None


@dataclass(slots=True)
class FinderCandidateResult:
    candidate_key: str
    entry_id: str
    name: str
    formula: str
    source: str
    scale: float = 0.0
    quantity_percent: float | None = None
    score: float = 0.0
    matched_peaks: int = 0
    total_peaks: int = 0
    mean_delta_two_theta: float = 0.0
    status: str = "unmatched"
    cell_scale: float = 1.0
    estimated_cell: dict[str, float] = field(default_factory=dict)
    cell_fit_peaks: int = 0
    cell_fit_initial_rms_deg: float = 0.0
    cell_fit_rms_deg: float = 0.0
    fwhm: float = 0.0
    profile_eta: float | None = 0.0  # None: calibrated TCH mixing depends on angle.
    two_theta: list[float] = field(default_factory=list)
    profile: list[float] = field(default_factory=list)
    peak_two_theta: list[float] = field(default_factory=list)
    peak_reference_two_theta: list[float] = field(default_factory=list)
    peak_intensity: list[float] = field(default_factory=list)
    peak_h: list[int] = field(default_factory=list)
    peak_k: list[int] = field(default_factory=list)
    peak_l: list[int] = field(default_factory=list)
    matched_reference_two_theta: list[float] = field(default_factory=list)
    matched_observed_two_theta: list[float] = field(default_factory=list)
    matched_delta_two_theta: list[float] = field(default_factory=list)
    sample_broadening: dict = field(default_factory=dict)
    mass_profile: list[float] = field(default_factory=list)


@dataclass(slots=True)
class FinderCandidateFailure:
    candidate_key: str
    entry_id: str
    source: str
    cif_path: str
    stage: str
    error_type: str
    message: str


@dataclass(slots=True)
class FinderResult:
    pattern_x: list[float]
    pattern_y: list[float]
    background: list[float]
    calculated_total: list[float]
    global_zero_shift: float
    fwhm: float
    candidates: list[FinderCandidateResult]
    profile_eta: float | None = 0.0
    observed_peaks: list[ObservedPeak] = field(default_factory=list)
    sample_broadening_requested: bool = False
    quantification_error: str = ''
    candidate_failures: list[FinderCandidateFailure] = field(default_factory=list)
    position_refinement: dict = field(default_factory=dict)
