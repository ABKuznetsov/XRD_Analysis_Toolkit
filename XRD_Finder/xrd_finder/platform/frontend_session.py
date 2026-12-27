"""Owner-thread application host with checked requests and detached view updates."""
from concurrent.futures import Future
import json
from threading import Event, Thread

from .application import Session
from .cancellation import JobCancelled, current_cancel_event, current_task_progress
from .core.task_manager import TaskManager, TaskStatus
from .interface_model.frontend import (
    FrontendCapabilities, FrontendCommand, FrontendCommandReceipt, FrontendPatch, FrontendView, ProjectTreeItem,
)
from .interface_model.standard import describe
from .interface_model.workbench import build_plan


class FrontendSession:
    """A renderer only needs the FrontendHost protocol. Poll on the owning thread."""

    def __init__(self, app, *, root=None):
        from copy import copy
        from dataclasses import replace
        from .component_updates import Maintenance
        from .core.app_paths import Profile
        self.maintenance = Maintenance(app, Profile.for_app(app.app_id, root))
        self.sdk_actions = (*app.actions, *(entry.contribution.implementation
                              for entry in app.plugins.contributions("action") if entry.release is None))
        app = replace(app, plugins=copy(app.plugins))
        self.issues = self.maintenance.plugins.activate(app.plugins, reserved=(
            {a.id for a in app.actions} | {m.identity.contribution_id for m in app.methods} | {"workflow.run"}))
        self.plugin_action_ids = frozenset(entry.contribution.id for slot in ("action","method")
                                           for entry in app.plugins.contributions(slot) if entry.release is not None)
        self._session = Session(app, root=root)
        from .settings import Settings
        from .io.recent import RecentProjects
        self.recent = RecentProjects(self._session.profile)
        self.settings = Settings(self._session.profile, app.default_language)
        self.preference_fields = app.preference_fields
        if app.interface:
            from .interface_model.standard import Control
            actions = self._session.actions
            self.settings.commands += tuple(Control(key, actions[key].label, seq)
                                            for key, seq in app.interface.shortcuts if key in actions)
        self.preferences = self.settings.read()
        self._language, self.messages = None, {}
        from .interface_model.learning import Guide, STEPS
        self.guide = Guide(self._session.profile.directory("settings") / "learning-progress.json",
                           app.lessons or (STEPS if app.workspace else STEPS[-1:]))
        self._tasks = TaskManager()
        self._job = self._preview = self._last_task = None
        self._view = self._previous = None
        self._compare, self._grid = False, self.preferences.grid
        self._message = ""
        self._recovery = None
        self._version = 0
        self._cache = {}
        self._data_revision = None
        self._generation = 0
        self._display_inputs = {}
        self._display_document = None
        self._display_language = 0
        self.plot_worker = None
        if app.prepare_plot:
            from .interface_model.plot_preview import PlotWorker
            self.plot_worker = PlotWorker(self._session)
        self._selected = ()
        self._overlays = None
        self._source, self._command = None, ""
        self._specs = {}
        self.refresh_language()
        self.describe_interface()
        self._advance()

    def set_graph_grid(self, visible):
        """A view option, including on an empty canvas. Never start a project command."""
        if self._grid != visible:
            self._grid = visible
            self._advance()

    def refresh_language(self):
        """Reload UI messages without touching the project, jobs or scientific cache."""
        language = self.preferences.language
        messages = {}
        for entry in self.maintenance.packs.values():
            if entry.contribution.id != language:
                continue
            messages.update(entry.contribution.implementation)
            feeds = self.maintenance.github
            if feeds and entry.plugin_id in feeds.desktop:
                # A newer data pack may only override some bundled strings.
                messages.update(feeds.active(entry.plugin_id)[1] or {})
        changed = self._language is not None and (language != self._language or messages != self.messages)
        self._language, self.messages = language, messages
        self._specs.clear()
        if changed:
            self._display_language += 1
            self._display_inputs.clear()
            self._advance()
        return changed

    def describe_interface(self, capabilities=FrontendCapabilities()):
        actions = self._session.actions
        from .plugins.presentation import visible_panels
        panels = visible_panels(self._session)
        key = capabilities, tuple(actions), panels
        if key not in self._specs:
            from dataclasses import replace
            spec = describe(self._session.app, actions, capabilities, panels)
            spec = replace(spec, actions=tuple(replace(a, parameters=self._session.parameters(actions[a.id]))
                                               for a in spec.actions))
            from .settings import localize
            spec = localize(spec, self.preferences, self._session.app.languages, self.settings.shortcuts(self.settings.commands))
            from .interface_model.language import localize_workbench
            spec = localize_workbench(spec, self.text)
            build_plan(spec)
            self._specs[key] = spec
        return self._specs[key]

    def text(self, label):
        caption = self._session.app.legacy_labels.get(label, label)
        return self.messages.get(caption, caption)

    def tasks(self):
        return self._tasks.snapshots()

    def methods(self):
        from .methods import describe_method
        return [describe_method(m) for m in self._session.methods if self._session._authorize(m)]

    def help_topics(self):
        from .interface_model.learning import topics
        return topics(self.describe_interface(), self._session.app.topics)

    def mark_ready(self, ask_recovery=None):
        """Opt into crash recovery only for interactive clients."""
        if self._recovery is not None or not ask_recovery:
            return
        from .io.recovery import Recovery
        self._recovery = Recovery(self._session.profile)
        if self._session.path is None and not self._session.dirty:
            with self._recovery.available() as (path, label):
                if path:
                    choice = ask_recovery(label)
                    if choice is True:
                        try:
                            self._recovery.restore(self._session, path)
                        finally:
                            self._advance()
                    elif choice is False:
                        path.unlink(missing_ok=True)
        self._recovery.sync(self._session)

    def discard_draft(self):
        if self._recovery is not None:
            self._recovery.close()
            self._recovery = None

    def _advance(self):
        self._version += 1
        self._previous = self._view or self._previous
        self._view = None
        session = self._session
        if self._recovery is not None:
            try:
                self._recovery.sync(session)
            except OSError as exc:
                self._message = f"Не удалось сохранить рабочую копию · {exc}"
        if session._data is not self._data_revision:
            from .core.document_history import materialize
            state = session._state.copy()
            rows = state.pop(session.app.workspace.section) if session.app.workspace else []
            # Binary data and detailed run records stay in the document until explicitly requested.
            if "plugin_data" in state and isinstance(state["plugin_data"], dict):
                state["plugin_data"] = {k: {"assets": [v["info"] for v in group.get("assets", {}).values()],
                                           "results": group.get("results", [])}
                                        for k, group in state["plugin_data"].items() if isinstance(group, dict)}
            if isinstance(state.get("method_runs"), list):
                state["method_runs"] = {"count": len(state["method_runs"])}
            # Applications with a presentation function can expose summaries
            # without unpacking every external array into each view snapshot.
            if session.app.present:
                for key, display in session.app.previews.items():
                    if key in state:
                        state[key] = display(state[key])
            state = materialize(state)
            previous = self._cache
            self._cache = {row["id"]: row for row in rows}
            if self._overlays is None and any("checked" in r.get("metadata", {}) for r in rows):
                self._overlays = tuple(k for k, r in self._cache.items() if r.get("metadata", {}).get("checked", True))
            elif self._overlays is not None:
                self._overlays += tuple(k for k, r in self._cache.items() if k not in previous and r.get("metadata", {}).get("checked", True))
            self._tree = tuple(ProjectTreeItem(row["id"], row["name"], "image" if "z" in row else "curve",
                                               len(row["x"]), str(row.get("metadata", {}).get("group", "")),
                                               str(row.get("metadata", {}).get("parent", ""))) for row in rows)
            self._sections = tuple((k, json.dumps(v, ensure_ascii=False, indent=2)) for k, v in state.items())
            previews = []
            for key, display in session.app.previews.items():
                if key in state and not session.app.present:
                    try:
                        text = json.dumps(display(state[key]), ensure_ascii=False, indent=2, allow_nan=False)
                    except Exception:
                        continue  # Keep the original display if an optional preview failed.
                    previews.append((key, text))
            self._previews = tuple(previews)
            self._data_revision = session._data
            self._generation += 1
            if self._overlays is not None:
                self._overlays = tuple(k for k in self._overlays if k in self._cache and "z" not in self._cache[k])
        if session.selection not in self._selected:
            self._selected = (session.selection,) if session.selection else ()
        else:
            self._selected = tuple(k for k in self._selected if k in self._cache)

    def _visible_ids(self):
        active = self._session.selection
        if not active:
            return ()
        if not self._compare or "z" in self._cache[active]:
            return (active,)
        overlays = self._cache if self._overlays is None else self._overlays
        return (active, *(k for k in overlays if k != active and "z" not in self._cache[k]))

    def _accepted(self, command, job=None):
        self._source, self._command = command.source, command.action_id
        if (command.action_id == "point" and self._view is not None and
                self._session.selection == self._view.selection):
            from dataclasses import replace
            self._version += 1
            self._previous = self._view
            self._view = replace(self._view, revision=self._version, point=self._session.point,
                                 source=self._source, command=self._command)
            return FrontendCommandReceipt("accepted")
        if command.action_id in ("new", "open", "history", "undo", "redo", "delete", "select", "select_many", "discard_preview"):
            self._last_task = None
        if command.action_id in ("new", "open", "history"):
            self._selected, self._overlays = (), None
        self._advance()
        return FrontendCommandReceipt("accepted", job)

    def read_view(self, after_revision=None):
        self._poll()
        if after_revision == self._version:
            return None
        if self._view is None:
            session = self._session
            name = session.path.name if session.path else self.text("New project")
            disabled = {"undo": not session.can_undo, "redo": not session.can_redo, "history": not session.path}
            reasons = {k: "Недоступно в текущем проекте" for k, value in disabled.items() if value}
            if session.app.series_summary and not self._tree:
                reasons["series_summary"] = self.text("Select a pattern.")
            if session.selection is None:
                for key in ("rename", "delete", "point", "export_csv", "group", "duplicate", "sort"):
                    reasons[key] = "Выберите данные."
            if session.selection is None or "z" in self._cache[session.selection]:
                reasons["grid"] = reasons["compare"] = "Выберите кривую."
            elif sum(item.kind == "curve" for item in self._tree) < 2:
                reasons["compare"] = "Добавьте вторую кривую."
            if not self._job:
                reasons["cancel"] = "Нет активной задачи."
            if self._preview is None:
                reasons["accept_preview"] = reasons["discard_preview"] = "Нет предпросмотра."
            for a in session.actions.values():
                if reason := session.unavailable(a):
                    reasons["action:" + a.id] = reason
            self._view = FrontendView(
                self._version, f"{'*' if session.dirty else ''}{name}  ·  {session.app.title}",
                session.dirty, bool(session.path), self._tree, session.selection, session.point,
                self._sections, tuple(reasons.items()), tuple(session.events), self._compare, self._grid,
                self._tasks.snapshot(self._job[0]) if self._job else None, self._message, self._previews, self.preview_summary(),
                self._selected, self._visible_ids(), self._generation, self._source, self._command,
                tuple(self._cache) if self._overlays is None else self._overlays, self._last_task,
            )
        return self._view

    def read_patch(self, after_revision=None):
        view = self.read_view(after_revision)
        if view is None:
            return None
        base = self._previous
        return FrontendPatch.between(base if base and base.revision == after_revision else None, view)

    def read_run(self, index=-1, *, workflow=False):
        from .core.document_history import materialize
        state = self._session._state
        try:
            rows = state["workflow_results"]["records"] if workflow else state["method_runs"][index]
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError("Нет выбранного расчёта.") from exc
        return materialize(rows)

    def read_records(self, action_id):
        session = self._session
        action = session.actions[action_id]
        if not action.editor or not session.app.editor_records:
            raise ValueError("Эта команда не редактирует записи.")
        reason = session.unavailable(action)
        if reason:
            raise ValueError(reason)
        from .core.document_history import materialize
        row = (self._cache[session.selection] if session.selection is not None
               else session.app.empty_workspace(session._state))
        section = action.editor.section
        if section:
            data = ({k: session._state[k] for k in section if k in session._state}
                    if isinstance(section, tuple) else session._state.get(section, ()))
            return materialize(session.app.editor_records(action_id, row, data))
        records = materialize(session.app.editor_records(action_id, row))
        for record in records:
            if record.pop("static_label", False):
                record["label"] = self.text(record["label"])
        return records

    def record_draft(self, action_id):
        from functools import partial
        callback = self._session.app.editor_drafts.get(action_id)
        return partial(callback, tr=self.text) if callback else None

    def record_library(self, action_id, form):
        session = self._session
        factory = session.app.editor_libraries.get(action_id)
        if factory is None:
            return None
        row = (self._cache[session.selection] if session.selection is not None
               else session.app.empty_workspace(session._state))
        return factory(form, row, session.profile, self.text)

    def record_diagram(self, action_id):
        session = self._session
        action = session.actions[action_id]
        if not action.editor or not action.editor.diagram or not session.app.editor_diagram:
            return None
        from .core.document_history import materialize
        # A detached snapshot keeps draft edits separate from the revision.
        return session.app.editor_diagram(action_id, materialize(self._cache[session.selection]["metadata"]))

    def series_summary(self, series=None):
        return self._session.series_summary(series, tr=self.text)

    def read_section(self, name):
        from .core.document_history import materialize
        return materialize(self._session._state[name])

    def empty_presentation(self):
        session = self._session
        if session.app.empty_workspace and session.app.present and session.selection is None:
            return self._present(session.app.present, session.app.empty_workspace(session._state))
        return {}

    def _present(self, callback, row):
        if self._session.app.localized_presentation:
            return callback(row, self._session._state, tr=self.text)
        return callback(row, self._session._state)

    def read_tree_notes(self):
        return {key: row["metadata"]["notes"] for key, row in self._cache.items()
                if row.get("metadata", {}).get("notes")}

    def read_comparison(self, key):
        """A plotted neighbour needs no catalog or active-scan diagnostics."""
        return self.read_data(key, comparison=True)

    def display_revisions(self, slots):
        """Issue view-local tokens. Only the host retains references to committed data."""
        from .core.document_history import unchanged_copy
        session = self._session
        select = session.app.presentation_inputs
        generation = (self._generation, self._display_language)
        if not select:
            return dict.fromkeys(slots, generation)
        if self._display_document is not session.document:
            self._display_inputs.clear()
            self._display_document = session.document
        current = {}
        for slot in slots:
            previous = self._display_inputs.get(slot)
            if previous and previous[0] == generation:
                current[slot] = previous
                continue
            key, comparison = slot
            inputs = select(self._cache[key], session._state, comparison)
            token = previous[1] if previous and unchanged_copy(inputs, previous[2]) else generation
            current[slot] = generation, token, inputs
        self._display_inputs = current
        return {slot: item[1] for slot, item in current.items()}

    def read_data(self, key, *, start=0, stop=None, comparison=False):
        """Copy the requested window only. Map shape always describes the full grid."""
        row = self._cache[key]
        if stop is None:
            stop = len(row["x"])
        if type(start) is not int or type(stop) is not int or not 0 <= start <= stop <= len(row["x"]):
            raise ValueError("Invalid data range.")
        from .core.document_history import materialize
        result = {k: v[start:stop] if k in ("x", "y", "z") else materialize(v) for k, v in row.items()}
        app = self._session.app
        present = (app.present_comparison if comparison else None) or app.present
        if present and not start and stop == len(row["x"]):
            result["presentation"] = self._present(present, result)
        return result

    def read_traces(self, keys, *, width, start=0, stop=None, masks=(), log=False, full=False):
        from .interface_model.traces import prepare_traces
        keys = tuple(keys)
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("Выберите независимые каналы.")
        x, channels = None, {}
        for key in keys:
            if "z" in self._cache[key]:
                raise ValueError("Выберите кривые.")
            row = self.read_data(key, start=start, stop=stop)
            if x is not None and row["x"] != x:
                raise ValueError("Каналы должны иметь общую ось X.")
            x, channels[key] = row["x"], row["y"]
        return prepare_traces(x, channels, width=width, masks=masks, start=start, log=log, full=full)

    def workspace_key(self):
        from hashlib import sha256
        path = self._session.path
        return sha256(str(path).encode()).hexdigest() if path else None

    def settings_path(self, name):
        if name != "desktop.ini":
            raise ValueError("Unknown desktop setting.")
        return self._session.profile.directory("settings") / name

    def history(self):
        return self._session.history()

    def preview_plot(self):
        render = self._session.app.preview_plot
        if self._preview is None or render is None:
            return None
        _, action, state = self._preview
        return render(action.id, self._session._state, state, self._session.selection, self.text)

    def preview_summary(self):
        if self._preview is None:
            return ""
        from .core.document_history import materialize
        _, action, state = self._preview
        if action.confirmation:
            return action.confirmation(self._session._state, state, self.text)
        describe = self._session.app.preview_description
        if describe:
            summary = describe(action.id, state, self._session.selection, self.text)
            if summary:
                return summary
        if action.reveal and action.reveal in state:
            value = state[action.reveal]
            return json.dumps(materialize(value[-1:] if isinstance(value, list) else value), ensure_ascii=False, indent=2)[:3000]
        if self._session.app.workspace and state[self._session.app.workspace.section]:
            row = state[self._session.app.workspace.section][-1]
            return f"{row['name']} · {len(row['x'])} точек · {list(row.get('z', row['y'])[:5])}"
        return action.label

    def _finish_result(self, result, preview):
        if preview:
            self._preview = result
        else:
            self._session.commit(result)

    def submit(self, command: FrontendCommand):
        view = self.read_view()
        # Progress can advance the view between the click and this poll.
        cancelling = command.action_id == "cancel" and command.job_id is not None
        if (cancelling and (not view.job or command.job_id != view.job.id)
                or not cancelling and command.view_revision != view.revision):
            return FrontendCommandReceipt("stale", message="Обновите представление перед повтором команды.")
        key = command.action_id
        if self._job and key != "cancel":
            return FrontendCommandReceipt("rejected", message="Дождитесь завершения задачи.")
        try:
            if command.source is not None and not self.describe_interface(command.capabilities).accepts(command.source, key):
                raise ValueError(f"No binding for {command.source} / {key}")
            # A requested batch can exclude the active row. Session.prepare
            # checks the actual targets as well as action-wide restrictions.
            if key in dict(view.unavailable) and not (command.targets and key.startswith("action:")):
                raise ValueError(dict(view.unavailable)[key])
            args = dict(command.parameters or {})
            if key in ("accept_preview", "discard_preview"):
                if self._preview is None:
                    raise ValueError("Нет предпросмотра.")
                if key == "accept_preview":
                    self._session.commit(self._preview)
                self._preview = None
                return self._accepted(command)
            if self._preview is not None:
                raise ValueError("Примените или отмените предпросмотр.")
            if key.startswith("action:"):
                action_id = key.removeprefix("action:")
                if command.preview and not self._session.actions[action_id].preview:
                    raise ValueError("Предпросмотр недоступен.")
                operation = self._session.prepare(action_id, args, targets=command.targets)
                if command.background:
                    job = self._start(action_id, operation, command.preview)
                    return self._accepted(command, job)
                self._finish_result(operation(), command.preview)
            elif self._dispatch(key, **args) is False:
                return FrontendCommandReceipt("accepted")
            return self._accepted(command)
        except Exception as exc:
            return FrontendCommandReceipt("rejected", message=str(exc) or type(exc).__name__)

    def _dispatch(self, command, **args):
        session = self._session

        def checked_ids(ids):
            if (not isinstance(ids, (list, tuple)) or not ids or len(ids) != len(set(ids))
                    or not all(k in self._cache for k in ids)):
                raise ValueError("Проверьте список объектов.")
            return tuple(ids)

        def select_many(ids, active=None):
            keys = checked_ids(ids)
            key = keys[0] if active is None else active
            if key not in keys:
                raise ValueError("Активный набор должен входить в выделение.")
            if session.selection == key and keys == self._selected:
                return False
            session.select(key)
            self._selected = keys

        def point(index, key_id=None):
            key = session.selection if key_id is None else key_id
            if key not in self._cache or type(index) is not int or not 0 <= index < len(self._cache[key]["x"]):
                raise ValueError("Invalid point.")
            if key != session.selection:
                select_many((key,))
            elif session.point == index:
                return False
            session.point = index

        def toggle(value, ids=None):
            if type(value) is not bool:
                raise ValueError("Expected a boolean.")
            if ids is not None:
                overlays = () if ids in ([], ()) else checked_ids(ids)
                if command != "compare" or any("z" in self._cache[k] for k in overlays):
                    raise ValueError("Для сравнения выберите кривые.")
            else:
                overlays = None
            if command == "compare" and overlays != self._overlays:
                self._overlays = overlays
            elif getattr(self, "_" + command) == value:
                return False
            setattr(self, "_" + command, value)

        def cancel():
            if not self._job:
                raise ValueError("No active job.")
            task_id, _, stop = self._job
            stop.set()
            self._tasks.cancel(task_id)

        def export_csv(path):
            row = self._cache[session.selection]
            spec = session.app.workspace
            from .workspace import column_labels
            names = column_labels(spec, row)
            from .io.tables import export_table
            export_table(path, names, zip(*(row[k] for k in ("x", "y", "z") if k in row), strict=True))

        routes = {
            "new": session.new, "open": session.open, "save": session.save, "save_as": lambda path: session.save(path),
            "undo": session.undo, "redo": session.redo, "select": lambda key_id: select_many((key_id,)),
            "select_many": select_many, "point": point,
            "rename": lambda name: session.edit_selected(name=name), "delete": lambda: session.edit_selected(remove=True),
            "group": lambda name, ids=None: session.organize("group", ids=self._selected if ids is None else ids, name=name),
            "sort": lambda: session.organize("sort"),
            "duplicate": lambda ids=None: session.organize("duplicate", ids=self._selected if ids is None else ids),
            "history": lambda revision: session.open(session.path, revision=revision),
            "cancel": cancel, "grid": toggle, "compare": toggle, "export_csv": export_csv,
        }
        if routes[command](**args) is False:
            return False
        if self._recovery and command in {"open", "save", "save_as"}:
            try:
                self.recent.remember(session.path)
            except OSError as exc:
                self._message = f"Не удалось обновить список недавних проектов · {exc}"

    def _start(self, action_id, operation, preview):
        self._preview_requested = preview
        task_id = self._tasks.submit(self._session.actions[action_id].label)
        self._tasks.take_next()
        future, stop = Future(), Event()

        def worker():
            current_cancel_event.set(stop)
            current_task_progress.set(lambda *args: self._tasks.report_progress(task_id, *args))
            try:
                future.set_result(operation())
            except BaseException as exc:
                future.set_exception(exc)

        thread = Thread(target=worker, name="sci-action")
        self._last_task = None
        self._job = task_id, future, stop
        self._message = ""
        try:
            thread.start()
        except Exception:
            self._tasks.finish(task_id, TaskStatus.FAILED)
            self._job = None
            raise
        return task_id

    def _poll(self):
        if not self._job:
            return
        task_id, future, stop = self._job
        if not future.done():
            snapshot = self._tasks.snapshot(task_id)
            if self._view and self._view.job != snapshot:
                # Progress is independent of document data, history and recovery.
                from dataclasses import replace
                self._version += 1
                self._previous = self._view
                self._view = replace(self._view, revision=self._version, job=snapshot)
            return
        self._job = None
        try:
            if stop.is_set():
                raise JobCancelled()
            self._finish_result(future.result(), self._preview_requested)
        except JobCancelled:
            status, self._message = TaskStatus.CANCELLED, "Действие отменено"
        except Exception as exc:
            status, self._message = TaskStatus.FAILED, str(exc) or type(exc).__name__
        else:
            status, self._message = TaskStatus.SUCCEEDED, "Готово"
            trace = self._session.steps.trace
            if trace:
                self._message += f" · выполнено этапов {sum(not reused for _, reused in trace)} из {len(trace)}"
        self._tasks.finish(task_id, status)
        self._last_task = self._tasks.snapshot(task_id)
        self._advance()

    def run(self, provider):
        try:
            return provider.run(self)
        finally:
            self.close()

    def close(self):
        if self.plot_worker:
            self.plot_worker.close()
        if self._job:
            _, future, stop = self._job
            stop.set()
            from concurrent.futures import wait
            wait([future])
            self._poll()
        if self._recovery:
            self._recovery.release()
            self._recovery = None
        self._session.close()
