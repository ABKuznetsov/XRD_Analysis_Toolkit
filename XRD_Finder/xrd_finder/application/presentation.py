"""Backend-independent labels, colors and calculated curves for one scan."""
from xrd_finder.platform.core.document_history import materialize
from .analysis import instrument
from .typography import display_formula, phase_name, typeset_space_group

COLORS = ("#8b5cf6", "#008f81", "#cd8122", "#ac4787", "#5779b8")


def presentation_inputs(row, state, comparison):
    """Track dependencies of present() without reading any Core array pages."""
    key = row["id"]
    sections = ("fits", "calibrations", "overlays", "peak_positions", "peak_quality")
    if not comparison:
        sections += ("candidates", "candidate_labels", "profile_ranking", "filters", "entry_cards")
    inputs = {k: state[k][key] for k in sections if key in state.get(k, {})}
    archive = row["metadata"].get("xpff")
    if not comparison:
        inputs["project_phases"] = state.get("project_phases")
        for field, fallback in (("candidates", "catalogs"), ("candidate_labels", "catalog_labels")):
            if field not in inputs:
                inputs[fallback] = state.get(fallback, {}).get(archive)
    # The embedded legacy archive is content-addressed by its asset ID in row.
    return [row, inputs]


def total_label(fit, tr=str):
    title = tr("Le Bail total" if fit.get("mode") == "Le Bail" else "calculated total")
    info = (fit.get("snapshot") or {}).get("fit", {})
    if all(info.get(k) is not None for k in ("score_percent", "explained_peaks", "total_peaks")):
        title += f" | {tr('fit')} {info['score_percent']:.0f}% | {tr('peaks')} {info['explained_peaks']}/{info['total_peaks']}"
    return title


