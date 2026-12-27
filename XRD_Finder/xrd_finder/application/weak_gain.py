"""Experimental residual-template search for additional phases with weak maxima."""
from dataclasses import dataclass, replace

import numpy as np
from scipy.optimize import nnls
from scipy.ndimage import gaussian_filter1d, maximum_filter1d

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.task_runtime import map_calculations
from .profile_search import _noise, _normalize, _windows, pool


@dataclass(frozen=True)
class WeakEvidence:
    gain: float = 0.
    z: float = 0.
    remainder: float = 0.
    second: float = 0.
    groups: int = 0
    coverage: float = 0.
    local: float = 0.
    strain: float = 0.
    contrast: float = 0.
    floor: float = 4.
    score: float = 0.
    reason: str = ""
    shape: str = "shared"


def candidates(match, gain, locked, limit=96):
    keep = pool(match, gain, locked)
    return list(dict.fromkeys(keep + sorted(match, key=match.get, reverse=True)))[:limit]


def _project(x, bank, residual, weights, zero):
    # Interpolate the same seven d-spacing hypotheses across every reference.
    theta = np.sin(np.deg2rad((x-zero)/2))
    aligned = np.zeros_like(bank, dtype=float)
    z = np.full(bank.shape[1], -np.inf)
    strains = np.zeros(bank.shape[1])
    for delta in (0., -.0015, .0015, -.003, .003, -.005, .005):
        checkpoint()
        arg = theta*(1.+delta)
        angle = 2*np.rad2deg(np.arcsin(np.clip(arg, -1., 1.)))
        right = np.clip(np.searchsorted(x, angle), 1, len(x)-1)
        left = right-1
        ratio = (angle-x[left])/(x[right]-x[left])
        projected = (1-ratio[:,None])*bank[left] + ratio[:,None]*bank[right]
        projected[(np.abs(arg)>1.) | (angle<x[0]) | (angle>x[-1])] = 0.
        weighted = projected*weights[:,None]
        norm = np.linalg.norm(weighted,axis=0)
        statistic = np.divide(residual @ weighted, norm, out=np.zeros_like(norm), where=norm>0)
        improve = statistic > z
        aligned[:, improve] = projected[:, improve]
        z[improve], strains[improve] = statistic[improve], delta
    return aligned, z, strains


def contrast_threshold(values):
    """Raise the floor when fit errors support many unrelated templates."""
    if len(values) < 24:
        return 4.
    values = np.asarray(values, float)
    middle = np.median(values)
    spread = 1.4826*np.median(np.abs(values-middle))
    return max(4., float(middle + 4.*spread))


def independent_widths(shared, instrument):
    """Compare two shapes on one residual, keeping one test per phase.

    Calibrate the contrast floor on the best contrast of each candidate
    to account for trying a second line shape. Keep all other safeguards.
    """
    alternatives = {k:(v, replace(instrument[k], shape="instrument")) for k,v in shared.items()}
    floor = contrast_threshold([max(a.contrast,b.contrast) for a,b in alternatives.values()
                                if a.reason!="fixed"])
    def checked(c):
        reason = c.reason
        if reason in ("", "ambiguous"):
            reason = "ambiguous" if c.contrast<floor else ""
        return replace(c, floor=floor, reason=reason, score=0. if reason else c.gain)
    return {k:max(map(checked,pair),key=lambda c:(c.score>0,c.reason=="ambiguous",c.gain))
            for k,pair in alternatives.items()}


