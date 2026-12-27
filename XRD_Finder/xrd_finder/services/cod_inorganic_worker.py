"""Bounded persistent native interpreters for explicit bulk library preparation."""
from collections import deque
from contextlib import closing, contextmanager
import warnings
import json
import os
from queue import Empty
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import time


@contextmanager
def _worker_directory():
    temporary = tempfile.TemporaryDirectory(prefix='xrd-cod-native-workers-')
    try:
        yield temporary.name
    finally:
        # Windows can briefly retain redirected-file handles after wait().
        # Cleanup must not replace a successful calculation or cancellation.
        for attempt in range(20):
            try:
                temporary.cleanup()
                break
            except PermissionError:
                if attempt == 19:
                    warnings.warn('Could not remove COD worker temporary logs: '+temporary.name,
                                  RuntimeWarning)
                else:
                    time.sleep(.05)


class _JobSource:
    def __init__(self, paths, source_done):
        self.streaming = source_done is not None
        self.pending = paths if self.streaming else deque(paths)
        self.done = source_done if self.streaming else lambda: True

    def empty(self):
        return self.pending.empty() if self.streaming else not self.pending

    def finished(self):
        return self.done() and self.empty()

    def size(self):
        return self.pending.qsize() if self.streaming else len(self.pending)

    def take(self):
        if self.streaming:
            try:
                return self.pending.get_nowait()
            except Empty:
                return None
        return self.pending.popleft() if self.pending else None


