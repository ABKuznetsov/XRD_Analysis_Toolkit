"""Two independent Core previews per document. Only the owner touches the view."""
from dataclasses import dataclass

from ..cancellation import JobCancelled
from ..core.preview_steps import PreviewChannel
from .catalog_workbench import CandidateActivity


@dataclass
class CandidatePreview:
    selection: str | None
    revision: int
    card: tuple
    overlay: dict | None = None
    cancelled: bool = False


def _paused(desktop):
    return desktop.axis_preview or desktop.labels.drag


class PlotWorker:
    def __init__(self, session):
        self.session = session
        self.closed = False
        self._attach(session.document)

    def _attach(self, document):
        self.document = document
        self.scores = PreviewChannel(document.task_group)
        # A local card must not queue behind a long Match / Gain pass.
        self.cards = PreviewChannel(document.task_group)
        self.pending = self.layer = self.candidate = None
        self.inputs = None

    def _release(self):
        self.cards.cancel()
        self.scores.cancel()
        self.cards.close()
        self.scores.close()
        self.pending = self.layer = self.candidate = self.inputs = None

    def close(self):
        if not self.closed:
            self.closed = True
            self._release()

    def _row(self, key):
        rows = self.session._state[self.session.app.workspace.section]
        return next((row for row in rows if row["id"] == key), None)

    def schedule(self, desktop):
        if self.closed:
            return
        view, session = desktop.current, self.session
        key, document = view.selection, session.document
        if self.document is not document:
            self._release()
            self._attach(document)
        if self.candidate:
            request = self.candidate
            if key != request.selection:
                self.cards.cancel()
                self.candidate = None
            elif view.data_revision != request.revision:
                self.cards.cancel()
                explicit = {"action:" + action for action, _, role in desktop.workbench.candidate_menu
                            if role in ("card", "overlay")}
                # A non-card edit may leave an older project overlay. Keep it hidden.
                if view.command.startswith("action:") and view.command not in explicit:
                    self.candidate = CandidatePreview(key, view.data_revision, ())
                else:
                    self.candidate = None
            elif view.job:
                request.cancelled = True
                self.cards.cancel()
        row = self._row(key) if not view.job and key else None
        prepared = None
        if row is not None:
            if self.inputs and self.inputs(session._state, row):
                return
            prepared = session.app.prepare_plot(session._state, row, True, session.app.storage.entry)
        if prepared:
            title, work = prepared
            if work and self.pending == (document, key, work.signature):
                return
        self.scores.cancel()
        self.pending = self.layer = self.inputs = None
        if not prepared:
            return
        if work is None:
            self.layer = key, dict(score_state=title)
            return
        self.inputs = getattr(work, "inputs_match", None)
        saved = document.plot_cache.get(key)
        if saved and saved["signature"] == work.signature:
            self.layer = key, saved["patch"]
            return
        self.pending = request = (document, key, work.signature)
        activity = CandidateActivity("busy", desktop.host.text(title)+"…")

        def current():
            return (not self.closed and self.pending is request and not desktop.job
                    and document is session.document and desktop.current.selection == key)

        def publish(result):
            self.pending = None
            if self.inputs and not self.inputs(session._state, self._row(key)):
                self.inputs = None
                self.schedule(desktop)
                self._redraw(desktop)
                return
            if result.error is not None:
                patch = {"score_state": "Error", "notice": result.error}
            elif result.value is None:
                self.inputs = None
                return
            else:
                patch, results = result.value
            self.layer = key, patch
            if patch.get("score_state") == "ready":
                self.session.steps.accept_preview(results)
                document.plot_cache[key] = dict(signature=request[2], patch=patch)
            else:
                self.inputs = None
            self._redraw(desktop)
            if getattr(desktop.view, "current_activity", None) != activity:
                return
            if patch.get("notice"):
                desktop.view.show_activity(CandidateActivity("error", desktop.host.text(patch["notice"])))
            else:
                count = len(patch.get("rows", ()))
                desktop.view.show_activity(CandidateActivity("complete",
                    f"{desktop.host.text('Found')} {count}   |   {desktop.host.text('Ready')}"))

        def paused():
            if _paused(desktop):
                return True
            if current() and self.scores.queue.waiting:
                desktop.view.show_activity(activity)
            return False

        # Keep document-bound input guards on the owner thread.
        self.scores.request(getattr(work, "calculate", work), publish, current=current,
                            later=desktop.view.later, paused=paused, capture=True)

    def apply(self, row):
        key = row["id"]
        if self.pending and self.pending[1] == key:
            patch = {"score_state": "Calculating…"}
        elif self.layer and self.layer[0] == key:
            patch = self.layer[1]
        else:
            patch = None
        candidate = self.candidate
        preview = candidate and candidate.selection == key
        if not patch and not preview:
            return row
        style = dict(row["presentation"])
        if patch:
            style["catalog"] = dict(style["catalog"], **patch)
        if preview:
            style["candidate"] = candidate.overlay
        return dict(row, presentation=style)

    def apply_references(self, style):
        if not self.candidate or self.candidate.selection is not None:
            return style
        layers = [layer for layer in style.get("reference_layers", ()) if not layer.get("preview")]
        if self.candidate.overlay:
            layers.append(self.candidate.overlay)
        return dict(style, reference_layers=layers)

    def preview_candidate(self, desktop, card, available):
        """Clear the previous preview immediately and prepare only the last click."""
        if self.closed or desktop.job:
            return
        previous = self.candidate
        self.cards.cancel()
        view = desktop.current
        self.candidate = request = CandidatePreview(view.selection, view.data_revision, card)
        if not previous or previous.overlay:
            self._redraw(desktop)
        if available:
            desktop.view.later(lambda: self._prepare_card(desktop, request))

    def _prepare_card(self, desktop, request):
        def current():
            return (not self.closed and request is self.candidate and not request.cancelled and not desktop.job
                    and self.session.document is self.document and desktop.current.selection == request.selection
                    and desktop.current.data_revision == request.revision)

        if not current():
            return
        if _paused(desktop):
            desktop.view.later(lambda: self._prepare_card(desktop, request))
            return

        def publish(result):
            if result.error is not None:
                desktop.view.status(desktop.host.text(result.error))
            elif result.value is not None:
                request.overlay, _ = result.value
                self._redraw(desktop)

        session = self.session
        try:
            work = session.app.prepare_plot(session._state, self._row(request.selection), True,
                                            session.app.storage.entry, candidate=request.card)
        except JobCancelled:
            return
        except (OSError, ValueError) as exc:
            desktop.view.status(desktop.host.text(str(exc)))
            return
        if work:
            self.cards.request(work, publish, current=current, later=desktop.view.later,
                               paused=lambda: _paused(desktop), start_now=True)

    @staticmethod
    def _redraw(desktop):
        desktop.view.set_series(desktop.workspace_rows(), desktop.current.selection)
        desktop.view.sync_workspace(desktop.current)
