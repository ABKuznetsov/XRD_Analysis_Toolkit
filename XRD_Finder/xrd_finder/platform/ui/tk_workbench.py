"""Tk widget bindings for the shared catalog workbench."""
from tkinter import ttk, messagebox
from tkinter.font import Font
import tkinter as tk
from ..interface_model.catalog_workbench import display_rectangle
from ..interface_model.graph_settings import axis_title, reference_bounds, style, tick_label, tick_levels


def sidebar(w, left):
    labels = dict(w.workbench.labels)
    add = ttk.Button(left, text=labels["add"], command=w.controller.callback("catalog", "action:"+w.controller.workbench.series_action) if w.controller.workbench.series_action else w.controller.callback("project", "group"))
    add.pack(fill="x", pady=4)
    line = ttk.Frame(left)
    line.pack(fill="x")
    w.order_label = ttk.Label(line, text=labels["order"])
    w.order_label.pack(side="left")
    w.order_buttons = [add]
    for key in ("up","down"):
        b = ttk.Button(line, text=labels[key], command=lambda k=key: w.catalog.model.work.move(k))
        b.pack(side="left", expand=True, padx=2)
        w.order_buttons.append(b)
    w.project_label = ttk.Label(left, text=labels["project"], padding=(4,10))
    w.project_label.pack(anchor="w")
    tree_parent = ttk.Panedwindow(left, orient="vertical") if w.workbench.note_action else left
    w.tree = ttk.Treeview(tree_parent, show="tree", selectmode="extended")
    w.tree.column("#0", width=156, minwidth=50)
    if w.workbench.note_action:
        tree_parent.pack(fill="both", expand=True)
        w.note_editor = Notes(w, tree_parent)
    else:
        w.tree.pack(fill="both", expand=True)
    w.tree.bind("<<TreeviewSelect>>", lambda _: select(w))
    for event, value in (("<<TreeviewOpen>>", True), ("<<TreeviewClose>>", False)):
        w.tree.bind(event, lambda _, opened=value: w.controller.expand_series(
            w.tree_groups.get(w.tree.focus()), opened))
    w.tree.bind("<Button-1>", lambda e: click(w, e))
    w.tree.bind("<B1-Motion>", lambda _: "break" if getattr(w, "drag_node", None) else None)
    w.tree.bind("<ButtonRelease-1>", lambda e: drop(w, e))
    w.tree.bind("<space>", lambda _: check(w, w.tree.focus()))
    w.tree.bind("<Double-1>", lambda e: activate(w,e))
    for event in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):
        w.tree.bind(event, lambda e: project_menu(w, e))


def project_menu(w, event):
    key = w.tree.identify_row(event.y)
    if key.startswith("project-cif-") and not w.controller.job:
        menu = tk.Menu(w.tree, tearoff=False)
        for title, command in w.catalog.model.work.project_commands(int(key.split("-")[-1])):
            menu.add_command(label=title, command=command)
        menu.tk_popup(event.x_root,event.y_root)
        return "break"
    if key not in w.names or w.controller.job:
        return "break"
    if key not in w.tree.selection():
        w.tree.selection_set(key)
        w.tree.focus(key)
        w.controller.select([key], key)
    menu = tk.Menu(w.tree, tearoff=False)
    for cmd in w.interface.commands_for("project"):
        menu.add_command(label=cmd.label, command=w.controller.callback("project", cmd.id),
                         state="normal" if w.controller.client.state(cmd.id).enabled else "disabled")
    menu.add_separator()
    menu.add_command(label=w.txt("Export CSV…"), command=w.export_csv)
    menu.tk_popup(event.x_root, event.y_root)
    return "break"


def activate(w,event):
    key = w.tree.identify_row(event.y)
    if key.startswith("project-cif-"):
        commands = w.catalog.model.work.project_commands(int(key.split("-")[-1]), primary=True)
        if commands:
            commands[0][1]()
        return "break"
    if key in w.names:
        w.controller.project_command("rename")
        return "break"


def check(w, key):
    if key in w.tree_groups:
        w.catalog.model.work.check_series(w.tree_groups[key])
        return "break"
    if key in w.names:
        w.controller.check(key)
        return "break"


def click(w,event):
    key = w.tree.identify_row(event.y)
    w.drag_node = None
    if key in w.names or key in w.tree_groups:
        if "indicator" in w.tree.identify_element(event.x,event.y):
            return
        box = w.tree.bbox(key, "#0")
        if box and event.x < box[0]+37:
            return check(w, key)
        w.drag_node = key


def drop(w,event):
    source, w.drag_node = getattr(w,"drag_node",None), None
    target = w.tree.identify_row(event.y)
    if not source or not target or target == source or source != w.tree.focus():
        return
    if target not in w.tree_groups and target not in w.names:
        return
    box = w.tree.bbox(target,"#0")
    parent = target if target in w.tree_groups else w.tree.parent(target)
    w.catalog.model.work.drop(w.tree_groups[parent], target if target in w.names else None,
                              event.y > box[1]+box[3]/2)
    return "break"


