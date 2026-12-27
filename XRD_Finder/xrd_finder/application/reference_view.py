"""Card comparison without an observed pattern or fitted quantities."""
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.platform.core.document_history import materialize
from xrd_finder.platform.plugins.project_storage import current_storage
from xrd_finder import __version__
from xrd_finder.finder.context import CalculationContext
from . import analysis, projects

LOW, HIGH = 10., 120.
KEY = "reference-view"
ACTIONS = {"search", "pdf2", "online", "prepare_online", "cif", "reference", "card", "accept", "clear_overlay",
           "export_candidate", "export_candidates", "project_add", "project_keep", "project_use",
           "remove", "clear", "phase_color", "rename_phase", "simulate", "simulate_all", "total_profile", "profile", "peak_profile",
           "instrument", "save_instrument", "wavelength", "save_cif"}


def context(state):
    # Read-only callers must never initialize the document.
    return state.get("reference_view", dict(id=KEY, name="Reference patterns", x=[], y=[], metadata={}))


def edit(state, params, handler, report):
    row = projects.selected(state, params)
    old = analysis.instrument(row).calculation_key()
    handler(state, params)
    state.get("entry_cards", {}).pop(KEY, None)
    state.get("overlays", {}).pop(KEY, None)
    meta = row["metadata"]
    refs = meta.get("references", ())
    if not refs:
        meta.pop("all_profiles", None)
        meta.pop("total_visible", None)
    if old != analysis.instrument(row).calculation_key():
        for ref in refs:
            ref.pop("pattern", None)
    for ref in refs:
        ref.setdefault("profile_visible", meta.get("all_profiles", False))
    refresh(row)
    if report:
        report(state, params)


def toggle(state, params):
    meta = projects.selected(state, params)["metadata"]
    refs = meta.get("references", ())
    if not 1 <= params["number"] <= len(refs):
        raise ValueError("Select a phase.")
    ref = refs[params["number"]-1]
    ref["profile_visible"] = not ref.get("profile_visible")
    meta["all_profiles"] = False


def toggle_all(state, params):
    meta = projects.selected(state, params)["metadata"]
    visible = not all(ref.get("profile_visible") for ref in meta["references"])
    meta["all_profiles"] = visible
    for ref in meta["references"]:
        ref["profile_visible"] = visible


def toggle_total(state, params):
    meta = projects.selected(state, params)["metadata"]
    meta["total_visible"] = not meta.get("total_visible")


def refresh(row):
    meta = row["metadata"]
    refs = meta.get("references", ())
    for index, ref in enumerate(refs):
        show = ref["profile_visible"] or meta.get("total_visible", False)
        if "pattern" not in ref or (show and "y" not in ref["pattern"]):
            analysis.progress("Calculating reference patterns", index, len(refs))
            ref["pattern"] = calculate(row, ref, show=show)
    if not meta.get("total_visible"):
        row.pop("total", None)
        row.pop("mixture_scale", None)
        return
    # A display comparison, not a phase-fraction or RIR model.
    def summed():
        values = None
        for ref in refs:
            checkpoint()
            y = np.asarray(materialize(ref["pattern"]["y"]),dtype=float)
            if values is None:
                values = np.zeros_like(y)
            values += y
        scale = 100. / float(values.max())
        return (values*scale).tolist(), scale

    row["total"], row["mixture_scale"] = incremental("xrd.reference_total",
        [__version__, "mixture", LOW, HIGH, analysis.instrument(row).calculation_payload(),
         [ref["asset"] for ref in refs]], summed)


