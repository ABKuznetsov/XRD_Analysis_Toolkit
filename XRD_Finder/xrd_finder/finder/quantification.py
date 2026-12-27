"""Joint structural phase model for quantities and accepted-phase curves."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from xrd_finder.core.memoization import memoized
import hashlib
import math
from pathlib import Path

import numpy as np

from xrd_finder.io.cif_loader import create_phase_from_cif
from xrd_finder.io.native_cif_session import read_native_cif
from xrd_finder.services.calculated_pattern_service import HKLPeak
from xrd_finder.finder.sample_broadening import broaden_profile, fit_sample_broadening
from xrd_finder.finder.composition_validation import CifCompositionError, validate_composition, occupied_cell as _occupied_cell


def quantification_source_signature(path, structure) -> tuple:
    """Invalidate Quant when a local physical model changes, without fetching it."""
    file_signature = None
    if path is not None:
        local = Path(path)
        try:
            stat = local.stat()
            file_signature = (str(local.resolve()), stat.st_mtime_ns, stat.st_size)
        except OSError:
            file_signature = (str(local), None, None)
    structure_signature = None
    if structure is not None:
        structure_signature = (
            getattr(structure, 'space_group', ''),
            getattr(structure, 'space_group_number', ''),
            tuple(getattr(structure, 'symops', ())),
            tuple(tuple(getattr(atom, name, None) for name in
                        ('label', 'element', 'x', 'y', 'z', 'occupancy', 'biso', 'uiso',
                         'wyckoff', 'multiplicity')) for atom in getattr(structure, 'atoms', ())),
        )
    return file_signature, structure_signature


def mass_fractions(scales, cell_masses, cell_volumes) -> np.ndarray:
    """Hill & Howard (1987): W = S * (Z M) * V / sum(S * (Z M) * V).

    S refers to an unnormalised, integrated-intensity structural profile, never
    the coefficient of a curve independently normalized to its tallest peak.
    """
    s,m,v=(np.asarray(values,dtype=float) for values in (scales,cell_masses,cell_volumes))
    if s.shape != m.shape or s.shape != v.shape:
        raise ValueError('Quantification arrays must have matching shapes')
    if not (np.all(np.isfinite(s)) and np.all(s>=0) and
            np.all(np.isfinite(m)) and np.all(m>0) and
            np.all(np.isfinite(v)) and np.all(v>0)):
        return np.full_like(s,np.nan)
    contributions=s*m*v
    total=float(np.sum(contributions))
    return contributions/total if math.isfinite(total) and total>0 else np.full_like(s,np.nan)


def normalized_profile_error(normalized):
    """Identifiability guard shared by fresh fits and restored project results."""
    singular_values = np.linalg.svd(normalized, compute_uv=False)
    if (len(singular_values) < normalized.shape[1] or singular_values[-1] <=
            singular_values[0] * max(normalized.shape) * np.finfo(float).eps):
        return 'Selected phase profiles are linearly dependent; individual mass fractions cannot be separated'
    condition = singular_values[0] / singular_values[-1]
    # Full rank still allows nearly identical columns to amplify small data
    # perturbations by orders of magnitude and produce arbitrary fractions.
    if condition > 1.e3:
        return (f'Selected phase profiles are nearly indistinguishable '
                f'(condition number {condition:.3g}); individual mass fractions are unreliable')
    return ''


def unit_cell_volume(cell) -> float:
    def value(name):
        measured=getattr(cell,name)
        return float(getattr(measured,'value',measured))
    a,b,c=(value(name) for name in ('a','b','c'))
    angles=np.asarray([value(name) for name in ('alpha','beta','gamma')])
    if not all(math.isfinite(x) and x>0 for x in (a,b,c)) or not np.all((angles>0)&(angles<180)):
        raise ValueError('Invalid unit cell')
    ca,cb,cg=np.cos(np.radians(angles))
    volume=a*b*c*math.sqrt(max(0.,float(1+2*ca*cb*cg-ca*ca-cb*cb-cg*cg)))
    if not math.isfinite(volume) or volume<=0:
        raise ValueError('Invalid cell volume')
    return volume


def unit_cell_mass(structure) -> float:
    """Use exactly the native diffraction engine's occupied symmetry orbits."""
    return _occupied_cell(structure)[0]


