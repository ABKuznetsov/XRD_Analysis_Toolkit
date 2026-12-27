"""Shared presentation and input state of a catalog workbench."""
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Workbench:
    # Each group contains command, accessible title, icon and compact flag.
    toolbar: tuple[tuple[tuple[str, str, str, bool], ...], ...]
    assets: str
    title: str
    category: str
    structures: str
    filters: tuple[tuple[str, str, str, str, str, str], ...]
    aspects: tuple[str, ...]
    plot_menu: tuple[tuple[str, str], ...]
    order: str
    instrument: str
    phase_menu: tuple[tuple[str, str, str], ...]
    candidate_menu: tuple[tuple[str, str, str], ...]
    marked_field: str
    labels: tuple[tuple[str, str], ...]
    # Role, parameters overriding action defaults, require structures for all rows.
    reference_menu: tuple[tuple[str, str, str], ...] = ()
    phase_presets: tuple[tuple[str, tuple[tuple[str, str], ...], bool], ...] = ()
    export: str = ""
    restore: str = ""
    project_menu: tuple[str, ...] = ()
    note_action: str = ""
    series_action: str = ""
    series_section: str = ""
    point_actions: tuple[str, str] | None = None

    def plot_context(self, multi=False):
        labels = dict(self.labels)
        options = dict(self.plot_menu)
        yield "export", labels["plot_export"]
        yield "", ""
        yield "fit", labels["full_pattern"]
        yield "legend", labels["pattern_names"] if multi else options["legend"]
        if multi:
            yield "phase_mode", labels["phase_legend"]
        yield "", ""
        for key, title in self.plot_menu:
            if key not in ("legend","grid","preview"):
                yield key, title
        yield "", ""
        for key in ("hide","show","clear"):
            yield key, labels[key+"_profiles"]

    def phase_modes(self):
        labels = dict(self.labels)
        return [(k, labels["legend_"+k]) for k in ("common","individual","hidden")]

    def icon(self, name):
        return str(Path(self.assets) / f"tool-{name}.png")


def display_rectangle(width, height, aspect):
    """Fit the canvas into the free area without changing data coordinates."""
    if ":" not in aspect:
        return 0, 0, width, height
    a, b = map(float, aspect.split(":"))
    w, h = min(width, round(height*a/b)), min(height, round(width*b/a))
    return (width-w)//2, (height-h)//2, w, h


def row_order(rows, column, reverse):
    def value(i):
        text = str(rows[i][column]).lstrip("←→ ").strip().strip("~%")
        try:
            return (0, float(text.replace(",", ".")))
        except ValueError:
            return (1, text.casefold())
    used, blank = [], []
    for i, row in enumerate(rows):
        (used if row[column] not in ("", None, "—") else blank).append(i)
    return sorted(used, key=value, reverse=reverse) + blank


def score_labels(rows, *, measured, gain, state, tr):
    """Display-only hints. Keep numerical scores and card identities untouched."""
    def display(row, column):
        value = row[column]
        active = measured and gain == (column == 7)
        if value not in ("", "—", None):
            if active and str(value).endswith("%"):
                return ("→ " if gain else "← ") + str(value)
            return value
        if measured and (active or column == 6):
            if state in ("Unavailable", "Calculating…", "Error"):
                return tr(state)
            if state == "ready" and row[6] in ("", "—", None):
                return tr("Unavailable")
        if not active:
            return tr("Inactive")
        if state == "ready":
            return tr("No score" if gain else "Unavailable")
        return tr(state or "Not calculated")
    return [[*row[:6], display(row, 6), display(row, 7), *row[8:]] for row in rows]


