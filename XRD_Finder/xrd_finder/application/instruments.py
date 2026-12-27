"""Instrument parameters, calibration and export shared by the three clients."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import math

import numpy as np
from xrd_finder.platform import ChoiceParameter, ParameterSpec, TextParameter
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.platform.interface_model.record_editor import DraftUpdate, RecordEditor
from xrd_finder import __version__
from xrd_finder.instrument.models import InstrumentProfile, RadiationProfile, ResolutionProfile
from xrd_finder.instrument.profile_io import export_instrument_profile, _validate_profile
from xrd_finder.instrument.radiation_catalog import available_tube_targets, radiation_profile_from_tube
from .analysis import arrays, cancelled, instrument, progress, publish, signal_key, table
from .projects import selected

EDITOR = RecordEditor((("name", "Instrument"), ("target", "Radiation"),
                       ("geometry", "Geometry"), ("resolution", "Resolution"), ("detector", "Detector")),
                      hidden=("profile_snapshot",))
MODES = {"Kα₁ + Kα₂": "kalpha_doublet", "Kα₁": "kalpha1_only", "Своё λ": "custom_monochromatic"}
GEOMETRIES = ("bragg_brentano", "debye_scherrer", "parallel_beam", "custom")
IDENTITY = {"name": "Profile", "manufacturer": "Manufacturer", "model": "Model",
            "serial_number": "Serial number", "laboratory": "Laboratory", "calibration_date": "Calibration date",
            "comment": "Comment"}
DETECTOR = {"detector": "Model", "vendor": "Manufacturer", "detector_type": "Type", "operating_mode": "Mode"}
OPTICS = {"divergence_slit": "Divergence slit", "receiving_slit": "Receiving slit", "soller_slit": "Soller slit"}


def parameters():
    def text(key, label):
        return TextParameter(key, label, required=False)
    return (
        *(text(k, v) for k, v in IDENTITY.items()),
        ChoiceParameter("target", "Target", available_tube_targets(), "Cu"),
        ChoiceParameter("mode", "Spectrum", tuple(MODES), "Kα₁ + Kα₂"),
        text("label1", "Component 1"),
        ParameterSpec("wavelength", "Custom λ, Å", "number", 1.54056, .001, 10., .00001),
        ParameterSpec("lambda1", "λ₁, Å", "number", 1.54056, .001, 10., .000001),
        ParameterSpec("weight1", "Weight 1", "number", 2., .000001, 1000., .000001),
        text("label2", "Component 2"),
        ParameterSpec("lambda2", "λ₂, Å", "number", 1.54439, .001, 10., .000001),
        ParameterSpec("weight2", "Weight 2", "number", 1., .000001, 1000., .000001),
        text("tube_voltage_kv", "Voltage, kV"), text("tube_current_ma", "Current, mA"),
        text("filter_material", "Filter"), text("monochromator", "Monochromator"),
        ChoiceParameter("geometry", "Geometry", GEOMETRIES, "bragg_brentano"),
        ChoiceParameter("lp", "Lorentz and polarization", ("on", "off"), "on"),
        ParameterSpec("polarization", "Polarization fraction", "number", .5, 0., 1., .01),
        text("goniometer_radius_mm", "Radius, mm"), *(text(k, v) for k, v in OPTICS.items()),
        ChoiceParameter("resolution", "Model", ("constant_fwhm", "tch"), "constant_fwhm"),
        ParameterSpec("fwhm", "Constant FWHM, °", "number", .12, .000001, 180., .001),
        ChoiceParameter("units", "TCH coefficients", ("caglioti_fwhm_deg", "gsas_cw"), "caglioti_fwhm_deg"),
        *(ParameterSpec(k, k.upper(), "number", 0., -1e9, 1e9, .001) for k in "uvwxy"),
        *(text(k, v) for k, v in DETECTOR.items()),
        TextParameter("profile_snapshot", "Instrument profile", required=False, limit=16384),
    )


def _component_values(radiation):
    values = {}
    for i, component in enumerate(radiation.components[:2], 1):
        values[f"label{i}"] = component.label
        values[f"lambda{i}"] = component.wavelength_angstrom
        values[f"weight{i}"] = component.weight
    return values


def _resolution_note(values, tr):
    from xrd_finder.instrument.resolution import cristma_tch_profile
    try:
        if values["resolution"] == "constant_fwhm":
            width = float(values["fwhm"])
        else:
            profile = ResolutionProfile.tch(coefficient_units=values["units"],
                                             **{key: float(values[key]) for key in "uvwxy"})
            width = cristma_tch_profile(profile).fwhm_deg_at(30.)
        if not math.isfinite(width) or width <= 0:
            raise ValueError
        return f'{tr("Instrument FWHM at 30°")} · {width:.6g}°'
    except (ValueError, ArithmeticError):
        return tr("Invalid width at 30°. Check the profile parameters.")


def draft_profile(original, values, changed=None, *, tr=str):
    """Recompute editor hints and dependent fields without touching the active pattern."""
    updates, defaults, notes = {}, {}, {}
    hidden = set()
    mode = MODES[values["mode"]]
    if mode != "kalpha_doublet":
        hidden.update(("label2", "lambda2", "weight2"))
    if mode == "custom_monochromatic":
        hidden.update(("target", "lambda1", "weight1"))
        if original["mode"] != values["mode"]:
            defaults["label1"] = "Custom"
    else:
        hidden.add("wavelength")
        if any(original[k] != values[k] for k in ("target", "mode")):
            profile = radiation_profile_from_tube(values["target"], mode=mode)
            defaults.update({k: str(v) for k, v in _component_values(profile).items()})
    if changed in ("target", "mode"):
        for key in ("label1", "lambda1", "weight1", "label2", "lambda2", "weight2"):
            updates[key] = defaults.get(key, original[key])
    if values["geometry"] != "bragg_brentano":
        hidden.update(("lp", "polarization"))
        notes["geometry"] = tr("Lorentz and polarization correction is only available for Bragg–Brentano geometry.")
    elif values["lp"] == "off":
        hidden.add("polarization")
    notes["resolution"] = _resolution_note(values, tr)
    if values["resolution"] == "constant_fwhm":
        hidden.update(("units", *"uvwxy"))
    else:
        hidden.add("fwhm")
        units = (tr("GSAS-II uses Gaussian variance in centideg² for U, V, W and centidegrees for X, Y.")
                 if values["units"] == "gsas_cw" else
                 tr("Finder uses Gaussian FWHM² in deg² for U, V, W and degrees for X, Y."))
        notes["resolution"] += "\n" + units + " " + tr("Changing units keeps the entered numbers.")
    return DraftUpdate(updates, hidden, notes, defaults)


def records(row):
    p = instrument(row)
    r = p.radiation
    values = {k: getattr(p.identity, k) for k in IDENTITY}
    values.update({k: getattr(p.geometry, k) for k in (*OPTICS, "goniometer_radius_mm")})
    values.update({k: getattr(r, k) for k in ("tube_voltage_kv", "tube_current_ma", "filter_material", "monochromator")})
    values.update({k: getattr(p.resolution, k) for k in "uvwxy"})
    values.update(_component_values(r))
    values["geometry"] = p.geometry.geometry if p.geometry.geometry in GEOMETRIES else "custom"
    values.update(target=r.target if r.target in available_tube_targets() else "Cu",
                  mode=next(k for k, v in MODES.items() if v == r.mode),
                  wavelength=r.components[0].wavelength_angstrom, lp="on" if p.geometry.apply_lorentz_polarization else "off",
                  polarization=p.geometry.polarization_fraction, resolution=p.resolution.model,
                  units=p.resolution.coefficient_units, fwhm=p.resolution.constant_fwhm_deg,
                  vendor=p.detector.manufacturer, detector=p.detector.model,
                  detector_type=p.detector.detector_type, operating_mode=p.detector.operating_mode)
    return [dict(label=row["name"], values={k: "" if v is None else v for k, v in values.items()})]


def apply_profile(row, profile):
    _validate_profile(profile)
    if profile.geometry.apply_lorentz_polarization and profile.geometry.geometry != "bragg_brentano":
        raise ValueError("Для этой геометрии поправка Лоренца и поляризации недоступна.")
    if profile.resolution.model == "tch":
        from xrd_finder.instrument.resolution import cristma_tch_profile
        model = cristma_tch_profile(profile.resolution)
        from xrd_finder.platform.cancellation import checkpoint
        for i, angle in enumerate(row["x"]):
            if i % 1024 == 0:
                checkpoint()
            if 0 < angle < 180:
                width = model.fwhm_deg_at(float(angle))
                if not math.isfinite(width) or width <= 0:
                    raise ValueError(f"TCH · недопустимая ширина при {angle:g}°.")
    row["metadata"]["instrument"] = profile.to_dict()


def edit_profile(state, params):
    row = selected(state, params)
    old = instrument(row)
    if params.get("profile_snapshot"):
        from .profile_library import unpack_snapshot
        old = unpack_snapshot(params["profile_snapshot"])
    updated = edited_profile(old, params)
    if params.get("profile_snapshot") or updated != old:
        apply_profile(row, updated)


def profile_library(form, row, profile, tr):
    from .profile_library import ProfileLibrary
    return ProfileLibrary(form, instrument(row), profile, tr)


def edited_profile(old, params):
    p = old.to_dict()
    for key in IDENTITY:
        if key in params:
            p["identity"][key] = params[key]
    for key in DETECTOR:
        if key in params:
            p["detector"][{"detector": "model", "vendor": "manufacturer"}.get(key, key)] = params[key]
    for key in (*OPTICS, "filter_material", "monochromator", "tube_voltage_kv", "tube_current_ma", "goniometer_radius_mm"):
        if key in params:
            value = params[key]
            if key.endswith(("_mm", "_kv", "_ma")):
                value = float(value) if value else None
                if value is not None and (not math.isfinite(value) or value <= 0):
                    raise ValueError("Радиус, ток и напряжение должны быть положительными.")
            p["geometry" if key in OPTICS or key == "goniometer_radius_mm" else "radiation"][key] = value
    if "geometry" in params:
        p["geometry"]["geometry"] = params["geometry"]
        if params["geometry"] != "bragg_brentano":
            p["geometry"]["apply_lorentz_polarization"] = False
    if "lp" in params:
        p["geometry"]["apply_lorentz_polarization"] = params["lp"] == "on"
    if "polarization" in params:
        p["geometry"]["polarization_fraction"] = params["polarization"]
    if {"mode", "target", "wavelength"} & params.keys():
        r = old.radiation
        mode = MODES[params["mode"]] if "mode" in params else r.mode
        if mode == "custom_monochromatic":
            if "target" in params:
                raise ValueError("Для выбора анода задайте спектр Kα₁ или дублет.")
            label = r.components[0].label if r.mode == mode else "Custom"
            spectrum = RadiationProfile.custom_monochromatic(
                params.get("wavelength", r.components[0].wavelength_angstrom), label=label)
        else:
            if "wavelength" in params:
                raise ValueError("Для ручного ввода длины волны выберите «Своё λ».")
            target = params.get("target", r.target if r.target in available_tube_targets() else "Cu")
            spectrum = radiation_profile_from_tube(target, mode=mode)
        p["radiation"].update(spectrum.calculation_payload())
    for i in (1, 2):
        fields = {k:params[f"{name}{i}"] for name,k in (("lambda","wavelength_angstrom"),("weight","weight"),("label","label"))
                  if f"{name}{i}" in params}
        if fields:
            if i>len(p["radiation"]["components"]):
                raise ValueError("Choose a doublet to edit the second component.")
            if "label" in fields and not fields["label"]:
                fields["label"] = "Primary" if i == 1 else "Secondary"
            if "wavelength" in params and "lambda1" in params:
                raise ValueError("Specify only one primary wavelength.")
            p["radiation"]["components"][i-1].update(fields)
    for key in ("resolution", "fwhm", "units", *"uvwxy"):
        if key in params:
            field = {"resolution": "model", "fwhm": "constant_fwhm_deg", "units": "coefficient_units"}.get(key, key)
            p["resolution"][field] = params[key]
    updated = InstrumentProfile.from_dict(p)
    return replace(updated, profile_id=f"instrument-{uuid4()}") if updated != old else old


def set_wavelength(state, params):
    edit_profile(state, dict(params, mode="Своё λ"))


def save_profile(state, params):
    from .projects import export_copy
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "instrument.json"
        export_instrument_profile(instrument(selected(state, params)), path)
        export_copy(path, params, ".json")


def standard(state, params):
    from xrd_finder.services.instrument_calibration import calibrate_instrument, calibrated_draft
    row = selected(state, params)
    profile = instrument(row)
    x, y = arrays(row)
    path = Path(params["path"])
    content = path.read_bytes()
    signature = sha256(content).hexdigest()
    key = [__version__, signal_key(x, y), signature, profile.calculation_payload()]
    with TemporaryDirectory() as tmp:
        standard_path = Path(tmp) / path.name
        standard_path.write_bytes(content)
        result = incremental("xrd.calibration", key, lambda: calibrate_instrument(
            np.column_stack((x, y)), standard_path, profile, cancelled=cancelled, progress=progress))
    draft = calibrated_draft(profile, replace(result, cif_path=str(path))) if result.transferable else None
    if params["apply"] == "yes":
        if not draft:
            raise ValueError("Калибровка непригодна для переноса. " + " ".join(result.diagnostics))
        apply_profile(row, draft)
    r = result.profile.resolution
    state.setdefault("calibrations", {})[row["id"]] = dict(
        total=result.calculated.tolist(), background=result.background.tolist(), residual=result.residual.tolist(),
        standard=path.name, transferable=result.transferable, applied=params["apply"] == "yes")
    stats = table([("rwp", "Rwp", "number", "%"), ("rp", "Rp", "number", "%"),
                   ("zero", "Сдвиг нуля", "number", "°"), ("status", "Перенос", "text")],
                  [(100*result.rwp, 100*result.rp, result.zero_shift_deg,
                    "Применено" if params["apply"] == "yes" else "Допустим" if draft else "Отклонён")])
    coefficients = table([("units", "Единицы", "text"), *((k, k.upper(), "number") for k in "uvwxy")],
                         [(r.coefficient_units, r.u, r.v, r.w, r.x, r.y)])
    diagnostics = table([("message", "Диагностика", "text")],
                        [(msg,) for msg in result.diagnostics] or [("Проверки пройдены",)])
    publish(state, row, "calibration", dict(standard=path.name, sha256=signature, apply=params["apply"]),
            [("coefficients", "TCH", coefficients), ("diagnostics", "Проверки", diagnostics),
             ("instrument", "Калибровка", stats)])


CURRENT = "Current profile"


def saved_profiles():
    """Read Finder's profile library without initializing or migrating its files."""
    import json
    import logging
    from xrd_finder.platform.core.app_paths import sci_runtime_root
    from xrd_finder.services.cache_paths import default_instrument_profile_library_path
    from xrd_finder.instrument.library import InstrumentProfileLibrary

    original = sci_runtime_root() / "apps/xrd_phase_finder/data/settings/instrument_profiles.json"
    profiles = {}
    for path in dict.fromkeys((default_instrument_profile_library_path(), original)):
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            for profile in InstrumentProfileLibrary._parse(data):
                _validate_profile(profile)
                name = profile.identity.name
                if name != CURRENT and name.isprintable() and len(name) <= 1024:
                    profiles.setdefault(name, profile)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            logging.getLogger(__name__).warning("Cannot read instrument profiles in %s: %s", path, exc)
    default = InstrumentProfile.default_cu_kalpha()
    profiles.setdefault(default.identity.name, default)
    return profiles