@memoized(maxsize=256)
def _cif_metadata(path: str, modified_ns: int, size: int) -> tuple[float,float]:
    from xrd_finder.services.cristma_powder_adapter import CristmaPowderAdapter

    # Resolve exactly the native setting used for diffraction; a CIF can omit
    # the explicit symmetry-operation loop and still have a nontrivial group.
    read_result=read_native_cif(path)
    # These diagnostics preserve a defined occupied structure. An absent
    # occupancy column has the CIF default 1; an explicit unknown/invalid value
    # remains recovery and is rejected. Mixed-element sites are checked by the
    # occupied-cell/composition validators below, not by a blanket warning ban.
    harmless = {'cif.map.symmetry_expanded_sites_collapsed',
                'cif.map.coincident_sites_unmerged',
                'cif.map.symmetry_equivalent_sites_unmerged',
                # Native occupied orbits, rather than the reported column,
                # drive both the diffraction intensities and cell mass below.
                'crystallography.orbit.reported_multiplicity_mismatch'}
    if any(
        getattr(diagnostic.severity, 'value', '') == 'error'
        or (not (diagnostic.code == 'cif.map.occupancy_defaulted'
                 and getattr(diagnostic, 'recovery', None) == '1.0')
            and (getattr(diagnostic, 'recovery', None) is not None
                 or (getattr(diagnostic.severity, 'value', '') == 'warning'
                     and diagnostic.code not in harmless)))
        for diagnostic in read_result.diagnostics
    ):
        raise ValueError('CIF physical metadata required parser recovery')
    native,_setting=CristmaPowderAdapter._structure_and_setting(path,read_result=read_result)
    mass,composition=_occupied_cell(native)
    try:
        validate_composition(native.formula,composition)
    except CifCompositionError as exc:
        raise CifCompositionError(f'{Path(path).name}: {exc}') from exc
    return mass,unit_cell_volume(native.cell)


@dataclass(frozen=True)
class AcceptedPhaseFit:
    fractions: np.ndarray
    # Columns are unnormalised integrated-intensity structural profiles.
    profiles: np.ndarray
    scales: np.ndarray
    peaks: tuple[tuple[HKLPeak, ...], ...]
    sample_broadening: tuple[dict, ...] = ()
    mass_factors: tuple[float, ...] = ()
    secondary_peaks: tuple[tuple[tuple[HKLPeak, ...], ...], ...] = ()


