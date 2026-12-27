"""Standard-library catalog renderer."""
import tkinter as tk
from tkinter import ttk
from ..interface_model.catalog_view import CatalogModel


def table(parent, names, height, widths=()):
    frame = ttk.Frame(parent)
    ids = list(range(len(names)))
    grid = ttk.Treeview(frame, columns=ids, show="headings", selectmode="browse", height=height)
    for i, name in enumerate(names):
        grid.heading(i, text=name)
        grid.column(i, width=widths[i] if i < len(widths) else 72, minwidth=40)
    for direction, side, fill, command in (("horizontal", "bottom", "x", grid.xview),
                                           ("vertical", "right", "y", grid.yview)):
        bar = ttk.Scrollbar(frame, orient=direction, command=command)
        bar.pack(side=side, fill=fill)
        grid.configure(**{fill + "scrollcommand": bar.set})
    grid.pack(fill="both", expand=True)
    grid.rows = []
    return frame, grid


def fill(grid, rows, *, auto_select=True):
    if rows == grid.rows:
        return
    grid.rows = rows
    grid.delete(*grid.get_children())
    for i, values in enumerate(rows):
        grid.insert("", "end", iid=str(i), values=values)
    if rows and auto_select:
        grid.selection_set("0")


class CatalogView:
    def __init__(self, w, right, toolbar):
        self.w = w
        self.txt = w.txt
        self.model = model = CatalogModel(w.controller)
        spec = model.spec
        self.pages = pages = ttk.Notebook(right)
        pages.pack(fill="both", expand=True)
        if model.work:
            self.page = ttk.Panedwindow(pages, orient="vertical")
            page = ttk.Frame(self.page)
            self.page.add(page, weight=1)
        else:
            self.page = page = ttk.Frame(pages)
        pages.add(self.page, text=spec.title)
        self.forms = ttk.Frame(pages)
        pages.add(self.forms, text=w.spec.inspector_title)
        self.card = tk.Text(pages, width=40, wrap="word")
        pages.add(self.card, text=spec.detail_title)
        self.cells, self.buttons = {}, []
        if model.work:
            self.element_title = ttk.Label(page, text=model.work.labels["elements"], padding=3)
            self.element_title.pack(anchor="w")
        self.grid = tk.Canvas(page, background="white", width=378, height=222, highlightthickness=0)
        self.grid.pack(fill="both", expand=True)
        self.grid.bind("<Configure>", self.paint)
        self.others = ttk.Button(self.grid,style="Action.TButton", command=self.toggle_others)
        if model.work:
            row = ttk.Frame(page)
            row.pack(fill="x")
            self.legend_labels = {}
            for name in ("Required", "Optional", "Excluded"):
                label = self.legend_labels[name] = ttk.Label(row, text="■ "+self.txt(name),
                                                            foreground=model.colors[name.lower()])
                label.pack(side="left",padx=3)
            page = ttk.Frame(self.page)
            self.page.add(page, weight=2)
        self.info = ttk.Label(page, text=model.legend, wraplength=355)
        self.info.pack(anchor="w", pady=4)
        self.query = ttk.Entry(page)
        self.query.pack(fill="x")
        self.query.bind("<Return>", lambda _: self.trigger(spec.search, lookup=True))
        self.options = {}
        self.flags = {}
        self.filter_labels = {}
        if model.work:
            for key,first,second,*_ in model.work.spec.filters:
                line = ttk.Frame(page)
                line.pack(fill="x")
                self.flags[key] = (tk.BooleanVar(),tk.BooleanVar())
                self.filter_labels[key] = []
                for variable,name in zip(self.flags[key],(first,second)):
                    field = ttk.Checkbutton(line,text=name,variable=variable)
                    field.pack(side="left",padx=4)
                    self.filter_labels[key].append(field)
        for param in model.choices:
            row = ttk.Frame(page)
            row.pack(fill="x")
            ttk.Label(row, text=param.label).pack(side="left")
            picker = self.options[param.id] = ttk.Combobox(row, state="readonly", values=param.choices)
            picker.set(param.default)
            picker.pack(side="left", fill="x", expand=True)
        bar = ttk.Frame(page)
        bar.pack(fill="x")
        self.button(bar, spec.search, model.actions[spec.search].label, lookup=True)
        self.find = self.buttons[-1][1]
        if model.work:
            self.find.configure(style="Action.TButton")
        self.reset = ttk.Button(bar, text=model.work.labels["reset"] if model.work else self.txt('Reset filters'), command=self.clear)
        self.reset.pack(side="left",fill="x",expand=True)
        self.selected_label = ttk.Label(page, text=spec.selected_title)
        self.selected_label.pack(anchor="w")
        frame, self.selected = table(page, spec.selected_columns, 4, spec.selected_widths)
        frame.pack(fill="both", expand=True)
        self.selected.bind("<<TreeviewSelect>>", self.show_card)
        self.selected.bind("<Double-1>", lambda e: self.phase_action(e,"rename"))
        self.selected.bind("<ButtonRelease-1>",lambda e:self.phase_action(e,"color") if e.x < 22 else None)
        for event in ("<Button-2>","<Button-3>","<Control-Button-1>"):
            self.selected.bind(event,lambda e:self.context(e,"phase"))
        self.pane, self.results = table(w.bottom, spec.columns, 5, spec.column_widths)
        w.bottom.insert(0,self.pane, text=spec.results_title)
        w.bottom.select(self.pane)
        self.results.bind("<Double-1>", self.activate_candidate)
        self.results.bind("<Return>", lambda _: self.trigger(spec.accept))
        if model.work:
            for i in range(len(spec.columns)):
                self.results.heading(i,command=lambda k=i:self.sort(k))
            self.results.bind("<ButtonRelease-1>",self.preview)
            for key in ("Up", "Down", "Home", "End", "Prior", "Next"):
                self.results.bind(f"<KeyRelease-{key}>", self.preview)
            for event in ("<Button-2>","<Button-3>","<Control-Button-1>"):
                self.results.bind(event,self.context)
            return
        for key, title in spec.tools:
            self.button(toolbar, key, title)
        for group, title in spec.quick_groups:
            ttk.Button(toolbar, text=title, command=lambda g=group: self.open_group(g)).pack(side="left")

    def retranslate(self):
        """Refresh existing controls without resetting the search or selected rows."""
        self.txt = self.w.txt
        spec = self.model.spec
        self.pages.tab(self.page, text=spec.title)
        self.pages.tab(self.forms, text=self.w.spec.inspector_title)
        self.pages.tab(self.card, text=spec.detail_title)
        self.w.bottom.tab(self.pane, text=spec.results_title)
        self.element_title.configure(text=self.model.work.labels["elements"])
        self.selected_label.configure(text=spec.selected_title)
        self.reset.configure(text=self.model.work.labels["reset"])
        for name, label in self.legend_labels.items():
            label.configure(text="■ "+self.txt(name))
        for key, first, second, *_ in self.model.work.spec.filters:
            for button, text in zip(self.filter_labels[key], (first, second)):
                button.configure(text=text)
        for grid, fields in ((self.selected, spec.selected_columns), (self.results, spec.columns)):
            for i, header in enumerate(fields):
                grid.heading(i, text=header)
        self.draw_marks()

    def activate_candidate(self, event):
        if self.results.identify_region(event.x, event.y) == "cell":
            row = self.results.identify_row(event.y)
            if row:
                self.results.selection_set(row)
                self.model.trigger(self.model.spec.accept, index=int(row))
        return "break"

    def row_index(self, table):
        grid = self.results if table == "candidate" else self.selected
        rows = grid.selection()
        return int(rows[0]) if rows else None

    def sort(self,index):
        model = self.model.work
        previous = model.source_index(self.row_index("candidate"))
        fill(self.results, model.sort(index), auto_select=False)
        if previous is not None:
            self.results.selection_set(str(model.order.index(previous)))

    def preview(self, event):
        if event.type == tk.EventType.ButtonRelease and self.results.identify_region(event.x, event.y) != "cell":
            return
        index = self.row_index("candidate")
        if index is not None:
            self.show_entry(self.model.work.preview(index))

    def show_entry(self, text=None):
        if text is None:
            text = self.model.data.get("entry_card", "")
            self.pages.select(self.card)
        self.card.configure(state="normal")
        self.card.delete("1.0","end")
        self.card.insert("1.0", text)
        self.card.configure(state="disabled")

    def phase_action(self,event,role):
        index = self.selected.identify_row(event.y)
        if index:
            self.model.work.invoke("phase",int(index),role)
            return "break"

    def context(self,event,table="candidate"):
        grid = self.results if table == "candidate" else self.selected
        index = grid.identify_row(event.y)
        if index:
            grid.selection_set(index)
            if table == "candidate" and not self.model.work.preview_text(int(index)):
                self.preview(event)
            menu = tk.Menu(grid,tearoff=False)
            variables = []
            for key,title,role,enabled in self.model.work.context(table,int(index)):
                value = self.model.work.checked(role,int(index))
                if value is not None:
                    checked = tk.BooleanVar(value=value)
                    variables.append(checked)
                    menu.add_checkbutton(label=title,variable=checked,state="normal" if enabled else "disabled",
                        command=lambda r=role:self.model.work.invoke_selected(table,r))
                    continue
                menu.add_command(label=title,state="normal" if enabled else "disabled",
                    command=lambda r=role:self.model.work.invoke_selected(table,r))
            menu.tk_popup(event.x_root,event.y_root)
            menu.destroy()
        return "break"

    def mark_mode(self, enabled):
        if enabled and self.model.work.spec.point_actions:
            self.w.point_edit.set(False)
            self.model.work.edit_mode(False)
        self.model.work.marking = enabled
        self.w.marking.set(enabled)
        if enabled:
            self.pages.select(self.page)
            self.w.status(self.model.work.labels["mark"])
        self.draw_marks()

    def mark(self,event,remove):
        if self.model.work.editing and self.w.current:
            left, top, width, height = self.w.chart_box
            u, v = event.x-left, event.y-top
            if 0 <= u <= width and 0 <= v <= height and width and height:
                (x0, x1), (y0, y1) = self.w.bounds or self.w.full
                dx, dy = (x1-x0)/width, (y1-y0)/height
                self.model.work.edit_point(self.w.active_plot, x0+u*dx, y1-v*dy, dx, dy, remove)
            return "break"
        if self.model.work.marking and self.w.current:
            from .tk_workbench import nearest
            self.model.work.mark(nearest(self.w,event),remove)
            self.draw_marks()
            return "break"

    def draw_marks(self):
        c = self.w.canvas
        c.delete("picked")
        model = self.model.work
        if model.marking:
            for index in model.marks:
                row = self.w.active_plot
                left,top,width,height = self.w.chart_box
                x,y = self.w.project_point(index)
                if left<=x<=left+width and top<=y<=top+height:
                    c.create_polygon(x-7,y-12,x+7,y-12,x,y,fill="#0775cb",outline="white",tags="picked")
        self.find.configure(text=self.txt("Peak search")+f" ({len(model.marks)})" if model.marking
                          else self.model.actions[self.model.spec.search].label)

    def set_options(self,options):
        for key,_,_,first,second,both in self.model.work.spec.filters:
            value = options.get(key,first)
            self.flags[key][0].set(value in (first,both))
            self.flags[key][1].set(value in (second,both))

    def open_group(self, group):
        self.pages.select(self.forms)
        self.w.picker.set(group)
        self.w.picker.event_generate("<<ComboboxSelected>>")

    def paint(self, *_):
        c = self.grid
        c.delete("all")
        step = max(1, (c.winfo_width()-17)/18)
        height = max(1, (c.winfo_height()-18)/9)
        if self.model.work:
            for k,t in enumerate(("P1","P2","P3","P4","P5","P6","P7","L","A"), 1):
                c.create_text(8 if k<=7 else 17+step*2.5,18+(k-.5)*height,text=t,fill="#788da9",font=("Helvetica",-10))
            self.info.configure(text=self.model.work.filter_summary())
        for i in range(18):
            c.create_text(17+(i+.5)*step, 9, text=str(i+1), fill="#627891",font=("Helvetica", 10))
        self.others.configure(style="Action.TButton" if self.model.others()=="optional" else "Exclude.TButton")
        self.others.configure(text=self.txt('Allow others') if self.model.others() == "optional" else self.txt('Exclude others'))
        c.create_window(17+step*7, 18+height*2, window=self.others, width=8*step-2)
        for key, r, col in self.model.spec.cells:
            x, y = 17+(col-1)*step, 18+(r-1)*height
            c.create_rectangle(x, y, x+step-1, y+height-1, fill=self.model.color(key), outline="", tags=key)
            c.create_text(x+step/2, y+height/2, text=key, fill="white", font=("Helvetica", 10, "bold"), tags=key)
            c.tag_bind(key, "<Button-1>", lambda _, k=key: self.toggle(k))
            for event in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):
                c.tag_bind(key, event, lambda _, k=key: self.toggle(k, True))

    def toggle(self, key, exclude=False):
        self.model.toggle(key, exclude)
        self.paint()

    def toggle_others(self):
        self.model.toggle_others()
        self.paint()

    def clear(self):
        self.model.filters.clear()
        if self.model.work:
            self.set_options({"material":"Все"})
            self.model.work.marks.clear()
            self.draw_marks()
        for p in self.model.choices:
            self.options[p.id].set(p.default)
        self.query.delete(0, "end")
        self.paint()

    def trigger(self, key, *, lookup=False):
        selected = (self.selected if key == self.model.spec.remove else self.results).selection()
        options = {k:v.get() for k,v in self.options.items()}
        if self.model.work and key == self.model.spec.search:
            try:
                options.update(self.model.work.parameters({k: [b.get() for b in pair]
                              for k,pair in self.flags.items()}, lookup))
            except ValueError as exc:
                from ..interface_model.catalog_workbench import CandidateActivity
                self.w.show_activity(CandidateActivity("error", str(exc)))
                self.w.status(str(exc))
                return
        self.model.trigger(key, index=int(selected[0]) if selected else None, query=self.query.get(),
                           options=options, lookup=lookup)

    def button(self, parent, key, title, *, lookup=False):
        button = ttk.Button(parent, text=title, command=lambda: self.trigger(key, lookup=lookup))
        button.pack(side="left", fill="x", expand=True)
        self.buttons.append((key, button))

    def show_card(self, *_):
        cards = self.model.data.get("cards", [])
        selection = self.selected.selection()
        i = int(selection[0]) if selection else -1
        self.card.configure(state="normal")
        self.card.delete("1.0", "end")
        self.card.insert("1.0", self.description + "\n\n" + (cards[i] if 0 <= i < len(cards) else ""))
        self.card.configure(state="disabled")

    def update(self, item):
        self.description = self.w.controller.client.describe_item(item) if item.get("id") else ""
        if self.model.update(item):
            self.query.delete(0, "end")
            self.query.insert(0, self.model.data.get("query", ""))
            if self.model.work:
                self.set_options(self.model.data.get("options", {}))
            for p in self.model.choices:
                self.options[p.id].set(self.model.data.get("options", {}).get(p.id, p.default))
            self.paint()
        if self.model.work:
            rows, selected = self.model.work.update_results(item, self.row_index("candidate"))
            fill(self.results, rows, auto_select=False)
            if selected is not None and selected != self.row_index("candidate"):
                self.results.selection_set(str(selected))
            self.w.marking.set(self.model.work.marking)
            if self.model.work.spec.point_actions:
                self.w.point_edit.set(self.model.work.editing)
                self.w.plot_popup.entryconfigure(self.w.point_edit_index,
                    state="normal" if self.model.work.editable else "disabled")
        else:
            fill(self.results, self.model.data.get("rows", []))
        fill(self.selected, [["■  "+r[0], *r[1:]] for r in self.model.data.get("selected", [])])
        for i,color in enumerate(self.model.data.get("colors",[])):
            self.selected.tag_configure(f"phase{i}",foreground=color)
            self.selected.item(str(i),tags=(f"phase{i}",))
        detail = self.model.work and self.model.work.preview_text(self.row_index("candidate"))
        if detail:
            self.show_entry(detail)
        else:
            self.show_card()

    def render(self, enabled, busy):
        for key, button in self.buttons:
            ok = enabled.get("action:" + key, True)
            if key == self.model.spec.remove:
                ok = ok and bool(self.selected.rows)
            if key == self.model.spec.accept:
                ok = ok and bool(self.results.rows)
            button.configure(state="normal" if not busy and ok else "disabled")