def select_peak_profile(state, params):
    row = selected(state, params)
    name = params["profile"]
    if name != CURRENT:
        profile = saved_profiles().get(name)
        if profile is None:
            raise ValueError("Instrument profile is no longer available.")
        apply_profile(row, profile)


def report_peak_profile(state, params):
    """Report instrument-only broadening, before the fitted sample width floor."""
    from xrd_finder.instrument.resolution import cristma_tch_profile
    row = selected(state, params)
    profile = instrument(row)
    r = profile.resolution
    model = cristma_tch_profile(r) if r.model == "tch" else None
    samples = []
    for angle in (10., 20., 30., 40., 50., 60., 70., 80., 90., 120.):
        try:
            width, eta = model._width_and_mixing_at(angle) if model else (r.constant_fwhm_deg, 0.)
        except ValueError:
            # A calibration may be valid only within the measured angular range.
            width = eta = None
        samples.append((angle, width, eta))
    widths = table([("angle", "2θ", "number", "°"), ("width", "Instrument FWHM", "number", "°"),
                    ("eta", "η", "number")], samples)
    model_info = table([("name", "Profile", "text"), ("model", "Model", "text"),
                        ("units", "Units", "text"), *((k,k.upper(),"number") for k in "uvwxy")],
                       [(profile.identity.name, r.model, r.coefficient_units if model else "°",
                         *(getattr(r,k) if model else None for k in "uvwxy"))])
    lines = table([("line","Component","text"), ("wave","λ","number","Å"), ("weight","Weight","number")],
                  [(c.label, c.wavelength_angstrom, c.weight) for c in profile.radiation.components])
    publish(state, row, "peak_profile", params, [("model","Resolution",model_info), ("lines","Radiation",lines),
                                                ("widths","Instrument FWHM",widths)])


