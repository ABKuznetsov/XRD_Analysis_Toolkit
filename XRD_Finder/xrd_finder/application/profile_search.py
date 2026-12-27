"""Experimental second pass over a bounded pool of indexed XRD references."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import math

import numpy as np
from scipy.optimize import nnls
from scipy.signal import find_peaks

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.task_runtime import map_calculations
from xrd_finder.finder.context import CalculationContext
from xrd_finder.finder.gain_evidence import estimate_noise_sigma
from xrd_finder.finder.profile_backend import FinderPeakProfileBackend


@dataclass(frozen=True)
class Evidence:
    match: float
    gain: float = 0.
    local: float = 0.
    effective: float = 0.
    confirmed: int = 0
    detectable: int = 0
    elastic: float = 0.
    delta_bic: float = 0.
    rank: float = 0.
    reason: str = ""
    independent: int = 0
    screened_rank: float = 0.


def pool(match, gain, locked):
    """Preserve the leading baseline Gain cards, even with weak Match."""
    first = sorted(match, key=match.get, reverse=True)[:25]
    extras = [k for k in sorted(gain, key=gain.get, reverse=True) if k not in locked][:20]
    return list(dict.fromkeys(first + extras))


def render(x, references, profile, width):
    first = profile.radiation.components[0].wavelength_angstrom
    ctx = CalculationContext(first, first, width, x[0], x[-1], (len(x), x[0], x[-1], 0))
    backend = FinderPeakProfileBackend()

    def calculate(lines):
        return backend.calculate_with_instrument(lines, x, ctx, profile)

    return np.column_stack(map_calculations(calculate, references, block_size=4,
                                            memory_bytes=max(8 << 20, 16*x.nbytes)))


def _normalize(matrix):
    norm = np.linalg.norm(matrix, axis=0)
    return matrix / np.where(norm > 0, norm, 1.)


def positive_net(fixed, candidates, target, l1=.02, l2=.005):
    """Positive Elastic Net on unit columns, with no penalty on locked phases.

    The extra rows give 1/2 ||sqrt(l2)c + l1/sqrt(l2)||², equal to the two
    penalties plus a constant. This also handles rank-deficient fixed phases.
    """
    count = candidates.shape[1]
    if not count:
        return np.empty(0)
    if l2 <= 0 or l1 < 0:
        raise ValueError("Invalid regularization")
    penalty = np.zeros((count, fixed.shape[1]+count))
    penalty[:, fixed.shape[1]:] = math.sqrt(l2)*np.eye(count)
    matrix = np.vstack((np.column_stack((fixed, candidates)), penalty))
    rhs = np.r_[target, np.full(count, -l1/math.sqrt(l2))]
    return nnls(matrix, rhs)[0][-count:]


def _noise(x, y):
    # Piecewise local MAD of first differences. No variance estimate from a trial fit.
    blocks = np.array_split(np.arange(len(x)), max(1, min(len(x)//40, int(np.ptp(x)/2))))
    global_sigma = estimate_noise_sigma(y)
    local = [max(estimate_noise_sigma(y[b]), global_sigma*.5) for b in blocks]
    return np.interp(x, [x[b[len(b)//2]] for b in blocks], local)


def _align(x, profiles, target, zero):
    """One zero shift for the entire measurement, then a bounded isotropic d change."""
    if zero is None:
        seeds = _normalize(profiles[:, :5])
        shifts = np.linspace(-.2, .2, 21)
        projections = [np.max(np.interp(x+s, x, target, left=0., right=0.) @ seeds) for s in shifts]
        zero = shifts[np.argmax(projections)] if max(projections) > 0 else 0.
    theta = np.sin(np.deg2rad((x-zero)/2))
    aligned = np.zeros_like(profiles)
    best = np.full(profiles.shape[1], -np.inf)
    for strain in (0., -.0015, .0015, -.003, .003, -.005, .005):
        checkpoint()
        # Bragg law at all angles. A single d-spacing multiplier per structure.
        arg = theta*(1+strain)
        original = 2*np.rad2deg(np.arcsin(np.clip(arg, -1., 1.)))
        for j in range(profiles.shape[1]):
            shifted = np.interp(original, x, profiles[:, j], left=0., right=0.)
            shifted[np.abs(arg) > 1] = 0.
            projection = (shifted @ target) / max(np.linalg.norm(shifted), 1e-15)
            if projection > best[j]:
                aligned[:, j], best[j] = shifted, projection
    return aligned


def _windows(x, curve, width, radiation):
    """Count unresolved maxima and radiation satellites as one observation."""
    centers = find_peaks(curve, height=.03*curve.max())[0]
    if not len(centers):
        return []
    waves = radiation.components
    span = max(abs(c.wavelength_angstrom/waves[0].wavelength_angstrom-1) for c in waves)
    widths = np.broadcast_to(width, x.shape)
    groups = []
    for i in centers:
        width = widths[i]
        limit = max(width, np.rad2deg(2*span*np.tan(np.deg2rad(x[i]/2))) + width*.45)
        if not groups or x[i] - x[groups[-1][0]] > limit:
            groups.append([i])
        else:
            groups[-1].append(i)
    windows = []
    for j, group in enumerate(groups):
        left, right = x[group[0]]-widths[group[0]], x[group[-1]]+widths[group[-1]]
        if j:
            left = max(left, .5*(x[groups[j-1][-1]]+x[group[0]]))
        if j+1 < len(groups):
            right = min(right, .5*(x[groups[j+1][0]]+x[group[-1]]))
        windows.append(slice(np.searchsorted(x, left), np.searchsorted(x, right)))
    return windows


def evaluate(x, y, profiles, baseline, profile, width, *, zero=None, locked=(), accepted=()):
    """Return per-card evidence. All RSS comparisons share the signed target and weights."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    if (x.ndim != 1 or len(x) < 7 or y.shape != x.shape or np.any(np.diff(x) <= 0)
            or not np.isfinite(x).all() or not np.isfinite(y).all() or not width > 0):
        raise ValueError("Invalid diffraction pattern")
    if not baseline:
        return {}
    if profiles.shape != (len(x), len(baseline)) or not np.isfinite(profiles).all():
        raise ValueError("Invalid reference profiles")
    sigma = _noise(x, y)
    dx = np.diff(x)
    weights = np.sqrt(np.r_[dx[0], dx[1:]+dx[:-1], dx[-1]] / (2*np.median(dx))) / sigma
    target = y*weights
    energy = max(np.linalg.norm(target), 1.e-15)
    target /= energy
    fixed = np.column_stack(accepted) if len(accepted) else np.empty((len(y), 0))
    fixed = _normalize(fixed*weights[:, None])
    before = fixed @ nnls(fixed, target)[0] if fixed.shape[1] else np.zeros_like(y)
    residual = target-before
    rss = float(residual @ residual)
    # Separate alignments on the full scan and residual use the same calibrated zero.
    if len(accepted) and zero is None:
        raise ValueError("A common fitted zero is required for Gain")
    aligned = _align(x, profiles, y, zero)
    full = _normalize(aligned*weights[:, None])
    keys = list(baseline)
    matches = .55*np.array(list(baseline.values())) + 45*np.maximum(full.T @ target, 0.)
    if not len(accepted):
        return {k: Evidence(float(m)) for k, m in zip(keys, matches)}
    residual_y = residual * energy / weights
    locked_y = before * energy / weights
    pool_matrix = _align(x, profiles, residual_y, zero)
    matrix = _normalize(pool_matrix*weights[:, None])
    eligible = [i for i,k in enumerate(keys) if k not in locked and np.any(matrix[:, i])]
    elastic = np.zeros(len(keys))
    checkpoint()
    elastic[eligible] = positive_net(fixed, matrix[:, eligible], target)
    support = elastic / max(float(elastic.sum()), 1e-15)

    def verify(i):
        match = float(matches[i])
        if i not in eligible or rss < 1e-14:
            return Evidence(match, reason="locked" if keys[i] in locked else "no_signal")
        # Both hypotheses refit every nonnegative amplitude, including locked phases.
        design = np.column_stack((fixed, matrix[:, i]))
        scales, _ = nnls(design, target)
        after = target-design @ scales
        error = float(after @ after)
        reduction = max(0., 1.-error/rss)
        bic = len(x)*math.log(rss/max(error, 1e-30))-math.log(len(x))
        curve = matrix[:, i]*scales[-1] * energy / weights
        if scales[-1] < 1e-12 or reduction < 1e-12:
            return Evidence(match, elastic=float(support[i]), reason="no_gain")
        improvements = []
        local_before = local_after = 0.
        detectable = independent = 0
        for b in _windows(x, curve, width, profile.radiation):
            diagnostic = curve[b]/sigma[b]
            if diagnostic.max(initial=0.) < 3:
                continue
            detectable += 1
            old = float(residual[b] @ residual[b])
            new = float(after[b] @ after[b])
            local_before += old
            local_after += new
            # Test positive height and signed template projection. Adjacent negative
            # lobes reduce the evidence, without deleting them from the residual.
            z = residual_y[b]/sigma[b]
            z_profile = z @ diagnostic / max(np.linalg.norm(diagnostic), 1e-15)
            if old > new and z_profile >= 3 and np.max(z) >= 3:
                improvements.append(old-new)
                # Evaluate the entire neighborhood: a slight width or position
                # error can give a large positive lobe next to a strong locked line.
                center = b.start + int(np.argmax(curve[b]))
                lo, hi = np.searchsorted(x, (x[center]-1.5*width, x[center]+1.5*width))
                if curve[center] > locked_y[lo:hi].max(initial=0.):
                    independent += 1
        local = 1-local_after/max(local_before, 1e-30) if detectable else 0.
        neff = float(sum(improvements)**2/np.dot(improvements, improvements)) if improvements else 0.
        coverage = len(improvements)/max(detectable, 1)
        reason = ("noise" if not detectable else "single_line" if len(improvements)<2 or neff<1.15
                  else "local" if local < .10 else "missing" if coverage < .5
                  else "bic" if bic <= 0 else "")
        quality = (math.log1p(100*reduction) + local + coverage + .5*min(1., (neff-1)/3)
                   - .5*(1-coverage) + .5*support[i])
        ranking = 0. if reason else float(quality)
        # X11 charges for both the amplitude and the d-spacing search.
        screened = ranking if independent >= 2 and bic > math.log(len(x)) else 0.
        return Evidence(match, 100*reduction, local, neff, len(improvements), detectable,
                        float(support[i]), bic, ranking, reason, independent, screened)

    values = map_calculations(verify, list(range(len(keys))), block_size=4, memory_bytes=16 << 20)
    return dict(zip(keys, values, strict=True))