def select(w):
    if w.controller.job:
        return
    model = w.catalog.model.work
    selected = w.tree.selection()
    groups = [w.tree_groups[k] for k in selected if k in w.tree_groups]
    if groups and len(selected)==1:
        if model.active_series != groups[0]:
            model.select_series(groups[0])
        return
    ids = set(selected).intersection(w.names)
    for name in groups:
        ids.update(model.members(name))
    if ids:
        model.active_series = None
        ordered = [k for k in w.names if k in ids]
        active = w.tree.focus() if w.tree.focus() in ids else ordered[0]
        view = w.controller.current
        if ids != set(view.selected_ids) or active != view.selection:
            w.controller.select(ordered, active)
        else:
            w.controller.sync_notes()


def tree(w, view):
    w.tree.delete(*w.tree.get_children())
    w.names = {}
    w.tree_groups = {}
    for name, entries in w.catalog.model.work.tree_rows(view).items():
        group = w.tree.insert("", "end", text=name, open=name in w.controller.expanded)
        w.tree_groups[group] = name
        for key,title in entries:
            w.names[key] = title
            w.tree.insert(group,"end",iid=key,text=title)


def sync(w, view):
    model = w.catalog.model.work
    current = model.selected_series(view)
    chosen = None
    for key,name in w.tree_groups.items():
        state = model.series_check(name, view.checked_ids)
        title = ("☐  ","◩  ","☑  ")[state]+name if w.tree.get_children(key) else name
        if hasattr(w, "note_editor") and name in w.note_editor.groups:
            title = "✎ " + title
        if title != w.tree.item(key,"text"):
            w.tree.item(key,text=title)
        if name == current:
            chosen = key
    for key,title in w.names.items():
        text = ("☑  " if key in view.checked_ids else "☐  ")+("✎ " if hasattr(w, "note_editor") and key in w.note_editor.scans else "")+title
        if text != w.tree.item(key,"text"):
            w.tree.item(key,text=text)
    selection = (chosen,) if chosen else view.selected_ids
    if set(w.tree.selection()) != set(selection):
        w.tree.selection_set(selection)
    if (chosen or view.selection) and w.tree.focus() != (chosen or view.selection):
        w.tree.focus(chosen or view.selection)
    labels = w.catalog.model.work.labels
    w.mode.configure(text=labels["compare" if view.compare else "single"])
    w.grid_var.set(view.grid)


def refs(w):
    item = w.current or {"presentation":w.controller.empty}
    project = item.get("presentation", {}).get("catalog", {}).get("project_titles", [])
    if project and not w.tree.exists("project-phases"):
        w.tree.insert("", "end", iid="project-phases", text=w.txt("Project phases"), open=True)
    if project:
        children = w.tree.get_children("project-phases")
        if project != [w.tree.item(k, "text") for k in children]:
            w.tree.delete(*children)
            for i, title in enumerate(project):
                w.tree.insert("project-phases", "end", iid=f"project-cif-{i}", text=title)
    elif w.tree.exists("project-phases"):
        w.tree.delete("project-phases")


def sync_plot_actions(w):
    for key, var in w.plot_vars.items():
        if key != "zero":  # Display zero belongs to each scan, not the global plot settings.
            var.set(getattr(w.controller.plot_options, key))


def plot_context(w):
    controller = w.controller
    menu = tk.Menu(w.canvas, tearoff=False)
    sync_plot_actions(w)
    for key,title in controller.workbench.plot_context(controller.current.compare):
        if not key:
            menu.add_separator()
        elif key == "phase_mode":
            sub = tk.Menu(menu,tearoff=False)
            menu.add_cascade(label=title,menu=sub)
            sub.mode = tk.StringVar(value=controller.plot_options.phase_mode)
            for mode,name in controller.workbench.phase_modes():
                sub.add_radiobutton(label=name,variable=sub.mode,value=mode,
                                    command=lambda m=mode:controller.plot_command("phase_mode",m))
        elif key in ("export","fit"):
            menu.add_command(label=title,command=w.export_image if key=="export" else lambda:w.zoom(None))
        elif key in ("show","hide","clear"):
            menu.add_command(label=title,command=lambda k=key:controller.plot_command(k))
        else:
            menu.add_checkbutton(label=title,variable=w.plot_vars[key],
                                 command=lambda k=key:controller.plot_command(k,w.plot_vars[k].get()))
    return menu


