"""Tk widgets for the same searchable program settings session as Qt."""
import re
import tkinter as tk
from tkinter import ttk, messagebox, colorchooser

from ..interface_model import shortcuts
from ..interface_model.graph_settings import OPTIONS
from ..interface_model.program_settings import ProgramSettings, SCALES


def event_stroke(event):
    os_id = event.widget.tk.call("tk", "windowingsystem")
    key = event.keysym
    if os_id == "win32":
        if 65 <= event.keycode <= 90 or 48 <= event.keycode <= 57:
            key = chr(event.keycode)
        if event.keycode == 188:
            key = ","
    ctrl = event.state & (8 if os_id == "aqua" else 4)
    alt = event.state & (0x20000 if os_id == "win32" else 16 if os_id == "aqua" else 8)
    return shortcuts.stroke(key, ctrl=ctrl, alt=alt, shift=event.state & 1)


class ProgramDialog(tk.Toplevel):
    def __init__(self, owner, initial="interface"):
        super().__init__(owner.root)
        self.owner = owner
        self.colors = owner.colors
        self.transient(owner.root)
        self.model = self.display = model = ProgramSettings(owner.controller.host)
        self.pending = None
        self.saved = False
        self.graph_group = ""
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.txt = tr = model.tr
        self.minsize(760, 495)
        self.geometry(f"{min(930,self.winfo_screenwidth()-60)}x{min(650,self.winfo_screenheight()-90)}")
        self.configure(background=self.colors["bg"])
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        self.title(model.title)
        self.bind("<Escape>", lambda _: self.destroy())
        self.drafts, self.nav, self.current = {}, {}, initial
        left = self.left = tk.Frame(self, bg=self.colors["panel"], padx=9, pady=9)
        left.grid(row=0, column=0, rowspan=3, sticky="ns", padx=12, pady=12)
        left.columnconfigure(0, minsize=188)
        self.search = tk.StringVar(self)
        search = ttk.Entry(left, textvariable=self.search, width=19)
        search.grid(row=0, column=0, sticky="ew", pady=(1, 10))
        hint = self.hint = tk.Label(search, text=tr("Find settings"), bg=self.colors["panel"], fg=self.colors["muted"])
        hint.bind("<Button-1>", lambda _: search.focus_set())
        search.bind("<FocusIn>", lambda _: hint.place_forget())
        search.bind("<FocusOut>", lambda _: hint.place(x=6, rely=.5, anchor="w") if not self.search.get() else None)
        hint.place(x=6, rely=.5, anchor="w")
        for i, page in enumerate(model.pages, 1):
            row = self.nav[page.id] = tk.Frame(left, bg=self.colors["panel"], padx=6, pady=5)
            row.grid(row=i, column=0, sticky="ew", pady=1)
            icon = tk.Label(row, text=page.symbol, fg="white", bg=page.color, width=2, font=("Helvetica", -16))
            icon.pack(side="left")
            label = tk.Label(row, text=tr(page.title), anchor="w", padx=8, font=("Helvetica", -13))
            label.pack(side="left", fill="x", expand=True)
            row.label = label
            for widget in (row, label, icon):
                widget.bind("<Button-1>", lambda _, p=page: self.show_page(p))
        self.heading = ttk.Label(self, font=("Helvetica", -21, "bold"))
        self.heading.grid(row=0, column=1, sticky="w", pady=16)
        self.group = ttk.Combobox(self, state="readonly", width=27)
        self.group.bind("<<ComboboxSelected>>", self.pick_group)
        self.canvas = tk.Canvas(self, highlightthickness=0, background=self.colors["bg"], width=1, height=1)
        self.canvas.grid(row=1, column=1, sticky="nsew")
        bar = ttk.Scrollbar(self, command=self.canvas.yview)
        bar.grid(row=1, column=2, sticky="ns")
        self.canvas.configure(yscrollcommand=bar.set)
        self.body = tk.Frame(self.canvas, bg=self.colors["panel"], padx=16, pady=12)
        self.body.columnconfigure(1, weight=1)
        item = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width))
        self.body.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.bind("<Button-4>", lambda _: self.canvas.yview_scroll(-1,"units"))
        self.bind("<Button-5>", lambda _: self.canvas.yview_scroll(1,"units"))
        buttons = ttk.Frame(self)
        buttons.grid(row=2, column=1, sticky="e", padx=12, pady=10)
        self.cancel_button = ttk.Button(buttons, text=tr("Cancel"), command=self.destroy)
        self.cancel_button.pack(side="left", padx=6)
        self.save_button = ttk.Button(buttons, text=tr("Save"), command=self.save, style="Action.TButton")
        self.save_button.pack(side="left")
        for page, fields in model.fields.items():
            for f in fields:
                var = tk.BooleanVar if type(f.value) is bool else tk.StringVar
                self.drafts[f.key] = var(self, value=f.value)
                if page in ("interface", "plot"):
                    self.drafts[f.key].trace_add("write", self.schedule_preview)
        self.search.trace_add("write", self.filter)
        self.filter()
        self.grab_set()

    def filter(self, *_):
        query = self.search.get().strip().casefold()
        matches, selected = self.display.filter_pages(query, self.current)
        for page in self.display.pages:
            row = self.nav[page.id]
            row.grid() if page in matches else row.grid_remove()
        if query and selected and selected.id == "plot":
            for f in self.display.fields["plot"]:
                words = " ".join((f.label, f.group, self.txt(f.label), self.txt(f.group))).casefold()
                if all(term in words for term in query.split()):
                    self.graph_group = f.group
                    break
        self.show_page(selected)

    def pick_group(self, *_):
        self.graph_group = self.groups[self.group.current()]
        self.show_page(next(p for p in self.display.pages if p.id == "plot"))

    def show_page(self, page):
        self.current = page.id if page else ""
        for key, row in self.nav.items():
            bg = "#ac2849" if self.current == key else self.colors["panel"]
            row.configure(bg=bg)
            row.label.configure(bg=bg, fg="white" if self.current == key else self.colors["text"])
        self.heading.configure(text=self.txt(page.title if page else "No settings found"))
        for child in self.body.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)
        self.group.grid_remove()
        self.swatches = {}
        self.sliders = {}
        if not page:
            return
        def full(widget):
            widget.grid(column=0, columnspan=2, sticky="ew", pady=6)
        def note(text):
            full(tk.Label(self.body, bg=self.colors["panel"], fg=self.colors["muted"], text=self.txt(text), anchor="w",
                          justify="left", wraplength=490))
        if page.hint and page.id != "interface":
            note(page.hint)
        fields = self.display.fields[page.id]
        if page.id == "plot":
            self.groups = tuple(dict.fromkeys(f.group for f in fields))
            if self.graph_group not in self.groups:
                self.graph_group = self.groups[0]
            self.group.configure(values=tuple(self.txt(k) for k in self.groups))
            self.group.current(self.groups.index(self.graph_group))
            self.group.grid(row=0, column=1, sticky="e", padx=10)
            fields = [f for f in fields if f.group == self.graph_group]
        for f in fields:
            row = self.body.grid_size()[1]
            tk.Label(self.body, bg=self.colors["panel"], fg=self.colors["text"], text=self.txt(f.label),
                     wraplength=230, justify="left").grid(
                row=row, column=0, sticky="w", padx=(0, 16), pady=7)
            self.editor(f).grid(row=row, column=1, sticky="ew", pady=5)
            if f.key == "frontend":
                note(page.hint)
        if page.id == "interface":
            full(ttk.Button(self.body, text=self.txt("Reset to 100%"), command=self.reset))
            sample = tk.Frame(self.body, bg=self.colors["panel"])
            full(sample)
            self.samples = {}
            for key, text in zip(SCALES, (self.txt("Example"), self.txt("Fit"), "Si   ·   28.44°   ·   14 820 a.u.")):
                label = self.samples[key] = tk.Label(sample, text=text, bg=self.colors["bg"], fg=self.colors["text"], padx=15, pady=8)
                label.pack(side="left", expand=True)
            self.update_samples()
        if page.id == "plot":
            full(ttk.Button(self.body, text=self.txt("Reset graph settings"), command=self.reset_plot))
        if page.id == "storage":
            note("\n".join(self.display.scan()))
            for key, size in self.display.report.options():
                title = self.display.cleanup_title(key, size)
                full(ttk.Button(self.body, text=title, command=lambda k=key, t=title: self.clean(page, k, t)))
        for text in self.display.notes.get(page.id, ()):
            note(text)
        for key, title in self.display.actions.get(page.id, ()):
            button = ttk.Button(self.body, text=self.txt(title), command=lambda k=key: self.save(k))
            if key == "instrument" and not self.owner.controller.client.state("action:"+self.owner.workbench.instrument).enabled:
                button.state(["disabled"])
            full(button)

    def reset(self):
        for key in SCALES:
            self.drafts[key].set(100)

    def reset_plot(self):
        for key, value in self.model.graph_defaults().items():
            self.drafts[key].set(value)
        self.show_page(next(p for p in self.display.pages if p.id == "plot"))

    def update_samples(self):
        for key, widget in self.samples.items():
            value = self.drafts[key].get()
            if value.isdecimal() and len(value) <= 3 and 75 <= int(value) <= 150:
                widget.configure(font=("Helvetica", -round(13 * int(value)/100)))
                slider = self.sliders[key]
                if round(slider.get()) != int(value):
                    slider.set(int(value))

    def values(self):
        return {key: var.get() for key, var in self.drafts.items()}

    def schedule_preview(self, *_):
        if self.pending is not None:
            self.after_cancel(self.pending)
        self.pending = self.after(65, self.preview)

    def preview(self):
        self.pending = None
        if self.current == "interface":
            self.update_samples()
        for key, swatch in self.swatches.items():
            color = self.drafts[key].get()
            if re.fullmatch("#[0-9a-fA-F]{6}", color):
                swatch.put(color, to=(0, 0, swatch.width(), swatch.height()))
        before = self.owner.controller.host.preferences
        prefs = self.model.preview(self.owner, self.values())
        if prefs is None or (before.language, before.theme) == (prefs.language, prefs.theme):
            return
        if before.language != prefs.language:
            # Keep the original model and its baseline for Cancel.
            self.display = ProgramSettings(self.owner.controller.host)
            self.txt = self.display.tr
            self.title(self.display.title)
            self.save_button.configure(text=self.txt("Save"))
            self.cancel_button.configure(text=self.txt("Cancel"))
            for page in self.display.pages:
                self.nav[page.id].label.configure(text=self.txt(page.title))
        self.colors = self.owner.colors
        self.configure(background=self.colors["bg"])
        self.canvas.configure(background=self.colors["bg"])
        self.body.configure(bg=self.colors["panel"])
        self.left.configure(bg=self.colors["panel"])
        self.hint.configure(text=self.txt("Find settings"), bg=self.colors["panel"], fg=self.colors["muted"])
        self.filter()

    def editor(self, f):
        var = self.drafts[f.key]
        if f.choices:
            keys, labels = zip(*f.choices)
            box = ttk.Combobox(self.body, state="readonly", values=labels)
            box.current(keys.index(var.get()))
            box.bind("<<ComboboxSelected>>", lambda _: var.set(keys[box.current()]))
            return box
        if f.kind == "scale":
            frame = tk.Frame(self.body, bg=self.colors["panel"])
            value = var.get()
            initial = int(value) if value.isdecimal() and len(value) <= 3 else 100
            def slider_changed(raw):
                current = str(round(float(raw)))
                if current != var.get():
                    var.set(current)
            scale = self.sliders[f.key] = ttk.Scale(frame, from_=75, to=150, value=initial, orient="horizontal",
                                                     command=slider_changed)
            scale.pack(side="left", fill="x", expand=True)
            spin = ttk.Spinbox(frame, from_=75, to=150, textvariable=var, width=5)
            spin.pack(side="left", padx=5)
            tk.Label(frame, text="%", bg=self.colors["panel"], fg=self.colors["text"]).pack(side="left")
            return frame
        if f.kind == "color":
            frame = tk.Frame(self.body, bg=self.colors["panel"])
            swatch = self.swatches[f.key] = tk.PhotoImage(master=self, width=26, height=16)
            def color():
                return var.get() if re.fullmatch("#[0-9a-fA-F]{6}", var.get()) else self.colors["panel"]
            swatch.put(color(), to=(0, 0, swatch.width(), swatch.height()))
            def choose():
                result = colorchooser.askcolor(color=color(), parent=self, title=self.txt(f.label))[1]
                if result:
                    var.set(result)
            ttk.Button(frame, image=swatch, command=choose).pack(side="right", padx=(5, 0))
            ttk.Entry(frame, textvariable=var, width=10).pack(fill="x", expand=True)
            return frame
        if type(f.value) is bool:
            return ttk.Checkbutton(self.body, variable=var)
        if f.key in OPTIONS and OPTIONS[f.key].limits:
            low, high = OPTIONS[f.key].limits
            step = 1 if type(f.value) is int else .01 if high <= 2 else .1
            return ttk.Spinbox(self.body, from_=low, to=high, increment=step, textvariable=var)
        if f.kind == "shortcut":
            shown = tk.StringVar(self, value=shortcuts.display(var.get()))
            def record(event):
                if event.keysym in ("Tab", "Escape"):
                    return
                value = "" if event.keysym in ("BackSpace","Delete") else event_stroke(event)
                if value is not None:
                    var.set(value)
                    shown.set(shortcuts.display(value))
                return "break"
            field = ttk.Entry(self.body, textvariable=shown, state="readonly")
            field.bind("<KeyPress>", record)
            return field
        return ttk.Entry(self.body, textvariable=var)

    def clean(self, page, key, title):
        if messagebox.askyesno(self.txt("Storage"), self.display.confirmation(key, title), default="no", parent=self):
            self.display.clean(key)
            self.show_page(page)

    def save(self, action=""):
        try:
            if action == "import":
                self.destroy()
                self.owner.transfer_settings(True)
                return
            self.model.commit(self.owner, self.values(), action)
            self.saved = True
            self.destroy()
        except (ValueError, TypeError, OSError) as exc:
            messagebox.showwarning(self.display.title, str(exc), parent=self)

    def destroy(self):
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None
        if not self.saved:
            self.model.cancel(self.owner)
        super().destroy()
