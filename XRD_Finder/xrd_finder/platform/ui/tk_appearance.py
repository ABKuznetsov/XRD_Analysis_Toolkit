"""Standard-library Tk adapter for the Finder palette and desktop appearance."""
import os
import tkinter as tk
from tkinter import ttk
from ..interface_model.palette import palette, BRAND_BLUE, BRAND_ACCENT, EDIT


def system_dark(root):
    platform = root.tk.call("tk", "windowingsystem")
    if platform == "aqua":
        try:
            return root.tk.getboolean(root.tk.call("tk::unsupported::MacWindowStyle", "isdark", "."))
        except tk.TclError:
            try:
                return sum(root.winfo_rgb("systemWindowBackgroundColor")) < 3*32768
            except tk.TclError:
                return False
    if platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return not winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
        except OSError:
            return False
    return "dark" in os.environ.get("GTK_THEME", "").lower() or sum(root.winfo_rgb(
        root.option_get("background", "Background") or "#eeeeee")) < 3*32768


def style(root, prefs, dark):
    c = palette(dark)
    s = ttk.Style(root)
    if "clam" in s.theme_names() and s.theme_use() != "clam":
        s.theme_use("clam")
    root.configure(bg=c["bg"])
    for kind, name in (("Toplevel", "bg"), ("Frame", "bg"), ("Text", "input"),
                       ("Listbox", "panel"), ("Label", "panel"), ("Menu", "panel")):
        root.option_add(f"*{kind}.background", c[name])
    for kind in ("Label", "Text", "Listbox", "Menu"):
        root.option_add(f"*{kind}.foreground", c["text"])
    root.option_add("*Text.insertBackground", c["text"])
    root.option_add("*Menu.activeBackground", c["selected"])
    root.option_add("*Menu.activeForeground", c["text"])
    text, button, table = (round(12*k/100) for k in (prefs.text_scale, prefs.button_scale, prefs.table_scale))
    # Keep one named font for entries and classic Tk widgets. Changing the option
    # database alone only affects widgets created after the change.
    if not hasattr(root, "finder_font"):
        from tkinter.font import Font
        root.finder_font = Font(root=root, family="Helvetica", size=-text)
        for kind in ("Label", "Text", "Listbox", "TCombobox", "TEntry", "TSpinbox"):
            root.option_add(f"*{kind}.font", root.finder_font)
    root.finder_font.configure(size=-text)
    s.configure(".", background=c["bg"], foreground=c["text"], bordercolor=c["border"],
                darkcolor=c["border"], lightcolor=c["border"], troughcolor=c["alt"],
                arrowcolor=c["text"], font=("Helvetica",-text))
    s.map(".", foreground=[("disabled",c["muted"])], background=[("active",c["hover"])])
    s.configure("TButton", font=("Helvetica",-button), padding=(6,5), width=0, background=c["alt"])
    button_states = [("disabled",c["panel"]), ("pressed",c["selected"]), ("active",c["hover"])]
    for key in ("TButton", "TMenubutton", "TSpinbox", "TCombobox", "TScrollbar", "Treeview.Heading"):
        s.configure(key, background=c["button"])
        s.map(key, background=button_states, bordercolor=[("active",BRAND_ACCENT),("!active",c["border"])],
              lightcolor=[("!disabled", c["border"])], darkcolor=[("!disabled", c["border"])])
    for key in ("TCheckbutton", "TRadiobutton"):
        s.configure(key, padding=(0,3), background=c["bg"])
        s.map(key, background=[("active",c["hover"]), ("!active",c["bg"])],
              indicatorbackground=[("selected",BRAND_ACCENT),("!selected",c["input"])])
    for key in ("TEntry", "TCombobox", "TSpinbox"):
        s.configure(key, padding=5, fieldbackground=c["input"], insertcolor=c["text"])
        s.map(key, fieldbackground=[("readonly",c["input"]), ("!disabled",c["input"])],
              foreground=[("disabled", c["muted"]), ("!disabled",c["text"])],
              selectbackground=[("!disabled",c["selected"])], selectforeground=[("!disabled",c["text"])])
    s.configure("TNotebook.Tab", padding=(9,7))
    s.map("TNotebook.Tab", background=[("selected",c["panel"]),("!selected",c["bg"])])
    s.configure("Treeview", font=("Helvetica",-table), rowheight=max(22,table+14),
                fieldbackground=c["panel"], background=c["panel"], foreground=c["text"])
    s.configure("Treeview.Heading", background=c["header"], foreground=c["muted"], padding=(2,6),
                font=("Helvetica",1-table,"bold"))
    s.map("Treeview", background=[("selected",c["selected"])], foreground=[("selected",c["text"])])
    for key, color in (("Action.TButton",BRAND_ACCENT), ("Exclude.TButton","#9b1b59")):
        s.configure(key, background=color, foreground="white")
        s.map(key, background=[("disabled",c["bg"]),("!disabled",color)])
    for key in ("Tool.TButton","Tool.TMenubutton"):
        s.configure(key, background=c["panel"], borderwidth=0, padding=(6,4), font=("Helvetica",-button))
        s.map(key, background=button_states)
    for key in ("Toggle.TCheckbutton","Segment.TRadiobutton","Edit.TCheckbutton"):
        s.configure(key, padding=(5,6), background=c["alt"], font=("Helvetica",-button))
        s.layout(key, s.layout("TButton"))
        s.map(key, background=[("selected", EDIT if key=="Edit.TCheckbutton" else c["selected"]),
                               ("active",c["hover"])])
    s.map("Edit.TCheckbutton", foreground=[("selected","white")])
    return c


