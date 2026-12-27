"""Share Scientific Core's machine budget between Platform jobs and interactive views."""

from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import replace
from functools import cache
import os
from threading import Event
from typing import TypeVar

from xrd_finder.platform.cancellation import (
    JobCancelled, checkpoint, current_cancel_event, current_runtime_checkpoint, current_task_progress,
)
from xrd_finder.platform.core.scientific_core_runtime import require_scientific_core
from xrd_finder.platform.core.power_profile import batch_slots


_T = TypeVar("_T")
_Input = TypeVar("_Input")
_owner = ContextVar("sci_core_owner", default=None)
# Default working set per operation.
_WORKING_BYTES = 64 << 20


@cache
def resource_host():
    """Keep local CPU and memory accounting shared, including with other applications via MachineBudget."""
    require_scientific_core()
    from scientific_core.resources import MachineBudget, ResourceHost

    machine = MachineBudget.default()
    limits = replace(machine.limits, files=32)  # Local file leases for instrument recordings.
    try:
        cap = int(os.environ.get("SCI_PLATFORM_MAX_WORKERS", "0"))
    except ValueError:
        cap = 0
    if cap > 0:
        limits = replace(limits, slots=min(limits.slots, cap))
    return ResourceHost.local(limits, machine=machine)


def _active_owner():
    owner = _owner.get()
    if owner is None:
        return None
    from scientific_core.runtime.context import current_execution

    # Only the root invocation can suspend and lend its CPU grant.
    return owner if current_execution() is owner else None


def wait_for_io(ready: Event, timeout: float) -> bool:
    """Release the CPU while a child process produces its response."""
    owner = _active_owner()
    if owner is None:
        return ready.wait(timeout)
    return owner.wait_for(ready, timeout=timeout)


def drive_queue(drive: Callable[[], _T], stop: Event) -> _T:
    """Lend the grant while a Core queue is driven outside a managed worker."""
    owner = _active_owner()
    if owner is None:
        return drive()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="sci-queue") as coordinator:
        future = coordinator.submit(drive)
        try:
            while not future.done():
                checkpoint()
                owner.wait_for(future, timeout=.05)
            return future.result()
        finally:
            stop.set()


class _PreviewCancellation(Event):
    """Existing scientific callbacks poll is_set(), while Core owns cancellation."""
    def __init__(self, context):
        super().__init__()
        self.context = context

    def is_set(self):
        try:
            self.context.checkpoint()
        except CancelledError:
            return True
        return super().is_set()


def run_preview(context, operation: Callable[[], _T]) -> _T:
    """Use LatestPreview's existing interactive grant, including its cancellation."""
    owner = _owner.set(context)
    stop = current_cancel_event.set(_PreviewCancellation(context))
    runtime = current_runtime_checkpoint.set(context.checkpoint)
    try:
        checkpoint()
        return operation()
    finally:
        current_runtime_checkpoint.reset(runtime)
        current_cancel_event.reset(stop)
        _owner.reset(owner)


def run_core_task(
    operation: Callable[[], _T], *, is_current: Callable[[], bool] | None = None,
    memory_bytes: int = _WORKING_BYTES, group=None,
) -> _T:
    """Keep the caller's thread and publish only after cancellation checks."""
    checkpoint()
    require_scientific_core()
    from scientific_core.runtime.context import ExecutionContext, current_execution
    from scientific_core.resources import Resources
    from scientific_core.sdk import Application

    event = current_cancel_event.get()
    progress = current_task_progress.get()

    def cancelled() -> bool:
        return (event is not None and event.is_set()) or (is_current is not None and not is_current())

    def execute(context: ExecutionContext) -> _T:
        owner_token = _owner.set(context if parent is None else None)
        # Core isolates child contexts. Carry only the Platform task controls.
        cancel_token = current_cancel_event.set(event)
        progress_token = current_task_progress.set(progress)
        # Use the *active* Core context, including one created inside a method,
        # so existing Platform checkpoints also observe inherited Core controls.
        token = current_runtime_checkpoint.set(lambda: current_execution().checkpoint())
        try:
            checkpoint()
            result = operation()
            checkpoint()
            return result
        finally:
            current_runtime_checkpoint.reset(token)
            current_task_progress.reset(progress_token)
            current_cancel_event.reset(cancel_token)
            _owner.reset(owner_token)

    try:
        parent = current_execution()
    except RuntimeError:
        parent = None

    try:
        if parent is not None:
            if is_current is None:
                if parent is _owner.get():
                    # Preserve the root's ability to lend its CPU grant during a wait.
                    result = operation()
                    checkpoint()
                    return result
                return parent.run_child(execute, slots=1)
            context = ExecutionContext(cancelled=cancelled, parent=parent, slots=1)
            with context.activate():
                return execute(context)

        with ExitStack() as stack:
            if group is None:
                group = stack.enter_context(Application()).resources(resource_host())
            request = Resources(slots=1, memory_bytes=min(group.limits.memory_bytes, memory_bytes))
            # Keep our place in Core's admission queue and let its machine
            # budget signal releases. Numerical work has no five-second limit.
            return group.run(execute, request=request, cancelled=cancelled, admission_timeout=5.0)
    except CancelledError as exc:
        raise JobCancelled() from exc


