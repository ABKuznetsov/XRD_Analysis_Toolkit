"""Tk widgets for the shared signal parameters and pending revision curves."""
import tkinter as tk
from tkinter import simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from ..interface_model.signal_form import SignalForm


def scroll_panel(parent):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    canvas = tk.Canvas(frame, width=1, height=1, highlightthickness=0, yscrollincrement=24)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    content = ttk.Frame(canvas)
    item = canvas.create_window((0, 0), window=content, anchor="nw")

    def resize(event):
        canvas.itemconfigure(item, width=event.width)
        canvas.configure(background=ttk.Style(canvas).lookup("TFrame", "background") or "white")

    canvas.bind("<Configure>", resize)
    content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))

    def wheel(event):
        if str(event.widget).startswith(str(canvas)) and canvas.yview() != (0., 1.):
            up = event.num == 4 or event.delta > 0
            canvas.yview_scroll(-1 if up else 1, "units")

    for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        parent.winfo_toplevel().bind(sequence, wheel, add=True)
    return content, canvas


class SignalPanel:
    def __init__(self, window, parent, action):
        self.window = window
        self.model = SignalForm(action, window.controller.host.settings)
        self.frame = ttk.LabelFrame(parent, text=action.label, padding=5)
        self.frame.pack(fill="x", pady=5)
        self.fields, self.labels = {}, {}
        for spec in self.model.fields:
            label = self.labels[spec.id] = ttk.Label(self.frame, text=spec.label)
            label.pack(fill="x")
            if spec.kind == "choice":
                widget = ttk.Combobox(self.frame, state="readonly",
                                      values=[window.txt(v) for v in spec.choices])
            else:
                widget = ttk.Spinbox(self.frame, from_=spec.minimum, to=spec.maximum, increment=spec.step)
            widget.pack(fill="x", pady=(1, 4))
            self.fields[spec.id] = widget
        self.load({})
        if self.model.supports_presets:
            self.presets = ttk.Menubutton(self.frame, text=window.txt("Presets"))
            self.menu = tk.Menu(self.presets, tearoff=False, postcommand=self.refresh_presets)
            self.presets.configure(menu=self.menu)
            self.presets.pack(fill="x", pady=2)

    def load(self, values):
        for spec in self.model.fields:
            value = values.get(spec.id, spec.default)
            if spec.kind == "choice":
                self.fields[spec.id].current(spec.choices.index(value))
            else:
                self.fields[spec.id].set(value)

    def read(self):
        return {p.id: p.choices[self.fields[p.id].current()] if p.kind == "choice"
                else self.fields[p.id].get() for p in self.model.fields}

    def refresh_presets(self):
        self.menu.delete(0, "end")
        self.menu.add_command(label=self.window.txt("Save current…"), command=self.save)
        self.menu.add_command(label=self.window.txt("Defaults"), command=lambda: self.load({}))
        for name, values in self.model.presets().items():
            self.menu.add_command(label=name, command=lambda v=values: self.load(v))

    def save(self):
        txt = self.window.txt
        name = simpledialog.askstring(txt("Presets"), txt("Name"), parent=self.window.root)
        if name is not None:
            try:
                self.model.save(name, self.read(), from_text=True)
            except (OSError, ValueError) as exc:
                self.window.error(txt(str(exc)))

    def retranslate(self, action):
        self.model = SignalForm(action, self.model.settings)
        self.frame.configure(text=action.label)
        if self.model.supports_presets:
            self.presets.configure(text=self.window.txt("Presets"))
        for p in self.model.fields:
            self.labels[p.id].configure(text=p.label)
            if p.kind == "choice":
                widget = self.fields[p.id]
                current = widget.current()
                widget.configure(values=[self.window.txt(v) for v in p.choices])
                widget.current(current)


def draw_plot(canvas, plot):
    curves = plot["curves"]
    left, top = 72, 32
    right, bottom = canvas.winfo_width()-22, canvas.winfo_height()-52
    if right <= left or bottom <= top:
        return
    xmin, xmax = min(min(c["x"]) for c in curves), max(max(c["x"]) for c in curves)
    ymin, ymax = min(min(c["y"]) for c in curves), max(max(c["y"]) for c in curves)
    if ymax == ymin:
        ymax += 1
    if xmax == xmin:
        xmax += 1
    canvas.delete("all")
    canvas.create_text((left+right)/2, bottom+38, text=plot["xlabel"])
    canvas.create_text(left, top-14, text=plot["ylabel"], anchor="w")
    for i in range(6):
        x, y = left+(right-left)*i/5, bottom-(bottom-top)*i/5
        canvas.create_line(x, top, x, bottom, fill="#e1e6eb")
        canvas.create_line(left, y, right, y, fill="#e1e6eb")
        canvas.create_text(x, bottom+14, text=f"{xmin+(xmax-xmin)*i/5:.5g}")
        canvas.create_text(left-6, y, text=f"{ymin+(ymax-ymin)*i/5:.4g}", anchor="e")
    for curve in curves:
        coords = [(left+(x-xmin)*(right-left)/(xmax-xmin), bottom-(y-ymin)*(bottom-top)/(ymax-ymin))
                  for x, y in zip(curve["x"], curve["y"], strict=True)]
        if len(coords) >= 2:
            canvas.create_line(coords, fill=curve["color"], width=1.5)


def confirm_plot(window, text, plot):
    dialog = tk.Toplevel(window.root)
    dialog.transient(window.root)
    dialog.title(window.txt("Apply result?"))
    canvas = tk.Canvas(dialog, background="white", width=740, height=310, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    canvas.bind("<Configure>", lambda _: draw_plot(canvas, plot))
    labels = tk.Frame(dialog, background="white")
    labels.pack(fill="x")
    for curve in plot["curves"]:
        tk.Label(labels, text="━ " + curve["label"], foreground=curve["color"],
                 background="white").pack(side="left", padx=8, pady=4)
    report = ScrolledText(dialog, height=5, width=58, wrap="word")
    report.pack(fill="x", padx=8, pady=8)
    report.insert("1.0", text)
    report.configure(state="disabled")
    accepted = False

    def apply():
        nonlocal accepted
        accepted = True
        dialog.destroy()

    ttk.Button(dialog, text=window.txt("Apply"), command=apply).pack(side="right", padx=8, pady=8)
    ttk.Button(dialog, text=window.txt("Cancel"), command=dialog.destroy).pack(side="right")
    dialog.bind("<Escape>", lambda *_: dialog.destroy())
    dialog.wait_visibility()
    dialog.grab_set()
    dialog.wait_window()
    return accepted