def _worker_budget(workers):
    """Follow Core's short startup sampling window, then its steady cadence."""
    if workers == 1 or os.environ.get("SCI_PLATFORM_MAX_WORKERS") == "1":
        return 1, 1.
    from xrd_finder.platform.core.task_runtime import resource_host, batch_slots
    host = resource_host()
    from scientific_core.resources import ResourceBusy
    try:
        usage = host.machine.refresh() if host.machine else None
    except ResourceBusy:
        # Keep only the foreground slot until the next successful sample.
        return 1, .14
    slots = batch_slots(host.limits.slots, usage)
    available = host.limits.memory_bytes - host.usage().used.memory_bytes
    if usage is not None:
        available = min(available, host.machine.limits.memory_bytes - usage.used.memory_bytes)
        # One native worker replaces the waiting foreground calculation.
        slots -= max(0, usage.used.slots - 1)
    count = max(1, min(4, int(workers or 4), slots, available // (192 << 20)))
    starting = getattr(usage, 'startup_phase', None) in ('cold', 'adaptive')
    return count, .14 if starting else 1.


def prepare_paths(cache_root, paths, *, workers=None, ready=None, cancelled=lambda: False,
                  source_done=None,source='COD'):
    from xrd_finder.services.cod_inorganic_library import LibraryCancelled
    source_name=source
    source = _JobSource(paths, source_done)
    while source.empty() and not source.finished():
        if cancelled():
            raise LibraryCancelled('COD preparation cancelled')
        time.sleep(.02)
    if cancelled():
        raise LibraryCancelled('COD preparation cancelled')
    if source.finished():
        return
    # Initialize the schema once in the parent when used without a library.
    # An existing Finder library is already initialized by the caller.
    index_path = Path(cache_root) / 'index.sqlite'
    if not index_path.is_file() or not index_path.stat().st_size:
        from xrd_finder.services.local_phase_cache import LocalPhaseCache
        LocalPhaseCache(cache_root)
    if source.done() and source.size() == 1:
        workers = 1
    count, interval = _worker_budget(workers)
    next_sample = time.monotonic() + interval
    package_root = str(Path(__file__).resolve().parents[2])
    environment = os.environ.copy()
    # Native packages keep dependencies in Resources/lib, outside site-packages.
    # Pass the launcher's import paths to the worker even with isolated Python.
    bootstrap = ("import json,runpy,sys;sys.path[:0]=json.loads(sys.argv.pop(1));"
                 "runpy.run_module('xrd_finder.services.cod_inorganic_worker',run_name='__main__')")
    paths_json = json.dumps([package_root, *(p for p in sys.path if p and os.path.isabs(p))])
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    environment['OMP_NUM_THREADS'] = '1'
    environment['OPENBLAS_NUM_THREADS'] = '1'
    running = []
    with _worker_directory() as folder:
        stop = Path(folder) / 'cancel'
        try:
            while not source.finished() or any(slot['current'] is not None for slot in running):
                if cancelled():
                    raise LibraryCancelled('COD preparation cancelled')
                if not source.empty() and time.monotonic() >= next_sample:
                    count, interval = _worker_budget(workers)
                    next_sample = time.monotonic() + interval
                # A mostly ready library often has just one missing card.
                # Do not import the native stack in four interpreters for it.
                backlog = source.size()
                active = sum(slot['current'] is not None for slot in running)
                target = min(count, active + (backlog+3)//4)
                while len(running) < target:
                    index = len(running)
                    output_path = Path(folder)/(str(index)+'.jsonl')
                    error_path = Path(folder)/(str(index)+'.stderr')
                    with output_path.open('wb') as output, error_path.open('wb') as errors:
                        process = subprocess.Popen([sys.executable,'-IBu','-c',bootstrap,paths_json,
                            '--worker',str(cache_root),str(stop)],
                            stdin=subprocess.PIPE,stdout=output,stderr=errors,cwd=package_root,
                            env=environment,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    running.append(dict(process=process,reader=output_path.open('rb'),
                                        errors=error_path,current=None,source=source_name,first=True))
                for index, slot in enumerate(running):
                    if slot['current'] is None:
                        if index < count:
                            _assign(slot, source, count)
                        if slot['current'] is None:
                            continue
                    reader = slot['reader']
                    offset = reader.tell()
                    line = reader.readline()
                    if line and line.endswith(b'\n'):
                        results = json.loads(line)
                        if [item['id'] for item in results] != slot['current']:
                            raise RuntimeError('COD native worker returned unexpected identifiers')
                        slot['current'] = None
                        if ready:
                            for result in results:
                                ready(result['id'], bool(result['ready']), str(result.get('error','')))
                        if index < count and not cancelled():
                            _assign(slot, source, count)
                    elif line:
                        reader.seek(offset)
                    if slot['current'] is not None and slot['process'].poll() is not None:
                        saved = reader.tell()
                        tail = reader.readline()
                        reader.seek(saved)
                        if not tail.endswith(b'\n'):
                            details = slot['errors'].read_text(encoding='utf-8',errors='replace')[-1500:]
                            raise RuntimeError('COD native worker stopped before completing a card: '+details)
                time.sleep(.005)
        finally:
            if any(slot['current'] is not None for slot in running):
                # Let workers drop uncommitted calculations and close SQLite
                # cleanly. The bounded wait still handles a stuck native parser.
                try:
                    stop.touch()
                except OSError:
                    pass
            for slot in running:
                process = slot['process']
                if process.stdin is not None and not process.stdin.closed:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass
            deadline = time.monotonic() + .5
            for slot in running:
                process = slot['process']
                if process.poll() is None:
                    try:
                        process.wait(timeout=max(0., deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2.)
                slot['reader'].close()


def _assign(slot, source, workers):
    # Commit the first result promptly. Keep two rounds of jobs near the tail
    # so a slow last card does not hold a whole group on a single worker.
    size = 1 if slot['first'] else min(8, max(1, source.size() // (2 * workers)))
    requests = []
    for _ in range(size):
        job = source.take()
        if job is None:
            break
        identifier, path = job[:2]
        options = job[2] if len(job) > 2 else {}
        request = dict(options, id=identifier, path=str(path))
        request.setdefault('source',slot['source'])
        requests.append(request)
    if requests:
        slot['first'] = False
        slot['current'] = [item['id'] for item in requests]
        slot['process'].stdin.write((json.dumps(requests)+'\n').encode())
        slot['process'].stdin.flush()
    elif source.finished() and not slot['process'].stdin.closed:
        slot['process'].stdin.close()


def store_prepared_batch(cache, connection, pending):
    """Report success only after commit. A bad card leaves its neighbors intact."""
    if not pending:
        return
    try:
        with connection:
            connection.execute('begin immediate')
            for result, prepared in pending:
                connection.execute('savepoint card')
                try:
                    result['ready'] = cache.save_prepared_cif(connection, *prepared)
                except Exception as exc:
                    connection.execute('rollback to card')
                    result['error'] = str(exc)
                connection.execute('release card')
    except sqlite3.Error as exc:
        # A failed commit rolls back the entire current group.
        for result, _ in pending:
            result.update(ready=False, error=str(exc))
    pending.clear()


def _prepare_batch(cache, connection, requests, *, cancelled=lambda: False):
    from xrd_finder.services.cod_online_service import CodEntry
    results, pending = [], []
    payload = 0
    for request in requests:
        if cancelled():
            return None
        result = dict(id=request['id'], ready=False)
        results.append(result)
        try:
            fallback = CodEntry(**request['fallback']) if request.get('fallback') else None
            prepared = cache.prepare_cif(request['path'], source=request.get('source','COD'),
                entry_id=request.get('entry_id',request['id']), fallback=fallback,
                reference_range=tuple(request['reference_range']) if request.get('reference_range') else None)
        except Exception as exc:
            result['error'] = str(exc)
            continue
        if prepared is None:
            result['error'] = getattr(cache,'_last_reference_preparation_error','CIF preparation failed')
            continue
        if cancelled():
            return None
        pending.append((result, prepared))
        entry = prepared[0]
        payload += len(entry.peaks_json) + len(entry.atoms_json)
        if payload >= 8 << 20:
            store_prepared_batch(cache, connection, pending)
            payload = 0
    store_prepared_batch(cache, connection, pending)
    return results


def main(cache_root, stop):
    from xrd_finder.services.local_phase_cache import LocalPhaseCache
    cache = LocalPhaseCache.open_initialized(cache_root)
    with closing(cache._connect()) as connection:
        for line in sys.stdin:
            results = _prepare_batch(cache, connection, json.loads(line), cancelled=stop.exists)
            if results is None:
                break
            print(json.dumps(results), flush=True)


if __name__ == '__main__':
    if len(sys.argv) != 4 or sys.argv[1] != '--worker':
        raise SystemExit('Expected --worker CACHE_ROOT STOP_FILE')
    main(sys.argv[2], Path(sys.argv[3]))