def map_calculations(
    calculate: Callable[[_Input], _T], items: Sequence[_Input], *, block_size: int, memory_bytes: int,
) -> list[_T]:
    """Score independent, read-only inputs. Only the owner consumes results, in input order."""
    checkpoint()

    def sequential() -> list[_T]:
        results = []
        for item in items:
            checkpoint()
            results.append(calculate(item))
        return results

    owner = _active_owner()
    if len(items) <= block_size or owner is None:
        return sequential()
    host = resource_host()
    slots = host.limits.slots
    usage = None
    available = host.limits.memory_bytes - host.usage().used.memory_bytes
    if host.machine is not None and slots > 1:
        # A long serial job has no queue admissions to refresh Core's load sample.
        usage = host.machine.refresh()
        available = min(available, host.machine.limits.memory_bytes - usage.used.memory_bytes)
    slots = batch_slots(slots, usage)
    # wait_for lends the owner's CPU grant, but its working memory stays reserved.
    slots = min(slots, (available - 32) // max(1, memory_bytes))
    if slots < 2:
        return sequential()

    from scientific_core.sdk import Application
    from scientific_core.tasks import Status

    # Keep the number of receipts bounded even for a very large CLI library.
    capacity = min(32, slots * 2)
    step = max(block_size, (len(items) + capacity - 1) // capacity)
    blocks = [range(i, min(i + step, len(items))) for i in range(0, len(items), step)]
    completed: dict[int, list[_T]] = {}
    errors: dict[int, Exception] = {}
    stop, wake = Event(), Event()

    from .action_steps import _memos
    bank = _memos.get()

    def job(index):
        def score(ctx):
            memo = _memos.set(bank)
            token = current_cancel_event.set(stop)
            runtime = current_runtime_checkpoint.set(ctx.checkpoint)
            try:
                values = []
                with ctx.reserve_threads(1):
                    for i in blocks[index]:
                        checkpoint()
                        values.append(calculate(items[i]))
                completed[index] = values
                return b""  # The stream retains only the receipt, never a series.
            except Exception as exc:
                errors[index] = exc
                raise
            finally:
                current_runtime_checkpoint.reset(runtime)
                current_cancel_event.reset(token)
                _memos.reset(memo)
                wake.set()
        return score

    def drive():
        # A managed worker cannot poll its own queue. This thread only drives
        # admission and completion. Core owns all numerical worker threads.
        with Application() as app:
            group = app.resources(host)
            plan = group.plan_batch((len(b) for b in blocks), max_workers=slots, memory_bytes=memory_bytes)
            stream = group.task_stream(capacity=len(blocks), batch_size=1, receipt_bytes=1, limits=plan.limits)
            try:
                idle_delay = .002
                stream.submit_many((job(i) for i in range(len(blocks))), seal=True, memory_bytes=memory_bytes)
                while not stream.done:
                    if stop.is_set():
                        raise JobCancelled()
                    batch = stream.poll()
                    if not batch:
                        # A worker wakes us on completion. When all slots are
                        # held elsewhere, poll to let Core act on release notices.
                        if stream.resources().active_tasks:
                            wake.wait(.005)
                            idle_delay = .002
                        else:
                            wake.wait(idle_delay)
                            idle_delay = min(.025, idle_delay + .003)
                        wake.clear()
                        continue
                    idle_delay = .002
                    for entry in batch:
                        if entry.status is not Status.SUCCEEDED:
                            raise errors.get(entry.index, RuntimeError(entry.error))
                    stream.acknowledge(batch)
            finally:
                stop.set()
                stream.close()

    drive_queue(drive, stop)
    checkpoint()
    return [result for i in range(len(blocks)) for result in completed[i]]