def preview_changes(before, after, translate):
    """Describe the pending Core revision without fitting a second time."""
    def fields(row):
        values = records(row)[0]["values"]
        values["correction"] = row["metadata"].get("angle_calibration_deg", 0.)
        return values

    def rms(state, key):
        data = state.get("fits", {}).get(key, {}).get("residual")
        return "—" if data is None else f"{np.sqrt(np.mean(np.square(data))):.6g}"

    names = {p.id: p.label for p in parameters()}
    names["correction"] = "Subtract from 2θ, °"
    lines = []
    count = 0
    from .reference_view import context
    for old, new in zip(before["series"] or [context(before)], after["series"] or [context(after)], strict=True):
        a, b = old["metadata"], new["metadata"]
        if all(a.get(k) == b.get(k) for k in ("angle_calibration_deg", "instrument")):
            continue
        count += 1
        if count > 6:
            continue
        left, right = fields(old), fields(new)
        lines.append(new["name"])
        for attr, value in right.items():
            if left[attr] != value:
                lines.append(f'{translate(names[attr])}    {left[attr]} → {value}')
        key = new["id"]
        if key in after.get("fits", {}):
            lines.append(f'{translate("Residual RMS")}    {rms(before, key)} → {rms(after, key)}')
    if count > 6:
        lines.append(f'… +{count - 6}')
    return "\n".join(lines) or translate("No parameter changes")