def toolbar(w, parent, menubar):
    model = w.catalog.model.work
    w.tools, w.icons = {}, {}
    w.edit_layout = tk.BooleanVar(value=not w.controller.host.settings.layout().get("pinned", False))
    def popup(key, button):
        menu = tk.Menu(button, tearoff=False)
        if key in ("plot", "layout"):
            w.menu_item(view, "cascade", "Plot settings" if key == "plot" else "Edit layout", menu=menu)
        else:
            button.configure(menu=menu)
        if key == "plot":
            menu.configure(postcommand=lambda:sync_plot_actions(w))
            for k,_ in w.workbench.plot_menu:
                title = lambda name=k: dict(w.workbench.plot_menu)[name]
                if k == "grid":
                    w.menu_item(menu, "checkbutton", title, variable=w.grid_var,
                                         command=lambda:w.controller.toggle("grid",w.grid_var.get()))
                else:
                    w.menu_item(menu, "checkbutton", title, variable=w.plot_vars[k],
                                         command=lambda k=k:w.controller.plot_command(k,w.plot_vars[k].get()))
            menu.add_separator()
            if model.spec.point_actions:
                w.point_edit = tk.BooleanVar()
                def editing():
                    if w.point_edit.get():
                        w.catalog.mark_mode(False)
                    model.edit_mode(w.point_edit.get())
                w.menu_item(menu, "checkbutton", lambda: model.labels["point_edit"], variable=w.point_edit,
                                     command=editing, state="disabled")
                w.point_edit_index = menu.index("end")
                def select_peaks(clear):
                    if model.select_peaks(clear):
                        w.catalog.mark_mode(not clear)
                w.menu_item(menu, "command", lambda: model.labels["select_peaks"], command=lambda:select_peaks(False))
                w.menu_item(menu, "command", lambda: model.labels["clear_peaks"], command=lambda:select_peaks(True))
            w.menu_item(menu, "command", "Show full pattern", command=lambda:w.zoom(None))
            w.menu_item(menu, "command", "Export image…", command=w.export_image)
            w.menu_item(menu, "command", "Clear candidate overlay",
                             command=w.controller.callback("menu.phases","action:xrd.clear_overlay"))
            zero = next((a for a in w.controller.spec.actions if a.id == "xrd.zero"), None)
            if zero:
                w.menu_item(menu, "command", lambda: w.action_label("xrd.zero"),
                            command=lambda: w.controller.start(next(a for a in w.interface.actions if a.id == "xrd.zero")))
            w.plot_popup = menu
        elif key == "import":
            for k in ("data.import","data.folder","xrd.cif","xrd.reference","xrd.merge","data.demo"):
                source = w.interface.source_for("action:"+k)
                w.menu_item(menu, "command", lambda name=k: w.action_label(name),
                            command=w.controller.callback(source, "action:"+k))
        elif key == "options":
            w.menu_item(menu, "command", "Search settings", command=lambda:w.catalog.open_group(w.txt('Search')))
            w.menu_item(menu, "command", "Instrument settings", command=lambda:w.catalog.trigger(w.workbench.instrument))
            w.menu_item(menu, "command", "Refinement and Le Bail", command=lambda:w.catalog.open_group(w.txt('Phases')))
        else:
            w.menu_item(menu, "command", "Reset layout", command=lambda:arrange(w))
            w.menu_item(menu, "command", "Wider plot", command=lambda:w.panes.sashpos(1,w.panes.winfo_width()-235))
            w.menu_item(menu, "command", "Wider inspector", command=lambda:w.panes.sashpos(1,w.panes.winfo_width()-490))
    view = tk.Menu(menubar, tearoff=False)
    w.menu_item(menubar, "cascade", "View", menu=view)
    popup("plot", view)
    popup("layout", view)
    actions = dict(identify=lambda:w.catalog.trigger(w.catalog.model.spec.search),
                   database=lambda:w.catalog.open_group(w.txt('Libraries')), fit=lambda:w.zoom(None),
                   reset=model.reset_processing, instrument=lambda:w.catalog.trigger(w.workbench.instrument),
                   help=lambda:messagebox.showinfo(w.txt('Help'), model.labels["mark"]+"\n"+model.catalog.tip+
                        w.txt('\nCheck patterns to compare them. Double-click a candidate to add a phase.')))
    w.marking = tk.BooleanVar()
    def escape(_):
        w.catalog.mark_mode(False)
        if model.spec.point_actions:
            w.point_edit.set(False)
            model.edit_mode(False)
    w.root.bind("<Escape>", escape)
    for i,group in enumerate(w.workbench.toolbar):
        frame = tk.Frame(parent,highlightthickness=1,highlightbackground="#3773bf",bg="white")
        frame.pack(side="right" if i==2 else "left", padx=3)
        for key,title,icon,compact in group:
            opts = dict(text="" if compact else title, compound="left")
            if key == "hotkeys":
                opts["text"] = "⌨ " + title
            if key in ("new","open","save"):
                actions[key] = w.controller.callback("toolbar",key)
            if key in ("options","import"):
                b = ttk.Menubutton(frame,style="Tool.TMenubutton",**opts)
                popup(key,b)
            elif key == "layout":
                b = ttk.Checkbutton(frame, style="Edit.TCheckbutton", variable=w.edit_layout,
                                    command=lambda: save_layout(w), **opts)
            elif key == "mark":
                b = ttk.Checkbutton(frame, style="Toggle.TCheckbutton", variable=w.marking,
                    command=lambda:w.catalog.mark_mode(w.marking.get()), **opts)
            else:
                b = ttk.Button(frame, style="Tool.TButton", command=actions.get(key), **opts)
            w.tools[key] = b
            b.pack(side="left", pady=3, padx=1)
    def adapt(event=None):
        scale = w.controller.host.preferences.button_scale
        width = (event.width if event else parent.winfo_width())*100/scale
        for i,group in enumerate(w.workbench.toolbar):
            for key,title,_,compact in group:
                if not compact:
                    text = title if width >= (1180 if i==2 else 850 if key!="identify" else 650) else ""
                    if key == "hotkeys":
                        text = "⌨ " + title if width >= 1260 else "⌨"
                    if w.tools[key].cget("text") != text:
                        w.tools[key].configure(text=text)
    w.adapt_tools = adapt
    parent.bind("<Configure>",adapt)


