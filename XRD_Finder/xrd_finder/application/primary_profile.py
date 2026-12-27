"""Estimate an effective sample profile from the first accepted phase, for Gain only."""
from dataclasses import dataclass

import numpy as np
from scipy.optimize import least_squares

from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.finder.gain_evidence import estimate_noise_sigma
from xrd_finder.instrument.models import ResolutionProfile
from xrd_finder.instrument.resolution import cristma_tch_profile
from xrd_finder.services.calculated_pattern_service import add_integrated_peak
from .analysis import signal_key


@dataclass(frozen=True)
class PrimaryFit:
    status: str
    groups: int = 0
    zero: float = 0.
    width: float = 0.
    resolution: ResolutionProfile | None = None
    curve: np.ndarray | None = None
    improvement: float = 0.


def _components(angles, radiation):
    waves = radiation.components
    yield angles, 1.
    if radiation.mode == "kalpha_doublet":
        ratio = waves[1].wavelength_angstrom/waves[0].wavelength_angstrom
        arg = np.sin(np.deg2rad(angles/2))*ratio
        yield 2*np.rad2deg(np.arcsin(np.clip(arg, -1., 1.))), waves[1].weight/waves[0].weight


def _resolution(g, left, right, span):
    # Effective, constrained TCH: Gaussian width and Lorentzian endpoints.
    return ResolutionProfile.tch(u=0.,v=0.,w=g*g,x=left,y=(right-left)/span)


def _amplitudes(x, y, angles, intensities, radiation, model, zero):
    # Keep weak reflections tied to the phase. Permit bounded relative intensity
    # changes for well-defined lines to accommodate preferred orientation.
    strongest = np.argsort(-intensities)
    free = strongest[intensities[strongest] >= .02][:96]
    matrix = np.zeros((len(x),len(free)+1),order="F")
    indices = np.full(len(angles),len(free),int)
    indices[free] = np.arange(len(free))
    step = float(np.median(np.diff(x)))
    for centers, weight in _components(angles,radiation):
        for j,center in enumerate(centers):
            if j%64==0:
                checkpoint()
            if 0.<center<180. and intensities[j]>0.:
                width, eta = model._width_and_mixing_at(float(center))
                add_integrated_peak(x,matrix[:,indices[j]],center=center+zero,
                                    fwhm=width,eta=eta,intensity=weight*intensities[j],step=step)
    total = matrix.sum(axis=1)
    scale = max(0., float(total@y)/max(float(total@total),1e-30))
    if scale<=0.:
        return np.zeros_like(y)
    design = matrix[:,:-1]
    normal = design.T@design
    penalty = .02*np.diag(normal) + max(1e-15, .0001*normal.max())
    adjustment = np.linalg.solve(normal+np.diag(penalty),design.T@(y-scale*total))
    return scale*total + design@np.clip(adjustment,-.7*scale,1.5*scale)


