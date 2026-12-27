"""Explicit cancellable reference preparation, separate from numeric ranking."""
from concurrent.futures import CancelledError
from contextlib import closing
import math
from pathlib import Path
from xrd_finder.services.source_registry import is_structure_source
from xrd_finder.services.local_phase_cache import LocalPhaseCache, DERIVED_CACHE_VERSION, REINDEXABLE_CACHE_VERSIONS
from xrd_finder.services.calculated_pattern_service import CU_KA1_WAVELENGTH


def crop_to_prepared_reference_range(observed, *, wavelength):
    """Use only the sampled scan inside the standard prepared library d range.

    Use the active wavelength, since even a rounded Cu wavelength moves the
    nominal 120-degree boundary. Wider measurements do not expand the library:
    observations and references use the same intersection. No overlap, or fewer
    than two retained samples, means no usable profile. Never modify the input.
    """
    import numpy as np
    values = np.asarray(observed, dtype=float)
    if values.ndim != 2 or values.shape[1] < 2:
        return values
    if len(values) < 2:
        return values[:0]
    wavelength = float(wavelength)
    if not math.isfinite(wavelength) or wavelength <= 0.:
        return values
    d_min, d_max = LocalPhaseCache._requested_d_range(CU_KA1_WAVELENGTH)
    if wavelength >= 2.*d_max:
        return values[:0]
    low = math.degrees(2.*math.asin(wavelength/(2.*d_max)))
    high = (math.degrees(2.*math.asin(wavelength/(2.*d_min)))
            if wavelength < 2.*d_min else 180.)
    x = values[:,0]
    finite = np.isfinite(x)
    if np.count_nonzero(finite) < 2:
        return values[:0]
    keep = ~finite | ((x >= low) & (x <= high))
    if np.count_nonzero(keep & finite) < 2:
        return values[:0]
    if keep.all():
        return values
    return values[keep]


def prepare_reference_rows(cache, rows, *, wavelength, two_theta_range=None, progress=None, cancelled=lambda: False):
    keys = list(dict.fromkeys((str(row[0]).upper(), str(row[1])) for row in rows
        if len(row) > 1 and is_structure_source(str(row[0]).upper()) and row[1]))
    low,high = two_theta_range if two_theta_range is not None else (5.,120.)
    coverage = cache.reference_range_coverage(keys,wavelength=wavelength,
        two_theta_min=low,two_theta_max=high,cancelled=cancelled)
    pending = [key for key in keys if not coverage[key]]
    # Catalog-only cards have nothing to calculate locally. Keep them visible
    # as unavailable without spawning interpreters or hydrating their JSON.
    states = cache.preparation_states(pending)
    local = [key for key in pending if key in states and states[key].cif_path
             and Path(states[key].cif_path).is_file()]
    local_keys = set(local)
    unavailable = [key for key in pending if key not in local_keys]
    pending = local
    # Spawned interpreters avoid blocking the GUI on native parser/GIL work.
    # Small fixtures and frozen binaries retain the same sequential contract.
    import sys
    if len(pending) >= 8 and not getattr(sys, 'frozen', False):
        return unavailable + _prepare_parallel(cache, pending, wavelength, progress, cancelled, (low,high))
    for index, (source, entry_id) in enumerate(pending):
        if cancelled():
            raise CancelledError('Reference preparation cancelled')
        if progress:
            progress('Preparing validated reference lines', index+1, len(pending))
        if not cache.ensure_reference_range(source,entry_id,wavelength=wavelength,two_theta_min=low,two_theta_max=high):
            unavailable.append((source, entry_id))
    return unavailable