def plot_controls(w, center):
    labels = dict(w.workbench.labels)
    opts = w.controller.plot_options
    fields = w.spec.plot_controls
    w.grid_var = tk.BooleanVar(value=w.controller.current.grid)
    w.plot_vars = {k:tk.BooleanVar(value=getattr(opts,k)) for k in vars(opts) if type(getattr(opts,k)) is bool}
    bar = w.plot_bar = ttk.Frame(center)
    bar.pack(fill="x",pady=3)
    groups = []
    def group():
        f = ttk.Frame(bar)
        groups.append(f)
        return f
    def toggle(key,title):
        b = ttk.Checkbutton(group(), text=title,style="Toggle.TCheckbutton",variable=w.plot_vars[key],
                            command=lambda:w.plot_option(key, w.plot_vars[key].get()))
        b.pack()
        return b
    w.mode = ttk.Checkbutton(group(), text=labels["single"],style="Toggle.TCheckbutton",variable=w.compare,
                              command=lambda:w.controller.toggle("compare",w.compare.get()))
    w.mode.pack()
    row = group()
    w.aspect_label = ttk.Label(row,text=labels["aspect"])
    w.aspect_label.pack(side="left")
    w.aspect = ttk.Combobox(row,values=w.workbench.aspects,width=8,state="readonly")
    w.aspect.set(opts.aspect)
    w.aspect.bind("<<ComboboxSelected>>",lambda _:w.plot_option("aspect",w.aspect.get()))
    w.aspect.pack(side="left")
    w.normalize = toggle("normalize",fields.normalize)
    row = group()
    w.offset_label = ttk.Label(row,text=fields.offset)
    w.offset_label.pack(side="left")
    value = w.offset_value = ttk.Label(row,text=f"{opts.offset}%",width=5)
    def offset(n):
        v = round(float(n))
        value.configure(text=f"{v}%")
        if v != opts.offset:
            w.plot_option("offset",v)
    w.offset = ttk.Scale(row,from_=0,to=150, length=74, value=opts.offset, command=offset)
    w.offset.pack(side="left")
    value.pack(side="left")
    w.zero = toggle("zero",labels["zero"])
    for event in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):
        w.zero.bind(event, w.controller.edit_display_zero)
    w.monochrome = toggle("monochrome",fields.monochrome)
    row = group()
    w.align = tk.StringVar(value=opts.alignment)
    for k in "LMR":
        ttk.Radiobutton(row,text=k,variable=w.align,value=k,style="Segment.TRadiobutton",
                        command=lambda:w.plot_option("alignment",w.align.get())).pack(side="left")
    for group_box in groups:
        for widget in group_box.winfo_children():
            widget.pack_configure(fill="y" if not isinstance(widget, ttk.Scale) else "none", side="left")
    def wrap(event=None):
        available = event.width if event else bar.winfo_width()
        if available < 5 or getattr(bar, "wrapped_width", None) == available:
            return
        bar.wrapped_width = available
        prefs = w.controller.host.preferences
        height = max(round(32 * max(prefs.text_scale, prefs.button_scale) / 100),
                     *(widget.winfo_reqheight() for widget in groups))
        # A wrapped line must not inherit the column widths of the previous
        # one, especially with larger buttons and translated labels.
        used = line = 0
        for widget in groups:
            width = widget.winfo_reqwidth()+4
            if used and used+width > available:
                line += 1
                used = 0
            widget.place(x=used+2, y=line*(height+2)+1, height=height)
            used += width
        bar.configure(height=(line+1)*(height+2))
    w.reflow = wrap
    bar.bind("<Configure>",wrap)
    w.canvas.bind("<Motion>", lambda e: cursor(w,e))
    w.canvas.bind("<Leave>", lambda _: clear_cursor(w))
    def popup(e):
        if w.marking.get() or w.catalog.model.work.editing:
            return w.catalog.mark(e,True)
        menu = plot_context(w)
        menu.bind("<Unmap>",lambda _:w.root.after_idle(menu.destroy))
        menu.tk_popup(e.x_root,e.y_root)
        return "break"
    for event in ("<Button-2>","<Button-3>","<Control-Button-1>"):
        w.canvas.bind(event,popup)


def clear_cursor(w):
    w.canvas.delete("cursor-line")
    if w.current:
        w.cursor.configure(text="")


def cursor(w,event):
    if not hasattr(w, "chart_box"):
        return
    left, top, width, height = w.chart_box
    if not (left <= event.x <= left+width and top <= event.y <= top+height):
        return clear_cursor(w)
    s = getattr(w, "graph_style", None)
    if s and s.cursor_line:
        if w.canvas.find_withtag("cursor-line"):
            w.canvas.coords("cursor-line", event.x, top, event.x, top+height)
        else:
            w.canvas.create_line(event.x, top, event.x, top+height, fill=s.axis_color, dash=(3, 3),
                                 tags="cursor-line")
    if not w.current or not getattr(w,"positions",None):
        return
    i = nearest(w,event)
    row = w.active_plot
    from ..interface_model.plot_controls import readout
    w.cursor.configure(text=readout(row["presentation"]["readout"],row["x"][i],w.current["y"][i]))


def nearest(w,event):
    from bisect import bisect_left
    x = w.active_plot["x"]
    angle = w.angle_at(event.x)
    i = min(len(x)-1,bisect_left(x,angle))
    return i-1 if i and angle-x[i-1] < x[i]-angle else i


def plot_font(w, role, points):
    """Keep Tk font handles alive while their canvas labels are displayed."""
    if not hasattr(w, "plot_fonts"):
        w.plot_fonts = {}
    font = w.plot_fonts.get(role)
    if font is None or font.cget("size") != points:
        font = w.plot_fonts[role] = Font(root=w.root, family="Helvetica", size=points)
    return font