def tint(path, color, scale=100):
    image = tk.PhotoImage(file=path)
    for y in range(image.height()):
        for x in range(image.width()):
            if not image.transparency_get(x,y):
                image.put(color,(x,y))
    width = image.width()
    size = round(width*scale/100)
    if size != width:
        image = image.zoom(size).subsample(width)
    return image


def refresh(w, mode, initial=False, ready=False):
    dark = system_dark(w.root) if mode == "system" else mode == "dark"
    if not ready and getattr(w,"dark",None) == dark:
        return
    w.dark = dark
    prefs = w.controller.host.preferences
    c = w.colors = style(w.root, prefs, dark)
    if initial:
        return
    icon_key = c["text"], prefs.button_scale
    for group in w.workbench.toolbar:
        for key, _, icon, _ in group:
            b = w.tools[key]
            b.master.configure(bg=c["panel"], highlightbackground=BRAND_BLUE)
            if icon and getattr(w, "icon_key", None) != icon_key:
                w.icons[key] = tint(w.workbench.icon(icon), *icon_key)
                b.configure(image=w.icons[key])
    w.icon_key = icon_key
    for label in (w.candidate_list_label, w.candidate_search_detail_label):
        label.configure(font=("Helvetica", -round(12*prefs.table_scale/100), "bold"))
    w.candidate_status_bar.configure(height=max(30, round(28*prefs.table_scale/100)))
    w.plot_bar.wrapped_width = None
    w.root.after_idle(w.reflow)
    w.root.after_idle(w.adapt_tools)
    w.catalog.grid.configure(bg=c["panel"])
    w.catalog.paint()
    if hasattr(w, "note_editor"):
        w.note_editor.editor.configure(bg=c["input"], fg=c["text"], insertbackground=c["text"],
                                       selectbackground=c["selected"])
    for box in (w.details, w.catalog.card, w.sections):
        box.configure(bg=c["panel"],fg=c["text"], selectbackground=c["selected"],
                      selectforeground=c["text"])
    if hasattr(w,"current_activity"):
        w.candidate_status_bar.activity_state = None
        w.show_activity(w.current_activity)


def watch(w):
    refresh(w, w.controller.host.preferences.theme, ready=True)
    def check(event):
        if event.widget is w.root and w.controller.host.preferences.theme == "system":
            refresh(w, "system")
    for event in ("<FocusIn>", "<<ThemeChanged>>", "<<TkWorldChanged>>"):
        w.root.bind(event, check, add="+")
