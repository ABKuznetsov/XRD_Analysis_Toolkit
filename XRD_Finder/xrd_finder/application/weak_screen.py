"""Small residual projection for routing cards to full scoring. Never a Gain value."""
import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d
from xrd_finder.platform.core.task_runtime import map_calculations
from .peak_screen import screen
from .ranking import ACTIVE as policy, SIGNATURE
from .profile_search import _noise


def diagnostic_hits(angles, peaks, eligible, tolerance, zero):
    """Check original maxima omitted by the two lists. Require the strongest line too."""
    obs = np.unique(peaks)
    obs = obs[np.isfinite(obs)]
    result = np.zeros(len(angles),np.int8)
    if len(obs)<policy.required or angles.shape[1]<policy.required:
        return result
    radius = tolerance/2
    indices = np.flatnonzero(eligible & (angles[:,policy.required-1]>0))
    lead = angles[indices,0]+zero
    ix = np.searchsorted(obs,lead)
    distance = np.minimum(abs(obs[np.maximum(ix-1,0)]-lead),abs(obs[np.minimum(ix,len(obs)-1)]-lead))
    indices = indices[distance<=radius]
    counts = screen(angles[indices],obs,radius,zero=zero)
    result[indices] = counts[:,1].astype(np.int8)
    return result


D_SHIFTS = np.asarray(policy.d_shifts)
D_SHIFTS.flags.writeable = False


def contrast_table(x,y,fitted,zero):
    from xrd_finder.platform.core.action_steps import incremental
    from .analysis import signal_key
    key = [SIGNATURE,signal_key(x,y),signal_key(fitted["background"],fitted["total"]),float(fitted["fwhm"]),zero]
    return incremental("xrd.residual_contrast",key,lambda:_contrast_table(x,y,fitted,zero))


def _contrast_table(x,y,fitted,zero):
    width = max(.001,float(fitted["fwhm"]))
    bg = np.asarray(fitted["background"])
    total = np.asarray(fitted["total"])
    grid = np.linspace(x[0],x[-1],len(x))
    dx = grid[1]-grid[0]
    blur = min(width/dx,len(x))
    envelope = maximum_filter1d(np.interp(grid,x,total-bg),2*round(1.5*blur)+1)
    sigma = np.interp(grid,x,_noise(x,y-bg))
    residual = np.interp(grid,x,y-total)
    contrast = gaussian_filter1d(residual,.3*blur)-gaussian_filter1d(residual,2*blur)
    signal = np.clip(contrast/np.maximum(np.hypot(sigma,.2*envelope),1e-12),-1.,2.)
    # Quantisation is only for priority, never for the angular acceptance test.
    shifts = D_SHIFTS
    theta = np.sin(np.deg2rad(np.arange(18001)*.005))
    arg = theta[:,None]/(1.+shifts)
    pos = 2*np.rad2deg(np.arcsin(np.minimum(arg,1.)))+zero
    lookup = np.interp(pos,grid,signal,left=0.,right=0.).astype(np.float32)
    lookup[arg>1.] = 0.
    lookup[0] = 0.
    return lookup


def projection(angles, eligible, x, y, fitted, zero, *, vary_d=True):
    """Approximate multiple-line support using one lookup table per spectrum."""
    x,y = np.asarray(x,float), np.asarray(y,float)
    scores = np.zeros(len(angles))
    ids = np.flatnonzero(eligible & (angles[:,policy.required-1]>0))
    if not len(ids) or len(x)<7 or np.any(np.diff(x)<=0):
        return scores
    lookup = contrast_table(x,y,fitted,zero)
    if not vary_d:
        lookup = lookup[:,:1]
    weights = (1./np.sqrt(np.arange(1,angles.shape[1]+1))).astype(np.float32)
    def block(start):
        part = angles[ids[start:start+4096]]
        idx = np.clip(np.rint(part*100).astype(np.int32),0,18000)
        acc = np.zeros((len(part),lookup.shape[1]),np.float32)
        highest = np.zeros_like(acc)
        for k,w in enumerate(weights):
            value = lookup[idx[:,k]]*w
            acc += value
            np.maximum(highest,value,out=highest)
        return (acc*np.sqrt(np.maximum(acc-highest,0.))).max(axis=1)
    scores[ids] = np.concatenate(map_calculations(block,list(range(0,len(ids),4096)),
                                                  block_size=2,memory_bytes=4<<20))
    return scores


