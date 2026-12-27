"""Tk renderer for a record editor."""
from tkinter import ttk, simpledialog, messagebox, filedialog, Menu, StringVar


class ProfilePicker(ttk.Frame):
    """Library operations affect the draft only. The dialog owns project approval."""

    def __init__(self, parent, editor, library, tr):
        super().__init__(parent)
        self.editor, self.library, self.tr = editor, library, tr
        self.name = None
        self.index = 0
        self.columnconfigure(1, weight=1)
        ttk.Label(self, text=tr("Profile")).grid(row=0, column=0, padx=(0, 6))
        self.selector = ttk.Combobox(self, state="readonly", width=28)
        self.selector.grid(row=0, column=1, sticky="ew")
        self.selector.bind("<<ComboboxSelected>>", lambda _: self.perform("load"))
        button = ttk.Menubutton(self, text=tr("Profiles…"))
        button.grid(row=0, column=2, padx=(6, 0))
        self.menu = Menu(button, tearoff=False)
        button.configure(menu=self.menu)
        for key, title in (("new", "New profile…"), ("save", "Save to my profiles"),
                           ("import", "Import profile from file…"), ("export", "Export profile to file…"),
                           ("delete", "Delete saved profile")):
            if key in ("import", "delete"):
                self.menu.add_separator()
            self.menu.add_command(label=tr(title), command=lambda k=key: self.perform(k))
        self.delete_index = self.menu.index("end")
        ttk.Label(self, wraplength=480, text=tr(
            "Saving a profile updates only the library. Click OK to apply it to measurements."
        )).grid(row=1, column=0, columnspan=3, sticky="w", pady=(5, 0))
        self.refresh()

    def refresh(self, name=None, *, new=False):
        names = self.library.names()
        labels = [self.tr("Current project profile"), *names]
        if new:
            labels.append(self.tr("New profile"))
        self.name = name
        self.names = (None, *names)
        self.index = len(labels)-1 if new else self.names.index(name)
        self.selector.configure(values=labels)
        self.selector.current(self.index)
        editable = name is not None and self.library.can_delete(name)
        self.menu.entryconfigure(self.delete_index, state="normal" if editable else "disabled")

    def perform(self, action):
        tr = self.tr
        library = self.library
        try:
            if action == "load":
                index = self.selector.current()
                if index == self.index or not 0 <= index < len(self.names):
                    return
                name = self.names[index]
            elif action == "new":
                name = None
            elif action == "save":
                name = library.save(self.editor.values())
            elif action == "delete":
                if self.name is None or not library.can_delete(self.name):
                    return
                if not messagebox.askyesno(tr("Delete saved profile"),
                        tr("Delete saved profile “{name}”?").format(name=self.name),
                        parent=self.editor, default="no"):
                    return
                library.delete(self.name)
                name = None
            else:
                options = dict(parent=self.editor, defaultextension=".json",
                               filetypes=[(tr("Instrument profile"), "*.json")])
                if action == "export":
                    path = filedialog.asksaveasfilename(title=tr("Export instrument profile"),
                                                        initialfile="instrument_profile.json", **options)
                    if path:
                        library.export_file(path, self.editor.values())
                    return
                path = filedialog.askopenfilename(title=tr("Import instrument profile"), **options)
                if not path:
                    return
                name = library.import_file(path)
            draft = library.new() if action == "new" else library.load(name)
            self.refresh(name, new=action == "new")
            self.editor.set_fields(draft)
            self.editor.update_draft()
        except (ValueError, OSError) as exc:
            self.selector.current(self.index)
            messagebox.showwarning(tr("Instrument profile"), str(exc), parent=self.editor)