def _prepare_parallel(cache, keys, wavelength, progress, cancelled, two_theta_range=None):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    import tempfile
    import time
    # Each child owns its SQLite connection; transactions remain atomic.
    count = min(4, max(1, (os.cpu_count() or 2)//2), len(keys))
    queue = list(keys)
    running = []
    unavailable = []
    completed = 0
    environment = os.environ.copy()
    package_root = str(Path(__file__).resolve().parents[2])
    environment['PYTHONPATH'] = package_root + os.pathsep + environment.get('PYTHONPATH', '')
    # Redirect protocols to owned temporary files; no pipe can fill while the
    # parent polls cancellation, and diagnostics remain available on errors.
    with tempfile.TemporaryDirectory(prefix='xrd-reference-workers-') as folder:
        try:
            while queue or running:
                if cancelled():
                    raise CancelledError('Reference preparation cancelled')
                while queue and len(running) < count:
                    # Small batches keep progress and cancellation granular.
                    chunk = queue[:8]; del queue[:8]
                    request = {
                        'root': str(cache.root), 'cache_initialized': True, 'keys': chunk,
                        'wavelength': float(wavelength), 'two_theta_range': two_theta_range,
                    }
                    label = str(completed) + '-' + str(len(queue))
                    input_path = Path(folder)/(label+'.input')
                    output_path = Path(folder)/(label+'.output')
                    error_path = Path(folder)/(label+'.error')
                    input_path.write_text(json.dumps(request))
                    with input_path.open('rb') as source, output_path.open('wb') as output, error_path.open('wb') as errors:
                        process = subprocess.Popen([sys.executable, '-m',
                            'xrd_finder.services.reference_preparation_worker'], stdin=source,
                            stdout=output, stderr=errors, env=environment, cwd=package_root)
                    running.append((process,chunk,output_path,error_path))
                for item in list(running):
                    process,chunk,output_path,error_path = item
                    if process.poll() is None:
                        continue
                    running.remove(item)
                    if process.returncode:
                        raise RuntimeError('Reference preparation failed: '+error_path.read_text()[-2000:])
                    results = json.loads(output_path.read_text())
                    unavailable.extend((source,entry) for source,entry,ready in results if not ready)
                    completed += len(chunk)
                    if progress:
                        progress('Preparing validated reference lines', completed, len(keys))
                time.sleep(.01)
        finally:
            for process,*_ in running:
                if process.poll() is None:
                    process.terminate()
            for process,*_ in running:
                try:
                    process.wait(timeout=3.)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()
    return unavailable


def prepare_gain_references(inputs, *, cache=None, progress=None, cancelled=lambda: False):
    scan_range = reference_scan_range(inputs.observed)
    if scan_range is None:
        return []
    cache = LocalPhaseCache(inputs.cache_root) if cache is None else cache.for_worker()
    # Existing geometry determines the SQL population. Metadata-only cards are
    # not silently promoted, and accepted/visible explicit cards are included.
    sources = tuple(inputs.local_sources)
    rows = [list(r[:2]) for r in inputs.rows[:120]]
    rows.extend([c.get('Source',''), c.get('Entry','')] for c in inputs.candidates)
    if sources:
        marks = ','.join('?' for _ in sources)
        with closing(cache._connect()) as connection:
            rows.extend([r['source'], r['entry_id']] for r in connection.execute(
                f"select source,entry_id from phases where source in ({marks}) and peaks_json != ''",
                sources))
    return prepare_reference_rows(cache, rows,
        wavelength=inputs.instrument_profile.radiation.components[0].wavelength_angstrom,
        two_theta_range=scan_range,progress=progress, cancelled=cancelled)


def reference_scan_range(observed):
    """Use measured angles for readiness, never an unrelated full-plot range."""
    if observed is None:
        return None
    import numpy as np
    values = np.asarray(observed,dtype=float)
    if values.ndim!=2 or not len(values) or values.shape[1]<1:
        return None
    angles = values[:,0]
    angles = angles[np.isfinite(angles)&(angles>0.)&(angles<180.)]
    if len(angles)<2 or float(angles.min())>=float(angles.max()):
        return None
    return float(angles.min()),float(angles.max())
