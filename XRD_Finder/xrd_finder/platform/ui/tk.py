"""Tk renderer using only the Python standard library."""
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from ..interface_model.desktop import Desktop
from ..interface_model.signal_form import SIGNAL_ACTIONS, signal_callback
from .tk_signal_form import SignalPanel, confirm_plot, scroll_panel
from .tk_formula_keys import ask_label
from ..interface_model.shortcuts import display, tk_stroke, protect_text_entry
from ..interface_model.map_view import Heatmap, MapRect


class Window:
    def __init__(self, session):
        self.root = root = tk.Tk()
        self.txt = session.text
        self.controller = Desktop(session, self)
        self.interface = self.controller.spec
        self.spec = self.interface.workspace
        self.workbench = self.controller.workbench
        if self.workbench:
            from . import tk_workbench
            from .tk_appearance import refresh
            refresh(self, session.preferences.theme, initial=True)
        if self.interface.icon:
            self.icon = tk.PhotoImage(file=self.interface.icon)
            root.iconphoto(True, self.icon)
        root.geometry(f"{min(1440, root.winfo_screenwidth())}x{min(820, root.winfo_screenheight()-70)}")
        root.minsize(680, 380)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.controls = {}
        self.batch_buttons = {}
        menu = self.menubar = tk.Menu(root)
        self.menu_labels = []
        recent = tk.Menu(menu, tearoff=False)
        def rebuild():
            recent.delete(0, "end")
            paths = session.recent.read()
            for path in paths:
                recent.add_command(label=path, command=lambda p=path: self.controller.open_recent(p))
            if paths:
                recent.add_separator()
                recent.add_command(label=self.txt('Clear list'), command=session.recent.clear)
            else:
                recent.add_command(label=self.txt('No recent projects'), state="disabled")
        recent.configure(postcommand=rebuild)
        self.menu_item(menu, "cascade", "Recent projects", menu=recent)
        self.menus, self.menu_entries = {}, {}
        for group in self.interface.menus:
            submenu = self.menus[group.id] = tk.Menu(menu, tearoff=False)
            self.menu_item(menu, "cascade", lambda key=group.id: next(g.label for g in self.interface.menus if g.id == key), menu=submenu)
        root.configure(menu=menu)
        toolbar = ttk.Frame(root, padding=6)
        toolbar.pack(fill="x")
        for cmd in self.interface.commands:
            key, label, shortcut = cmd.id, cmd.label, cmd.shortcut
            source = "menu." + cmd.menu
            submenu = self.menus[source]
            activate = self.controller.callback(source, key)
            submenu.add_command(label=label, command=activate, accelerator=display(shortcut))
            self.menu_entries[key] = (submenu, submenu.index("end"))
            if not self.workbench and self.interface.accepts("toolbar", key):
                button = ttk.Button(toolbar, text=label, command=self.controller.callback("toolbar", key))
                button.pack(side="left")
                self.controls[key] = button
            if shortcut and not self.interface.accepts("project", key):
                self.bind_key(root, shortcut, activate)
        status = ttk.Frame(root)
        status.pack(side="bottom", fill="x")
        self.info = ttk.Label(status, text=f"{self.interface.title}  ·  {self.interface.version}", padding=8)
        self.info.pack(side="left", fill="x", expand=True)
        if self.workbench:
            self.cursor = ttk.Label(status, anchor="e", padding=(8, 0))
            self.cursor.pack(side="right")
        self.panes = panes = ttk.Panedwindow(root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8)
        left, center, right = [ttk.LabelFrame(panes, text=label, padding=8)
                               for label in ((self.spec.tree_title if self.spec else self.txt('Sections')), self.txt('Content'),
                                             (self.spec.inspector_title if self.spec else self.txt('Actions')))]
        if self.workbench:
            left,center,right = [ttk.Frame(panes,padding=3) for _ in range(3)]

        for pane, weight in zip((left, center, right), (1, 5, 1)):
            panes.add(pane, weight=weight)
        self.sections = tk.Listbox(left, width=20, exportselection=False)
        self.sections.pack(fill="both", expand=True)
        self.sections.bind("<<ListboxSelect>>", self.show_section)
        if not self.workbench:
            self.details = ScrolledText(center, width=44, wrap="word")
        if self.spec:
            self.build_workspace(left, center)
            self.sections.pack_forget()
        if self.workbench:
            self.bottom.add(self.details, text=self.txt('Project data'))
        else:
            self.details.pack(fill="both", expand=not self.spec)
        if not self.interface.actions:
            ttk.Label(right, text=self.txt('Actions will appear once the application loads.'), wraplength=185).pack()
        self.catalog = None
        if self.interface.catalog:
            from .tk_catalog import CatalogView
            tools = toolbar if self.workbench else ttk.Frame(root)
            if not self.workbench:
                tools.pack(before=panes, fill="x", padx=8)
            self.catalog = CatalogView(self, right, tools)
            right = self.catalog.forms
        self.groups = {}
        self.signal_panels = {}
        if self.interface.groups:
            self.picker = picker = ttk.Combobox(right, values=self.interface.groups, state="readonly")
            picker.pack(fill="x")
            picker.current(0)
            if self.catalog:
                picker.set(self.spec.inspector_title)
            self.selection_info = ttk.Label(right, wraplength=225)
            self.selection_info.pack(fill="x", pady=6)
            buttons, viewport = scroll_panel(right)
            for name in self.interface.groups:
                self.groups[name] = ttk.Frame(buttons)
            def change_group(*_):
                for frame in self.groups.values():
                    frame.pack_forget()
                self.groups[picker.get()].pack(fill="x")
                viewport.yview_moveto(0)
            picker.bind("<<ComboboxSelected>>", change_group)
            change_group()
        for source, submenu in self.menus.items():
            for action in self.interface.actions_for(source):
                key = "action:" + action.id
                activate = self.action_callback(source, action)
                if self.catalog and action.id in (self.catalog.model.spec.search, "xrd.fit", "xrd.peaks"):
                    activate = lambda *_, k=action.id: self.catalog.trigger(k)
                submenu.add_command(label=action.label, command=activate, accelerator=display(action.shortcut))
                if action.shortcut:
                    self.bind_key(root, action.shortcut, activate)
                self.menu_entries[key] = (submenu, submenu.index("end"))
        self.preview_buttons = []
        for source in ("toolbar", "parameters"):
            for action in self.interface.actions_for(source):
                key = "action:" + action.id
                if self.workbench and source == "toolbar":
                    continue
                parent = toolbar if source == "toolbar" else self.groups.get(action.group, right)
                if source == "parameters" and action.id in SIGNAL_ACTIONS:
                    panel = self.signal_panels[action.id] = SignalPanel(self, parent, action)
                    parent = panel.frame
                button = ttk.Button(parent, text=action.label, command=self.action_callback(source, action))
                button.pack(side="left" if source == "toolbar" else "top", fill="x", pady=2)
                self.controls[key] = button
                if action.batch:
                    batch = ttk.Button(parent, text=self.txt('Apply to selected'), command=self.action_callback(source, action, batch=True))
                    batch.pack(fill="x")
                    self.batch_buttons[key] = batch
                if action.preview:
                    preview = ttk.Button(parent, text=self.txt('Preview'), command=self.action_callback(source, action, preview=True))
                    preview.pack(fill="x")
                    self.preview_buttons.append(preview)
        if self.workbench:
            tk_workbench.toolbar(self,toolbar,menu)
            from .tk_appearance import watch
            watch(self)
            tk_workbench.setup_layout(self)
            from ..interface_model.plugin_center import MENU as PLUGINS, plugin_tools
            self.plugins_menu = tk.Menu(menu,tearoff=False)
            self.menu_item(menu, "cascade", PLUGINS[0], menu=self.plugins_menu)
            self.menu_item(self.plugins_menu, "command", PLUGINS[1], command=self.plugin_center)
            entries = plugin_tools(session,self.interface)
            if entries:
                tools = tk.Menu(self.plugins_menu,tearoff=False)
                self.menu_item(self.plugins_menu, "cascade", PLUGINS[2], menu=tools)
                for action in entries:
                    key = "action:"+action.id
                    self.menu_item(tools, "command", lambda k=action.id: self.action_label(k),
                                   command=self.controller.callback(self.interface.source_for(key),key))
            if self.interface.panels:
                panels = tk.Menu(self.plugins_menu,tearoff=False)
                self.menu_item(self.plugins_menu, "cascade", PLUGINS[3], menu=panels)
                for panel in self.interface.panels:
                    self.menu_item(panels, "command", lambda s=panel.section: next(
                        p.label for p in self.interface.panels if p.section == s), command=lambda p=panel:self.reveal(p.section))
            tools_menu = tk.Menu(menu,tearoff=False)
            self.menu_item(menu, "cascade", "Tools", menu=tools_menu)
            self.tools["plugins"].configure(command=self.plugin_center)
            self.menu_item(tools_menu, "command", "History log", command=lambda:messagebox.showinfo(
                self.txt("History log"),"\n".join(f"{e.revision}  {e.action_id or e.kind}" for e in reversed(self.controller.current.events))))
            self.menu_item(tools_menu, "command", "Tutorial", command=lambda:messagebox.showinfo(
                self.txt("Tutorial"),"\n\n".join(self.txt(step.task) for step in self.controller.host.guide.steps)))
            from ..interface_model.program_settings import MENU
            from .tk_settings import ProgramDialog
            self.settings_menu = tk.Menu(menu, tearoff=False)
            self.menu_item(menu, "cascade", MENU[0], menu=self.settings_menu)
            show = lambda: ProgramDialog(self)
            self.menu_item(self.settings_menu, "command", MENU[1], command=show, accelerator=display(MENU[2]))
            self.bind_key(root, MENU[2], show)
            self.tools["settings"].configure(command=show)
            self.tools["hotkeys"].configure(command=lambda: ProgramDialog(self, "shortcuts"))
            from . import tk_database_guide
            help_menu = tk.Menu(menu, tearoff=False)
            self.menu_item(menu, "cascade", "Help", menu=help_menu)
            self.menu_item(help_menu, "command", tk_database_guide.db.TITLE, command=lambda: tk_database_guide.show(self))
        self.cancel = ttk.Button(toolbar if self.workbench else right, text=self.txt('Cancel task'), command=self.controller.cancel)
        self.controller.refresh()

    def menu_item(self, parent, kind, source, **options):
        """Track static, UI-owned menu labels. Never translate user project paths."""
        label = source if callable(source) else lambda: self.txt(source)
        parent.add(kind, label=label(), **options)
        self.menu_labels.append((parent, parent.index("end"), label))

    def action_label(self, key):
        return next(a.label for a in self.interface.actions if a.id == key)

    def bind_key(self, target, shortcut, activate):
        def handle(event):
            if protect_text_entry(shortcut) and event.widget.winfo_class() in ("Entry", "TEntry", "Text", "TCombobox"):
                return
            activate()
            return "break"
        target.bind(tk_stroke(shortcut), handle)

    def build_workspace(self, left, center):
        self.items = []
        if self.workbench:
            from . import tk_workbench
            tk_workbench.sidebar(self,left)
            self.center = ttk.Panedwindow(center, orient="vertical")
            self.center.pack(fill="both", expand=True)
            center, lower = ttk.Frame(self.center), ttk.Frame(self.center)
            self.center.add(center, weight=3)
            self.center.add(lower, weight=1)
        else:
            self.tree = tk.Listbox(left, width=20, exportselection=False, selectmode="extended")
            self.tree.pack(fill="both", expand=True)
            self.tree.bind("<<ListboxSelect>>", self.select_item)
        for cmd in self.interface.commands_for("project"):
            activate = self.controller.callback("project", cmd.id)
            if cmd.shortcut:
                self.bind_key(self.tree, cmd.shortcut, activate)
            if not self.workbench and cmd.id == "rename":
                self.tree.bind("<Double-1>", activate)
        self.compare = tk.BooleanVar(value=False)
        if not self.workbench:
            ttk.Checkbutton(left, text=self.txt('Compare'), variable=self.compare,
                        command=lambda: self.controller.toggle("compare", self.compare.get())).pack(fill="x")
        self.bounds = None
        navigation = ttk.Frame(center)
        if not self.workbench:
            navigation.pack(fill="x")
        for title, key, factor in (("−", "minus", .8), ("+", "plus", 1.25), (self.txt('Fit'), "0", None)):
            callback = lambda f=factor: self.zoom(f)
            ttk.Button(navigation, text=title, width=8, command=callback).pack(side="right")
            self.bind_key(self.root, "Ctrl+" + key, callback)
        self.bind_key(self.root, "Ctrl+equal", lambda: self.zoom(1.25))
        self.heading = ttk.Label(navigation)
        self.heading.pack(side="left")
        if self.spec.plot_controls and not self.workbench:
            options = ttk.Frame(center)
            options.pack(fill="x")
            self.plot_vars = {}
            for key, title in vars(self.spec.plot_controls).items():
                if key == "offset":
                    ttk.Label(options, text=title).pack(side="left")
                    field = ttk.Combobox(options, width=4, values=(0, 5, 10, 20, 50, 100, 150, 200), state="readonly")
                    field.set(self.controller.plot_options.offset)
                    field.bind("<<ComboboxSelected>>", lambda e: self.plot_option("offset", int(e.widget.get())))
                else:
                    v = self.plot_vars[key] = tk.BooleanVar(value=getattr(self.controller.plot_options, key))
                    field = ttk.Checkbutton(options, text=title, variable=v,
                                            command=lambda k=key: self.plot_option(k, self.plot_vars[k].get()))
                field.pack(side="left")
        self.legend = ttk.Frame(center)
        self.legend.pack(fill="x")
        self.canvas = tk.Canvas(center, width=440, height=235, background="#ffffff", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        from ..core.plot_runtime import FrameLoop
        self.frames = FrameLoop(self.draw, self.root.after, self.root.after_cancel)
        self.canvas.bind("<Configure>", lambda _: self.frames.request())
        self.canvas.bind("<Destroy>", lambda _: self.frames.close())
        self.series_cache = {}
        self.plot_dirty = True
        self._box_start = None
        self.canvas.bind("<Button-1>", self.hit)
        if self.workbench:
            self.canvas.bind("<B1-Motion>", self.drag_graph)
            self.canvas.bind("<ButtonRelease-1>", lambda e: self.drag_graph(e, finish=True))
        self.canvas.bind("<Double-1>", lambda _: self.zoom(None))
        self.canvas.bind("<MouseWheel>", self.wheel)
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            self.canvas.bind("<Button-4>", lambda e: self.zoom(1/.9, e))
            self.canvas.bind("<Button-5>", lambda e: self.zoom(1/1.1, e))
        if self.workbench:
            tk_workbench.plot_controls(self,center)
            center = lower
        self.bottom = ttk.Notebook(center)
        if self.workbench:
            tk_workbench.activity_panel(self, center)
        self.bottom.pack(fill="both" if self.workbench else "x", expand=bool(self.workbench))
        self.table = ttk.Treeview(self.bottom, show="headings", height=7, selectmode="browse")
        self.bottom.add(self.table, text=self.spec.table_title)
        self.report_page = report = ttk.Frame(self.bottom)
        self.bottom.add(report, text=self.txt('Results'))
        self.choice = ttk.Combobox(report, state="readonly")
        self.choice.pack(fill="x")
        self.choice.bind("<<ComboboxSelected>>", self.show_table)
        self.report = ttk.Treeview(report, show="headings", height=7)
        bar = ttk.Scrollbar(report, orient="horizontal", command=self.report.xview)
        bar.pack(side="bottom", fill="x")
        self.report.configure(xscrollcommand=bar.set)
        self.report.pack(fill="x")
        if self.workbench:
            self.menu_item(self.menus["menu.project"], "command", "Export CSV…", command=self.export_csv)
        else:
            ttk.Button(left, text=self.txt('Export CSV…'), command=self.export_csv).pack(fill="x")
        self.table.bind("<<TreeviewSelect>>", self.choose_point)
        if self.workbench:
            self.details = ScrolledText(self.bottom, width=44, wrap="word")
        self.details.configure(height=3)

    def export_image(self):
        path = filedialog.asksaveasfilename(defaultextension=".eps",filetypes=[("PostScript","*.eps")])
        if path:
            self.canvas.postscript(file=path,colormode="color")

    def export_csv(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        if self.bottom.select() == str(self.report_page) and self.choice.current() >= 0:
            from ..io.tables import export_table
            table = self.tables[self.choice.current()]
            try:
                export_table(path, table.headers, table.rows, indices=table.indices())
            except (OSError, ValueError) as error:
                self.error(str(error))
        elif self.current:
            self.controller.send("export_csv", source="table", path=path)

    def show_table(self, *_):
        self.report.delete(*self.report.get_children())
        if self.choice.current() < 0:
            self.report.configure(columns=())
            return
        table = self.tables[self.choice.current()]
        keys = [str(i) for i in range(len(table.headers))]
        self.report.configure(columns=keys)
        for key, name in zip(keys, table.headers):
            self.report.heading(key, text=name)
            self.report.column(key, width=110, stretch=False)
        for values in table.rows:
            self.report.insert("", "end", values=["" if v is None else v for v in values])

    def set_series(self, rows, selected):
        if not self.workbench:
            self.tree.configure(state="normal")
        self.items = rows
        snapshot = self.controller.current.project_tree
        if self.workbench:
            snapshot = (snapshot, self.catalog.model.work.series_names(self.controller.current))
        if getattr(self, "tree_snapshot", None) != snapshot:
            self.tree_snapshot = snapshot
            if self.workbench:
                from . import tk_workbench
                tk_workbench.tree(self,self.controller.current)
            else:
                self.tree.delete(0, "end")
                if rows:
                    self.tree.insert("end", *(row["name"] for row in rows))
        if self.controller.plot_changed:
            self.plot_dirty = True
            self.series_cache.clear()
            self.plot_rows = self.controller.plot_options.transform(rows,self.controller.display_ids()) if self.spec.plot_controls else rows
        if selected != getattr(self, "current", {}).get("id"):
            self.bounds = None
        self.current = {}
        for i, row in enumerate(rows):
            if row["id"] == selected:
                self.current = row
        if self.workbench:
            from . import tk_workbench
            tk_workbench.refs(self)
            self.normalize.configure(state="normal" if self.current else "disabled")
        else:
            self.tree.configure(state="disabled" if self.controller.job else "normal")
        self.heatmap = Heatmap(self.current["z"], self.current["shape"]) if "z" in self.current else None
        if self.controller.points_changed:
            self.page(self.controller.current.point or 0)
        if self.workbench:
            self.cursor.configure(text="" if self.current else self.controller.empty.get("heading", ""))
        else:
            self.heading.configure(text=self.current.get("presentation", {}).get("heading") or self.current.get("name", ""))
        if self.catalog:
            self.catalog.update(self.current or {"presentation":self.controller.empty})
        presentation = self.current.get("presentation", {})
        if self.groups:
            self.selection_info.configure(text=presentation.get("details", ""))
        legend = [(curve["label"], curve["color"]) for curve in presentation.get("curves", [])]
        if self.workbench:
            legend = []
        if getattr(self, "_legend_items", None) != legend:
            self._legend_items = legend
            for label in self.legend.winfo_children():
                label.destroy()
            for name, color in legend:
                ttk.Label(self.legend, foreground=color, text="━ " + name).pack(side="left", padx=5)

    def sync_workspace(self, view):
        if self.compare.get() != view.compare:
            self.plot_dirty = True
        self.compare.set(view.compare)
        selected = set(view.selected_ids)
        wanted = tuple(i for i, row in enumerate(self.items) if row["id"] in selected)
        if self.workbench:
            from . import tk_workbench
            if view.grid != self.grid_var.get():
                self.plot_dirty = True
            tk_workbench.sync(self,view)
        elif self.tree.curselection() != wanted:
            self.tree.selection_clear(0, "end")
            for index in wanted:
                self.tree.selection_set(index)
        if self.plot_dirty:
            self.plot_dirty = False
            self.draw()
        self.sync_point(view)

    def sync_point(self, view):
        if view.point is not None:
            row = str(view.point)
            if not self.table.exists(row):
                self.page(view.point)
            elif self.table.selection() != (row,):
                self.table.selection_set(row)
                self.table.see(row)
            self.move_marker(view.point)

    def select_item(self, *_):
        selection = self.tree.curselection()
        if not selection:
            self.sync_workspace(self.controller.current)
            return
        ids = tuple(self.items[i]["id"] for i in selection)
        previous = self.controller.current
        added = [key for key in ids if key not in previous.selected_ids]
        active = added[-1] if added else previous.selection if previous.selection in ids else ids[0]
        self.controller.select(ids, active)

    def show_series_summary(self, table):
        from .tk_series_summary import show
        show(self, table)

    def ask_name(self, command, initial):
        title, prompt = (self.txt('Name'), self.txt('New name')) if command == "rename" else (
            self.txt('Series'), self.txt('Series name (empty to ungroup)'))
        return ask_label(self.root, title, prompt, initial, self.controller.host.preferences)

    def reset_layout(self):
        from .tk_workbench import arrange
        arrange(self)

    def apply_theme(self, mode):
        from .tk_appearance import refresh
        refresh(self, mode)

    def apply_interface_settings(self, previous, prefs):
        from .tk_appearance import refresh
        self.txt = self.controller.host.text
        self.interface = self.controller.spec
        self.spec = self.interface.workspace
        self.workbench = self.controller.workbench
        if previous.language != prefs.language:
            self.retranslate()
        refresh(self, prefs.theme, ready=True)
        if hasattr(self, "note_editor") and (previous.subscript, previous.superscript) != (
                prefs.subscript, prefs.superscript):
            from .tk_formula_keys import bind_indices
            bind_indices(self.note_editor.editor, prefs)

    def action_callback(self, source, action, **options):
        if action.id in SIGNAL_ACTIONS:
            return signal_callback(self.controller, action, source,
                                   lambda: self.signal_panels[action.id].read(), from_text=True, **options)
        return self.controller.callback(source, "action:" + action.id, **options)

    def retranslate(self):
        """Only UI-owned labels change. Preserve selections, scroll, drafts and project text."""
        for parent, index, label in self.menu_labels:
            parent.entryconfigure(index, label=label())
        labels = {c.id: c.label for c in self.interface.commands}
        labels.update(("action:" + a.id, a.label) for a in self.interface.actions)
        for key, (menu, index) in self.menu_entries.items():
            menu.entryconfigure(index, label=labels[key])
        for key, button in self.controls.items():
            button.configure(text=labels[key])
        for button in self.batch_buttons.values():
            button.configure(text=self.txt("Apply to selected"))
        for button in self.preview_buttons:
            button.configure(text=self.txt("Preview"))
        for action in self.interface.actions:
            if action.id in self.signal_panels:
                self.signal_panels[action.id].retranslate(action)
        if self.groups:
            current = self.picker.current()
            self.groups = dict(zip(self.interface.groups, self.groups.values(), strict=True))
            self.picker.configure(values=self.interface.groups)
            self.picker.current(max(0, current))
        titles = dict(self.workbench.labels)
        self.cancel.configure(text=self.txt("Cancel task"))
        self.order_label.configure(text=titles["order"])
        self.project_label.configure(text=titles["project"])
        for button, key in zip(self.order_buttons, ("add", "up", "down")):
            button.configure(text=titles[key])
        if self.tree.exists("project-phases"):
            self.tree.item("project-phases", text=self.txt("Project phases"))
        if hasattr(self, "note_editor"):
            item = self.controller.notes.current
            self.note_editor.caption = self.txt("Notes") + (" · "+item.title if item else "")
            self.note_editor.fold()
        self.mode.configure(text=titles["compare" if self.controller.current.compare else "single"])
        self.aspect_label.configure(text=titles["aspect"])
        self.aspect.configure(values=self.workbench.aspects)
        self.aspect.set(self.controller.plot_options.aspect)
        self.normalize.configure(text=self.spec.plot_controls.normalize)
        self.offset_label.configure(text=self.spec.plot_controls.offset)
        self.zero.configure(text=titles["zero"])
        self.monochrome.configure(text=self.spec.plot_controls.monochrome)
        self.catalog.retranslate()
        self.bottom.tab(self.table, text=self.spec.table_title)
        self.bottom.tab(self.report_page, text=self.txt("Results"))
        self.bottom.tab(self.details, text=self.txt("Project data"))
        selected = self.bottom.select()
        if selected:
            self.candidate_list_label.configure(text=self.bottom.tab(selected, "text") + "  ▾")
        self.adapt_tools()

    def apply_graph_settings(self, prefs):
        from .tk_workbench import sync_plot_actions
        opts = self.controller.plot_options
        sync_plot_actions(self)
        self.grid_var.set(self.controller.current.grid)
        self.compare.set(self.controller.current.compare)
        self.aspect.set(opts.aspect)
        self.align.set(opts.alignment)
        if self.offset.get() != opts.offset:
            self.offset.set(opts.offset)
        self.offset_value.configure(text=f"{opts.offset}%")
        self.series_cache.clear()
        self.plot_rows = opts.transform(self.items, self.controller.display_ids())
        self.frames.request()

    def transfer_settings(self, load):
        host = self.controller.host
        dialog = filedialog.askopenfilename if load else filedialog.asksaveasfilename
        path = dialog(parent=self.root, defaultextension=".json", filetypes=[("JSON", "*.json")])
        if not path:
            return
        if load:
            if messagebox.askyesno(self.txt("Import settings"), self.txt("Replace settings, shortcuts, panel layout and presets?")):
                host.settings.import_bundle(path, self.interface)
                self.imported_layout = True
                self.status(self.txt("Settings loaded. Restart the application."))
        else:
            host.settings.export_bundle(path, self.interface)
            self.status(self.txt("Settings saved."))

    def update_message(self, text, question=False):
        if question:
            return messagebox.askyesno(self.txt("Updates"), text, parent=self.root, default="no")
        messagebox.showinfo(self.txt("Updates"), text, parent=self.root)

    def plugin_center(self, check=False):
        from .tk_plugins import PluginDialog
        PluginDialog(self,check)

    def context_input(self,role,title,value):
        from pathlib import Path
        if role=="rename":
            name = ask_label(self.root, title, self.txt("Phase name"), value, self.controller.host.preferences)
            return {"display_name":name} if name and name.strip() else None
        if role=="color":
            from tkinter.colorchooser import askcolor
            color=askcolor(color=value,title=title,parent=self.root)[1]
            return {"color":color} if color else None
        target=filedialog.asksaveasfilename(title=title,initialfile=Path(value).name+".cif",defaultextension=".cif")
        return {"directory":str(Path(target).parent),"name":Path(target).name} if target else None

    def confirm_removal(self, name):
        return messagebox.askyesno(self.txt('Project'), f"Удалить набор «{name}»?")

    def page(self, index):
        self.table.delete(*self.table.get_children())
        keys = [k for k in ("x", "y", "z") if k in self.current]
        self.table.configure(columns=keys)
        from ..workspace import column_labels
        for k, name in zip(keys, column_labels(self.spec, self.current)):
            self.table.heading(k, text=name)
            self.table.column(k, width=95, anchor="center")
        if keys:
            size = len(self.current["x"])
            start = max(0, min(index - 100, size - 200))
            for i in range(start, min(start + 200, size)):
                self.table.insert("", "end", iid=str(i), values=[self.current[k][i] for k in keys])
            self.table.selection_set(str(index))
            self.table.see(str(index))

    def choose_point(self, *_):
        rows = self.table.selection()
        if rows and self.current and not self.controller.job:
            self.controller.point(int(rows[0]))

    def sync_zero(self, enabled, checked):
        self.plot_vars["zero"].set(checked)
        self.zero.configure(state="normal" if enabled else "disabled")

    def plot_option(self, key, value):
        if self.workbench and key == "zero":
            return self.controller.display_zero(value)
        if key == "alignment":
            self.controller.labels.reset()
        self.controller.plot_options.change(key, value)
        if key in ("normalize","offset","layers","zero"):
            self.bounds = None
        self.series_cache.clear()
        self.plot_rows = self.controller.plot_options.transform(self.items,self.controller.display_ids())
        if key == "layers":
            self.set_series(self.items,self.controller.current.selection)
        self.frames.request()

    def preview_axis(self, delta):
        from dataclasses import replace
        from ..interface_model.plot_controls import EXPERIMENTAL_LAYERS
        visible = set(self.controller.display_ids())
        opts = self.controller.plot_options
        key = self.controller.current.selection
        if delta is not None:
            if not hasattr(self, "_axis_bounds"):
                self._axis_bounds = self.bounds
                self.bounds = self.bounds or getattr(self, "full", None)
            opts = replace(opts, raw_axis=key, observed=True, peak_labels=False, difference=False, sticks=True)
            visible.add(key)
        elif hasattr(self, "_axis_bounds"):
            self.bounds = self._axis_bounds
            del self._axis_bounds
        self.plot_rows = opts.transform(self.items, visible)
        if delta is not None:
            row = next(r for r in self.plot_rows if r["id"] == key)
            style = row["presentation"]
            for curve in style["draw_curves"]:
                if curve.get("layer") not in EXPERIMENTAL_LAYERS:
                    curve["x"] = row["x"]
            row["x"] = [v - delta for v in row["x"]]
            style["markers"] = [dict(g, x=[v-delta for v in g["x"]]) for g in style.get("markers", ())]
        self.series_cache.clear()
        self.frames.request()

    def wheel(self, event):
        from ..interface_model.zoom import wheel_factor
        delta = event.delta if self.root.tk.call("tk", "windowingsystem") == "aqua" else event.delta / 120
        self.zoom(wheel_factor(delta), event)

    def zoom(self, factor, event=None):
        from ..interface_model.zoom import scale_interval, xrd_range
        if self.heatmap or not getattr(self, "full", None):
            return
        if factor is None:
            self._box_start = None
            self.canvas.delete("zoom-box")
            self.bounds = None
        else:
            left, top, width, height = getattr(self, "chart_box", (16,16,
                max(20, self.canvas.winfo_width()-32), max(20, self.canvas.winfo_height()-32)))
            (a,b), y = self.bounds or self.full
            fraction = (event.x-left)/width if event else .5
            if event and not (0 <= fraction <= 1 and top <= event.y <= top+height):
                return
            x = scale_interval((a,b), a+(b-a)*fraction, factor, self.full[0][1]-self.full[0][0])
            self.bounds = (xrd_range(x) if self.workbench else x, y)
        self.frames.request()

    def drag_graph(self, event, finish=False):
        from ..interface_model.zoom import rectangle_zoom
        if self.controller.labels.drag:
            from .tk_workbench import move_label
            return move_label(self, event, finish=finish)
        if self._box_start is None:
            return
        x, y = self._box_start
        left, top, width, height = self.chart_box
        end = min(left+width, max(left, event.x)), min(top+height, max(top, event.y))
        self.canvas.delete("zoom-box")
        if not finish:
            self.canvas.create_rectangle(x, y, *end, tags="zoom-box", outline="#076bce", dash=(4,2))
            return "break"
        self._box_start = None
        bounds = rectangle_zoom(self.bounds or self.full, self.chart_box, (x, y), end)
        if bounds:
            self.bounds = bounds
            self.frames.request()
        elif abs(event.x-x)+abs(event.y-y) < 5:
            self.pick_plot_point(event)
        return "break"

    def sampled(self, x, y, lo, hi, width):
        from ..core.plot_runtime import ScreenSeries
        if len(x) <= 4 * width:
            return zip(x, y), None
        key = (id(x), id(y))
        if key not in self.series_cache:
            try:
                self.series_cache[key] = ScreenSeries(x, y)
            except ValueError:
                self.series_cache[key] = None
        series = self.series_cache[key]
        if series is None:
            return zip(x, y), None
        curve = series.visible(lo, hi, width)
        return curve.points, curve.indices

    def draw(self, *_):
        c = self.canvas
        c.delete("all")
        self.label_boxes = {}
        self.positions = []
        self.sample_ids = None
        w, h = max(20, c.winfo_width()-32), max(20, c.winfo_height()-32)
        row = getattr(self, "current", {})
        if not row:
            self.project_point = None
            if self.workbench and self.controller.empty.get("plot_bounds"):
                from .tk_workbench import draw_references
                self.heatmap = None
                draw_references(self, self.controller.empty)
                return
            c.create_text(w/2, h/2, text=self.txt('Open a project or import data'), fill="#506582")
            return
        if "z" in row:
            ny, nx = row["shape"]
            width = max(1, min(w, round(h*self.heatmap.aspect)))
            height = max(1, min(h, round(width/self.heatmap.aspect)))
            box = self.map_rect = MapRect(16+(w-width)//2, 16+(h-height)//2, width, height, nx, ny)
            data = f"P6\n{width} {height}\n255\n".encode() + self.heatmap.raster(width, height)
            self.image = tk.PhotoImage(master=c, data=data, format="PPM")
            c.create_image(box.x, box.y, image=self.image, anchor="nw")
            self.project_point = lambda i: (box.x + (i % nx + .5)*width/nx, box.y + (i // nx + .5)*height/ny)
        else:
            row = next(r for r in self.plot_rows if r["id"] == row["id"])
            x, y = row["x"], row["y"]
            self.active_plot = row
            presentation = row.get("presentation",{})
            hidden = presentation.get("hidden")
            from ..interface_model.graph_settings import style as graph_style, measured_bounds
            from . import tk_workbench
            s = graph_style(self.controller.host.preferences)
            extra = [(c.get("x", x), c["y"], c["color"], c.get("width",1.4), False)
                     for c in presentation.get("draw_curves",presentation.get("curves", []))] if not hidden else []
            discrete = []
            from ..interface_model.plot_legend import pattern_color, pattern_legend
            prefs = self.controller.host.preferences
            colors = {r["id"]: pattern_color(r, i, row["id"], prefs.accent)
                      for i, r in enumerate(self.plot_rows)}
            for other in self.plot_rows:
                style = other.get("presentation", {})
                if not other["x"] or "z" in other or style.get("hidden") or not style.get("show_observed", True):
                    continue
                color = colors[other["id"]]
                if "observed_baseline" in style:
                    discrete.append((other["x"], other["y"], style["observed_baseline"], color))
                elif other["id"] != row["id"]:
                    extra.append((other["x"], other["y"], color, s.line_width, True))
            self.full = measured_bounds(self.plot_rows, row["id"], set(self.controller.display_ids()), s)
            (a, end), (b, top) = self.bounds or self.full
            dx, dy = end-a, top-b
            left, top = 16,16
            if self.workbench:
                from . import tk_workbench
                left,top,w,h = tk_workbench.axes(self,a,b,dx,dy)
            points, self.sample_ids = self.sampled(x, y, a, a+dx, w)
            def project(u, v):
                return left+w*(u-a)/dx, top+h*(1-(v-b)/dy)
            self.positions = [project(u, v) for u, v in points]
            def curve(points, color, width=1.45):
                if len(points)<2:
                    return
                if not self.workbench:
                    c.create_line(points,fill=color,width=1.3)
                else:
                    from .tk_workbench import clipped
                    for line in clipped(points,self.chart_box):
                        c.create_line(line,fill=color,width=width)
            def observed(points, color):
                if s.observed_draw_mode != "Scatter":
                    curve(points, color, s.line_width)
                if s.observed_draw_mode != "Line":
                    radius = max(1., s.line_width)
                    for px, py in points:
                        if left <= px <= left+w and top <= py <= top+h:
                            c.create_oval(px-radius, py-radius, px+radius, py+radius, fill=color, outline="")
            for tx, ty, base, color in discrete:
                for u, v in zip(tx, ty):
                    curve([project(u, base), project(u, v)], color, s.line_width)
            if not hidden and presentation.get("show_observed", True) and "observed_baseline" not in presentation:
                observed(self.positions, colors[row["id"]])
            for tx, ty, color, thickness, is_scan in extra:
                samples, _ = self.sampled(tx, ty, a, a+dx, w)
                coords = [project(u, v) for u, v in samples]
                if is_scan:
                    observed(coords, color)
                else:
                    curve(coords, color, thickness)
            from ..interface_model.plot_legend import marker_symbols
            for other in self.plot_rows:
                for color, points, part, diameter in marker_symbols(other, s.marker_size):
                    for angle, value in points:
                        u, v = project(angle, value)
                        if left<=u<=left+w and top<=v<=top+h:
                            tk_workbench.marker(c, u, v, color, s, "assignments", part=part, diameter=diameter)
            if self.workbench:
                if not hidden:
                    for segment, thickness in zip(presentation.get("sticks",()), presentation.get("stick_widths",())):
                        u, v1, v2, color = segment
                        curve([project(u,v1),project(u,v2)],color,thickness)
                    for (u,title,color), height in zip(presentation.get("labels",()), presentation.get("label_heights",())):
                        lx,py=project(u,height)
                        if left<=lx<=left+w and top<=py<=top+h:
                            c.create_text(lx,py-5,text=title,anchor="s",fill=color,font=("Helvetica",s.legend_font_size))
                visible = set(self.controller.display_ids())
                names = [(r, colors[r["id"]]) for r in self.plot_rows if r["id"] in visible]
                if self.controller.current.compare:
                    tk_workbench.draw_series_labels(self,names,(b,b+dy),left,top,w,h)
                else:
                    entries = pattern_legend(names,False,self.controller.plot_options.phase_mode)
                    tk_workbench.draw_legend(self,entries,left,top,w)
            for i in range(0 if self.workbench else 6):
                c.create_text(16+i*w/5, h+23, text=f"{a+i*dx/5:.4g}", fill="#344054")
            self.project_point = lambda i: project(x[i], y[i])
            if self.workbench:
                self.catalog.draw_marks()
        self.move_marker(self.controller.current.point or 0)

    def move_marker(self, index):
        if not getattr(self,"project_point",None) or not self.current:
            return
        x, y = self.project_point(index)
        if self.workbench:
            self.canvas.delete("marker")
            if self.active_plot.get("presentation", {}).get("hidden"):
                return
            left,top,width,height = self.chart_box
            if left<=x<=left+width and top<=y<=top+height and index:
                self.canvas.create_oval(x-4,y-4,x+4,y+4,fill="#ed752d",outline="white",tags="marker")
            return
        values = self.current.get("presentation", {}).get("readout")
        if values:
            from ..interface_model.plot_controls import readout
            text = readout(values, self.current["x"][index], self.current["y"][index])
            title = self.current.get("presentation", {}).get("heading", "")
            self.heading.configure(text=f"{title}   {text}".strip())
        self.canvas.delete("marker")
        self.canvas.create_oval(x-4, y-4, x+4, y+4, fill="#ed752d", outline="white", tags="marker")

    def hit(self, event):
        if self.controller.job:
            return
        if self.workbench and (self.catalog.model.work.marking or self.catalog.model.work.editing):
            return self.catalog.mark(event,False)
        if self.workbench:
            from .tk_workbench import begin_label
            self._box_start = None
            if begin_label(self, event):
                return "break"
            if not self.heatmap and hasattr(self, "chart_box"):
                left, top, width, height = self.chart_box
                if left <= event.x <= left+width and top <= event.y <= top+height:
                    self._box_start = event.x, event.y
                return "break"
        self.pick_plot_point(event)

    def pick_plot_point(self, event):
        if self.heatmap:
            cell = self.map_rect.cell(event.x, event.y)
            if cell:
                self.controller.point(cell[1] * self.map_rect.columns + cell[0], "plot")
        elif self.positions:
            index = min(range(len(self.positions)), key=lambda i:
                        (self.positions[i][0]-event.x)**2 + (self.positions[i][1]-event.y)**2)
            self.controller.point(self.sample_ids[index] if self.sample_ids is not None else index, "plot")

    def show_section(self, *_):
        selection = self.sections.curselection()
        text = self.contents[self.sections.get(selection[0])] if selection else self.txt('No data in project.')
        if self.spec:
            text = self.current.get("name", "") + "\n" + "\n".join(f"{key}    {value}" for key, value in self.contents.items())
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    def render(self, title, enabled, contents, busy):
        self.root.title(title)
        if self.catalog:
            self.catalog.render(enabled, busy)
        if self.workbench:
            self.tree.state(["disabled" if busy else "!disabled"])
            for i, button in enumerate(self.order_buttons):
                live = self.items or (not i and self.workbench.series_action)
                button.configure(state="normal" if live and not busy else "disabled")
            for key,b in self.tools.items():
                live = key in ("new","open","save","import","settings","plugins","hotkeys","help","database","layout","options","identify") or self.items
                if key=="fit" and self.controller.empty.get("reference_layers"):
                    live = True
                b.configure(state="normal" if not busy and live and enabled.get(key, True) else "disabled")
        elif self.spec:
            self.tree.configure(state="disabled" if busy else "normal")
        for key, (menu, index) in self.menu_entries.items():
            menu.entryconfigure(index, state="normal" if not busy and enabled.get(key, True) else "disabled")
        for key, button in self.controls.items():
            button.configure(state="normal" if not busy and enabled.get(key, True) else "disabled")
        for key, button in self.batch_buttons.items():
            button.configure(state="normal" if self.controller.client.state(key, batch=True).enabled else "disabled")
        if busy:
            self.cancel.pack(side="bottom", fill="x")
        else:
            self.cancel.pack_forget()
        selected = self.sections.curselection()
        name = self.sections.get(selected[0]) if selected else None
        self.contents = contents = dict(contents)
        if self.spec:
            tables = self.controller.client.tables()
            if tables != getattr(self, "tables", None):
                self.tables = tables
                self.choice.set("")
                self.choice.configure(values=[t.title for t in tables])
                if tables:
                    self.choice.current(len(tables)-1)
                self.show_table()
        for panel in self.interface.panels:
            if panel.section in contents and panel.label not in contents:
                contents[panel.label] = contents.pop(panel.section)
        self.sections.delete(0, "end")
        if contents:
            self.sections.insert("end", *contents)
            self.sections.selection_set(list(contents).index(name) if name in contents else 0)
        self.show_section()

    def reveal(self, section):
        if self.catalog and section == "entry_cards":
            self.catalog.show_entry()
            return
        if self.catalog and section == "candidates":
            self.bottom.select(self.catalog.pane)
            return
        if self.spec and section == "results":
            self.bottom.select(self.report_page)
        self.sections.selection_clear(0, "end")
        if section not in self.contents:
            section = next((p.label for p in self.interface.panels if p.section == section), section)
        if section in self.contents:
            self.sections.selection_set(list(self.contents).index(section))
        self.show_section()

    def close(self):
        if self.controller.may_close():
            if self.workbench and not getattr(self,"imported_layout",False):
                from .tk_workbench import save_layout
                save_layout(self)
            self.controller.host.discard_draft()
            self.root.destroy()

    def ask_recovery(self, label):
        return messagebox.askyesnocancel(self.txt('Recovery'),
            f"Восстановить документ в отдельном проекте?\n{label}\n"
            "«Нет» удалит рабочую копию. «Отмена» оставит её до следующего запуска.")

    def confirm_preview(self, text):
        plot = self.controller.client.preview_plot()
        if plot:
            return confirm_plot(self, text, plot)
        return messagebox.askyesno(self.txt('Apply result?'), text)

    def confirm_alignment(self, text, decided):
        if self.root.grab_current() or not self.root.winfo_viewable():
            return False
        dialog = tk.Toplevel(self.root)
        dialog.title(self.txt("Confirm peak alignment"))
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=text, wraplength=460, justify="left").pack(fill="x", pady=(0, 18))
        buttons = ttk.Frame(body)
        buttons.pack(anchor="e")
        def finish(value=None):
            dialog.destroy()
            decided(value)
        ttk.Button(buttons, text=self.txt("Cancel"), command=finish).pack(side="left")
        ttk.Button(buttons, text=self.txt("Continue"), command=lambda: finish("accept")).pack(side="left", padx=8)
        reject = ttk.Button(buttons, text=self.txt("Reject"), command=lambda: finish("reject"), default="active")
        reject.pack(side="left")
        dialog.protocol("WM_DELETE_WINDOW", finish)
        dialog.bind("<Escape>", lambda _: finish())
        dialog.bind("<Return>", lambda _: reject.invoke())
        dialog.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
        dialog.grab_set()
        reject.focus_set()
        return True

    def confirm(self, *_):
        return messagebox.askyesnocancel(self.txt('Project'), self.txt('Save changes before closing?'))

    def pick_path(self, save):
        suffix = self.interface.suffix
        dialog = filedialog.asksaveasfilename if save else filedialog.askopenfilename
        return dialog(defaultextension=suffix, filetypes=[(self.txt('Projects'), "*" + suffix)])

    def pick_revision(self, versions):
        labels = "\n".join(v.label for v in versions[:12])
        return simpledialog.askinteger(self.txt('History'), labels + self.txt('\n\nRevision'), minvalue=1,
                                       maxvalue=versions[0].number)

    def edit_record(self, form):
        from .tk_record import edit_record
        return edit_record(self.root, form, self.txt, self.controller.host.preferences)

    def ask(self, spec):
        if getattr(spec, "scientific_label", False):
            return ask_label(self.root, self.txt("Parameters"), spec.label, str(spec.default), self.controller.host.preferences)
        if spec.kind == "directory":
            return filedialog.askdirectory(title=spec.label, mustexist=True) or None
        if spec.kind in {"file", "table"}:
            return filedialog.askopenfilename(title=spec.label, filetypes=[(self.txt('Files'), spec.pattern)]) or None
        if spec.kind == "choice":
            labels = [self.txt(v) for v in spec.choices]
            class Pick(simpledialog.Dialog):
                def body(self, master):
                    ttk.Label(master, text=spec.label).pack()
                    self.box = ttk.Combobox(master, state="readonly", values=labels)
                    self.box.current(spec.choices.index(spec.default))
                    self.box.pack()
                    return self.box

                def apply(self):
                    self.result = spec.choices[self.box.current()]
            return Pick(self.root, title=self.txt('Parameters')).result
        choices = ""
        return simpledialog.askstring(self.txt('Parameters'), spec.label + choices, initialvalue=str(spec.default))

    def later(self, callback):
        self.root.after(50, callback)

    def error(self, text):
        messagebox.showerror(self.txt('Error'), text)

    def show_activity(self, activity):
        from .tk_workbench import show_activity
        show_activity(self, activity)

    def status(self, text):
        self.info.configure(text=text)


def launch(session):
    window = Window(session)
    from ..startup_handshake import StartupHandshake
    signal = StartupHandshake.from_environment()
    window.root.withdraw()
    signal.mark_prepared()
    signal.wait_until_show(window.root.update)
    window.root.deiconify()
    window.controller.ready()
    signal.mark_ready()
    if window.workbench:
        from .tk_database_guide import schedule
        schedule(window)
    window.root.mainloop()
    return 0