def weak_ranking(checks, sensitivity="strict"):
    """Let the user inspect borderline alternatives without changing the fit."""
    relaxed = sensitivity == "sensitive"
    checks = [dict(c, score=c["gain"] if relaxed or not c["reason"] else 0.)
              if c["reason"] in ("", "ambiguous") else c for c in checks]
    stopped = not any(c["score"] for c in checks)
    if stopped:
        notice = "Weak Gain · stopped · no further support in the checked profiles"
    elif relaxed:
        notice = "Weak Gain · sensitive · inspect possible overlaps"
    else:
        notice = "Weak Gain · compare candidates against the residual"
    return dict(mode="weak", checks=checks, notice=notice, stopped=stopped, sensitivity=sensitivity)


def ordered_cards(cards, ranking):
    """The same order drives both display and actions. Preserve untested cards."""
    if not ranking:
        return cards
    if ranking.get("mode") == "weak":
        # Show every supported alternative. Keep Match and the remaining cards
        # in their original order, without mixing baseline and residual Gains.
        checks = sorted((c for c in ranking["checks"] if c["score"] > 0),
                        key=lambda c: -c["score"])
        tested = {c["index"] for c in checks}
        result = []
        for c in checks:
            card = list(cards[c["index"]])
            card[6] = f"{c['gain']:.2f}%"
            result.append(card)
        result.extend([*r[:6], "", r[7]] for i, r in enumerate(cards) if i not in tested)
        return result
    tested = set()
    result = []
    for check in ranking["checks"]:
        i = check["index"]
        tested.add(i)
        card = list(cards[i])
        card[5] = f"{check['match']:.1f}%"
        card[6] = f"{check['gain']:.2f}%" if check["screened_rank"] > 0 else ""
        result.append(card)
    for i, card in enumerate(cards):
        if i not in tested:
            result.append([*card[:5], "", "", card[7]])
    return result


