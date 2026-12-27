"""Read-only PDF-2 source, compact local line index and batched peak screening."""
import mmap
import os
import re
from tempfile import NamedTemporaryFile

import numpy as np
from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.platform.core.action_steps import incremental
from xrd_finder.platform.core.task_runtime import map_calculations
from .analysis import progress
from .ranking import ACTIVE as policy, SIGNATURE

# Store the same numeric lines as the card reader. HKL and metadata stay in the source.
LINE = np.dtype([("code","<u4"),("intensity","<f4"),("d","<f8")])
TAG = re.compile(rb"[A-Za-z](\d{6})[A-Za-z]G")


def build_index(db, signature):
    from .powder import fingerprint
    root = db.index_root
    root.mkdir(exist_ok=True, parents=True)
    path = root/f"lines-v1-{signature}.bin"
    if path.is_file() and path.stat().st_size % LINE.itemsize == 0:
        return path
    progress("Indexing powder lines",0,db.pdf2_path.stat().st_size)
    with NamedTemporaryFile(dir=root,delete=False) as out:
        try:
            seen = set()
            offsets = np.zeros(1000000,dtype=np.int64)
            buffer = []
            with db.pdf2_path.open("rb") as source, mmap.mmap(source.fileno(),0,access=mmap.ACCESS_READ) as data:
                matches = TAG.finditer(data)
                current = next(matches,None)
                while current:
                    following = next(matches,None)
                    start = current.start()
                    stop = min(start+42000, following.start() if following else len(data))
                    if following and following.group()==current.group():
                        stop = start+42000
                    code = int(current.group(1))
                    if code not in seen:
                        seen.add(code)
                        offsets[code] = start+1
                        tag = current.group()[:-1].decode("ascii")
                        chunk = data[start:stop].decode("latin1")
                        buffer.extend((code,p.intensity,p.d_spacing)
                                      for p in db._parse_diffraction_peaks(chunk,tag,limit=None))
                        if len(buffer)>=65536:
                            np.asarray(buffer,dtype=LINE).tofile(out)
                            buffer.clear()
                        if len(seen)%256==0:
                            progress("Indexing powder lines",start,len(data))
                    current = following
            if buffer:
                np.asarray(buffer,dtype=LINE).tofile(out)
            out.close()
            checkpoint()
            if fingerprint(db.root)!=signature:
                raise ValueError("PDF-2 source changed while indexing.")
            from xrd_finder.platform.component_store import atomic
            atomic(path.with_suffix(".offsets"),offsets.tobytes())
            os.replace(out.name,path)
        finally:
            out.close()
            if os.path.exists(out.name):
                os.unlink(out.name)
    return path


def ranges(data):
    codes = data["code"]
    start = np.r_[0,np.flatnonzero(codes[1:]!=codes[:-1])+1]
    result = np.zeros((1000000,2),dtype=np.int64)
    result[codes[start],0] = start
    result[codes[start],1] = np.r_[start[1:],len(data)]
    return result


def _line_indices(positions):
    """Gather a batch of cards, preserving source order for ties."""
    sizes = positions[:,1]-positions[:,0]
    groups = np.repeat(np.arange(len(sizes)),sizes)
    offsets = np.cumsum(sizes)-sizes
    return groups, np.arange(len(groups)) + (positions[:,0]-offsets)[groups]


def strongest_angles(data, bounds, wave, low, high):
    """Pick in-range strengths before restricting the number of probe lines."""
    low, high = max(low,5.),min(high,120.)
    def chunk(offset):
        positions = bounds[offset:offset+1024]
        result = np.zeros((len(positions),policy.probes))
        if high<=low:
            return result
        groups, indices = _line_indices(positions)
        d = data["d"][indices]
        valid = (d>=wave/(2*np.sin(np.deg2rad(high/2)))) & (d<=wave/(2*np.sin(np.deg2rad(low/2))))
        indices,groups = indices[valid],groups[valid]
        order = np.lexsort((-data["intensity"][indices],groups))
        groups = groups[order]
        values = np.rad2deg(2.*np.arcsin(wave/(2*data["d"][indices[order]])))
        n = np.bincount(groups,minlength=len(positions))
        start = np.cumsum(n)-n
        rank = np.arange(len(groups))-start[groups]
        take = rank<policy.probes
        result[groups[take],rank[take]] = values[take]
        sorted_values = np.sort(result,axis=1)
        close = (np.diff(sorted_values,axis=1)<=.01)&(sorted_values[:,:-1]>0.)
        for j in np.flatnonzero(close.any(axis=1)):
            picked = []
            for angle in values[start[j]:start[j]+n[j]]:
                if all(abs(angle-v)>.01 for v in picked):
                    picked.append(angle)
                    if len(picked)==policy.probes:
                        break
            result[j] = 0.
            result[j,:len(picked)] = picked
        return result
    # Keep only this compact, scan-specific projection in the Core session.
    return np.vstack(map_calculations(chunk,list(range(0,len(bounds),1024)),block_size=8,memory_bytes=4<<20))