def edit_record(parent, form, tr=str, prefs=None):
    single_profile = form.library is not None and len(form.records) == 1

    class Editor(simpledialog.Dialog):
        def body(self, master):
            ttk.Label(master, text=form.action.description, wraplength=480).pack(fill="x", pady=6)
            self.picker = ttk.Combobox(master, state="readonly", width=55, values=[r["label"] for r in form.records])
            if not single_profile:
                self.picker.pack(fill="x", pady=4)
            if form.library is not None:
                self.profiles = ProfilePicker(master, self, form.library, tr)
                self.profiles.pack(fill="x", pady=4)
            self.fields, self.labels, self.hints = {}, {}, {}
            self.updating = False
            pages = ttk.Notebook(master)
            if form.pages:
                pages.pack(fill="both", expand=True)
            for title, parameters in form.pages:
                page = ttk.Frame(pages, padding=10)
                pages.add(page, text=title)
                page.columnconfigure(1, weight=1)
                for i, p in enumerate(parameters):
                    self.labels[p.id] = ttk.Label(page, text=p.label)
                    self.labels[p.id].grid(row=i, column=0, sticky="w", padx=5)
                    field = (ttk.Combobox(page, state="readonly", values=[tr(v) for v in p.choices]) if p.kind == "choice"
                             else ttk.Entry(page, width=35))
                    if getattr(p, "scientific_label", False):
                        from .tk_formula_keys import bind_indices
                        bind_indices(field, prefs)
                    if form.preview_axis and p.id == form.axis:
                        field.destroy()
                        self.offset = StringVar(self)
                        field = ttk.Spinbox(page, from_=p.minimum, to=p.maximum, increment=p.step,
                                            textvariable=self.offset, format="%.7f")
                        def refresh(*_, spec=p):
                            try:
                                value = spec.normalize(float(self.offset.get()))
                            except (TypeError, ValueError):
                                return
                            form.preview_axis(value)
                        self.offset.trace_add("write", refresh)
                        ttk.Label(page, text=tr("Observed 2θ, °")).grid(row=i+1, column=0, sticky="w")
                        ttk.Label(page, text=f"{form.point:.7f}").grid(row=i+1, column=1, sticky="w")
                        ttk.Label(page, text=tr("Reference 2θ, °")).grid(row=i+2, column=0, sticky="w")
                        target = ttk.Spinbox(page, from_=0., to=180., increment=.01, format="%.7f")
                        target.set(str(form.point))
                        target.grid(row=i+2, column=1, sticky="ew")
                        def adjust(spec=p):
                            try:
                                angle = float(target.get())
                                if not 0 <= angle <= 180:
                                    raise ValueError(tr("Reference 2θ, °"))
                                self.offset.set(str(spec.normalize(form.align(angle))))
                            except ValueError as exc:
                                messagebox.showwarning(form.action.label, str(exc), parent=self)
                        ttk.Button(page, text=tr("Align selected point"), command=adjust).grid(row=i+3, column=0)
                        ttk.Button(page, text=tr("Reset correction"), command=lambda: self.offset.set("0")).grid(row=i+3, column=1)
                    field.grid(row=i, column=1, sticky="ew", pady=3)
                    field.choices = getattr(p, "choices", ())
                    self.fields[p.id] = field
                    if form.draft:
                        if field.choices:
                            field.bind("<<ComboboxSelected>>", lambda _, k=p.id: self.update_draft(k))
                        else:
                            field.value = StringVar(self)
                            field.configure(textvariable=field.value)
                            field.value.trace_add("write", lambda *_, k=p.id: self.update_draft(k))
                if form.draft and parameters:
                    hint = ttk.Label(page, wraplength=430)
                    hint.grid(row=len(parameters), columnspan=2, sticky="ew", pady=6)
                    self.hints[parameters[0].id] = hint
            self.picker.bind("<<ComboboxSelected>>", self.load)
            self.active = None
            self.picker.current(form.initial_index)
            self.load()
            if form.drawing:
                from .record_diagram import tk_diagram
                tk_diagram(master, form, self, pages)
            if form.preview_axis:
                self.after_idle(lambda: self.geometry(f"+{parent.winfo_rootx()}+{parent.winfo_rooty()}"))
            return self.profiles.selector if single_profile else self.picker

        def buttonbox(self):
            if form.library is None:
                return super().buttonbox()
            bar = ttk.Frame(self, padding=8)
            bar.pack(fill="x")
            ttk.Button(bar, text=tr("OK"), command=self.ok, style="Action.TButton").pack(side="right")
            ttk.Button(bar, text=tr("Cancel"), command=self.cancel).pack(side="right", padx=6)
            self.bind("<Return>", self.ok)
            self.bind("<Escape>", self.cancel)

        def values(self):
            # A write trace runs before Tk updates the entry's display buffer.
            return {k: v.choices[v.current()] if v.choices else (v.value.get() if form.draft else v.get())
                    for k, v in self.fields.items()}

        def update_draft(self, changed=None):
            if self.updating or not form.draft:
                return
            draft = form.draft(form.baseline(self.active), self.values(), changed)
            self.set_fields(draft.updates)
            for key, field in self.fields.items():
                for widget in (self.labels[key], field):
                    if key in draft.hidden:
                        widget.grid_remove()
                    else:
                        widget.grid()
            for key, hint in self.hints.items():
                hint.configure(text=draft.notes.get(key, ""))

        def load(self, *_):
            if self.active is not None and form.values(self.active) != self.values():
                self.picker.current(self.active)
                messagebox.showinfo(form.action.label, tr("Apply or cancel the current edits first."), parent=self)
                return
            self.active = self.picker.current()
            self.set_fields(form.values(self.active))
            self.update_draft()

        def set_fields(self, values):
            self.updating = True
            try:
                for key, value in values.items():
                    field = self.fields[key]
                    if isinstance(field, ttk.Combobox):
                        field.current(field.choices.index(value))
                    else:
                        field.delete(0, "end")
                        field.insert(0, value)
            finally:
                self.updating = False

        def validate(self):
            try:
                self.changes = form.changes(self.picker.current(), self.values())
                return True
            except ValueError as exc:
                messagebox.showwarning(form.action.label, str(exc), parent=self)
                return False

        def apply(self):
            self.result = self.changes
    title = form.action.label + (" · " + form.records[0]["label"] if single_profile else "")
    return Editor(parent, title=title).result