def weak_evidence(x, y, bank, ids, profile, width, *, zero, accepted, locked, effective=False, instrument_only=False):
    """Refit amplitudes at common zero. Keep both signs in all template projections."""
    x,y,bank = (np.asarray(a,float) for a in (x,y,bank))
    if (zero is None or not len(accepted) or len(x)<7 or np.any(np.diff(x)<=0)
            or bank.shape!=(len(x),len(ids)) or y.shape!=x.shape or width<=0):
        raise ValueError("Weak Gain requires a calibrated fit and measured pattern.")
    fixed = np.column_stack(accepted)
    if not all(np.isfinite(a).all() for a in (x,y,bank,fixed)):
        raise ValueError("Invalid diffraction pattern")
    sigma = _noise(x,y)
    dx = np.diff(x)
    integration = np.sqrt(np.r_[dx[0], dx[1:]+dx[:-1], dx[-1]]/(2*np.median(dx)))
    init = nnls(fixed*(integration/sigma)[:,None],y*integration/sigma)[0]
    prediction = fixed @ init
    # Discount uncertain shoulders of strong fitted reflections. Use the same
    # weights and the same grid in both nested hypotheses for every candidate.
    radius = max(1, round(1.5*width/np.median(dx)))
    envelope = maximum_filter1d(prediction,size=2*min(radius,len(x))+1,mode="nearest")
    uncertainty = np.hypot(sigma,.2*envelope)
    weights = integration/uncertainty
    base = _normalize(fixed*weights[:,None])
    target = y*weights
    residual = target-base @ nnls(base,target)[0]
    rss = float(residual@residual)
    aligned, z, strain = _project(x, bank, residual, weights, zero)
    normalized = _normalize(aligned*weights[:,None])

    # A smooth positive background can support many unrelated templates.
    # Require narrow structure too. Smooth on an angular grid, even for
    # nonuniform scans. This diagnostic never changes the error used for Gain.
    grid = np.linspace(x[0], x[-1], len(x))
    blur = 2*width/(grid[1]-grid[0])
    trend = gaussian_filter1d(np.interp(grid, x, residual), min(blur, len(x)), mode="nearest")
    contrast = (residual - np.interp(x, grid, trend)) @ normalized

    floor = contrast_threshold([v for k,v in zip(ids, contrast) if k not in locked])

    # Match the TCH scaling used by the template backend. Each phase has
    # its own reference angle, estimated here from its unshifted maximum.
    if profile.resolution.model == "tch":
        from xrd_finder.instrument.resolution import cristma_tch_profile
        model = cristma_tch_profile(profile.resolution)
        angles = np.clip(x-zero, 0., 179.999)
        widths = np.array([model.fwhm_deg_at(float(a)) for a in angles])
        anchor = None if effective else np.array([model.fwhm_deg_at(float(a)) for a in x[bank.argmax(axis=0)]])
    else:
        widths = (profile.resolution.constant_fwhm_deg if instrument_only else
                  max(width, profile.resolution.constant_fwhm_deg))
        anchor = None

    def verify(j):
        if ids[j] in locked:
            return WeakEvidence(reason="fixed")
        stats = dict(z=float(z[j]), strain=float(strain[j]), contrast=float(contrast[j]), floor=floor)
        if z[j]<2 or rss<1e-14:
            return WeakEvidence(**stats, reason="projection")
        column = normalized[:,j]
        design = np.column_stack((base,column))
        scale = nnls(design,target)[0]
        after = target-design @ scale
        gain = max(0.,100.*(1.-float(after@after)/rss))
        if gain<=1e-12 or scale[-1]<=0.:
            return WeakEvidence(**stats, reason="no_gain")
        groups = []
        old = new = 0.
        local_width = widths if anchor is None else widths*max(1., width/anchor[j])
        for b in _windows(x, aligned[:,j], local_width, profile.radiation):
            vector = column[b]
            norm = np.linalg.norm(vector)
            if norm<1e-9:
                continue
            projection = float(residual[b] @ vector)/norm
            groups.append((projection,norm))
            old += float(residual[b] @ residual[b])
            new += float(after[b] @ after[b])
        if len(groups)<2:
            return WeakEvidence(**stats, gain=gain, reason="single")
        # Remove the strongest positive contribution. A large single accidental
        # coincidence cannot by itself pass this second projection.
        peaks, norms = np.array(groups).T
        keep = np.ones(len(groups),bool)
        keep[np.argmax(peaks*norms)] = False
        remainder = (peaks[keep] @ norms[keep])/max(np.linalg.norm(norms[keep]),1e-15)
        second = np.partition(peaks,-2)[-2]
        supported = peaks>=2.5
        coverage = float(norms[supported].sum()/max(norms.sum(),1e-15))
        local = 1-new/max(old,1e-15)
        reason = ("projection" if z[j]<6 else "second" if second<3 else "remainder" if remainder<4
                  else "coverage" if coverage<.25 else "local" if local<=0
                  else "contrast" if contrast[j]<4 else "ambiguous" if contrast[j]<floor else "")
        return WeakEvidence(**stats, gain=gain, remainder=float(remainder), second=float(second),
                            groups=int(supported.sum()), coverage=coverage, local=local,
                            score=gain if not reason else 0., reason=reason)

    checks = map_calculations(verify,list(range(len(ids))),block_size=8,memory_bytes=16<<20)
    return dict(zip(ids,checks,strict=True))