def grid_color(s, minor):
    # Canvas lines are opaque. Blend them against the user's chosen plot colour.
    opacity = s.grid_alpha * (.4 if minor else 1.)
    def channel(i):
        bg = int(s.plot_background[i:i+2], 16)
        fg = int(s.grid_color[i:i+2], 16)
        return round(bg + (fg-bg)*opacity)
    return "#{:02x}{:02x}{:02x}".format(*(channel(i) for i in (1, 3, 5)))


def axes(w, a, b, dx, dy):
    """Use shared tick values and reserve space for the actual Tk text metrics."""
    c = w.canvas
    s = w.graph_style = style(w.controller.host.preferences)
    if c.cget("background") != s.plot_background:
        c.configure(background=s.plot_background)
    width, height = max(1,c.winfo_width()), max(1,c.winfo_height())
    x0,y0,cw,ch = display_rectangle(width,height,w.controller.plot_options.aspect)
    tick_font = plot_font(w, "tick", s.tick_font_size)
    label_font = plot_font(w, "axis", s.label_font_size)
    title_font = plot_font(w, "title", s.title_font_size)
    tick_height = tick_font.metrics("linespace")
    title_height = title_font.metrics("linespace") + 6 if s.title_visible else 0
    labels = {}
    values = {}
    reserve = {}
    y_title = "I / Imax (%)" if not w.current or w.controller.plot_options.normalize else w.txt("Intensity")
    wave = (w.active_plot.get("presentation", {}).get("readout", {}).get("wavelength")
            if w.current else w.controller.empty.get("wavelength"))
    for side in ("left", "right", "bottom", "top"):
        visible = getattr(s, side+"_axis_visible")
        labels[side] = axis_title(s, side, y_title) if visible else ""
        values[side] = visible and getattr(s, side+"_axis_values_visible")
        reserve[side] = (label_font.metrics("linespace")+4 if labels[side] else 0) + (
            s.tick_length+4 if visible else 0)
    vertical = any(values[k] for k in ("left", "right"))
    for side in ("bottom", "top"):
        reserve[side] = max(reserve[side]+(tick_height+2 if values[side] else 0), tick_height/2 if vertical else 0)+4
    top = round(y0 + title_height + reserve["top"])
    height = max(1, round(ch-title_height-reserve["top"]-reserve["bottom"]))
    levels = {"y": tick_levels(s, "y", b, b+dy, height)}
    step, ticks = levels["y"][0]
    tick_width = max((tick_font.measure(tick_label(v, step)) for v in ticks), default=0) if vertical else 0
    for side in ("left", "right"):
        reserve[side] = max(reserve[side]+(tick_width if values[side] else 0), tick_font.measure("000") if (
            values["bottom"] or values["top"]) else 0)+5
    left = round(x0+reserve["left"])
    width = max(1, round(cw-reserve["left"]-reserve["right"]))
    levels["x"] = tick_levels(s, "x", a, a+dx, width)
    w.chart_box = left,top,width,height
    w.angle_at = lambda pixel: a+dx*(pixel-left)/width
    right, bottom = left+width, top+height
    if s.title_visible:
        c.create_text(x0+cw/2, y0+title_height/2, text=s.title_text.strip() or w.workbench.title,
                      fill=s.title_color, font=title_font, tags="plot-title")
    if s.plot_border_visible and s.plot_border_width:
        c.create_rectangle(left,top,right,bottom,outline=s.plot_border_color,width=s.plot_border_width,tags="frame")
    for axis, sides in (("x", ("bottom", "top")), ("y", ("left", "right"))):
        horizontal = axis == "x"
        def xy(along, across):
            return (along, across) if horizontal else (across, along)
        start, end = (left, right) if horizontal else (top, bottom)
        near, far = (top, bottom) if horizontal else (left, right)
        for side in sides:
            if not getattr(s, side+"_axis_visible"):
                continue
            sign = 1 if side in ("bottom", "right") else -1
            base = far if sign > 0 else near
            c.create_line(*xy(start, base), *xy(end, base), fill=s.axis_color, width=s.axis_width, tags=side)
            if labels[side]:
                space = (tick_height+2 if horizontal else tick_width) if values[side] else 0
                offset = s.tick_length+7+space+label_font.metrics("linespace")/2
                c.create_text(*xy((start+end)/2, base+sign*offset), text=labels[side], font=label_font,
                              angle=0 if horizontal else 90, fill=s.axis_color, tags=side+"-title")
        for minor, (step, ticks) in enumerate(levels[axis]):
            color = grid_color(s, minor)
            length = s.tick_length * (.55 if minor else 1.)
            for value in ticks:
                pos = left+width*(value-a)/dx if horizontal else bottom-height*(value-b)/dy
                if w.grid_var.get() and s.grid_alpha:
                    c.create_line(*xy(pos, near), *xy(pos, far), fill=color, width=s.grid_width, tags="grid")
                for side in sides:
                    if not getattr(s, side+"_axis_visible"):
                        continue
                    sign = 1 if side in ("bottom", "right") else -1
                    base = far if sign > 0 else near
                    if length:
                        c.create_line(*xy(pos, base), *xy(pos, base+sign*length), fill=s.axis_color,
                                      width=s.axis_width, tags=side)
                    if values[side] and not minor:
                        text = tick_label(value, step, getattr(s, side+"_axis_scale", None), wave)
                        anchor = {"top":"s", "bottom":"n", "left":"e", "right":"w"}[side]
                        c.create_text(*xy(pos, base+sign*(length+3)), text=text, anchor=anchor,
                                      fill=s.axis_color, font=tick_font, tags=side+"-tick")
    if w.grid_var.get() and s.grid_alpha:
        c.tag_lower("grid")
    return left,top,width,height


