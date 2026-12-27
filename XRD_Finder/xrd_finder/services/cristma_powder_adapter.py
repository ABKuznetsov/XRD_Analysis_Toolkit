from __future__ import annotations

from dataclasses import dataclass, replace
from collections import OrderedDict
from inspect import signature
from pathlib import Path
import math
import re

import numpy as np

import cristma
from xrd_finder.io.native_cif_session import read_native_cif, reference_geometry
from cristma.crystallography import (
    SpaceGroupCatalog,
    resolve_space_group_setting,
)
from cristma.diffraction import (
    BraggBrentanoGeometry,
    ConstantWidthProfile, PseudoVoigtProfile,
    IsotropicSampleBroadening,
    PowderCorrectionCalculator,
    PowderLineCalculator,
    PowderPatternCalculator,
    RadiationSpectrum,
    ReferencePowderLineCalculator,
    ReflectionSetStatus,
    TchProfile,
    UniformTwoThetaGrid,
    XRayScatteringContext,
)

from xrd_finder.core.structure import CellParameters
from xrd_finder.instrument.models import InstrumentProfile
from xrd_finder.instrument.resolution import cristma_tch_profile
from xrd_finder.instrument.radiation_catalog import cristma_spectrum_from_profile
from xrd_finder.services.calculated_pattern_service import HKLPeak
from xrd_finder.services.profile_support import PROFILE_KERNEL_WINDOW_FWHM
from xrd_finder.services.explicit_powder_symmetry import (
    SOURCE_OPERATIONS, explicit_powder_model, regroup_powder_peaks, filter_absent_powder_families,
)


class CristmaPowderError(RuntimeError):
    """Raised when a CIF cannot be passed safely to the CrIStMa powder API."""


@dataclass(frozen=True, slots=True)
class CristmaPowderResult:
    profile_x: np.ndarray
    profile_y: np.ndarray
    peaks: tuple[HKLPeak, ...]
    backend: str = "cristma"
    setting_id: int | None = None


@dataclass(frozen=True, slots=True)
class CristmaLineResult:
    intrinsic_lines: object
    corrected_lines: object | None
    radiation: RadiationSpectrum
    peaks: tuple[HKLPeak, ...]
    setting_id: int
    source_path: str | None = None
    source_use_lp: bool = True
    source_cell: tuple[float, ...] | None = None
    reflection_limit_deg: float = 0.
    source_symmetry_operations: tuple = ()

    @property
    def profile_lines(self):
        return self.intrinsic_lines if self.corrected_lines is None else self.corrected_lines


def _normalized_symbol(value: str | None) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().casefold())


def _cell_angle(cell, name: str) -> float:
    measured = getattr(cell, name)
    return float(measured.value)


def _rhombohedral_choice(cell) -> str | None:
    alpha = _cell_angle(cell, "alpha")
    beta = _cell_angle(cell, "beta")
    gamma = _cell_angle(cell, "gamma")
    if abs(alpha - 90.0) < 0.05 and abs(beta - 90.0) < 0.05 and abs(gamma - 120.0) < 0.05:
        return "H"
    if max(abs(alpha - beta), abs(alpha - gamma), abs(beta - gamma)) < 0.05:
        return "R"
    return None


class _ReferenceCalculator(ReferencePowderLineCalculator):
    """Reuse HKLs only. CrIStMa still evaluates each model's structure factors."""
    __slots__ = ()

    def calculate_reflections(self, cell, space_group, *, d_min):
        return reference_geometry(self.reflection_kernel, cell, space_group, d_min,
                                  super().calculate_reflections)


def _primary_reference_rows(calculator, structure, setting, radiation, **limits):
    """Read only the primary component, in CrIStMa's emitted family order."""
    calculate_arrays = getattr(calculator, "calculate_arrays", None)
    calculate = calculate_arrays if callable(calculate_arrays) else calculator.calculate
    lines = calculate(structure, setting, radiation, **limits)
    if lines.status != ReflectionSetStatus.COMPLETE:
        raise CristmaPowderError("CrIStMa returned an incomplete reference reflection set")
    if callable(calculate_arrays):
        primary = lines.component_index == 0
        # The representative is the first member in reflection-ID order,
        # including for Friedel pairs. Leave the native columns untouched.
        yield from zip(
            lines.representative_hkl[primary].tolist(),
            lines.d_spacing[primary].tolist(),
            lines.two_theta_deg[primary].tolist(),
            lines.multiplicity_crystallographic[primary].tolist(),
            lines.family_strength[primary].tolist(),
            lines.intrinsic_line_intensity[primary].tolist(),
            strict=True,
        )
        return

    primary_id = radiation.components[0].component_id
    for line in lines.lines:
        if line.radiation_component_id == primary_id:
            hkl = line.representative_hkls[0]
            yield ((hkl.h, hkl.k, hkl.l), line.d_spacing, line.two_theta_deg,
                   line.multiplicity_crystallographic, line.family_strength, line.intrinsic_line_intensity)