def present(row, state, *, comparison=False, tr=str, legacy_preview=None):
    from . import alignment, reference_view
    if row["id"] == reference_view.KEY:
        return reference_view.presentation(row, state, tr=tr)
    meta = row["metadata"]
    profile = instrument(row)
    wavelengths = " / ".join(f"{line.wavelength_angstrom:.6g}" for line in profile.radiation.components)
    fields = [f"{profile.identity.name} · λ {wavelengths} Å"]
    quality = meta.get("quality")
    if not comparison and "quality" not in meta and not meta.get("peak_list") and len(row["y"]):
        from .signal_quality import scan_quality
        quality = scan_quality(row["y"])
    heading = row["name"]
    if quality:
        fields.append(f"SNR max {quality['snr']:.2f} · σ {quality['sigma']:.4g}")
    if meta.get("sample") or meta.get("sample_datetime") or meta.get("notes"):
        fields.append(" · ".join(filter(None, (meta.get("sample"), meta.get("sample_datetime"), meta.get("notes")))))
    refs = meta.get("references", [])
    fields.extend(f"{i}. {item['name']}" for i, item in enumerate(refs, 1))
    if not refs:
        fields.append(tr("No phases selected"))
    curves = []
    fit = state.get("fits", {}).get(row["id"])
    calibration = state.get("calibrations", {}).get(row["id"])
    if meta.get("angle_calibration_deg"):
        fields.append(f"{tr('Zero correction')} · {meta['angle_calibration_deg']:.5g}°")
    if calibration:
        status = "applied" if calibration["applied"] else "available" if calibration["transferable"] else "rejected"
        fields.append(f"{tr('Calibration')} · {calibration['standard']} · {tr(status)}")
    if calibration and calibration.get("visible", True):
        curves.extend([(tr("Standard"), "#d45336", calibration["total"]), (tr("Background"), "#bc8a17", calibration["background"]),
                       (tr("Residual"), "#00917a", calibration["residual"])])
    elif fit:
        curves.extend([(total_label(fit, tr), "#d45336", fit["total"]), (tr("background"), "#bc8a17", fit["background"]),
                       (tr("difference"), "#00917a", fit["residual"])])
    overlay = state.get("overlays", {}).get(row["id"])
    markers, references = [], []
    color_map = {r["asset"].split(".")[0]: r.get("color") or COLORS[i % len(COLORS)] for i, r in enumerate(refs)}
    phase_legend = [(r["asset"], display_formula(r.get("display_name") or r.get("name") or r["entry"] or "phase"),
                     color_map[r["asset"].split(".")[0]]) for r in refs]
    if fit and not (calibration and calibration.get("visible", True)):
        titles = {asset.split(".")[0]: name for asset,name,_ in phase_legend}
        for i, phase in enumerate(fit["phases"]):
            key = phase["key"]
            title = titles.get(key) or display_formula(phase["name"])
            curves.append((title, color_map.get(key, COLORS[i % len(COLORS)]), phase["y"]))
    for i, phase in enumerate((fit or {}).get("phases", [])):
        references.append(dict(x=materialize(phase["positions"]), intensity=materialize(phase["intensities"]),
                               hkl=list(zip(*(materialize(phase[k]) for k in ("h","k","l")))),
                               color=color_map.get(phase["key"], COLORS[i % len(COLORS)])))
        markers.append({"x": materialize(phase.get("markers", phase["positions"])),
                        "styles": materialize(phase.get("marker_styles", [])),
                        "color": color_map.get(phase["key"], COLORS[i % len(COLORS)])})
    annotations = meta.get("saved_annotations", {}) if not fit else {}
    preview = None
    proposal = meta.get("alignment_proposal")
    if annotations:
        markers = [dict(x=materialize(annotations["positions"][asset]), color=tint,
                        styles=materialize(annotations.get("styles", {}).get(asset, [])))
                   for asset, _, tint in phase_legend if asset in annotations["positions"]]
        for asset, _, tint in phase_legend:
            line = annotations.get("lines", {}).get(asset)
            if line:
                references.append(dict(x=materialize(line["positions"]), intensity=materialize(line["intensities"]),
                                       hkl=materialize(line["hkl"]), color=tint))
    elif not fit and refs and meta.get("snapshot") and not meta.get("peak_list"):
        preview = alignment.preview_for(row, state, legacy_preview)
        if preview:
            waiting = not preview["alignment"]["automatic"]
            if waiting and not proposal:
                proposal = preview["alignment"]
            markers = [dict(x=materialize(preview["positions"][asset]), color=tint, pending=waiting,
                            label=tr("Pending alignment"),
                            styles=materialize(preview["styles"][asset]))
                       for asset, _, tint in phase_legend if preview["positions"].get(asset)]
    if not markers and row["id"] in state.get("peak_positions", {}):
        markers.append({"x": materialize(state["peak_positions"][row["id"]]), "color": "#dd3526", "peaks": True})
    peaks = state.get("peak_quality", {}).get(row["id"], [])
    notes = dict(x=[p[0] for p in peaks], radius=[p[1] / 2 for p in peaks],
                 labels=[f"{tr('Height SNR')} {p[2]:.2f} · {tr('area')} {p[3]:.2f}" for p in peaks])
    zero = alignment.refined_zero(meta, fit, preview)
    visual = meta.get("zero_shift_visual_deg", 0.)
    if proposal:
        fields.append(f"{tr('Pending alignment')} · {proposal['zero']:+.3f}° · σ {proposal['sigma']:.3f}°")
    if not meta.get("peak_list"):
        fields.append(f"{tr('Refined zero')} {zero:+.3f}° · {tr('Visual correction')} {visual:+.3f}°")
        if abs(zero) > .5:
            fields.append(tr("This correction exceeds 0.500°. Check phase alignment and instrument calibration."))
    return {"phase_legend":phase_legend, "phase_lines":references, "unknown":materialize((fit or annotations).get("unknown", [])), "candidate": materialize(overlay) if overlay else None,
            "zero": zero, "visual_zero": visual,
            **({"correct_zero": bool(meta["correct_zero"])} if "correct_zero" in meta else {}),
            "alignment_proposal": {k: proposal[k] for k in ("zero", "sigma", "signature")} if proposal else None,
            "calibration": bool(calibration and calibration.get("visible", True)),
            "discrete": bool(meta.get("peak_list")), "plot_bounds": ((0., 125.), (0., 100.)) if meta.get("peak_list") else None,
            "heading": heading, "catalog": {} if comparison else catalog(row, state, fit, tr=tr), "markers": markers, "observed": "#202124",
            "readout": {"x": "2θ", "y": "I", "annotations": notes, "wavelength": profile.radiation.components[0].wavelength_angstrom},
            "details": "\n".join(fields),
            "curves": [{"label": label, "color": color, "y": materialize(y),
                        "layer": ("total","background","difference")[i] if i<3 else "individual"}
                       for i,(label,color,y) in enumerate(curves)]}


def candidate_rows(row, state):
    meta = row["metadata"]
    archive = meta.get("xpff")
    candidates = state.get("candidates", {}).get(row["id"], state.get("catalogs", {}).get(archive, []))
    ranking = state.get("profile_ranking", {}).get(row["id"])
    if ranking:
        from .profile_search import ordered_cards
        candidates = ordered_cards(candidates, ranking)
    from .library import candidate_label
    labels = state.get("candidate_labels", {}).get(row["id"], state.get("catalog_labels", {}).get(archive, {}))
    rows_for_display = [[*r[:2], candidate_label(labels, r),
                         display_formula(r[2]), display_formula(phase_name(r[3])), typeset_space_group(r[4]),
                         *(value or "—" for value in r[5:])]
                        for r in materialize(candidates)]
    return candidates, rows_for_display