def _details(db, selected):
    from contextlib import closing
    selected = list(selected)
    details = {}
    with closing(db._connect()) as conn:
        for i in range(0,len(selected),400):
            batch = selected[i:i+400]
            sql = 'select entry_id,formula,name,chemical_name from pdf2_entries where summary_path=? and entry_id in ('+','.join('?'*len(batch))+')'
            for entry,formula,name,chemical in conn.execute(sql,[str(db.summary_path),*batch]):
                details[entry] = ["PDF2",entry,formula,name or chemical or "","","","",""]
    return [details[k] for k in selected if k in details]


def _manual_scores(data, bounds, query):
    """Weighted one-to-one coverage over all indexed d lines, including weak ones."""
    from xrd_finder.services.selected_peak_search import _d_windows, match_selected_peaks
    angles = np.asarray(query.selected_two_theta) - query.zero_shift_deg
    weights = np.ones(len(angles)) if query.selected_intensities is None else np.asarray(query.selected_intensities)
    total_weight = sum(query.selected_intensities) if query.selected_intensities else len(angles)
    # d decreases with increasing angle. Negating gives two ascending arrays.
    lower, upper = -np.asarray(_d_windows(query)).T

    def chunk(offset):
        checkpoint()
        positions = bounds[offset:offset+1024]
        groups, indices = _line_indices(positions)
        d = data["d"][indices]
        first = np.searchsorted(lower, -d)
        stop = np.searchsorted(upper, -d, side="right")
        valid = ((first < stop) & (d >= query.wavelength/2) & np.isfinite(d)
                 & (data["intensity"][indices] > 0))
        # Independent windows need only the nearest reference per (card, peak).
        pair, inverse = np.unique(groups[valid]*len(angles)+first[valid], return_inverse=True)
        card, peak = divmod(pair, len(angles))
        distance = np.full(len(pair), np.inf)
        projected = np.degrees(2*np.arcsin(query.wavelength/(2*d[valid])))
        np.minimum.at(distance, inverse, np.abs(angles[first[valid]]-projected))
        count = np.bincount(card, minlength=len(positions))
        coverage = 100*np.bincount(card, weights=weights[peak], minlength=len(positions))/total_weight
        error = np.bincount(card, weights=distance, minlength=len(positions))/np.maximum(count,1)
        # A shared reference must be assigned only once. Route those cards
        # through the very same weighted solver as the selected-CIF search.
        for n, i in enumerate(np.unique(groups[valid & (stop-first > 1)])):
            if n % 64 == 0:
                checkpoint()
            raw = data[slice(*positions[i])]
            match = match_selected_peaks(query, raw["d"][raw["intensity"]>0])
            coverage[i], count[i], error[i] = match.coverage_percent, match.matched_count, match.mean_angle_error_deg
        return np.column_stack((coverage, count, error))

    return np.vstack(map_calculations(chunk, list(range(0,len(bounds),1024)), block_size=8, memory_bytes=4<<20))