class WorkbenchModel:
    def __init__(self, catalog):
        self.catalog = catalog
        self.spec = catalog.spec.workbench
        self.labels = dict(self.spec.labels)
        self.marking = False
        self.editing = False
        self.editable = False
        self.marks = set()
        self.detected = ()
        self.origin = None
        self.rows = []
        self.order = []
        self.sort_key = None
        self.descending = False
        self.search_options = {}
        self.active_series = None

    def update(self, item):
        key = (item.get("id"), item.get("x"))
        self.detected = item.get("presentation", {}).get("readout", {}).get("annotations", {}).get("x", ())
        self.editable = bool(self.spec.point_actions and item.get("presentation", {}).get("discrete"))
        if self.editable:
            self.detected = [u for u, v in zip(item["x"], item["y"]) if v > 0]
        if not self.editable or not self.origin or self.origin[0] != key[0]:
            self.editing = False
        if key != self.origin:
            self.marks.clear()
            self.origin = key
            self.marking = False
        data = self.catalog.data
        rows = data.get("rows", [])
        if rows and len(rows[0]) == 9:
            rows = score_labels(rows, measured="simulated" not in data and bool(item.get("x")),
                                gain=bool(data.get("selected")) and not data.get("marked"),
                                state=data.get("score_state"), tr=self.catalog.desktop.host.text)
        if self.rows != rows:
            same_list = len(self.rows) == len(rows) and all(a[:2] == b[:2] for a,b in zip(self.rows, rows))
            self.rows = rows
            if not same_list:
                self.order = list(range(len(rows)))
                self.sort_key = None
            elif self.sort_key is not None:
                self.order = row_order(rows, self.sort_key, self.descending)
        return self.ordered()

    def edit_mode(self, enabled):
        self.editing = enabled and self.editable
        if self.editing:
            self.marking = False
            self.catalog.desktop.view.status(self.labels["point_hint"])

    def edit_point(self, item, x, y, dx, dy, remove):
        """Hit-test in pixels, then send unscaled coordinates to the application."""
        desktop = self.catalog.desktop
        style = item.get("presentation", {})
        if (not self.editing or desktop.job or item.get("id") != desktop.current.selection
                or not style.get("show_observed") or style.get("hidden") or not dx or not dy):
            return
        add, delete = self.spec.point_actions
        if remove:
            distance, index = min((((u-x)/dx)**2 + ((v-y)/dy)**2, i)
                                  for i, (u, v) in enumerate(zip(item["x"], item["y"]), 1))
            if distance > 18**2:
                return
            if len(item["x"]) == 1:
                desktop.view.status(self.labels["last_point"])
                return
            action = self.catalog.actions[delete]
            params = {action.parameters[0].id: index}
        else:
            action = self.catalog.actions[add]
            y = (y - style["observed_baseline"]) / style["observed_scale"]
            params = {p.id: v for p, v in zip(action.parameters, (x, y), strict=True)}
            if any(not p.minimum <= params[p.id] <= p.maximum for p in action.parameters):
                return
        desktop.start(action, params, source="catalog")

    def ordered(self):
        return [self.rows[i] for i in self.order]

    def project_commands(self, index, *, primary=False):
        desktop = self.catalog.desktop
        entries = self.catalog.data.get("project_titles", ())
        if not 0 <= index < len(entries):
            return []
        def bind(action):
            def open_record(*_):
                desktop.start(action, {self.catalog.spec.number_field:index+1}, source="catalog")
            return open_record
        return [(self.catalog.actions[key].label, bind(self.catalog.actions[key]))
                for key in (self.spec.project_menu[:1] if primary else self.spec.project_menu)
                if desktop.client.state("action:"+key, source="catalog").enabled]

    def sort_column(self):
        return 0 if self.sort_key is None else (self.sort_key + 1) * (-1 if self.descending else 1)

    def sort(self, index):
        self.descending = not self.descending if self.sort_key == index else False
        self.sort_key = index
        self.order = row_order(self.rows, index, self.descending)
        return self.ordered()

    def source_index(self, index):
        return self.order[index] if index is not None and 0 <= index < len(self.order) else None

    def update_results(self, item, selected):
        """Keep the same candidate highlighted when new scores change the sort order."""
        source = self.source_index(selected)
        same_scan = self.origin and self.origin[0] == item.get("id")
        identity = self.rows[source][:2] if same_scan and source is not None else None
        rows = self.update(item)
        if identity and source < len(self.rows) and self.rows[source][:2] == identity:
            return rows, self.order.index(source)
        return rows, None

    def preview(self, index):
        source = self.source_index(index)
        worker = self.catalog.desktop.plot_worker
        if source is not None and worker:
            flags = self.catalog.data.get("has_cif", ())
            available = source < len(flags) and flags[source]
            if self.rows[source][0] in self.catalog.data.get("preview_sources", ()):
                available = True
            worker.preview_candidate(self.catalog.desktop, (source, *self.rows[source][:2]), available)
        return self.card(index)

    def preview_text(self, index):
        worker = self.catalog.desktop.plot_worker
        source = self.source_index(index)
        if (source is not None and worker and worker.candidate
                and worker.candidate.card == (source, *self.rows[source][:2])):
            return self.card(index)

    def card(self, index):
        i = self.source_index(index)
        if i is None:
            return ""
        return "\n".join(f"{label}   {value}" for label, value in
                         zip(self.catalog.spec.columns, self.rows[i]) if value)

    def invoke_menu(self, action):
        """Route numbered menu actions through the same row mapping as a context click."""
        field = self.catalog.spec.number_field
        if not any(p.id == field for p in action.parameters):
            return False
        for table, entries in (("candidate", self.spec.candidate_menu), ("phase", self.spec.phase_menu)):
            role = next((r for key, _, r in entries if key == action.id), None)
            if role is None or role == "prepare":  # Explicit range, not a single row.
                continue
            self.invoke_selected(table, role)
            return True
        return False

    def invoke_selected(self, table, role):
        # A score refresh may have re-sorted the rows while the popup was open.
        desktop = self.catalog.desktop
        index = desktop.view.catalog.row_index(table)
        if index is None:
            message = "Select a candidate." if table == "candidate" else "Select a phase."
            desktop.view.status(desktop.host.text(message))
            return
        self.invoke(table, index, role)

    def context(self, table, index):
        phase = table == "phase"
        entries = self.spec.phase_menu if phase else self.spec.candidate_menu
        data = self.catalog.data
        if phase and "simulated" in data:
            entries = self.spec.reference_menu + tuple(e for e in entries if e[2] in
                ("rename", "color", "project", "export", "row", "clear"))
        flags = data.get("phase_cif" if phase else "has_cif", [])
        source = index if phase else self.source_index(index)
        if source is None or not 0 <= source < len(flags):
            return []
        requires_all = {role for role,_,required in self.spec.phase_presets if required} if phase else set()
        return [(key,title,role, self.catalog.desktop.client.state("action:"+key,source="catalog").enabled
                and (flags[source] or role not in ("export","overlay","fit","project","atom","cell","size"))
                and (role not in requires_all or all(flags)))
                for key,title,role in entries if key in self.catalog.actions
                and (role != "prepare" or data.get("online"))
                and (role != "overlay" or "simulated" not in data)]

    def checked(self, role, index):
        data = self.catalog.data
        if role == "simulate":
            return data["simulated"][index]
        if role in ("simulate_all", "total_profile"):
            return data[role]
        return None

    def invoke(self, table, index, role):
        entry = next((item for item in self.context(table,index) if item[2] == role),None)
        if not entry or not entry[3]:
            return
        key,title,role,_ = entry
        action = self.catalog.actions[key]
        if not action.parameters:
            return self.catalog.trigger(key)
        if table == "phase":
            for preset, fields, _ in self.spec.phase_presets:
                if preset == role:
                    return self.catalog.trigger(key, **dict(fields))
        if role in ("fit","row","clear"):
            return self.catalog.trigger(key,index=index)
        desktop = self.catalog.desktop
        source = index if table == "phase" else self.source_index(index)
        params = {self.catalog.spec.number_field:source+1}
        if role == "prepare":
            params["count"] = 1
        if role == "replace":
            from .parameters import ChoiceParameter
            names = tuple(f"{i}. {r[0]}"[:120] for i, r in enumerate(self.catalog.data["selected"], 1))
            if not names:
                return
            if len(names) > 128 or not all(n.isprintable() for n in names):
                return desktop.start(action, params, source="catalog")
            field = action.parameters[1]
            choice = desktop.view.ask(ChoiceParameter(field.id, field.label, names, names[0]))
            if choice is None:
                return
            params[field.id] = names.index(choice) + 1
        if role in ("rename","color","export"):
            data = self.catalog.data
            value = (data["selected"][index][0] if table=="phase" else self.rows[source][1])
            if role == "color":
                value = data["colors"][index]
            extra = desktop.view.context_input(role,title,value)
            if not extra:
                return
            params.update(extra)
        desktop.start(action,params,source="catalog")

    def mark(self, index, remove=False):
        if not self.marking or self.catalog.desktop.job or index is None:
            return
        if remove and self.marks:
            self.marks.discard(min(self.marks, key=lambda j: abs(j-index)))
        elif not remove:
            self.marks.add(index)

    def select_peaks(self, clear=False):
        from bisect import bisect_left
        if self.catalog.desktop.job:
            return False
        if not clear and not self.detected:
            self.catalog.desktop.view.status(self.labels["find_first"])
            return False
        self.marks.clear()
        if not clear:
            x = self.origin[1]
            for angle in self.detected:
                i = min(len(x)-1, bisect_left(x, angle))
                if i and angle-x[i-1] < x[i]-angle:
                    i -= 1
                self.marks.add(i)
        return True

    def parameters(self, flags, lookup):
        tr = self.catalog.desktop.host.text
        values = dict(self.search_options)
        for name, first, second, a, b, both in self.spec.filters:
            left, right = flags[name]
            if not left and not right:
                raise ValueError(tr("Select {first} or {second}.").format(first=first, second=second))
            values[name] = both if left and right else a if left else b
        if self.marking and lookup:
            if not self.marks:
                raise ValueError(tr("Left-click peaks on the graph first."))
            values[self.spec.marked_field] = " ".join(str(i+1) for i in sorted(self.marks))
        return values

    def filter_summary(self):
        active = self.catalog.filters
        required = [key for key, value in active.items() if value == "required"]
        count = sum(value == "excluded" for value in active.values())
        text = " ".join(required[:7]) + (" …" if len(required) > 7 else "")
        tr = self.catalog.desktop.host.text
        summary = "   ".join(filter(None, (text, f"{count} {tr('excluded')}" if count else "")))
        return tr("Chemical filter") + "  ·  " + (summary or tr("all elements"))

    def series_names(self, view):
        import json
        return tuple(json.loads(dict(view.sections).get(self.spec.series_section, "[]")))

    def tree_rows(self, view):
        groups = {name: [] for name in self.series_names(view)}
        for i, item in enumerate(view.project_tree):
            groups.setdefault(item.group or self.labels["project"], []).append((item.id, f"{i+1:02d}  {item.name}"))
        return groups

    def members(self, name):
        return tuple(row.id for row in self.catalog.desktop.current.project_tree
                     if (row.group or self.labels["project"]) == name)

    def series_check(self, name, checked):
        ids = self.members(name)
        n = len(set(ids).intersection(checked))
        return 0 if not n else 2 if n == len(ids) else 1

    def check_series(self, name):
        desktop = self.catalog.desktop
        view = desktop.current
        ids = set(self.members(name))
        if not ids or desktop.job or len(view.project_tree) < 2:
            return
        checked = set(view.checked_ids)
        wanted = checked - ids if ids <= checked else checked | ids
        desktop.send("compare", source="plot", value=view.compare,
                     ids=[row.id for row in view.project_tree if row.id in wanted])
        desktop.refresh()

    def select_series(self, name):
        desktop = self.catalog.desktop
        if desktop.job:
            return
        if not desktop.flush_notes():
            return
        self.active_series = name
        ids = self.members(name)
        if not ids:
            desktop.sync_notes()
            return
        active = desktop.current.selection
        if desktop.send("select_many", source="project", ids=ids, active=active if active in ids else ids[0]):
            if len(desktop.current.project_tree) > 1:
                desktop.send("compare", source="plot", ids=ids, value=len(ids)>1)
            desktop.refresh()
        desktop.sync_notes()

    def selected_series(self, view):
        if self.active_series is not None and self.active_series not in self.tree_rows(view):
            self.active_series = None
        if self.active_series is not None and self.members(self.active_series) and set(self.members(self.active_series)) != set(view.selected_ids):
            self.active_series = None
        return self.active_series

    def move(self, direction, target=""):
        controller = self.catalog.desktop
        series = self.active_series or ""
        if series and series not in self.series_names(controller.current) and not any(
                row.group == series for row in controller.current.project_tree):
            return
        controller.start(self.catalog.actions[self.spec.order],
                         dict(direction=direction, series=series, target=target), source="catalog")

    def drop(self, name, key, after):
        desktop = self.catalog.desktop
        if desktop.job:
            return
        if self.active_series is not None:
            if name and name != self.active_series:
                self.move("after" if after else "before", name)
        elif key and key != desktop.current.selection:
            self.move("after" if after else "before", key)
        elif not key and name:
            target = name if name in self.series_names(desktop.current) or any(
                row.group == name for row in desktop.current.project_tree) else ""
            desktop.send("group", source="project", name=target)
            desktop.refresh()

    def reset_processing(self):
        desktop = self.catalog.desktop
        nodes = {r.id:r for r in desktop.current.project_tree}
        key = desktop.current.selection
        seen = set()
        while key in nodes and nodes[key].parent in nodes and key not in seen:
            seen.add(key)
            key = nodes[key].parent
        if seen:
            desktop.select((key,), key)
        elif self.spec.restore and desktop.client.state("action:" + self.spec.restore).enabled:
            desktop.start(self.catalog.actions[self.spec.restore], source="catalog")
        else:
            desktop.view.status(desktop.host.text("Original pattern selected."))