def clipped(points, rect):
    """Clip line segments to the plot area when the user zooms in."""
    left, top, width, height = rect
    right, bottom = left+width, top+height
    line = []
    for (x,y),(xx,yy) in zip(points, points[1:]):
        if max(x,xx)<left or min(x,xx)>right or max(y,yy)<top or min(y,yy)>bottom:
            continue
        dx,dy = xx-x,yy-y
        start,end = 0.,1.
        for p,q in ((-dx,x-left),(dx,right-x),(-dy,y-top),(dy,bottom-y)):
            if p<0:
                start = max(start, q/p)
            elif p>0:
                end = min(end, q/p)
        if start > end:
            continue
        a = (x,y) if not start else (x+start*dx,y+start*dy)
        b = (xx,yy) if end == 1 else (x+end*dx,y+end*dy)
        if not line or line[-1] != a:
            if line:
                yield line
            line = [a]
        line.append(b)
    if line:
        yield line


def activity_panel(w, center):
    style = ttk.Style(w.root)
    style.layout("Finder.TNotebook.Tab", [])
    w.bottom.configure(style="Finder.TNotebook")
    bar = w.candidate_status_bar = tk.Frame(center, highlightthickness=1, height=30, padx=7)
    bar.pack(fill="x", pady=(1, 4))
    bar.pack_propagate(False)
    title = w.candidate_list_label = tk.Label(bar, borderwidth=0, highlightthickness=0, cursor="hand2",
                                                  font=("Helvetica", -12, "bold"), padx=0)
    title.pack(side="left")
    detail = w.candidate_search_detail_label = tk.Label(bar, anchor="e", font=("Helvetica", -12, "bold"))
    detail.pack(side="right", fill="x", expand=True)
    def refresh():
        menu.delete(0, "end")
        for tab in w.bottom.tabs():
            menu.add_command(label=w.bottom.tab(tab, "text"), command=lambda page=tab: w.bottom.select(page))
    menu = tk.Menu(title, tearoff=False, postcommand=refresh)
    title.bind("<Button-1>", lambda _: menu.tk_popup(title.winfo_rootx(), title.winfo_rooty()+title.winfo_height()))
    def current(_):
        key = w.bottom.select()
        if key:
            title.configure(text=w.bottom.tab(key, "text") + "  ▾")
    w.bottom.bind("<<NotebookTabChanged>>", current, add="+")


def show_activity(w, activity):
    w.current_activity = activity
    bar = w.candidate_status_bar
    if getattr(bar, "activity_state", None) != activity.state:
        bg, border, fg = activity.theme_colors(w.dark)
        bar.activity_state = activity.state
        bar.configure(bg=bg, highlightbackground=border)
        w.candidate_list_label.configure(bg=bg, fg=fg, activebackground=bg, activeforeground=fg)
        w.candidate_search_detail_label.configure(bg=bg, fg=fg)
    w.candidate_search_detail_label.configure(text=activity.detail)


def splitters(w):
    yield "main", w.panes, w.panes.winfo_width(), w.spec.sizes
    yield "center", w.center, w.center.winfo_height(), w.spec.center_sizes
    yield "composition", w.catalog.page, w.catalog.page.winfo_height(), (280, 380)


def grids(w):
    spec = w.catalog.model.spec
    yield "results", w.catalog.results, spec.column_widths
    yield "selected", w.catalog.selected, spec.selected_widths


def arrange(w, saved=None):
    from ..interface_model.layout import workspace_sizes, column_sizes
    saved = saved or {}
    for key, pane, extent, defaults in splitters(w):
        if extent <= 20:
            continue
        sizes = workspace_sizes(key, saved.get(key), defaults, extent)
        for i in range(len(sizes)-1):
            pane.sashpos(i, sum(sizes[:i+1]))
    for key, grid, defaults in grids(w):
        for i, size in enumerate(column_sizes(saved.get(key), defaults, grid.winfo_width())):
            grid.column(i, width=size)


def save_layout(w):
    values = {"pinned": not w.edit_layout.get()}
    for key, pane, extent, defaults in splitters(w):
        stops = [0, *(pane.sashpos(i) for i in range(len(defaults)-1)), extent]
        values[key] = [b-a for a,b in zip(stops, stops[1:])]
    for key, grid, defaults in grids(w):
        values[key] = [grid.column(i,"width") for i in range(len(defaults))]
    try:
        w.controller.host.settings.save_layout({k:v for k,v in values.items() if k=="pinned" or min(v)>0})
    except (ValueError, OSError) as exc:
        w.status(str(exc))


def setup_layout(w):
    def lock(event):
        if w.edit_layout.get():
            return
        if isinstance(event.widget, ttk.Panedwindow) or event.widget.identify_region(event.x,event.y) == "separator":
            return "break"
    for _, pane, *_ in splitters(w):
        pane.bind("<ButtonPress-1>",lock)
        pane.bind("<B1-Motion>",lock)
    for _, grid, _ in grids(w):
        grid.bind("<ButtonPress-1>",lock,add="+")
    w.root.after(100, lambda: arrange(w, w.controller.host.settings.layout()))


