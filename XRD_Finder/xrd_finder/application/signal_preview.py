"""Read-only comparison of a pending Core revision and the current measurement."""


def preview_description(action_id, state, selection, text):
    if action_id == "xrd.calibrate":
        return calibration_summary(state, selection, text)
    if action_id == "xrd.process":
        row = state["series"][-1]
        params = row["metadata"]["processing"]
        return (f"{row['name']} · {len(row['x'])} {text('points')} · "
                f"2θ {row['x'][0]:.6g}–{row['x'][-1]:.6g}°\n"
                f"{text('Background subtraction')} · {text(params['background'])}    "
                f"{text('Smoothing')} · {text(params['smoothing'])}    "
                f"Δ2θ {-params['shift']:+.6g}°")
    return ""


def calibration_summary(state, selection, text):
    """Include the calibration report even if a dependent fit was appended later."""
    report = next((r for r in reversed(state["results"]) if r.get("method") == "calibration"
                   and r.get("source_id") == selection), None)
    if report is None:
        return ""
    rwp, rp, zero, _ = report["Калибровка"]["rows"][0]
    result = state["calibrations"][selection]
    status = "Applied" if result["applied"] else "Accepted" if result["transferable"] else "Rejected"
    units, *coefficients = report["TCH"]["rows"][0]
    diagnostics = [text("Checks passed" if value == "Проверки пройдены" else value)
                   for value, in report["Проверки"]["rows"]]
    lines = [
        f"{text('Standard')} · {report['parameters']['standard']}    {text('Transfer')} · {text(status)}",
        f"Rwp {rwp:.4g}%    Rp {rp:.4g}%    {text('Zero shift')} {zero:+.6g}°",
        f"TCH ({units})    " + "    ".join(f"{key} {v:.5g}" for key, v in zip("UVWXY", coefficients)),
        f"{text('Diagnostics')} · " + "\n".join(diagnostics),
    ]
    return "\n".join(lines)


def _curve(label, color, x, y):
    from xrd_finder.services.signal_sampling import peak_envelope
    x, y = peak_envelope(x, y)
    return dict(label=label, color=color, x=x.tolist(), y=y.tolist())


def preview_plot(action_id, before, after, selection, text):
    if action_id not in {"xrd.process", "xrd.calibrate", "xrd.align", "xrd.zero"}:
        return None
    original = next((r for r in before["series"] if r["id"] == selection), None)
    if original is None:
        return None
    x, y = original["x"], original["y"]
    curves = []
    if action_id == "xrd.process":
        row = after["series"][-1]
        meta = row["metadata"]
        if meta.get("parent") != selection:
            return None
        params = meta["processing"]
        from xrd_finder.services.signal_sampling import pattern_window
        x, y = pattern_window(x, y, low=params["low"], high=params["high"])
        curves.append(_curve(text("Processed copy"), "#006bc7", row["x"], row["y"]))
        if "background" in meta:
            curves.append(_curve(text("Background"), "#ae5a00", row["x"], meta["background"]))
    elif action_id == "xrd.calibrate":
        result = after["calibrations"][selection]
        for key, label, color in (("total", "Calculated total", "#006bc7"),
                                  ("background", "Background", "#ae5a00"), ("residual", "Residual", "#af236a")):
            curves.append(_curve(text(label), color, x, result[key]))
    else:
        row = next(r for r in after["series"] if r["id"] == selection)
        curves.append(_curve(text("Shifted pattern"), "#006bc7", row["x"], row["y"]))
    curves.insert(0, _curve(text("Original pattern"), "#364453", x, y))
    return dict(curves=curves, xlabel="2θ (°)", ylabel=text("Intensity"))
