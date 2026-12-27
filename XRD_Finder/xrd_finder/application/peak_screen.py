"""Common first pass for Match and residual Gain, prior to expensive scoring."""
import math
from .ranking import ACTIVE as policy, SIGNATURE
import numpy as np
from xrd_finder.platform.core.task_runtime import map_calculations


def plan(count, limit):
    # A strong-line list truncated to three discarded weak phases even in
    # small databases. Vary the shortlist, never discard available probes.
    probes = policy.probes
    budget = min(count, max(2*limit, min(policy.budget_max, math.ceil(math.sqrt(count))), policy.budget_min))
    return probes, budget


def anchors(records, probes, count=100000):
    # Height and area both contribute. Keep a second route for broad peaks.
    probes = min(policy.anchor_limit, max(probes, math.ceil(3000/math.sqrt(max(1,count)))))
    height = sorted(records,key=lambda p:-p.height)[:probes]
    area = sorted(records,key=lambda p:-p.area)[:probes]
    return sorted(set(float(r.two_theta) for r in height+area))


def residual_anchors(row, fitted):
    """Retain measured detail lost to a broadened or overlapping first phase."""
    if not fitted:
        return []
    from .analysis import observed
    residual = np.asarray(row["y"])-np.asarray(fitted["total"])
    scan = dict(row,y=residual,metadata=dict(row["metadata"],processed=True,corrected=True))
    return anchors(observed(scan).records,policy.anchor_limit)


def strongest(peaks, count=policy.probes):
    out = np.zeros(count)
    selected = []
    for peak in sorted(peaks,key=lambda p:-p.intensity):
        if peak.intensity>0 and all(abs(peak.two_theta-v)>.01 for v in selected):
            selected.append(peak.two_theta)
            if len(selected)==count:
                break
    out[:len(selected)] = selected
    return out


def screen_spacings(loader, rows, row, fitted, positions, tolerance, limit, cancelled):
    """Keep projected reference lines independent of the current Fit and residual."""
    from xrd_finder.platform.core.action_steps import incremental
    from .reference_batches import identity

    probes, _ = plan(len(rows), limit)
    # References.namespace covers the database revision, instrument and angular range.
    # Positions, zero shift and tolerance affect screening, never the projected lines.
    inputs = [SIGNATURE, loader.namespace.hex(), probes, [identity(card) for card in rows]]
    grid = incremental("xrd.d_probes", inputs, lambda: np.array(
        [strongest(lines, probes) for lines in loader.read(rows, cancelled)]), scheduled=True)
    scores = screen(grid, positions, tolerance)
    rest = residual_anchors(row, fitted)
    second = (screen(grid, rest, tolerance, zero=fitted["snapshot"]["fit"].get("zero_shift_deg", 0.))
              if rest else None)
    indices = shortlist(scores, len(rows), second, limit=limit)
    info = dict(total=len(grid), available=int(np.count_nonzero(grid[:, 0])), probes=probes,
                passing=int(np.count_nonzero(scores[:, 0])), detailed=len(indices))
    return indices, info


def screen(angles, observed, tolerance, *, zero=0.):
    """Match distinct maxima in order. Never require more lines than exist.

    Earliest feasible partner maximizes cardinality for equal tolerance
    intervals. In particular a cluster cannot reuse one measured maximum.
    """
    obs = np.unique(np.asarray(observed,float))
    obs = obs[np.isfinite(obs)]
    if not len(obs):
        return np.zeros((len(angles),3))
    def block(start):
        original = angles[start:start+4096]
        lines = np.sort(np.where(original>0,original+zero,np.inf),axis=1)
        available = np.minimum(np.isfinite(lines).sum(axis=1),len(obs))
        required = np.minimum(policy.required,available)
        hits = np.zeros(len(lines),int)
        next_index = np.zeros(len(lines),int)
        support = np.zeros(len(lines))
        for line in lines.T:
            index = np.maximum(next_index,np.searchsorted(obs,np.nextafter(line-tolerance,-np.inf)))
            distance = np.abs(obs[np.minimum(index,len(obs)-1)]-line)
            good = (index<len(obs)) & (distance<=tolerance)
            hits += good
            next_index = np.where(good,index+1,next_index)
            support += np.where(good,1.-.5*(distance/tolerance)**2,0.)
        score = np.where((required>0)&(hits>=required), support/np.sqrt(np.maximum(available,1)),0.)
        return np.column_stack((score,hits,required))
    if not len(angles):
        return np.empty((0,3))
    return np.vstack(map_calculations(block,list(range(0,len(angles),4096)),block_size=2,memory_bytes=4<<20))