def draw_references(w, data):
    import numpy as np
    data = w.controller.plot_options.reference_plot(data, w.txt)
    s = style(w.controller.host.preferences)
    w.full = reference_bounds(data, s)
    (low,high),(base,top) = w.bounds or w.full
    left, start, width, height = axes(w, low,base,high-low,top-base)
    c = w.canvas
    for layer in data.get("reference_layers", ()):
        color = layer["color"]
        baseline = layer["baseline"]
        if "y" in layer:
            y = np.asarray(layer["y"])+baseline
            x = np.linspace(*data["plot_bounds"][0],len(y))
            pen = s.calculated_width if layer.get("total") else s.phase_profile_width
            a,b = np.searchsorted(x,[low,high])
            points = list(zip(left+(x[max(0,a-1):b+1]-low)*width/(high-low),
                              start+(top-y[max(0,a-1):b+1])*height/(top-base)))
            for path in clipped(points,w.chart_box):
                c.create_line(path,fill=color,width=pen)
        else:
            pen = s.reference_width if layer.get("preview") or layer.get("tick") else s.stick_width
            for x,y in zip(layer["x"],layer["intensities"]):
                y += baseline
                if low <= x <= high and y>base and top>baseline:
                    u = left+(x-low)*width/(high-low)
                    c.create_line(u,start+(top-max(baseline,base))*height/(top-base),
                                  u,start+(top-min(y,top))*height/(top-base),fill=color,width=pen)
    for x,y,title,color in data.get("reference_labels", ()):
        if low <= x <= high and base <= y <= top:
            c.create_text(left+(x-low)*width/(high-low),start+(top-y)*height/(top-base),
                          text=title,fill=color,anchor="s",font=plot_font(w,"legend",s.legend_font_size))
    draw_legend(w, data.get("legend_entries", ()), left,start,width)


def register_label(w, key, tag):
    left, top, width, height = w.chart_box
    box = w.canvas.bbox(tag)
    if not box:
        return
    x, y, right, bottom = box
    size = right-x, bottom-y
    origin = x-left, y-top
    nx, ny = w.controller.labels.resolve(key, origin, (width, height), size)
    w.canvas.move(tag, nx-origin[0], ny-origin[1])
    w.label_boxes[key] = tag, w.canvas.bbox(tag)


def begin_label(w, event):
    for key, (_, box) in getattr(w, "label_boxes", {}).items():
        x,y,right,bottom = box
        if x <= event.x <= right and y <= event.y <= bottom:
            left, top, *_ = w.chart_box
            w.controller.labels.begin(key, (event.x,event.y), (x-left,y-top))
            return True
    return False


def move_label(w, event, finish=False):
    layout = w.controller.labels
    if not layout.drag:
        return
    key = layout.drag[0]
    if key in w.label_boxes:
        tag, (x,y,right,bottom) = w.label_boxes[key]
        left, top, width, height = w.chart_box
        size = right-x, bottom-y
        layout.move((event.x,event.y), (width,height), size)
        nx, ny = layout.resolve(key, (), (width,height), size)
        w.canvas.move(tag, nx+left-x, ny+top-y)
        w.label_boxes[key] = tag, w.canvas.bbox(tag)
    if finish:
        layout.drag = None
    return "break"


def marker(canvas, x, y, color, s, tag, *, outline="white", part="full", diameter=None):
    """Draw the same phase symbol on the pattern and in both legends."""
    r = (diameter or s.marker_size) / 2
    if part in ("left", "right") or isinstance(part, tuple):
        index, count = part if isinstance(part, tuple) else (int(part == "right"), 2)
        span = 360. / count
        return canvas.create_arc(x-r, y-r, x+r, y+r, start=90. + index*span, extent=span,
                                 style=tk.PIESLICE, fill=color, outline="white",
                                 width=.9 if count == 2 else .65, tags=tag)
    if part == "unknown":
        return canvas.create_polygon(x-r, y-r, x, y+r, x+r, y-r, fill="white", outline="#6f6f6f",
                                     width=1.2, tags=tag)
    paint = dict(fill=color, outline=outline, width=1., tags=tag)
    if part == "diamond" or s.marker_shape == "Diamond":
        return canvas.create_polygon(x, y-r, x+r, y, x, y+r, x-r, y, **paint)
    if s.marker_shape == "Triangle":
        return canvas.create_polygon(x, y-r, x+r, y+r, x-r, y+r, **paint)
    draw = canvas.create_rectangle if s.marker_shape == "Square" else canvas.create_oval
    return draw(x-r, y-r, x+r, y+r, **paint)


def draw_legend(w, entries, left, top, width):
    if not entries:
        return
    s = w.graph_style
    font = plot_font(w, "legend", s.legend_font_size)
    prefix = max(24, s.marker_size+4)
    line = max(font.metrics("linespace"), s.marker_size)+3
    size = max(font.measure(item.label) for item in entries)+prefix+5
    pos = {"L":0,"M":.5,"R":1}[w.controller.plot_options.alignment]
    x = left+12+max(0,width-size-24)*pos
    canvas = w.canvas
    for i,entry in enumerate(entries):
        y = top+8+(i+.5)*line
        if entry.symbol in ("line","phase"):
            canvas.create_line(x,y,x+prefix,y,tags="legend",fill=entry.color,
                               width=s.phase_profile_width if entry.symbol=="phase" else s.line_width)
        if entry.symbol in ("phase","dot"):
            marker(canvas, x+prefix/2, y, entry.color, s, "legend", outline=entry.color)
        canvas.create_text(x+prefix+5,y,anchor="w",text=entry.label,tags="legend",font=font,
                           fill=entry.color if entry.symbol=="pattern" else s.axis_color)
    register_label(w, "legend", "legend")