def estimate(x, y, positions, intensities, initial, profile, zero):
    """Fit raw unsmoothed peaks with a local intercept and slope per window."""
    x,y,pos,intensity,initial = (np.asarray(a,float) for a in (x,y,positions,intensities,initial))
    if len(x)<32 or len(pos)<3 or len(pos)!=len(intensity) or not np.any(initial>0):
        return PrimaryFit("insufficient")
    if not all(np.isfinite(a).all() for a in (x,y,pos,intensity,initial)) or np.any(np.diff(x)<=0):
        raise ValueError("Invalid measured or reference profile")
    step = float(np.median(np.diff(x)))
    if step>.1 or intensity.max()<=0 or x[0]<0 or x[-1]>=179.:
        return PrimaryFit("range")
    order = np.argsort(pos)
    angles = pos[order]-zero
    strength = intensity[order]/intensity.max()
    visible = (strength>=.01) & (angles>x[0]+.5) & (angles<x[-1]-.5)
    anchors = angles[visible]
    gaps = np.diff(np.r_[-10.,anchors,190.])
    isolated = np.flatnonzero((np.minimum(gaps[1:],gaps[:-1])>.48) & (strength[visible]>=.045))
    isolated = isolated[np.argsort(-strength[visible][isolated])[:16]]
    if len(isolated)<3:
        return PrimaryFit("insufficient",len(isolated))
    anchors = anchors[isolated]
    # The common displacement may have been rejected by the initial indexer.
    # Seed with a bounded correlation, then estimate a single continuous shift.
    shifts = np.linspace(zero-.32,zero+.32,65)
    response = np.interp(anchors[:,None]+shifts,x,y)
    seed = float(shifts[np.argmax(np.maximum(response,0.).sum(axis=0))])
    offsets = np.linspace(-.32,.32,33)
    index = np.searchsorted(x,anchors[:,None]+seed+offsets)
    index = np.clip(index,1,len(x)-1)
    index -= (x[index]-anchors[:,None]-seed-offsets > np.diff(x)[index-1]/2)
    samples = y[index]
    noise = max(float(estimate_noise_sigma(y)),np.ptp(y)*1.e-6)
    heights = samples.max(axis=1)-np.median(samples,axis=1)
    good = (heights>6*noise) & (np.ptp(x[index],axis=1)>0.)
    if sum(good)<3:
        return PrimaryFit("weak",int(sum(good)))
    anchors = anchors[good]
    samples = samples[good]/heights[good,None]
    grid = x[index[good]]
    slopes = grid-grid.mean(axis=1,keepdims=True)
    slopes /= np.linalg.norm(slopes,axis=1,keepdims=True)

    def center(a):
        return a-a.mean(axis=1,keepdims=True)-slopes*(slopes*a).sum(axis=1,keepdims=True)

    target = center(samples)
    span = float(np.sin(np.deg2rad(x[-1]/2)))
    components = tuple(_components(anchors,profile.radiation))

    def error(params):
        checkpoint()
        shift,g,left,right = params
        model = cristma_tch_profile(_resolution(g,left,right,span))
        predicted = np.zeros_like(grid)
        for angles_i, weight in components:
            valid = (angles_i>=0.) & (angles_i<180.)
            w, eta = np.array([model._width_and_mixing_at(float(t)) for t in np.where(valid,angles_i,0.)]).T
            u = ((grid-angles_i[:,None]-shift)/w[:,None])**2
            predicted += valid[:,None]*weight*((1-eta[:,None])*np.sqrt(4*np.log(2)/np.pi)*np.exp(-4*np.log(2)*u)
                                 +eta[:,None]*2/np.pi/(1+4*u))/w[:,None]
        shape = center(predicted)
        scale = np.maximum(0.,(shape*target).sum(axis=1)/np.maximum((shape*shape).sum(axis=1),1.e-15))
        return (target-scale[:,None]*shape).ravel()

    fit = least_squares(error,[seed,.09,.03,.03],bounds=([seed-.14,.015,0.,0.],
                        [seed+.14,.45,.4,.4]),loss="soft_l1",f_scale=.04,max_nfev=32)
    reliable = np.sqrt(np.mean(fit.fun.reshape(target.shape)**2,axis=1))<.12
    count = int(reliable.sum())
    if count<3 or not fit.success:
        return PrimaryFit("unstable",count)
    shift,g,left,right = map(float,fit.x)
    resolution = _resolution(g,left,right,span)
    model = cristma_tch_profile(resolution)
    width = model.fwhm_deg_at(float(np.median(anchors[reliable])))
    if width<1.6*step or min(left,right)<0. or (right-left)/span < -left:
        return PrimaryFit("range",count)
    curve = _amplitudes(x,y,angles,strength,profile.radiation,model,shift)
    old = y-initial*max(0.,float(initial@y)/max(float(initial@initial),1.e-30))
    diff = y-curve
    improvement = 1-float(diff@diff)/max(float(old@old),1.e-30)
    if improvement<=.01:
        return PrimaryFit("unchanged",count)
    return PrimaryFit("applied",count,shift,width,resolution,curve,improvement)


def primary_fit(x, y, phases, profile, zero):
    first = phases[0]
    target = np.asarray(y,float).copy()
    for other in phases[1:]:
        target -= np.asarray(other["y"],float)
    inputs = [signal_key(x,target),signal_key(first["positions"],first["intensities"]),
              signal_key(first["y"],[]),profile.calculation_payload(),zero]
    return incremental("xrd.primary_profile",inputs,lambda:
        estimate(x,target,first["positions"],first["intensities"],first["y"],profile,zero))
