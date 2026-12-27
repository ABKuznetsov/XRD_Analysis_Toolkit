"""Common presenter. Renderers supply dialogs, drawing and scheduling only."""
from .frontend import FrontendPatch
from .interaction import Interaction, Update
from .project_close import ProjectClose


def parse_value(spec, text):
    if spec.kind == "number":
        return float(text)
    if spec.kind == "integer":
        return int(text)
    return text


class Desktop:
    def __init__(self, host, view):
        self.host = host
        self.client = Interaction(host)
        self.spec = self.client.spec
        from .plot_legend import LabelLayout
        self.labels = LabelLayout()
        self.axis_preview = False
        self.plot_worker = getattr(host, "plot_worker", None) if hasattr(view, "later") else None
        self.expanded = set()
        self.document_key = None
        self.view = view
        from .tree_notes import TreeNotes
        self.notes = TreeNotes(self)
        self.close = ProjectClose()
        self.rendered = None
        from .plot_controls import PlotOptions
        self.plot_options = PlotOptions()
        self.workbench = self.spec.catalog.workbench if self.spec.catalog else None
        if self.workbench:
            from .graph_settings import graph_values
            self.plot_options.configure(graph_values(host.preferences), self.workbench)
        self._display_cache = {}
        self._display_version = None
        self._points = self._plot = None
        self._references = ((), False)
        self._measured_options = None
        self._active_plot = {}
        self._alignment_seen = set()
        self._alignment_open = False

    @property
    def current(self):
        return self.client.current

    def ready(self):
        try:
            self.host.mark_ready(self.view.ask_recovery)
        except Exception as exc:
            self.view.error(f"Ошибка восстановления · {exc}")
        self.refresh()
        from .update_dialog import run
        run(self.view, "startup")

    @property
    def job(self):
        return self.current.job

    def sync_notes(self):
        self.notes.sync()

    def flush_notes(self):
        return self.notes.flush()

    def commit_notes(self):
        if self.flush_notes():
            self.refresh()

    def send(self, key, *, source=None, **args):
        if key not in ("point", "cancel") and not self.flush_notes():
            return False
        return self._report(self.client.send(key, args, source=source))

    def _report(self, receipt):
        if receipt.status != "accepted":
            self.view.error(receipt.message)
            return False
        return True

    def expand_series(self, name, opened):
        if not name or (name in self.expanded) == opened:
            return
        (self.expanded.add if opened else self.expanded.discard)(name)
        if self.document_key:
            from ..component_store import atomic
            import json
            try:
                atomic(self.tree_file, json.dumps(sorted(self.expanded)).encode())
            except OSError as exc:
                self.view.status(str(exc))

    def load_layout(self):
        import json
        key = self.host.workspace_key()
        if key == self.document_key and self.current.command not in ("open", "new"):
            return
        self.labels.reset()
        self.document_key = key
        self._alignment_seen.clear()
        self.expanded.clear()
        if key:
            self.tree_file = self.host.settings_path("desktop.ini").parent / "trees" / (key+".json")
            try:
                names = json.loads(self.tree_file.read_bytes())
                if isinstance(names, list):
                    self.expanded.update(n for n in names if isinstance(n, str))
            except (OSError, ValueError):
                pass

    def workspace_rows(self):
        """Reuse displayed rows while their application inputs remain unchanged."""
        view = self.current
        visible = set(view.visible_ids)
        slots = {key: (key, key != view.selection and hasattr(self.host, "read_comparison"))
                 for key in visible}
        revisions = (self.host.display_revisions(slots.values()) if hasattr(self.host, "display_revisions")
                     else dict.fromkeys(slots.values(), view.data_revision))
        # Visible rows are already retained by the chart. Never evict them while
        # traversing a long series. Keep only a few small inactive rows for navigation.
        keep = {}
        if self._display_version == view.data_revision:
            for slot, cached in reversed(self._display_cache.items()):
                if slot not in revisions and len(cached[1]["x"]) <= 50000:
                    keep[slot] = cached
                    if len(keep) == 3:
                        break
        self._display_version = view.data_revision
        cache = dict(reversed(keep.items()))
        rows = []
        active = {}
        for node in view.project_tree:
            if node.id not in visible:
                row = dict(id=node.id, name=node.name, x=[], y=[],
                           metadata=dict(group=node.group, parent=node.parent))
                if node.kind == "image":
                    row["z"] = []
            else:
                slot = slots[node.id]
                cached = self._display_cache.get(slot)
                if cached and cached[0] == revisions[slot]:
                    row = cached[1]
                else:
                    load = self.host.read_comparison if slot[1] else self.host.read_data
                    row = load(node.id)
                cache[slot] = revisions[slot], row
            if self.plot_worker and node.id in visible:
                row = self.plot_worker.apply(row)
            if node.id == view.selection:
                active = row
            rows.append(row)
        self._display_cache = cache
        self.empty = self.host.empty_presentation() if not rows and hasattr(self.host, "empty_presentation") else {}
        if self.plot_worker and self.empty:
            self.empty = self.plot_worker.apply_references(self.empty)
        if self.workbench:
            catalog = self.empty.get("catalog", {})
            current = (tuple(catalog.get("simulated", ())), catalog.get("total_profile", False))
            opts = self.plot_options
            if current[0] and self._measured_options is None:
                self._measured_options = {k:getattr(opts,k) for k,_ in self.workbench.plot_menu
                                          if k not in ("legend","grid")}
                opts.show_profiles(False)
            opts.reference_selection(self._references, current)
            if not current[0] and self._measured_options is not None:
                for key, value in self._measured_options.items():
                    opts.change(key, value)
                self._measured_options = None
            self._references = current
        from ..workspace import column_labels
        coordinates = ("id", "x", "y", "z", "shape")
        points = ([active.get(k) for k in coordinates], column_labels(self.spec.workspace, active))
        presentation = active.get("presentation", {})
        if self.workbench:
            self._active_plot = presentation
        scan_fields = ("phase_legend", "markers", "zero", "correct_zero", "visual_zero")
        plot = (points, self.empty.get("reference_layers"), self.empty.get("reference_lines"), view.compare, [presentation.get(k) for k in ("observed", "curves", "markers", "readout", "zero", "name", "candidate", "calibration", "phase_lines", "unknown")],
                [(r["name"], *(r.get("presentation", {}).get(k) for k in scan_fields), *(r.get(k) for k in coordinates))
                 for r in rows if r["id"] in visible], self.display_ids())
        self.points_changed = points != self._points
        self.plot_changed = plot != self._plot
        self._points, self._plot = points, plot
        return rows

    def refresh(self, *, retranslate=False):
        self.client.sync()
        current = self.current
        if not retranslate and self.rendered and self.rendered.revision == current.revision:
            return
        patch = FrontendPatch.between(self.rendered, current)
        if self.workbench and (not self.rendered or patch.affects("data_revision", "project_has_path")):
            self.load_layout()
        update = Update(current, patch)
        if self.spec.workspace:
            if self.plot_worker and (update.needs_data or patch.affects("job")):
                self.plot_worker.schedule(self)
            if update.needs_data or retranslate:
                self.view.set_series(self.workspace_rows(), current.selection)
            if update.needs_data or retranslate or patch.affects("selected_ids", "grid", "compare", "checked_ids"):
                if hasattr(self.view, "sync_workspace"):
                    self.view.sync_workspace(current)
            elif patch.affects("point"):
                if hasattr(self.view, "sync_point"):
                    self.view.sync_point(current)
                elif hasattr(self.view, "sync_workspace"):
                    self.view.sync_workspace(current)
        busy_changed = not self.rendered or bool(current.job) != bool(self.rendered.job)
        if retranslate or busy_changed or patch.affects("title", "sections", "previews", "events", "unavailable",
                                         "preview", "selected_ids", "selection"):
            contents, reveal = self.client.contents()
            enabled = dict.fromkeys(dict(current.unavailable), False)
            if self.workbench and not self._active_plot.get("alignment_proposal"):
                enabled["action:xrd.resolve_alignment"] = False
            self.view.render(current.title, enabled, contents, current.job is not None)
            if patch.affects("events") and reveal and hasattr(self.view, "reveal"):
                keep_list = self.workbench and current.source == "catalog" and any(
                    role == "fit" and current.command == "action:" + key
                    for key, _, role in self.workbench.phase_menu)
                if not keep_list:
                    self.view.reveal(reveal)
        elif patch.affects("point") and hasattr(self.view, "update_lesson"):
            self.view.update_lesson()
        if self.workbench and (retranslate or patch.affects("job", "last_task", "selection", "data_revision", "preview")):
            if hasattr(self.view, "show_activity"):
                from .catalog_workbench import CandidateActivity
                count = len(self.view.catalog.model.work.rows)
                activity = CandidateActivity.from_view(current, count, self.host.text)
                notice = self.view.catalog.model.data.get("notice")
                if notice and activity.state in ("idle", "complete") and not current.preview:
                    activity = CandidateActivity(activity.state, self.host.text(notice))
                if activity.state == "complete" and current.last_task:
                    duration = current.last_task.elapsed_seconds
                    if duration is not None:
                        elapsed = f"{duration:.2f} {self.host.text('s')}"
                        activity = CandidateActivity(activity.state, f"{elapsed}   |   {activity.detail}")
                self.view.show_activity(activity)
        self.rendered = current
        self.sync_notes()
        if self.workbench and (retranslate or update.needs_data or patch.affects("job", "preview", "unavailable")):
            self.sync_zero()
            self._offer_alignment()

    def sync_zero(self):
        if hasattr(self.view, "sync_zero"):
            enabled = bool(self.current.selection and not self._active_plot.get("discrete")
                           and self.client.state("action:xrd.display_zero").enabled)
            self.view.sync_zero(enabled, bool(self._active_plot.get("correct_zero")))

    def display_zero(self, value):
        """Only change the active scan, even when a whole series is checked."""
        key = "action:xrd.display_zero"
        if self.client.state(key).enabled:
            self.send(key, enabled="on" if value else "off", visual=self._active_plot.get("visual_zero", 0.))
            self.refresh()
        self.sync_zero()

    def edit_display_zero(self, *_):
        if self.client.state("action:xrd.display_zero").enabled:
            self.start(next(a for a in self.spec.actions if a.id == "xrd.display_zero"))
        return "break"

    def _alignment_target(self):
        proposal = self._active_plot.get("alignment_proposal")
        if (proposal and self.current.selection and not self.axis_preview
                and self.client.state("action:xrd.resolve_alignment").enabled):
            return self.document_key, self.current.selection, proposal["signature"]

    def _offer_alignment(self, *, manual=False):
        """Wait for an idle desktop and revalidate the scan before showing and applying."""
        if self._alignment_open or not hasattr(self.view, "confirm_alignment"):
            return
        target = self._alignment_target()
        if not target or (not manual and target in self._alignment_seen):
            return
        self._alignment_open = True

        def decided(decision):
            self.refresh()
            self._alignment_open = False
            if decision in ("accept", "reject") and target == self._alignment_target() and self.flush_notes():
                key = "action:xrd.resolve_alignment"
                params = dict(decision=decision, signature=target[2])
                if self._report(self.client.send(key, params, source=self.spec.source_for(key), background=True)):
                    self.poll()
                else:
                    self.refresh()
            self._offer_alignment()

        def show():
            self.refresh()
            if target != self._alignment_target():
                decided(None)
                return
            proposal = self._active_plot["alignment_proposal"]
            name = next(item.name for item in self.current.project_tree if item.id == target[1])
            tr = self.host.text
            text = "\n".join((name, "",
                f"{tr('Proposed zero shift')}  {proposal['zero']:+.3f}°",
                f"{tr('Estimated zero uncertainty')}  {proposal['sigma']:.3f}°", "",
                tr("This correction exceeds 0.500°. Check phase alignment and instrument calibration."),
                tr("Continue to apply the proposed shift and cell, or reject these changes.")))
            self._alignment_seen.add(target)
            if self.view.confirm_alignment(text, decided) is False:
                # Another modal editor is still open.
                self._alignment_seen.discard(target)
                self.view.later(show)

        self.view.later(show)

    def select(self, ids, active):
        if not self.job and ids:
            self.send("select_many", source="project", ids=tuple(ids), active=active)
            self.refresh()
            self.sync_notes()

    def point(self, index, source="table"):
        if not self.job and index != self.current.point:
            self.send("point", source=source, index=index)
            self.refresh()

    def plot_command(self, key, value=None):
        """Route layer commands without changing scientific inputs or removing phases."""
        if key == "clear":
            self.view.plot_option("hide", False)
            action = "action:xrd.clear_overlay"
            source = self.spec.source_for(action)
            if source and not self.job:
                self.callback(source, action)()
            return
        flags, total = self._references
        if flags and value and ((key == "total" and not total) or
                                (key == "individual" and not any(flags))):
            role = "total_profile" if key == "total" else "simulate_all"
            action = next(a for a,_,r in self.workbench.reference_menu if r == role)
            self.callback("catalog", "action:"+action)()
            return
        self.view.plot_option(key, value)

    def display_ids(self):
        view = self.current
        if self.workbench and view.compare:
            return tuple(n.id for n in view.project_tree if n.id in view.checked_ids)
        return view.visible_ids

    def check(self, key):
        if self.job:
            return
        view = self.current
        wanted = set(view.checked_ids) ^ {key}
        self.send("compare", source="plot", ids=[r.id for r in view.project_tree if r.id in wanted],
                  value=view.compare)
        self.refresh()

    def toggle(self, command, value):
        if not self.job:
            options = {"ids": self.current.checked_ids} if self.workbench and command == "compare" else {}
            self.send(command, source="plot", value=value, **options)
            self.refresh()

    def project_command(self, command, *, source="project"):
        if not self.flush_notes():
            return
        if command not in {c.id for c in self.spec.commands_for("project")}:
            raise ValueError(f"Unknown project edit: {command}")
        if not self.client.state(command, source=source).enabled:
            return
        row = next(i for i in self.current.project_tree if i.id == self.current.selection)
        revision = self.current.revision
        args = {}
        if command in ("rename", "group"):
            name = self.view.ask_name(command, row.name if command == "rename" else row.group)
            if name is None or command == "rename" and not name.strip():
                return
            args["name"] = name
        elif command == "delete" and not self.view.confirm_removal(row.name):
            return
        self._report(self.client.send(command, args, source=source, expected_revision=revision))
        self.refresh()

    def callback(self, source, key, *, values=None, batch=False, preview=False):
        """Bind menus, shortcuts and buttons once. Always check the live selection."""
        if not self.spec.accepts(source, key):
            raise ValueError(f"No binding for {source} / {key}")
        def activate(*_event):
            action = next((a for a in self.spec.actions if "action:" + a.id == key), None)
            if not self.client.state(key, source=source, batch=batch).enabled:
                return
            if action:
                if (self.workbench and source.startswith("menu.") and not (batch or preview)
                        and self.view.catalog.model.work.invoke_menu(action)):
                    return
                self.start(action, values() if values else None, source=source, batch=batch, preview=preview)
            elif self.spec.accepts("project", key):
                self.project_command(key, source=source)
            elif key == "cancel":
                self.cancel()
            else:
                self.dispatch(key, source=source)
        return activate

    def save(self, *, new=False, source=None):
        if new or not self.current.project_has_path:
            path = self.view.pick_path(True)
            if not path:
                return False
            ok = self.send("save_as", source=source if new else "menu.project", path=path)
        else:
            ok = self.send("save", source=source)
        self.refresh()
        return ok

    def may_close(self):
        if not self.flush_notes():
            return False
        if self.job:
            self.view.status("Отмените задачу или дождитесь её завершения.")
            return False
        ok = self.close.request(needs_save=self.current.project_modified, revision=lambda: self.current.revision,
                                ask=self.view.confirm, save=self.save)
        return ok or self.close.saved(self.current.project_modified)

    def open_recent(self, path):
        if not self.job and self.may_close():
            self.send("open", path=path)
            self.refresh()

    def dispatch(self, command, *, source=None):
        if self.job:
            return
        try:
            if command == "series_summary":
                if self.flush_notes():
                    self.refresh()
                    self.view.show_series_summary(self.client.series_summary())
                return
            if command in ("save", "save_as"):
                self.save(new=command == "save_as", source=source)
            elif command == "open":
                path = self.view.pick_path(False)
                if path and self.may_close():
                    self.send(command, source=source, path=path)
            elif command == "history":
                versions = self.host.history()
                if not versions:
                    self.view.status("В этом формате нет сохранённых версий.")
                    return
                revision = self.view.pick_revision(versions)
                if revision and self.may_close():
                    self.send(command, source=source, revision=revision)
            elif command != "new" or self.may_close():
                self.send(command, source=source)
            self.refresh()
        except Exception as exc:
            self.view.error(str(exc))

    def start(self, action, values=None, *, preview=False, targets=None, batch=False, source=None):
        if action.id == "xrd.resolve_alignment":
            self._offer_alignment(manual=True)
            return
        if not self.flush_notes():
            return
        revision = self.current.revision
        if not self.client.state("action:" + action.id, batch=batch).enabled:
            return
        try:
            params = dict(values or {})
            if self.workbench and action.id == self.workbench.export and not params.get("sort_column"):
                params["sort_column"] = self.view.catalog.model.work.sort_column()
            if action.editor:
                from .record_editor import RecordForm
                form = RecordForm(action, self.host.read_records(action.id), params)
                form.draft = self.host.record_draft(action.id)
                form.library = self.host.record_library(action.id, form)
                if action.editor.diagram:
                    form.drawing = self.host.record_diagram(action.id)
                if form.axis and hasattr(self.view, "preview_axis"):
                    row = self.host.read_data(self.current.selection)
                    form.point = row["x"][self.current.point or 0]
                    original = float(form.values(0)[form.axis])
                    form.preview_axis = lambda value: self.view.preview_axis(value - original)
                    try:
                        self.axis_preview = True
                        form.preview_axis(original)
                        params = self.view.edit_record(form)
                    finally:
                        self.axis_preview = False
                        self.view.preview_axis(None)
                else:
                    params = self.view.edit_record(form)
                if params is None:
                    return
            for spec in action.parameters:
                if not action.editor and spec.id not in params:
                    if (self.workbench and action.id == self.workbench.order
                            and params.get("direction") in ("up", "down") and spec.id in ("series", "target")):
                        params[spec.id] = (self.view.catalog.model.work.active_series or "") if spec.id == "series" else ""
                        continue
                    if action.placement == "import" and spec.kind == "choice":
                        continue
                    value = self.view.ask(spec)
                    if value is None:
                        return
                    params[spec.id] = parse_value(spec, value)
            source = source or self.spec.source_for("action:" + action.id)
            if self._report(self.client.send("action:" + action.id, params, source=source, background=True,
                                             preview=preview or action.confirm_preview, targets=targets, batch=batch, expected_revision=revision)):
                self.poll()
            else:
                self.refresh()
        except Exception as exc:
            self.view.error(str(exc))

    def cancel(self):
        if self.job:
            self.send("cancel", source="jobs")
            self.refresh()

    def poll(self):
        self.refresh()
        task = self.current.job
        if task:
            progress = task.progress
            count = f"  {progress.completed}/{progress.total}" if progress.total else ""
            self.view.status(self.host.text(progress.message or task.label) + count)
            self.view.later(self.poll)
        elif self.current.preview:
            accept = self.view.confirm_preview(self.current.preview)
            self.send("accept_preview" if accept else "discard_preview", source="jobs")
            self.refresh()
        else:
            message = self.current.message
            if self.workbench and message.startswith("Готово"):
                message = message.replace("Готово · выполнено этапов", self.host.text("Ready · steps computed")).replace(" из ", self.host.text(" of ")).replace("Готово",self.host.text("Ready"))
            self.view.status(self.host.text(message))
