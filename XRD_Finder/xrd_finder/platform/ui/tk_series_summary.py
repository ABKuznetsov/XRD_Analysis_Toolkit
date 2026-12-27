"""Tk presentation of the shared project summary."""
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk

from ..io.tables import clipboard_text, export_table


def show(window, table):
    root, tr = window.root, window.txt
    dialog = tk.Toplevel(root, name="seriessummary")
    dialog.title(table.title)
    dialog.transient(root)
    width = min(1260, int(root.winfo_screenwidth() * .92))
    height = min(650, int(root.winfo_screenheight() * .85))
    x = max(0, root.winfo_rootx() + (root.winfo_width() - width) // 2)
    y = max(0, root.winfo_rooty() + (root.winfo_height() - height) // 2)
    dialog.geometry(f"{width}x{height}+{x}+{y}")
    body = ttk.Frame(dialog, padding=10)
    body.pack(fill="both", expand=True)
    bar = ttk.Frame(body)
    bar.pack(fill="x", pady=(0, 8))
    search = tk.StringVar(dialog)
    ttk.Label(bar, text=tr("Search results")).pack(side="left", padx=(0, 6))
    entry = ttk.Entry(bar, textvariable=search)
    entry.pack(side="left", fill="x", expand=True)
    footer = ttk.Frame(body)
    footer.pack(side="bottom", fill="x", pady=(8, 0))
    count = ttk.Label(footer)
    count.pack(side="left")
    ttk.Label(footer, text=tr("Selected rows or all filtered rows")).pack(side="left", padx=12)
    ttk.Button(footer, text=tr("Close"), command=dialog.destroy).pack(side="right")

    grid = ttk.Frame(body)
    grid.pack(fill="both", expand=True)
    grid.columnconfigure(0, weight=1)
    grid.rowconfigure(0, weight=1)
    columns = tuple(f"col{i}" for i in range(len(table.headers)))
    view = ttk.Treeview(grid, show="headings", columns=columns, selectmode="extended")
    vertical = ttk.Scrollbar(grid, orient="vertical", command=view.yview)
    horizontal = ttk.Scrollbar(grid, orient="horizontal", command=view.xview)
    view.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
    view.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    face = font.Font(root=dialog, font=ttk.Style(dialog).lookup("Treeview", "font") or "TkDefaultFont")
    for i, key in enumerate(columns):
        title = table.headers[i]
        view.heading(key, text=title, anchor="w")
        samples = [face.measure(table.display(row, i)) for row in range(min(100, len(table.rows)))]
        size = min(340, max(face.measure(title), *samples, 130 if i < 2 else 70) + 20)
        view.column(key, width=size, minwidth=size, stretch=True)

    indices = []

    def output(copy):
        selected = set(view.selection())
        rows = [i for i in indices if str(i) in selected] if selected else indices
        if not rows:
            return
        try:
            if copy:
                text = clipboard_text(table.headers, table.rows, rows)
                root.clipboard_clear()
                root.clipboard_append(text)
            else:
                path = filedialog.asksaveasfilename(parent=dialog, title=tr("Export result"),
                    defaultextension=".csv", filetypes=[("CSV", "*.csv")])
                if path:
                    export_table(path, table.headers, table.rows, indices=rows)
        except (ValueError, OSError, tk.TclError) as exc:
            messagebox.showwarning(tr("Export"), str(exc), parent=dialog)

    copy = ttk.Button(bar, text=tr("Copy"), command=lambda: output(True))
    export = ttk.Button(bar, text=tr("Export CSV…"), command=lambda: output(False))
    for button in (copy, export):
        button.pack(side="left", padx=(6, 0))

    def refresh(*_):
        indices[:] = table.indices(search.get())
        view.delete(*view.get_children())
        for i in indices:
            values = tuple(table.display(i, column) for column in range(len(columns)))
            view.insert("", "end", iid=str(i), values=values)
        count.configure(text=f"{len(indices)} / {len(table.rows)}")
        for button in (copy, export):
            button.configure(state="normal" if indices else "disabled")

    search.trace_add("write", refresh)
    refresh()
    view.bind("<<Copy>>", lambda _: output(True))
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    dialog.wait_visibility()
    dialog.grab_set()
    entry.focus_set()
    dialog.wait_window()