class CristmaPowderAdapter:
    """Translate Finder instrument state into CrIStMa's powder facade."""

    def __init__(self, calculator: PowderPatternCalculator | None = None) -> None:
        self._calculator = calculator or PowderPatternCalculator()
        self._reference_line_calculator = _ReferenceCalculator()
        self._profile_support_cache = OrderedDict()
        self._profile_calculator_supports_d_scale = (
            "d_spacing_scale"
            in signature(self._calculator.profile_calculator.calculate).parameters
        )

    @staticmethod
    def radiation_from_profile(profile: InstrumentProfile) -> RadiationSpectrum:
        return cristma_spectrum_from_profile(
            profile.radiation,
            source_id=f"xrd-finder:{profile.calculation_key()}",
        )

    @staticmethod
    def resolution_from_profile(profile: InstrumentProfile) -> ConstantWidthProfile | TchProfile:
        resolution = profile.resolution
        if resolution.model == "constant_fwhm":
            return ConstantWidthProfile(float(resolution.constant_fwhm_deg))
        return cristma_tch_profile(resolution)

    @staticmethod
    def _geometry_from_profile(profile: InstrumentProfile, use_lp: bool):
        if not use_lp or not profile.geometry.apply_lorentz_polarization:
            return None
        if profile.geometry.geometry != "bragg_brentano":
            raise CristmaPowderError(
                f"Unsupported diffraction geometry: {profile.geometry.geometry}"
            )
        return BraggBrentanoGeometry(
            perpendicular_polarization_fraction=float(
                profile.geometry.polarization_fraction
            )
        )

    @staticmethod
    def _uniform_grid(x_grid: np.ndarray) -> UniformTwoThetaGrid:
        if x_grid.ndim != 1 or len(x_grid) < 2:
            raise CristmaPowderError("The two-theta grid must contain at least two points")
        differences = np.diff(x_grid)
        if not np.all(np.isfinite(x_grid)) or np.any(differences <= 0.0):
            raise CristmaPowderError("The two-theta grid must be finite and strictly increasing")
        step = float(np.median(differences))
        return UniformTwoThetaGrid(
            start_deg=float(x_grid[0]),
            stop_deg=float(x_grid[-1]),
            step_deg=step,
        )

    @staticmethod
    def _structure_and_setting(
        cif_path: str | Path,
        cell_override: CellParameters | None = None,
        *, read_result=None,
    ):
        if read_result is None:
            read_result = read_native_cif(cif_path)
        if not read_result.structures:
            raise CristmaPowderError(f"CrIStMa did not read a structure from {cif_path}")
        structure = read_result.structures[0]
        definition = structure.space_group
        if definition is None:
            raise CristmaPowderError("The CIF does not define a space group")

        catalog = SpaceGroupCatalog.default()
        resolution = resolve_space_group_setting(definition, catalog)
        setting = resolution.setting
        if setting is None and definition.number is not None:
            candidates = list(catalog.by_number(int(definition.number)))
            reported_choice = _normalized_symbol(definition.setting or definition.origin_choice)
            if reported_choice:
                candidates = [
                    candidate
                    for candidate in candidates
                    if _normalized_symbol(candidate.choice) == reported_choice
                ]
            reported_symbol = _normalized_symbol(definition.hm_symbol)
            if reported_symbol:
                symbol_matches = [
                    candidate
                    for candidate in candidates
                    if reported_symbol
                    in {
                        _normalized_symbol(candidate.hm_short),
                        _normalized_symbol(candidate.hm_full),
                    }
                ]
                if symbol_matches:
                    candidates = symbol_matches
            if len(candidates) > 1:
                basis_choice = _rhombohedral_choice(structure.cell)
                basis_matches = [candidate for candidate in candidates if candidate.choice == basis_choice]
                if len(basis_matches) == 1:
                    candidates = basis_matches
            if len(candidates) == 1:
                setting = candidates[0]

        # Keep the established standard-setting resolution above. For settings
        # it cannot represent, use the complete reported cell without inventing
        # a conventional setting or changing the cell basis.
        if setting is None and definition.provenance == "reported":
            try:
                calculation, setting = explicit_powder_model(structure)
            except ValueError as exc:
                raise CristmaPowderError(f"Invalid reported CIF symmetry: {exc}") from exc
            if cell_override is not None:
                calculation = replace(calculation, cell=CristmaPowderAdapter._cell_with_override(
                    calculation.cell, cell_override))
            return calculation, setting

        if setting is None:
            raise CristmaPowderError(
                "The reported CIF symmetry cannot be resolved to one CrIStMa setting"
            )
        canonical_structure = replace(
            structure,
            space_group=setting.definition(provenance="derived"),
        )
        if cell_override is not None:
            canonical_structure = replace(
                canonical_structure,
                cell=CristmaPowderAdapter._cell_with_override(
                    canonical_structure.cell,
                    cell_override,
                ),
            )
        return canonical_structure, setting

    @staticmethod
    def _cell_with_override(cell, override: CellParameters):
        replacements = {}
        for name in ("a", "b", "c", "alpha", "beta", "gamma"):
            value = getattr(override, name)
            if value is None or not math.isfinite(float(value)):
                raise CristmaPowderError(f"Invalid fitted cell parameter: {name}")
            measured = getattr(cell, name)
            replacements[name] = replace(
                measured,
                value=float(value),
                uncertainty=None,
                raw=f"{float(value):.12g}",
            )
        return replace(cell, **replacements)

    def calculate_from_cif(
        self,
        cif_path: str | Path,
        *,
        x_grid,
        instrument_profile: InstrumentProfile,
        use_lp: bool,
        zero_shift_deg: float = 0.0,
        crystallite_size_nm: float | None = None,
        microstrain: float | None = None,
        d_spacing_scale: float = 1.0,
        cell_override: CellParameters | None = None,
    ) -> CristmaPowderResult:
        requested_x = np.asarray(x_grid, dtype=float)
        lines = self.lines_from_cif(
            cif_path,
            two_theta_min=float(requested_x[0]),
            two_theta_max=float(requested_x[-1]),
            instrument_profile=instrument_profile,
            use_lp=use_lp,
            cell_override=cell_override,
        )
        return self.profile_from_lines(
            lines,
            x_grid=requested_x,
            instrument_profile=instrument_profile,
            zero_shift_deg=zero_shift_deg,
            crystallite_size_nm=crystallite_size_nm,
            microstrain=microstrain,
            d_spacing_scale=d_spacing_scale,
            include_boundary_wings=True,
        )

    def profile_from_lines(
        self,
        lines: CristmaLineResult,
        *,
        x_grid,
        instrument_profile: InstrumentProfile,
        zero_shift_deg: float = 0.0,
        crystallite_size_nm: float | None = None,
        microstrain: float | None = None,
        d_spacing_scale: float = 1.0,
        normalize: bool = True,
        include_boundary_wings: bool = False,
        effective_profile=None,
    ) -> CristmaPowderResult:
        """Evaluate the supplied lines; optionally extend their native CIF support.

        High-level CIF/profile workflows request boundary wings. Explicit line
        callers retain control over which reflections are present by default.
        """
        requested_x = np.asarray(x_grid, dtype=float)
        grid = self._uniform_grid(requested_x)
        sample_broadening = None
        if crystallite_size_nm is not None or microstrain not in (None, 0.0):
            sample_broadening = IsotropicSampleBroadening(
                crystallite_size_nm=crystallite_size_nm,
                microstrain=microstrain,
            )
        scale = float(d_spacing_scale)
        if not math.isfinite(scale) or scale <= 0.0:
            raise CristmaPowderError("The d-spacing scale must be positive and finite")
        if include_boundary_wings:
            lines = self._lines_with_profile_support(lines, requested_x, instrument_profile,
                zero_shift_deg, scale, sample_broadening, effective_profile)
        profile_lines = lines.profile_lines
        profile_kwargs = {
            "sample_broadening": sample_broadening,
            "zero_shift_deg": float(zero_shift_deg),
        }
        if self._profile_calculator_supports_d_scale:
            profile_kwargs["d_spacing_scale"] = scale
        elif not math.isclose(scale, 1.0, rel_tol=0.0, abs_tol=1.0e-12):
            profile_lines = self._scaled_profile_lines(profile_lines, scale)
        profile = self._calculator.profile_calculator.calculate(
            profile_lines,
            grid,
            effective_profile or self.resolution_from_profile(instrument_profile),
            **profile_kwargs,
        )

        calculated_x = np.asarray(profile.two_theta_deg, dtype=float)
        calculated_y = np.asarray(profile.intensity, dtype=float)
        if normalize and len(calculated_y) and float(np.max(calculated_y)) > 0.0:
            calculated_y = 100.0 * calculated_y / float(np.max(calculated_y))
        if len(calculated_x) != len(requested_x) or not np.allclose(
            calculated_x,
            requested_x,
            rtol=0.0,
            atol=max(1.0e-8, grid.step_deg * 1.0e-6),
        ):
            calculated_y = np.interp(requested_x, calculated_x, calculated_y)
            calculated_x = requested_x.copy()

        raw_peaks = self._visible_component_peaks(lines, requested_x, zero_shift_deg, scale)

        calculated_x.setflags(write=False)
        calculated_y.setflags(write=False)
        return CristmaPowderResult(
            profile_x=calculated_x,
            profile_y=calculated_y,
            peaks=raw_peaks,
            setting_id=lines.setting_id,
        )

    def profile_peak_sets(self, lines, x, *, instrument_profile, zero_shift_deg, d_spacing_scale=1.0):
        """Return primary sticks and secondary assignment evidence at the fitted positions."""
        lines = self._lines_with_profile_support(
            lines, x, instrument_profile, zero_shift_deg, d_spacing_scale, None)
        primary = self._visible_component_peaks(lines, x, zero_shift_deg, d_spacing_scale)
        secondary = tuple(self._visible_component_peaks(lines, x, zero_shift_deg, d_spacing_scale, index)
                          for index in range(1, len(lines.radiation.components)))
        maximum = max((peak.raw_intensity for group in (primary, *secondary) for peak in group),
                      default=0.0)
        if maximum > 0.0:
            for group in secondary:
                for peak in group:
                    peak.intensity = 100.0 * peak.raw_intensity / maximum
        return primary, secondary

    def _visible_component_peaks(self, lines, x, zero_shift_deg, d_spacing_scale, component_index=0):
        peaks = self._peaks_from_line_sets(
            lines.intrinsic_lines,
            lines.corrected_lines,
            lines.radiation,
            two_theta_min=float(x[0]),
            two_theta_max=float(x[-1]),
            zero_shift_deg=float(zero_shift_deg),
            d_spacing_scale=float(d_spacing_scale),
            component_index=component_index,
        )
        return regroup_powder_peaks(peaks, lines.source_symmetry_operations)

    def _profile_upper_support(self, x, instrument, zero=0., cell_scale=1., sample=None, effective_profile=None):
        """Original Bragg-angle bound for all kernels reaching this scan."""
        broadening = effective_profile or self.resolution_from_profile(instrument)
        physical_upper = min(179.999, max(.001, float(x[-1])-zero))
        lower = max(.001, float(x[0])-zero)
        wavelengths = [component.wavelength_angstrom for component in instrument.radiation.components]
        width = 0.
        for _ in range(16):
            angles = list(np.linspace(min(lower,physical_upper),physical_upper,17))
            if isinstance(broadening, TchProfile):
                if broadening.u < 0.:
                    tangent = -broadening.v/(2.*broadening.u)
                    if tangent >= 0.:
                        angles.append(math.degrees(2.*math.atan(tangent)))
                if broadening.x != 0. and 0. <= -broadening.y/broadening.x <= 1.:
                    angles.append(math.degrees(2.*math.asin(-broadening.y/broadening.x)))
            gaussian_widths, lorentzian_widths = [], []
            sample_gaussian, sample_lorentzian = [0.], [0.]
            for angle in angles:
                if not min(lower,physical_upper) <= angle <= physical_upper:
                    continue
                if isinstance(broadening, (ConstantWidthProfile, PseudoVoigtProfile)):
                    gaussian, lorentzian = broadening.fwhm_deg, 0.
                else:
                    gaussian, lorentzian = broadening._component_widths_at(float(angle))
                gaussian_widths.append(gaussian)
                lorentzian_widths.append(lorentzian)
                if sample is not None:
                    for wavelength in wavelengths:
                        sg, sl = sample.component_fwhm_deg_at(float(angle), wavelength)
                        sample_gaussian.append(sg)
                        sample_lorentzian.append(sl)
            # G+L bounds the TCH combined FWHM; retain the existing finite
            # kernel window rather than inventing an angle-independent pad.
            width = max(width, math.hypot(max(gaussian_widths),max(sample_gaussian))
                        +max(lorentzian_widths)+max(sample_lorentzian))
            next_upper = min(179.999, max(.001,float(x[-1])-zero)+PROFILE_KERNEL_WINDOW_FWHM*width)
            if next_upper <= physical_upper+1.e-7:
                break
            physical_upper = next_upper
        else:
            # A model diverging towards backscattering needs full physical
            # coverage; silently stopping the expansion would drop tails.
            physical_upper = 179.999
        argument = min(1., cell_scale*math.sin(math.radians(physical_upper/2.)))
        required = min(179.999, math.degrees(2.*math.asin(argument)))
        return required

    def _lines_with_profile_support(self, lines, x, instrument, zero, cell_scale, sample, effective_profile=None):
        """Extend reciprocal coverage only for a continuous profile, not sticks."""
        if not getattr(lines, 'source_path', None):
            return lines
        required = self._profile_upper_support(x,instrument,zero,cell_scale,sample,effective_profile)
        if required <= lines.reflection_limit_deg+1.e-8:
            return lines
        path = Path(lines.source_path)
        stat = path.stat()
        basis = (str(path), stat.st_mtime_ns, stat.st_size,
                 repr(instrument.radiation.calculation_payload()),
                 repr(instrument.geometry.calculation_payload()),
                 lines.source_use_lp, lines.source_cell)
        for key, cached in reversed(self._profile_support_cache.items()):
            if key[:-1]==basis and cached.reflection_limit_deg>=required:
                self._profile_support_cache.move_to_end(key)
                return cached
        limit = min(179.999, math.ceil(required*2.)/2.)
        override = (None if lines.source_cell is None else CellParameters(**dict(zip(
            ('a','b','c','alpha','beta','gamma'),lines.source_cell))))
        extended = self.lines_from_cif(path,two_theta_min=.001,two_theta_max=limit,
            instrument_profile=instrument,use_lp=lines.source_use_lp,cell_override=override)
        self._profile_support_cache[(*basis,limit)] = extended
        while len(self._profile_support_cache)>16:
            self._profile_support_cache.popitem(last=False)
        return extended

    @classmethod
    def _scaled_profile_lines(cls, line_set, d_spacing_scale: float):
        if hasattr(line_set, "powder_lines"):
            powder_lines = cls._scaled_powder_line_set(
                line_set.powder_lines,
                d_spacing_scale,
            )
            two_theta_by_id = {
                line.line_id: float(line.two_theta_deg)
                for family in powder_lines.families
                for line in family.lines
            }
            corrected = tuple(
                replace(
                    line,
                    two_theta_deg=two_theta_by_id.get(
                        line.powder_line_id,
                        float(line.two_theta_deg),
                    ),
                )
                for line in line_set.lines
            )
            return replace(line_set, powder_lines=powder_lines, lines=corrected)
        return cls._scaled_powder_line_set(line_set, d_spacing_scale)

    @classmethod
    def _scaled_powder_line_set(cls, line_set, d_spacing_scale: float):
        families = tuple(
            cls._scaled_powder_family(family, d_spacing_scale)
            for family in line_set.families
        )
        return replace(line_set, families=families)

    @classmethod
    def _scaled_powder_family(cls, family, d_spacing_scale: float):
        scaled_d = float(family.d_spacing) * float(d_spacing_scale)
        if not math.isfinite(scaled_d) or scaled_d <= 0.0:
            raise CristmaPowderError("Scaled d spacing must be positive and finite")
        lines = tuple(
            replace(
                line,
                two_theta_deg=cls._two_theta_from_d(
                    float(line.wavelength_angstrom),
                    scaled_d,
                ),
            )
            for line in family.lines
        )
        return replace(family, d_spacing=scaled_d, lines=lines)

    @staticmethod
    def _two_theta_from_d(wavelength_angstrom: float, d_spacing: float) -> float:
        bragg_argument = float(wavelength_angstrom) / (2.0 * float(d_spacing))
        if not 0.0 < bragg_argument <= 1.0:
            raise CristmaPowderError("Scaled d spacing violates the Bragg condition")
        return float(math.degrees(2.0 * math.asin(bragg_argument)))

    @staticmethod
    def _peaks_from_line_sets(
        intrinsic_lines,
        corrected_lines,
        radiation: RadiationSpectrum,
        *,
        two_theta_min: float,
        two_theta_max: float,
        zero_shift_deg: float,
        d_spacing_scale: float = 1.0,
        component_index: int = 0,
    ) -> tuple[HKLPeak, ...]:
        corrected_by_id = {
            line.powder_line_id: line
            for line in (() if corrected_lines is None else corrected_lines.lines)
        }
        component_id = radiation.components[component_index].component_id
        raw_peaks: list[HKLPeak] = []
        for family in intrinsic_lines.families:
            component_line = next(
                (line for line in family.lines if line.radiation_component_id == component_id),
                None,
            )
            if component_line is None:
                continue
            scaled_d = float(family.d_spacing) * float(d_spacing_scale)
            bragg_argument = float(component_line.wavelength_angstrom) / (2.0 * scaled_d)
            if not 0.0 < bragg_argument <= 1.0:
                continue
            shifted_two_theta = float(
                math.degrees(2.0 * math.asin(bragg_argument)) + zero_shift_deg
            )
            if not two_theta_min <= shifted_two_theta <= two_theta_max:
                continue
            hkl = family.representative_hkls[0]
            corrected = corrected_by_id.get(component_line.line_id)
            raw_intensity = float(
                component_line.intrinsic_line_intensity
                if corrected is None
                else corrected.corrected_line_intensity
            )
            intrinsic = float(component_line.intrinsic_line_intensity)
            lp = raw_intensity / intrinsic if intrinsic > 0.0 else 1.0
            raw_peaks.append(
                HKLPeak(
                    h=int(hkl.h),
                    k=int(hkl.k),
                    l=int(hkl.l),
                    d=scaled_d,
                    two_theta=shifted_two_theta,
                    intensity=raw_intensity,
                    multiplicity=int(family.multiplicity_crystallographic),
                    f2=float(family.family_strength),
                    intrinsic_intensity=float(family.family_strength),
                    intensity_origin="cristma-structure",
                    lp=float(lp),
                    raw_intensity=raw_intensity,
                )
            )
        maximum = max((peak.raw_intensity for peak in raw_peaks), default=0.0)
        if maximum > 0.0:
            for peak in raw_peaks:
                peak.intensity = 100.0 * peak.raw_intensity / maximum
        return tuple(raw_peaks)

    def sticks_from_cif(
        self,
        cif_path: str | Path,
        *,
        two_theta_min: float,
        two_theta_max: float,
        instrument_profile: InstrumentProfile,
        use_lp: bool,
        cell_override: CellParameters | None = None,
    ) -> tuple[HKLPeak, ...]:
        try:
            return self.reference_sticks_from_cif(
                cif_path,
                two_theta_min=two_theta_min,
                two_theta_max=two_theta_max,
                instrument_profile=instrument_profile,
                use_lp=use_lp,
                cell_override=cell_override,
            )
        except Exception:
            return self.lines_from_cif(
                cif_path,
                two_theta_min=two_theta_min,
                two_theta_max=two_theta_max,
                instrument_profile=instrument_profile,
                use_lp=use_lp,
                cell_override=cell_override,
            ).peaks

    def reference_sticks_from_cif(
        self,
        cif_path: str | Path,
        *,
        two_theta_min: float,
        two_theta_max: float,
        instrument_profile: InstrumentProfile,
        use_lp: bool,
        cell_override: CellParameters | None = None,
    ) -> tuple[HKLPeak, ...]:
        structure, setting = self._structure_and_setting(cif_path, cell_override)
        return self.reference_sticks_from_structure(
            structure, setting, two_theta_min=two_theta_min, two_theta_max=two_theta_max,
            instrument_profile=instrument_profile, use_lp=use_lp)

    def reference_sticks_from_structure(
        self, structure, setting, *, two_theta_min: float, two_theta_max: float,
        instrument_profile: InstrumentProfile, use_lp: bool,
    ) -> tuple[HKLPeak, ...]:
        radiation = self.radiation_from_profile(instrument_profile)
        rows = _primary_reference_rows(
            self._reference_line_calculator,
            structure,
            setting,
            radiation,
            two_theta_min_deg=float(two_theta_min),
            two_theta_max_deg=float(two_theta_max),
        )
        geometry = self._geometry_from_profile(instrument_profile, use_lp)
        raw_peaks: list[HKLPeak] = []
        for (h, k, l), spacing, angle, multiplicity, strength, intrinsic in rows:
            lp = self._lorentz_polarization_factor(float(angle), geometry)
            raw_intensity = float(intrinsic) * lp
            raw_peaks.append(
                HKLPeak(
                    h=int(h),
                    k=int(k),
                    l=int(l),
                    d=float(spacing),
                    two_theta=float(angle),
                    intensity=raw_intensity,
                    multiplicity=int(multiplicity),
                    f2=float(strength),
                    intrinsic_intensity=float(strength),
                    intensity_origin="cristma-structure",
                    lp=lp,
                    raw_intensity=raw_intensity,
                )
            )
        maximum = max((peak.raw_intensity for peak in raw_peaks), default=0.0)
        if maximum > 0.0:
            for peak in raw_peaks:
                peak.intensity = 100.0 * peak.raw_intensity / maximum
        return regroup_powder_peaks(raw_peaks, structure.metadata.get(SOURCE_OPERATIONS, ()))

    @staticmethod
    def _lorentz_polarization_factor(two_theta_deg: float, geometry) -> float:
        if geometry is None:
            return 1.0
        theta = math.radians(float(two_theta_deg) / 2.0)
        lorentz = 1.0 / (math.sin(theta) ** 2 * math.cos(theta))
        perpendicular = float(geometry.perpendicular_polarization_fraction)
        polarization = perpendicular + (1.0 - perpendicular) * math.cos(
            2.0 * theta
        ) ** 2
        return lorentz * polarization

    def lines_from_cif(
        self,
        cif_path: str | Path,
        *,
        two_theta_min: float,
        two_theta_max: float,
        instrument_profile: InstrumentProfile,
        use_lp: bool,
        cell_override: CellParameters | None = None,
    ) -> CristmaLineResult:
        structure, setting = self._structure_and_setting(cif_path, cell_override)
        radiation = self.radiation_from_profile(instrument_profile)
        if not 0.0 < two_theta_max < 180.0:
            raise CristmaPowderError("The upper two-theta limit must lie within (0, 180)")
        theta_max = math.radians(float(two_theta_max) / 2.0)
        d_min = min(
            component.wavelength_angstrom for component in radiation.components
        ) / (2.0 * math.sin(theta_max))
        reflections = self._calculator.reflection_generator.generate(
            structure.cell,
            setting,
            d_min,
        )
        factors = self._calculator.structure_factor_calculator.calculate(
            structure,
            setting,
            reflections,
            XRayScatteringContext.default(),
        )
        intrinsic_lines = PowderLineCalculator().calculate(factors, radiation)
        intrinsic_lines = filter_absent_powder_families(
            intrinsic_lines, structure.metadata.get(SOURCE_OPERATIONS, ()))
        geometry = self._geometry_from_profile(instrument_profile, use_lp)
        corrected_lines = (
            None
            if geometry is None
            else PowderCorrectionCalculator().calculate(intrinsic_lines, geometry)
        )
        peaks = self._peaks_from_line_sets(
            intrinsic_lines,
            corrected_lines,
            radiation,
            two_theta_min=float(two_theta_min),
            two_theta_max=float(two_theta_max),
            zero_shift_deg=0.0,
        )
        source_operations = structure.metadata.get(SOURCE_OPERATIONS, ())
        peaks = regroup_powder_peaks(peaks, source_operations)
        return CristmaLineResult(
            intrinsic_lines=intrinsic_lines,
            corrected_lines=corrected_lines,
            radiation=radiation,
            peaks=peaks,
            setting_id=int(setting.setting_id),
            source_path=str(Path(cif_path).resolve()),
            source_use_lp=bool(use_lp),
            source_cell=(None if cell_override is None else tuple(float(getattr(cell_override,name))
                for name in ('a','b','c','alpha','beta','gamma'))),
            reflection_limit_deg=float(two_theta_max),
            source_symmetry_operations=source_operations,
        )


__all__ = [
    "CristmaPowderAdapter",
    "CristmaPowderError",
    "CristmaLineResult",
    "CristmaPowderResult",
]