def catalog(row, state, fit, *, tr=str):
    from .powder import missing_notice
    meta = row["metadata"]
    ranking = state.get("profile_ranking", {}).get(row["id"])
    _, rows_for_display = candidate_rows(row, state)
    saved = (fit or {}).get("snapshot") or meta.get("snapshot") or {}
    missing = missing_notice(meta.get("references", ()))
    solver = saved.get("le_bail") or {}
    refinement = ((fit or {}).get("notice") or solver.get("message")) if solver else ""
    amounts = {(p["source"], p["source_id"]): p.get("fraction_percent") for p in saved.get("phases", [])}
    phases = {p["key"]: p for p in (fit or {}).get("phases", [])}
    score = saved.get("fit", {}).get("score_percent")
    rows, colors, cards = [], [], []
    for i, ref in enumerate(meta.get("references", [])):
        amount = None if missing else amounts.get((ref["source"], ref["entry"]))
        phase = phases.get(ref["asset"].split(".")[0])
        quality = f"{score:.1f}%" if score is not None and not missing else "—"
        if phase:
            quality += f" · {phase['matched']}/{phase['count']}"
        value = phase.get("snr") if phase else None
        title = ref.get("display_name") or display_formula(ref["name"])
        if ref.get("missing_lines"):
            title += " · PDF-2 " + ref["entry"] + " (" + tr("missing lines") + ")"
        rows.append([title, quality, f"{amount:.2f}" if amount is not None else "—", (fit or {}).get("iics", {}).get(ref["asset"]) or ref.get("iic") or "—"])
        colors.append(ref.get("color") or COLORS[i % len(COLORS)])
        refined = (phase or {}).get("cell")
        if not refined and meta.get("accepted_alignment"):
            refined = next((p.get("estimated_starting_cell") for p in saved.get("phases", ())
                            if (p["source"], p["source_id"]) == (ref["source"], ref["entry"])), None)
        cell = refined or ref["cell"]
        lines = [title, f"{ref['source']} · {ref['entry']}", display_formula(ref["formula"]), typeset_space_group(ref["group"]),
                 tr("Refined cell" if refined else "CIF cell") + "   (Å, °, Å³)", "   ".join(f"{k}={v:.6g}" for k, v in cell.items() if v is not None),
                 "", tr("Atoms    x    y    z    Occ    B")]
        if ref.get("symmetry_recovery"):
            lines.insert(4, ref["symmetry_recovery"])
        lines.extend("  ".join(str(a.get(k) if a.get(k) is not None else "—")
                      for k in ("label", "x", "y", "z", "occupancy", "biso")) for a in ref["atoms"])
        if ref.get("missing_lines"):
            lines = lines[:4] + [missing_notice([ref])]
        elif "lines" in ref:
            lines = lines[:4] + [tr("Reference lines · no weight fractions"), "d (Å)   I   h k l"]
            lines.extend(f"{d:.6g}   {intensity:.5g}   {h} {k} {l}" for d, intensity, h, k, l in ref["lines"])
        if phase:
            shape = phase.get("sample_broadening", {})
            if shape.get("profile_model") == "scherrer":
                size = shape.get("crystallite_size_nm")
                lines.append(f"{tr('Crystallite size')}   {size:.4g} {tr('nm')} ({tr(shape['status'])})" if size else tr("Crystallite size unresolved"))
                lines.append(f"{tr('Microstrain')}   {shape['microstrain']:.4g}    FWHM   {shape['fwhm_deg']:.4g}° {tr('at')} {shape['angle_deg']:.4g}°")
            if fit.get("notice") and fit["notice"] != " / ".join(saved.get("symmetry_recovery", ())):
                lines.append(fit["notice"])
            if value is not None:
                lines.append(f"{tr('Phase SNR')}   {value:.3g}")
            lines += ["", "2θ (°)    I    h k l"]
            lines.extend(f"{x:.4f}    {y:.4g}    {h} {k} {l}" for x, y, h, k, l in
                         zip(*(phase[k] for k in ("positions", "intensities", "h", "k", "l"))))
        cards.append("\n".join(lines))
    filters = state.get("filters", {}).get(row["id"], {})
    active = dict(meta.get("filters", {}))
    if "include" in filters:
        active = {s: mode for field, mode in (("include", "required"), ("exclude", "excluded"))
                  for s in filters[field].replace(",", " ").split()}
    from xrd_finder.services.source_registry import is_structure_source
    project_titles = [f"{i}. {ref.get('display_name') or ref['name']} · {ref['source']}"
                      for i, ref in enumerate(state.get("project_phases", ()), 1)]
    online = bool(filters.get("source"))
    files = set(filters.get("online_files", ()))
    return dict(project_titles=project_titles, online=online, marked=bool(filters.get("marked") or meta.get("peak_list")),
                score_state="ready" if any(v[6] != "—" for v in rows_for_display) else "",
                entry_card=state.get("entry_cards", {}).get(row["id"], ""),
                notice=missing or refinement or (ranking.get("notice") if ranking else None) or saved.get("quantification", {}).get("unavailable_reason")
                       or " / ".join(saved.get("symmetry_recovery", ())), rows=rows_for_display, has_cif=[r[1] in files if online else is_structure_source(r[0]) for r in rows_for_display],
                preview_sources=["PDF2"] if filters.get("pdf2") else [],
                phase_cif=["lines" not in ref for ref in meta.get("references",[])], selected=rows, colors=colors, cards=cards,
                options={"material": filters.get("material", meta.get("material", "Все")),
                         "reference_kind": filters.get("reference_kind", meta.get("reference_kind", "CIF"))},
                origin=row["id"], filters=active, query=filters.get("query", meta.get("query", "")))
