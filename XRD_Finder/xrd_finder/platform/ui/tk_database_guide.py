"""Tk rendering of the common Finder database guide."""
import tkinter as tk
from tkinter import ttk
from ..interface_model import database_guide as db


def schedule(window):
    root = window.root
    def offer():
        if root.grab_current() or window.controller.job or not root.winfo_viewable():
            root.after(300, offer)
        elif db.should_offer(window):
            show(window)
        else:
            from ..interface_model.program_settings import offer_cleanup
            offer_cleanup(window)
    root.after(db.DELAY_MS, offer)


def show(window):
    root, tr = window.root, window.txt
    if "databaseguide" in root.children:
        root.children["databaseguide"].lift()
        return
    dialog = tk.Toplevel(root, name="databaseguide")
    dialog.withdraw()
    dialog.transient(root)
    dialog.title(tr(db.TITLE))
    frame = ttk.Frame(dialog, padding=(20, 18))
    frame.pack(fill="both", expand=True)

    def label(text, heading=False):
        options = dict(font=("Helvetica", 14, "bold")) if heading else {}
        ttk.Label(frame, text=tr(text), wraplength=480, justify="left", **options).pack(
            fill="x", pady=(8 if heading else 0, 6))

    online = not db.offline()
    label(db.HEADING, True)
    label(db.INTRO if online else db.NO_NETWORK)
    active = tk.BooleanVar(dialog, online)
    source = ttk.Checkbutton(frame, text=tr(db.SOURCE), variable=active)
    source.pack(anchor="w")
    if not online:
        source.state(["disabled"])
    for title, text in db.SEARCH:
        label(title, True)
        label(text)
    hide = tk.BooleanVar(dialog, db.hidden(window.controller.host))
    ttk.Checkbutton(frame, text=tr(db.HIDE), variable=hide).pack(anchor="w", pady=8)
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")

    def finish(action=None):
        value = hide.get()
        dialog.destroy()
        db.finish(window, value, action)
    dialog.protocol("WM_DELETE_WINDOW", finish)
    dialog.bind("<Escape>", lambda _: finish())
    ttk.Button(buttons, text=tr(db.MANAGE), command=lambda: finish("manage")).pack(side="left")
    download = ttk.Button(buttons, text=tr(db.GET), command=lambda: finish("download"), style="Action.TButton")
    download.pack(side="right")
    ttk.Button(buttons, text=tr(db.LATER), command=finish).pack(side="right", padx=8)
    def refresh():
        download.configure(state="normal" if active.get() and not window.controller.job else "disabled")
    source.configure(command=refresh)
    refresh()
    dialog.update_idletasks()
    x = root.winfo_rootx() + (root.winfo_width()-dialog.winfo_reqwidth())//2
    y = root.winfo_rooty() + (root.winfo_height()-dialog.winfo_reqheight())//2
    dialog.geometry(f"+{max(0,x)}+{max(0,y)}")
    dialog.deiconify()
    dialog.lift()