def search_index(db, signature, row, state, params, records, required, excluded):
    from types import SimpleNamespace
    from . import library
    from .analysis import instrument, signal_key
    from .peak_screen import plan, screen, shortlist
    from .reference_batches import key_for
    from xrd_finder.services.auto_search_ranker import _pdf2_reference_peaks
    wave = instrument(row).radiation.components[0].wavelength_angstrom
    tolerance = float(params.get("tolerance",.35))
    manual = library.marked_query(row, "", wave, tolerance) if row["metadata"].get("peak_list") else None
    low,high = min(row["x"]),max(row["x"])
    fitted = state.get("fits",{}).get(row["id"])
    query = [signature,params["query"],required,excluded]
    def identifiers():
        ids = db.search(params["query"],required,excluded,limit=2147483647,
                        cancelled=library.cancelled,ids_only=True)
        return np.asarray(ids,dtype="S12")
    ids = incremental("xrd.pdf_ids",query,identifiers)
    probes,budget = plan(len(ids),params["limit"])
    if not len(ids):
        return [],{}
    path = build_index(db,signature)
    if not path.stat().st_size:
        return [],{}
    data = np.memmap(path,mode="r",dtype=LINE)
    def card_ranges():
        codes = np.fromiter((int(i[3:6])*10000+int(i[7:]) if len(i)==11 else 0 for i in ids),int,count=len(ids))
        return ranges(data)[codes]

    if manual is not None:
        from .peak_screen import label_sparse
        def match_manual():
            bounds = card_ranges()
            progress("Matching selected peaks", 0, len(ids))
            coverage, hits, error = _manual_scores(data, bounds, manual).T
            valid = np.flatnonzero(hits)
            order = np.lexsort((ids[valid], error[valid], -hits[valid], -coverage[valid]))
            selected = {ids[i].decode():(int(hits[i]),coverage[i]) for i in valid[order[:params["limit"]]]}
            rows = _details(db, selected)
            sparse = {}
            for card in rows:
                count, score = selected[card[1]]
                if count < policy.required:
                    sparse[tuple(card[:2])] = count
                else:
                    card[5] = f"{score:.1f}%"
            label_sparse(rows,sparse)
            return rows,dict(total=len(ids),available=int(np.count_nonzero(bounds[:,1]-bounds[:,0])),
                             probes=len(manual.selected_two_theta),passing=len(valid),detailed=len(rows))
        key = [query,wave,tolerance,manual.selected_two_theta,manual.selected_intensities,params["limit"]]
        return incremental("xrd.pdf_marked",key,match_manual,scheduled=True)

    key = [SIGNATURE,query,wave,low,high]
    def project():
        bounds = card_ranges()
        progress("Selecting strong lines",0,len(ids))
        return bounds,strongest_angles(data,bounds,wave,low,high)
    bounds,angles = incremental("xrd.pdf_lines",key,project,scheduled=True)
    angles = angles[:,:probes]
    from .peak_screen import anchors, residual_anchors
    observed = anchors(records,probes,len(ids))
    progress("Screening peak positions",0,len(ids))
    screening = [key,observed,tolerance,probes]
    scores = incremental("xrd.pdf_screen",screening,lambda:screen(angles,observed,tolerance),scheduled=True)
    if fitted:
        from .weak_screen import after_fit
        unexplained = residual_anchors(row,fitted)
        original = anchors(records,policy.anchor_limit)
        dependencies = [screening,original,unexplained,params["limit"],fitted["fwhm"],
                        fitted["snapshot"]["fit"].get("zero_shift_deg"),
                        signal_key(row["x"],row["y"]),signal_key(fitted["background"],fitted["total"])]
        chosen = incremental("xrd.pdf_residual",dependencies,
            lambda:after_fit(angles,scores,original,unexplained,tolerance,row,fitted,budget,params["limit"]),
            scheduled=True)
    else:
        chosen = shortlist(scores,budget,limit=params["limit"])
    selected = {ids[i].decode():i for i in chosen}
    info = dict(total=len(ids),available=int(np.count_nonzero(bounds[:,1]-bounds[:,0])),
                probes=probes,passing=int(np.count_nonzero(scores[:,0])),detailed=len(chosen))
    rows = _details(db, selected)
    loaded = {}
    def load(card):
        entry = card[1]
        if entry not in loaded:
            start,end = bounds[selected[entry]]
            raw = data[start:end]
            loaded[entry] = _pdf2_reference_peaks((SimpleNamespace(d_spacing=d,intensity=v)
                                for d,v in zip(raw["d"],raw["intensity"])),wave)
        return loaded[entry]
    sparse = {("PDF2",k):int(scores[i,1]) for k,i in selected.items()
              if 0<scores[i,2]<policy.required and scores[i,0]>0}
    if not rows:
        return [],info
    signature_key = key_for(signature, signal_key(row["x"],row["y"]), instrument(row).calculation_payload(),
                            bool(row["metadata"].get("processed")), bool(row["metadata"].get("corrected")), observed)
    _, shown = library.search_scores(row, rows, records, wave, load, signature_key, fitted,
                                     params["limit"], tolerance, powder_sparse=sparse)
    return shown, info