@memoized(maxsize=256)
def _cif_source_hash(path: str, modified_ns: int, size: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fit_accepted_phases(items, x, target, context, instrument, calculator, *,
                        refine_sample_broadening=False, observed_peaks=(), diagnostics=None,
                        observed_y=None) -> AcceptedPhaseFit | None:
    """Fit accepted structural phases once in physical units.

    Keep the fitted columns and coefficients alongside Hill--Howard fractions
    so plotted phase contributions cannot describe a different mixture.
    Cached reference cards require their local CIF for this physical model.
    Intensity-based weights use the signal before background subtraction:
    subtracting a fitted background does not remove its counting noise.
    They remain approximate for smoothed or otherwise transformed intensities.
    """
    from scipy.optimize import nnls
    def unavailable(reason):
        if diagnostics is not None:
            diagnostics.append(reason)
        return None

    if not items:
        return unavailable('No selected phases for quantitative analysis')
    if instrument is None:
        return unavailable('An instrument profile is required for quantitative analysis')
    profiles=[];masses=[];volumes=[];peak_sets=[];broadening_fits=[]
    secondary_peak_sets = []
    size_factories = {}
    phase_label='selected phases'
    seen_sources=set()
    try:
        target=np.asarray(target,dtype=float)
        if not np.all(np.isfinite(target)):
            return unavailable('Observed signal contains non-finite intensities')
        if not np.any(target>0):
            return unavailable('No positive diffraction signal (zero or nonpositive intensity) for quantitative analysis')
        measured=target if observed_y is None else np.asarray(observed_y,dtype=float)
        if measured.shape != target.shape or not np.all(np.isfinite(measured)):
            return unavailable('Measured intensities for profile weights must be finite and match the diffraction signal')
        for phase_index,item in enumerate(items):
            candidate,_structure,_reference,_adjusted,_display,cell_scale,width,eta,estimate=item
            phase_label=candidate.name or candidate.entry_id or candidate.cif_path or 'selected phase'
            cif_path=candidate.cif_path or candidate.quantification_cif_path
            if not cif_path:
                return unavailable(f'{phase_label}: no local CIF structure for quantitative analysis')
            path=Path(cif_path).resolve()
            phase_label=path.name
            stat=path.stat()
            mass,volume=_cif_metadata(str(path),stat.st_mtime_ns,stat.st_size)
            source_hash=_cif_source_hash(str(path),stat.st_mtime_ns,stat.st_size)
            input_cell=candidate.initial_cell or getattr(candidate.structure,'cell',None)
            input_metric=(None if input_cell is None else tuple(getattr(input_cell,name)
                for name in ('a','b','c','alpha','beta','gamma')))
            # Identical inputs cannot become distinct phases merely through
            # separate heuristic refinements. Explicitly different cell models
            # still reach the independent profile-rank check below.
            source_identity=(source_hash,input_metric)
            if source_identity in seen_sources:
                return unavailable(f'{path.name}: identical CIF structures cannot be separated into individual phase fractions')
            seen_sources.add(source_identity)
            override=estimate.cell if estimate is not None else candidate.initial_cell
            if candidate.structure is not None and not candidate.cif_path:
                # Preserve the sample-linked display model. A CIF supplies
                # absolute intensities only while its sites/symmetry agree.
                _phase,source=create_phase_from_cif(path)
                active=candidate.structure
                if any(getattr(active,name)!=getattr(source,name) for name in
                       ('atoms','symops','space_group','space_group_number')):
                    return unavailable(f'{path.name}: selected atomic sites or symmetry differ from the physical CIF model')
                if override is None:
                    override=active.cell
            phase_context=context.with_alignment(context.global_zero_shift,cell_scale)
            phase_context=replace(phase_context,fwhm=width,profile_eta=float(eta or 0.0))
            _structure,lines=calculator.line_calculator.candidate_structure_and_lines(
                str(path),phase_context,use_lp=True,instrument_profile=instrument,cell_override=override)
            adapter=calculator.line_calculator.cristma_adapter
            profile=None
            broadening={}
            if candidate.uses_size_model:
                def size_profile(size, native=lines.cristma_lines, scale=cell_scale, strain=candidate.microstrain):
                    return adapter.profile_from_lines(native, x_grid=x, instrument_profile=instrument,
                        zero_shift_deg=context.global_zero_shift, d_spacing_scale=scale,
                        crystallite_size_nm=size, microstrain=strain,
                        normalize=False, include_boundary_wings=True).profile_y
                if candidate.refine_crystallite_size:
                    size_factories[phase_index] = size_profile
                profile = size_profile(None if candidate.refine_crystallite_size else candidate.crystallite_size_nm)
                broadening = dict(profile_model="scherrer", status="fixed",
                                  crystallite_size_nm=candidate.crystallite_size_nm, microstrain=candidate.microstrain)
            elif candidate.effective_profile is not None:
                shape = candidate.effective_profile
                profile = adapter.profile_from_lines(lines.cristma_lines, x_grid=x, instrument_profile=instrument,
                    zero_shift_deg=context.global_zero_shift, d_spacing_scale=cell_scale,
                    effective_profile=shape, normalize=False, include_boundary_wings=True).profile_y
                angle = float(np.median(x))-context.global_zero_shift
                width, mixing = (shape._width_and_mixing_at(angle) if hasattr(shape, "fwhm_deg_at")
                                 else (shape.fwhm_deg, shape.eta))
                broadening = dict(profile_model="le_bail", fwhm_deg=width, eta=mixing)
            elif refine_sample_broadening:
                base=adapter.profile_from_lines(
                    lines.cristma_lines,x_grid=x,instrument_profile=instrument,
                    zero_shift_deg=context.global_zero_shift,d_spacing_scale=cell_scale,
                    normalize=False,include_boundary_wings=True).profile_y
                def native_profile(sample_fwhm):
                    return broaden_profile(x,base,sample_fwhm)
                phase_positions=[]
                for peak in lines.peaks:
                    if float(peak.intensity)<3.:
                        continue
                    angle=2*math.degrees(math.asin(context.primary_wavelength/(2*peak.d*cell_scale)))
                    phase_positions.append(angle+context.global_zero_shift)
                other_positions=[peak.two_theta for index,other in enumerate(items)
                                 if index!=phase_index for peak in other[3] if peak.intensity>=3.]
                fitted=fit_sample_broadening(
                    x=x,target=target,phase_positions=phase_positions,observed_peaks=observed_peaks,
                    other_phase_positions=other_positions,profile_factory=native_profile)
                broadening=asdict(fitted)
                broadening['profile_model']='effective_gaussian_convolution' if fitted.available else 'legacy_width_floor'
                if fitted.available:
                    profile=native_profile(fitted.sample_fwhm_deg)
            if profile is None:
                profile=calculator.profile_from_lines(lines,x,phase_context,
                    instrument_profile=instrument,normalize=False)
            broadening_fits.append(broadening)
            profiles.append(np.asarray(profile,dtype=float))
            visible, secondary = adapter.profile_peak_sets(
                lines.cristma_lines, x, instrument_profile=instrument,
                zero_shift_deg=context.global_zero_shift, d_spacing_scale=cell_scale)
            peak_sets.append(visible)
            secondary_peak_sets.append(secondary)
            masses.append(mass)
            volumes.append(unit_cell_volume(override) if override is not None else volume*float(cell_scale)**3)
        matrix=np.column_stack(profiles)
        if not np.all(np.isfinite(matrix)) or not np.all(np.isfinite(target)):
            return unavailable('Calculated profiles or observed signal contain non-finite intensities')
        weights=1./np.sqrt(np.maximum(np.abs(measured),1.))
        from .crystallite import effective_tch, refine_sizes
        if size_factories:
            refine_sizes(matrix, target, weights, size_factories, broadening_fits)
        for info in broadening_fits:
            if info.get("profile_model") == "scherrer":
                shape = effective_tch(instrument, info["crystallite_size_nm"], info["microstrain"])
                angle = float(np.median(x))-context.global_zero_shift
                width, mixing = shape._width_and_mixing_at(angle)
                info.update(fwhm_deg=width, eta=mixing, angle_deg=angle)
        weighted=matrix*weights[:,None]
        norms=np.linalg.norm(weighted,axis=0)
        if not np.all(norms>0):
            return unavailable('A selected phase has no usable calculated intensity within the scan range')
        normalized=weighted/norms
        separation_error = normalized_profile_error(normalized)
        if separation_error:
            return unavailable(separation_error)
        scales,_=nnls(normalized,target*weights)
        scales=scales/norms
        fractions=mass_fractions(scales,masses,volumes)
        if not np.all(np.isfinite(fractions)):
            return unavailable('No identifiable positive phase contribution; mass fractions cannot be normalized')
        return AcceptedPhaseFit(fractions,matrix,scales,tuple(peak_sets),tuple(broadening_fits),
                                tuple(float(m*v) for m,v in zip(masses,volumes)),
                                tuple(secondary_peak_sets))
    except CifCompositionError as exc:
        return unavailable(str(exc))
    except (OSError,ValueError,TypeError,AttributeError,RuntimeError,np.linalg.LinAlgError) as exc:
        return unavailable(f'Quant calculation failed for {phase_label}: {type(exc).__name__}: {exc}')


def accepted_phase_quantities(items, x, target, context, instrument, calculator) -> np.ndarray:
    """Compatibility accessor for callers needing only mass fractions."""
    fit=fit_accepted_phases(items,x,target,context,instrument,calculator)
    return fit.fractions if fit is not None else np.full(len(items),np.nan)