def rerank(state, row, cards, db, revision, matches, gains, measured, *, weak=False, sensitivity="strict", peak_shape="fitted"):
    from xrd_finder.platform.core.action_steps import incremental, reuse_batch
    from .reference_batches import key_for, references
    from xrd_finder.services.reference_batch_reader import REFERENCE_BATCH_SIZE
    from .analysis import arrays, cancelled, instrument, progress, signal_key

    profile = instrument(row)
    x, raw = arrays(row)
    key = row["id"]
    fit = state.get("fits", {}).get(key)
    locked = [(r["source"], r["entry"]) for r in row["metadata"].get("references", [])] if fit else []
    width = float(fit["fwhm"]) if fit else .18
    zero = fit["snapshot"]["fit"].get("zero_shift_deg") if fit else None
    accepted = [np.asarray(p["y"], float) for p in fit["phases"]] if fit else []
    # Use the same measured target in both nested models. Keep negative residuals.
    y = raw - np.asarray(fit["background"]) if fit else np.asarray(measured.corrected)
    positions = {}
    for i, c in enumerate(cards):
        positions.setdefault(tuple(c[:2]), i)
    match = {k:float(matches[k].rstrip("%")) for k in positions if matches.get(k,"").endswith("%")}
    gain = {k:float(gains[k].rstrip("%")) for k in match if gains.get(k)}
    if weak:
        from .weak_gain import candidates, weak_evidence
        # XPFF export can rename a selected CIF before local reindexing.
        # Compare contents for USER cards, since names and formulas can collide.
        from hashlib import sha256
        assets = {r["asset"] for r in row["metadata"]["references"] if r["asset"].endswith(".cif")}
        ids = candidates(match, gain, locked)
        for source, entry in ids:
            if source == "USER" and (source, entry) not in locked:
                checkpoint()
                path = db.cif_path(source, entry)
                if path and path.is_file() and sha256(path.read_bytes()).hexdigest()+".cif" in assets:
                    locked.append((source, entry))
    else:
        ids = pool(match, gain, locked)
    if not ids:
        raise ValueError("No indexed profiles in the measured range.")
    primary = None
    reference_profile = profile
    render_width = width
    if weak and peak_shape in ("primary", "independent", "narrow"):
        from .primary_profile import primary_fit, PrimaryFit
        first = fit["phases"][0]
        if len(accepted)>1 or first.get("sample_broadening",{}).get("profile_model")=="scherrer":
            # Never move a single component away from the zero of a joint fit.
            width = first.get("fwhm",width)
            render_width = width
            primary = PrimaryFit("joint", zero=zero, width=width)
        else:
            progress("Estimating profile from first phase", 0, None)
            primary = primary_fit(x, y, fit["phases"], profile, zero)
            if primary.resolution is not None:
                profile = replace(profile, resolution=primary.resolution)
                zero, width = primary.zero, primary.width
                accepted[0] = primary.curve
                render_width = 0.
    progress("Calculating reference profiles", 0, len(ids))

    def columns(indices, model, floor):
        lines = []
        with references(db, reference_profile, (x[0], x[-1]), revision) as loader:
            for start in range(0, len(indices), REFERENCE_BATCH_SIZE):
                batch = [cards[positions[ids[i]]] for i in indices[start:start+REFERENCE_BATCH_SIZE]]
                loader.prepare_batch(batch, cancelled=cancelled)
                lines.extend(loader(c) for c in batch)
                progress("Calculating reference profiles", len(lines), len(ids))
        if not all(lines):
            raise ValueError("No indexed profiles in the measured range.")
        return [col.copy() for col in render(x, lines, model, floor).T]

    def templates(model, floor):
        grid_key = key_for("xrd.column", revision, model.calculation_payload(), floor, signal_key(x, []))
        bank_key = [grid_key.hex(), ids]
        bank = incremental("xrd.profile_bank", bank_key, lambda:
            np.column_stack(reuse_batch(grid_key, ids, lambda indices: columns(indices,model,floor))), scheduled=True)
        progress("Checking candidate profiles", 0, None)
        inputs = [bank_key, signal_key(x, y), zero, width, locked, [signal_key(p, []) for p in accepted],
                  [match[k] for k in ids]]
        return bank, inputs

    if weak:
        from .weak_gain import independent_widths
        def screen(model, floor, instrument_only):
            bank, inputs = templates(model, floor)
            return incremental("xrd.weak_gain", [inputs,instrument_only], lambda:
                weak_evidence(x, y, bank, ids, model, width, zero=zero, locked=locked, accepted=accepted,
                              effective=floor==0., instrument_only=instrument_only), scheduled=True)
        if peak_shape == "narrow":
            evidence = screen(reference_profile,0.,True)
            evidence = {k:replace(c,shape="instrument") for k,c in evidence.items()}
        else:
            evidence = screen(profile,render_width,False)
            if peak_shape == "independent":
                evidence = independent_widths(evidence,screen(reference_profile,0.,True))
        checks = [dict(index=positions[k], **asdict(evidence[k])) for k in ids]
        ranking = weak_ranking(checks, sensitivity)
        ranking["peak_shape"] = peak_shape
        if primary is not None:
            ranking["primary"] = dict(status=primary.status, groups=primary.groups,
                                      width=width, zero=zero, improvement=primary.improvement,
                                      resolution=asdict(primary.resolution) if primary.resolution else None)
        state.setdefault("profile_ranking", {})[key] = ranking
        return ordered_cards(cards, ranking)

    bank, inputs = templates(profile,render_width)
    evidence = incremental("xrd.profile_evidence", inputs, lambda:
        evaluate(x, y, bank, {k:match[k] for k in ids}, profile, width,
                 zero=zero, locked=locked, accepted=accepted), scheduled=True)
    order = sorted(ids, key=lambda k:(-evidence[k].screened_rank, -evidence[k].match))
    checks = [dict(index=positions[k], **asdict(evidence[k])) for k in order]
    notice = "Experimental profile Match"
    if fit:
        notice = ("Experimental profile Match and Gain" if any(c["screened_rank"] for c in checks)
                  else "No additional phase passed the profile checks.")
    ranking = dict(checks=checks, notice=notice)
    state.setdefault("profile_ranking", {})[key] = ranking
    return ordered_cards(cards, ranking)