def after_fit(angles, main, original, residual, tolerance, row, fitted, budget, limit):
    """Keep the original Match quota. Use at most half as many additional cards."""
    from .peak_screen import shortlist
    zero = float(fitted["snapshot"]["fit"].get("zero_shift_deg") or 0.)
    second = screen(angles,residual,tolerance,zero=zero) if len(residual) else None
    if len(angles)<=2*budget or len(original)<policy.required or len(row["x"])<7:
        return shortlist(main,budget,second,limit=limit)
    passed = main[:,0]>0
    if second is not None:
        passed |= second[:,0]>0
    hits = diagnostic_hits(angles,original,~passed,tolerance,zero)
    priority = projection(angles,passed | (hits>=policy.required),row["x"],row["y"],fitted,zero)
    return shortlist(main,budget,second,limit=limit,priority=priority)


def detailed_support(angles, intensities, x, y, fitted, *, vary_d=True):
    """Rank the full line lists by signed residual support, never by a single spike."""
    x,y = np.asarray(x,float), np.asarray(y,float)
    zero = float(fitted["snapshot"]["fit"].get("zero_shift_deg") or 0.)
    table = contrast_table(x,y,fitted,zero)
    if not vary_d:
        table = table[:,:1]
    idx = np.clip(np.rint(angles*100).astype(np.int32),0,len(table)-1)
    values = table[idx]
    weights = np.sqrt(np.maximum(intensities,0.))
    weights /= np.maximum(np.linalg.norm(weights,axis=1,keepdims=True),1e-12)
    projection = np.einsum("ijk,ij->ik",values,weights)
    best = projection.argmax(axis=1)
    score = projection[np.arange(len(best)),best]
    support = (values[np.arange(len(best)),:,best]>policy.min_contrast) & (weights>policy.min_weight)
    # A cluster of nearby reflections must not count as separate evidence.
    locations = np.sort(np.where(support,angles,np.inf),axis=1)
    last = np.full(len(angles),-np.inf)
    groups = np.zeros(len(angles),int)
    for pos in locations.T:
        good = np.isfinite(pos) & (pos>last+fitted["fwhm"])
        last[good] = pos[good]
        groups += good
    return score, groups, D_SHIFTS[best]


def line_matrix(batches, low, high):
    """Retain the strongest in-range lines, including weak diagnostic reflections."""
    from heapq import nlargest
    angles = np.zeros((len(batches),policy.detailed_lines))
    strengths = np.zeros_like(angles)
    for i,lines in enumerate(batches):
        usable = ((p.intensity,p.two_theta) for p in lines if low<=p.two_theta<=high and p.intensity>0.)
        for k,(v,pos) in enumerate(nlargest(policy.detailed_lines,usable)):
            angles[i,k], strengths[i,k] = pos,v
    return angles,strengths


def profile_order(rows, lines, row, fitted, sparse):
    """Only orders the suggested candidates. Match and Gain keep their own units."""
    x = np.asarray(row["x"],float)
    if len(x)<7 or np.any(np.diff(x)<=0):
        return []
    accepted = {(r["source"].upper(),r["entry"]) for r in row["metadata"]["references"]}
    angles,strengths = line_matrix(lines,x[0],x[-1])
    score,groups,_ = detailed_support(angles,strengths,x,row["y"],fitted)
    return supported_keys(rows,score,groups,accepted,sparse)


def supported_keys(rows,score,groups,accepted,sparse):
    return [tuple(rows[i][:2]) for i in np.argsort(-score,kind="stable")
            if score[i]>0 and groups[i]>=policy.min_groups and tuple(rows[i][:2]) not in sparse
            and (rows[i][0].upper(),rows[i][1]) not in accepted]