def calculate(row, ref, path=None, *, show=False, bounds=(LOW, HIGH)):
    """Use the Fit line and instrument backends, with no observed width floor."""
    from xrd_finder.finder import FinderService
    from .powder import line_set
    low, high = bounds
    profile = analysis.instrument(row)
    wave = profile.radiation.components[0].wavelength_angstrom
    resolution = profile.resolution
    width = resolution.constant_fwhm_deg if resolution.model == "constant_fwhm" else 0.
    step = min(.01, max(.001, width / 10)) if width else .005
    count = int(np.ceil((high-low)/step))+1
    ctx = CalculationContext(wave, wave, width, low, high, (count,low,high,0),
                             include_kalpha2=profile.radiation.mode=="kalpha_doublet",
                             instrument_profile_key=profile.calculation_key())
    key = [__version__, ref["asset"], profile.calculation_payload(), low, high, count]
    store = current_storage() if path is None and "lines" not in ref else None
    def run():
        calc = FinderService().profile_calculator
        grid = np.linspace(low, high, count)
        if "lines" in ref:
            peaks = calc.peaks_from_reference_lines(line_set(ref), ctx, instrument_profile=profile)
            if show:
                support = calc.peaks_from_reference_lines(line_set(ref), ctx, instrument_profile=profile,
                                                          include_boundary_wings=True)
                y = calc.profile_from_peaks(support, grid, ctx, instrument_profile=profile)
        else:
            with TemporaryDirectory() as tmp:
                source = path or projects.unpack_asset(store,ref["asset"],Path(tmp)/"phase.cif")
                _, lines = calc.line_calculator.candidate_structure_and_lines(
                    str(source),ctx,use_lp=True,instrument_profile=profile)
                peaks = lines.peaks
                if show:
                    y = calc.profile_from_lines(lines,grid,ctx,instrument_profile=profile)
        peaks = [p for p in peaks if low <= p.two_theta <= high and p.intensity>0]
        if not peaks and show:
            raise ValueError("No reference lines between 10° and 120°.")
        peak_max = max((p.intensity for p in peaks),default=1.)
        data = dict(x=[p.two_theta for p in peaks], intensities=[100*p.intensity/peak_max for p in peaks],
                    h=[p.h for p in peaks], k=[p.k for p in peaks], l=[p.l for p in peaks])
        if show:
            if not np.isfinite(y).all() or np.max(y)<=0:
                raise ValueError("No positive reference intensity.")
            data["y"] = (100*y/np.max(y)).tolist()
        return data
    checkpoint()
    return incremental("xrd.reference_profile" if show else "xrd.reference_sticks", key, run)


def presentation(row, state, *, tr=str):
    from .presentation import catalog
    refs = row["metadata"].get("references", ())
    data = catalog(row,state,None,tr=tr)
    data["simulated"] = [r.get("profile_visible",False) for r in refs]
    data["simulate_all"] = bool(refs) and all(data["simulated"])
    data["total_profile"] = "total" in row
    layers, reflections = [], []
    scale = row.get("mixture_scale", 1.)
    if "total" in row and "mixture_scale" not in row and refs:
        # Older reference-only projects stored just the normalized sum.
        scale = 100. / max(sum(np.asarray(materialize(r["pattern"]["y"])) for r in refs))
    for i, ref in enumerate(refs):
        pattern = ref["pattern"]
        name = data["selected"][i][0]
        info = dict(name=name, color=data["colors"][i])
        lines = dict(**info, **display(pattern, False), as_sticks=not ref.get("profile_visible"),
                     hkl=list(zip(*(materialize(pattern[k]) for k in ("h","k","l")))))
        reflections.append(lines)
        if ref.get("profile_visible"):
            y = materialize(pattern["y"])
            layers.append(dict(**info, y=y if scale == 1 else (np.asarray(y)*scale).tolist()))
        elif "total" not in row:
            layers.append(lines)
        data["cards"][i] += "\n\n2θ (°)    I    h k l\n" + "\n".join(
            f"{x:.4f}    {y:.4g}    {h} {k} {l}" for x,y,h,k,l in
            zip(*(materialize(pattern[k]) for k in ("x","intensities","h","k","l")),strict=True))
    overlay = state.get("overlays",{}).get(KEY)
    if overlay and not any(r["asset"] == overlay.get("asset") for r in refs):
        layers.append(dict(name=overlay["name"], color="#1a73e8", preview=True, **display(overlay,False)))
    if "total" in row:
        layers.append(dict(name="Total · equal peak heights", total=True, color="#202124", y=materialize(row["total"])))
    profile = analysis.instrument(row)
    resolution = profile.resolution
    width = f"FWHM {resolution.constant_fwhm_deg:g}°" if resolution.model=="constant_fwhm" else "FWHM · TCH"
    return dict(catalog=data, reference_layers=layers, reference_lines=reflections,
                wavelength=profile.radiation.components[0].wavelength_angstrom,
                plot_bounds=((LOW,HIGH),(0.,105. if layers else 100.)),
                heading=f"{tr('References')} · {width} · I / Imax (%)" if layers else "")


def display(pattern, show):
    if show:
        return {"y":materialize(pattern["y"])}
    return {k:materialize(pattern[k]) for k in ("x","intensities")}