@dataclass(frozen=True, slots=True)
class CandidateActivity:
    state: str = "idle"
    detail: str = ""

    @property
    def colors(self):
        return self.theme_colors(False)

    def theme_colors(self, dark):
        from .palette import palette
        colors = palette(dark)
        return {"idle": (colors["panel"], colors["border"], colors["text"]),
                "busy": ("#fff0cf", "#ba914a", "#202124"),
                "complete": ("#e2f4eb", "#23997e", "#202124"),
                "error": ("#fce8ed", "#bb6578", "#202124")}[self.state]

    @classmethod
    def from_view(cls, view, count, tr):
        from ..core.task_manager import TaskStatus
        task = view.job or view.last_task
        if not task:
            return cls("idle", f"{tr('Found')} {count}" if count else "")
        if task.status == TaskStatus.CANCELLING:
            return cls("busy", tr("Cancelling…"))
        if task.status == TaskStatus.CANCELLED:
            return cls("idle", tr("Cancelled"))
        if task.status in (TaskStatus.FAILED, TaskStatus.BLOCKED):
            return cls("error", tr("Failed") + " · " + tr(view.message or task.label))
        if task.status == TaskStatus.SUCCEEDED:
            if view.preview:
                return cls("complete", tr("Preview ready"))
            if task.progress.message == "Preparing candidate list":
                return cls("complete", f"{tr('Found')} {count}   |   {tr('Loading')} 0   |   {tr('Ready')} {count}")
            return cls("complete", f"{tr(task.label)}   |   {tr('Ready')}")
        progress = task.progress
        label = tr(progress.message or task.label)
        if progress.total:
            if progress.message in ("Ranking local candidates", "Calculating Gain"):
                return cls("busy", f"{label}   |   {tr('Found')} {progress.total}   |   "
                           f"{tr('Loading')} {progress.total - progress.completed}   |   {tr('Ready')} {progress.completed}")
            label += f"   {progress.completed}/{progress.total}"
        return cls("busy", label if progress.total or label.endswith(("…","...")) else label + "…")