def shortlist(scores, budget, residual=None, *, limit=0, priority=None):
    """Keep a route for additional phases, including sparse reference cards."""
    if len(scores)<=limit:
        # All entries already fit on screen. Compute their exact scores, even
        # for explicit chemical searches with no convincing positional hit.
        return np.flatnonzero(scores[:,2]>0).tolist()
    def best(values,n):
        valid = np.flatnonzero(values>0)
        if len(valid)>n>0:
            cutoff = np.partition(values[valid],-n)[-n]
            valid = valid[values[valid]>=cutoff]
        return valid[np.argsort(-values[valid],kind="stable")[:n]].tolist()
    rare = best(np.where(scores[:,2]<policy.required,scores[:,0],0.), max(1,budget//policy.sparse_divisor))
    extra = [] if residual is None else best(residual[:,0],budget//policy.residual_divisor)
    projected = [] if priority is None else best(priority,budget//policy.profile_divisor)
    # A previous Match already offered the strongest phases. Keep a positional
    # route for residual peaks and a separate one for weak profile support.
    # Fall back to the full positional quotas if there is no profile evidence.
    main = best(scores[:,0],budget-len(projected))
    extra = extra[:budget//policy.residual_divisor-len(projected)//policy.residual_divisor]
    return list(dict.fromkeys(main+extra+projected+rare))


def label_sparse(rows, sparse):
    # Reserve room for direct peak evidence when the regular score is undefined.
    # No fabricated Match/Gain percentages enter the scientific tables.
    limited = [r for r in rows if tuple(r[:2]) in sparse]
    # Report the count of independent hits, not a percent extrapolated
    # from one or two observations.
    for r in limited:
        hits = sparse[tuple(r[:2])]
        r[5] = "1 peak" if hits==1 else "2 peaks"
        if hits<2:
            r[6] = ""
    return limited


def keep_rows(rows, limit, sparse, *, priority=()):
    limited = label_sparse(rows, sparse)
    regular = [r for r in rows if tuple(r[:2]) not in sparse]
    if not regular:
        return limited[:limit]
    count = min(len(limited), max(0,limit-1), max(1,limit//policy.sparse_divisor))
    extras = sorted((r for r in regular if r[6] and float(r[6].rstrip("%"))>0),
                    key=lambda r:-float(r[6].rstrip("%")))[:(limit-count)//(policy.profile_per_gain+1)]
    if priority:
        # Keep the existing Gain allocation. Fill the other slots with candidates
        # supported at several independent positions, then the original Match.
        capacity = limit-count
        indexed = {tuple(r[:2]):r for r in regular}
        chosen = {}
        for j,key in enumerate(priority[:capacity-len(extras)]):
            if key in indexed:
                chosen[key] = indexed[key]
            if (j+1)%policy.profile_per_gain==0 and j//policy.profile_per_gain<len(extras):
                card = extras[j//policy.profile_per_gain]
                chosen[tuple(card[:2])] = card
        for card in extras+regular:
            if len(chosen)>=capacity:
                break
            chosen[tuple(card[:2])] = card
        return (list(chosen.values())+limited)[:limit]
    keys = {(r[0],r[1]) for r in extras}
    selected = [r for r in regular if (r[0],r[1]) not in keys][:limit-count-len(extras)]
    keys.update((r[0],r[1]) for r in selected)
    result = [r for r in regular if (r[0],r[1]) in keys]
    return (result+limited)[:limit]


def cif_candidates(db, options, row, records, wave, tolerance, fitted, revision):
    """The CIF cache stores its ten strongest lines in the 5–60° Cu window."""
    import json
    from xrd_finder.services.cache_json import unpack_json
    from xrd_finder.services.calculated_pattern_service import CU_KA1_WAVELENGTH
    from xrd_finder.platform.cancellation import checkpoint
    from xrd_finder.platform.core.action_steps import incremental
    low,high = min(row["x"]),max(row["x"])
    quality = {}
    unexplained = residual_anchors(row,fitted)
    limit = options["limit"]

    def choose(cards):
        keys, rows = [],[]
        sparse = {}
        for key, raw in cards:
            if len(keys)%512==0:
                checkpoint()
            keys.append(key)
            angles = []
            for angle,_ in json.loads(unpack_json(raw) or "[]"):
                arg = wave/CU_KA1_WAVELENGTH * math.sin(math.radians(angle/2))
                if not 0.<arg<=1.:
                    continue
                pos = math.degrees(2*math.asin(arg))
                if low<=pos<=high and all(abs(pos-v)>.01 for v in angles):
                    angles.append(pos)
                    if len(angles)==policy.probes:
                        break
            if len(angles) < policy.required:
                sparse[key] = angles
            rows.append(angles)
        # The cached Cu leaders may all have fallen outside this scan. Only
        # complete cards lacking enough probes, after the chemistry filters.
        if sparse:
            for key, d in db.card_spacings(cards.connection, list(sparse), wave, low, high):
                angles = sparse[key]
                if len(angles) < policy.probes:
                    pos = math.degrees(2*math.asin(min(1., wave/(2*d))))
                    if all(abs(pos-v)>.01 for v in angles):
                        angles.append(pos)
        for angles in rows:
            angles.extend([0.]*(policy.probes-len(angles)))
        probes,budget = plan(len(keys),limit)
        observed = anchors(records,probes,len(keys))
        grid = np.asarray(rows,float).reshape(-1,policy.probes)[:,:probes]
        scores = screen(grid,observed,tolerance)
        if fitted:
            from .weak_screen import after_fit
            chosen = after_fit(grid,scores,anchors(records,policy.anchor_limit),unexplained,tolerance,row,fitted,budget,limit)
        else:
            chosen = shortlist(scores,budget,limit=limit)
        quality.update(total=len(keys),available=sum(bool(r[0]) for r in rows),probes=probes,
                       passing=int(np.count_nonzero(scores[:,0])),detailed=len(chosen))
        return [keys[i] for i in chosen]

    def select():
        entries = db.search(**dict(options,limit=2000,peak_selector=choose))
        quality["detailed"] = len(entries)
        return entries,quality
    from .analysis import signal_key
    identity = [SIGNATURE,"cu-probes-v2",revision,{k:v for k,v in options.items() if k!="cancelled"},wave,low,high,tolerance,
                [(r.two_theta,r.height,r.area) for r in records],
                [unexplained,fitted["snapshot"]["fit"].get("zero_shift_deg"),fitted["fwhm"],
                 signal_key(row["x"],row["y"]),signal_key(fitted["background"],fitted["total"])] if fitted else None]
    return incremental("xrd.cif_screen",identity,select,scheduled=True)
