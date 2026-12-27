"""Detached, bounded step reuse on Core's preparation-only preview workers."""
from copy import deepcopy

from .action_steps import ActionSteps, _bytes, reuse_batch
from .task_runtime import _WORKING_BYTES, run_preview
from ..cancellation import JobCancelled


class PreviewSteps(ActionSteps):
    def evaluate(self, name, digest, calculate, scheduled):
        # LatestPreview forbids publishing even a private IncrementalWorkflow.
        # Only the owner of the current preview can promote detached results.
        computed = False

        def build(_):
            nonlocal computed
            computed = True
            return [calculate()]

        value, = reuse_batch(("preview", name), [digest], build)
        self.trace.append((name, not computed))
        if self._capture is not None and digest not in self._capture:
            cost = _bytes(value)
            if cost <= self._capture_left:
                self._capture[digest] = value
                self._capture_left -= cost
        return deepcopy(value)


class PreviewChannel:
    """One LatestPreview per interaction, owned by the active document."""
    def __init__(self, group):
        self.queue = group.preview()
        self.memory = min(group.limits.memory_bytes, _WORKING_BYTES)
        self.steps = PreviewSteps()
        self.queued = False
        self.publish = self.paused = None

    def cancel(self):
        self.publish = None
        self.paused = None
        if not self.queue.closed:
            self.queue.cancel()

    def close(self):
        self.publish = self.paused = None
        if not self.queue.closed:
            self.queue.close()
        self.steps.clear()

    def request(self, work, publish, *, current, later, paused, capture=False, start_now=False):
        def execute():
            with self.steps.scope(preview=capture) as results:
                return work(), results

        def calculate(context):
            try:
                return run_preview(context, execute)
            except JobCancelled:
                return None

        self.identifier = self.queue.request(calculate, current=current, memory_bytes=self.memory)
        self.publish = publish
        self.paused = paused
        if start_now:
            # A card has already waited for one debounce frame. Submit it now.
            self.queue.poll()
        if not self.queued:
            self.queued = True
            later(lambda: self._poll(later))

    def _poll(self, later):
        if self.queue.closed:
            return
        # Cancelled tasks still have to be collected to release their grant.
        if self.publish is None or not self.paused():
            result = self.queue.poll()
            if result is not None and self.publish and result.request_id == self.identifier:
                publish, self.publish = self.publish, None
                self.paused = None
                publish(result)
        self.queued = self.queue.busy
        if self.queued:
            later(lambda: self._poll(later))
        else:
            self.publish = self.paused = None