def draw_series_labels(w, names, bounds, left, top, width, height):
    from ..interface_model.plot_legend import series_labels, caption_positions
    labels, shared = series_labels(names, w.controller.plot_options.phase_mode, keyed=True)
    s = w.graph_style
    font = plot_font(w, "legend", s.legend_font_size)
    line = max(font.metrics("linespace"), s.marker_size)+2
    canvas = w.canvas
    anchor = {"L":0,"M":.5,"R":1}[w.controller.plot_options.alignment]

    def phase_row(phases):
        return [(label, tint, font.measure(label)+s.marker_size+13) for label,tint in phases]

    def symbols(x, y, cells, tag):
        for label, tint, span in cells:
            marker(canvas, x+s.marker_size/2, y, tint, s, tag, outline=tint)
            canvas.create_text(x+s.marker_size+4,y,text=label,fill=s.axis_color,tags=tag,anchor="w",font=font)
            x += span

    header = 0
    if shared:
        x = left+5
        header = line+4
        for cell in phase_row(shared):
            if x+cell[2] > left+width and x>left+5:
                header += line
                x = left+5
            symbols(x,top+header-line/2,[cell],"common-phase-legend")
            x += cell[2]
        register_label(w, "common-phase-legend", "common-phase-legend")
        if "common-phase-legend" in w.controller.labels.positions:
            header = 0
    sizes = [(base, line*(bool(title)+bool(phases))) for base,title,_,phases,key in labels]
    positions = dict(caption_positions(bounds,height,header,sizes))
    for index, (_, title, color, phases, key) in enumerate(labels):
        tag = "pattern-name-"+key
        if index not in positions and tag not in w.controller.labels.positions:
            continue
        y = positions.get(index, 0)
        cells = phase_row(phases)
        size = max(font.measure(title), sum(c[2] for c in cells))
        x = left+5+anchor*max(0,width-size-10)
        y += top+line/2
        if title:
            canvas.create_text(x,y,text=title,fill=color,anchor="w",tags=tag,font=font)
            y += line
        symbols(x,y,cells,tag)
        register_label(w, tag, tag)


class Notes:
    def __init__(self, w, split):
        from .tk_formula_keys import bind_indices
        self.w, self.split = w, split
        self.scans, self.groups = set(), set()
        self.open = True
        self.saved, self.timer = None, None
        w.tree.configure(height=4)
        split.add(w.tree, weight=72)
        self.box = ttk.Frame(split)
        split.add(self.box, weight=28)
        self.caption = w.txt("Notes")
        self.title = ttk.Button(self.box, width=1, command=self.toggle)
        self.title.pack(fill="x")
        self.owner = None
        self.editor = tk.Text(self.box, width=1, height=3, wrap="word", undo=True,
                              padx=5, pady=4, highlightthickness=0, relief="flat")
        bind_indices(self.editor, w.controller.host.preferences)
        self.editor.bind("<<Modified>>", self.modified)
        self.editor.bind("<FocusOut>", lambda _: self.flush())
        self.fold()
        split.after_idle(self.initial_size)

    def initial_size(self):
        if self.split.winfo_height() > 10:
            self.split.sashpos(0, round(self.split.winfo_height()*.72))

    def modified(self, event):
        if self.editor.edit_modified():
            self.editor.edit_modified(False)
            if self.timer:
                self.editor.after_cancel(self.timer)
            self.timer = self.editor.after(1600, self.flush)

    def flush(self):
        if self.timer:
            self.editor.after_cancel(self.timer)
            self.timer = None
        self.w.controller.commit_notes()

    def value(self):
        return self.editor.get("1.0", "end-1c")

    def toggle(self):
        if self.open:
            self.saved = self.split.sashpos(0)
            self.flush()
        self.open = not self.open
        self.fold()
        self.split.sashpos(0, self.saved if self.open else self.split.winfo_height()-self.title.winfo_reqheight()-6)

    def fold(self):
        self.title.configure(text=("▾ " if self.open else "▸ ")+self.caption)
        if self.open:
            self.editor.pack(fill="both", expand=True, pady=2)
        else:
            self.editor.pack_forget()

    def update_note(self, item, changed, busy):
        if changed:
            self.caption = self.w.txt("Notes") + (" · "+item.title if item else "")
            text = item.text if item else ""
            owner = (item.series, item.target) if item else None
            if owner != self.owner or text != self.value():
                self.owner = owner
                self.editor.configure(state="normal")
                self.editor.delete("1.0", "end")
                self.editor.insert("1.0", text)
                self.editor.edit_reset()
                self.editor.edit_modified(False)
            self.fold()
        self.editor.configure(state="normal" if item and not busy else "disabled")

    def mark(self, groups, scans):
        if self.groups != groups or self.scans != scans:
            self.groups, self.scans = groups, scans
            sync(self.w, self.w.controller.current)
