"""Tk renderer for the desktop plugin center."""
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from ..interface_model.plugin_center import PluginCenter, TOP, BOTTOM, WIDTHS, COLUMNS


class PluginDialog:
    def __init__(self, owner, check=False):
        from ..interface_model.program_settings import ProgramSettings
        self.model = PluginCenter(owner.controller.host,"tk", on_language=lambda: ProgramSettings.refresh(owner))
        self.tr = self.model.tr
        w = self.window = tk.Toplevel(owner.root)
        w.transient(owner.root)
        w.geometry("970x490")
        w.protocol("WM_DELETE_WINDOW",self.close)
        top = ttk.Frame(w)
        top.pack(fill="x",padx=10,pady=8)
        self.buttons = {}
        self.actions(top,TOP)
        self.language = ttk.Combobox(top,values=("English","Русский"),state="readonly",width=13)
        if self.model.service.packs:
            self.language.pack(side="right")
            self.language_label = ttk.Label(top)
            self.language_label.pack(side="right",padx=8)
            self.language.bind("<<ComboboxSelected>>",lambda _:self.safe(self.choose_language))
        box = ttk.Frame(w)
        box.pack(fill="both",expand=True,padx=10)
        table = self.table = ttk.Treeview(box,columns=COLUMNS,show="headings",selectmode="browse")
        scroll = ttk.Scrollbar(box,command=table.yview)
        scroll.pack(side="right",fill="y")
        table.configure(yscrollcommand=scroll.set)
        for i,(name,width) in enumerate(zip(COLUMNS,WIDTHS)):
            table.column(name,width=width,stretch=i==0,anchor="center" if i else "w")
        table.pack(fill="both",expand=True)
        table.bind("<<TreeviewSelect>>",lambda _:self.update_buttons())
        table.bind("<ButtonRelease-1>",self.clicked)
        table.bind("<space>",lambda _:self.invoke("toggle"))
        self.details = ttk.Label(w,wraplength=910)
        self.details.pack(fill="x",padx=10,pady=6)
        actions = ttk.Frame(w)
        actions.pack(fill="x",padx=10)
        self.actions(actions,BOTTOM)
        self.note = ttk.Label(w,wraplength=910)
        self.note.pack(fill="x",padx=10,pady=8)
        self.render()
        if check:
            self.invoke("check")

    def clicked(self,event):
        item = self.table.identify_row(event.y)
        if item:
            self.table.selection_set(item)
            col = self.table.identify_column(event.x)
            if col in ("#2","#3"):
                self.invoke("toggle" if col=="#2" else "permissions")

    def choose_language(self):
        self.model.language(bool(self.language.current()))
        self.render("xrd.ru")

    def actions(self,parent,items):
        for key,title in items:
            b = self.buttons[key] = ttk.Button(parent,text=self.tr(title),command=lambda k=key:self.invoke(k))
            b.pack(side="right" if key=="close" else "left",padx=2)

    def invoke(self,key):
        self.safe(lambda:self.model.run(key,self.selected(),self))

    def selected(self):
        items = self.table.selection()
        return self.model.rows[int(items[0])] if items else None

    def render(self,focus=None):
        self.window.title(self.tr("Plugin Center"))
        if self.model.service.packs:
            self.language_label.configure(text=self.tr("Language"))
        for name in COLUMNS:
            self.table.heading(name,text=self.tr(name))
        self.language.current(int(self.model.russian))
        self.table.delete(*self.table.get_children())
        current = "0"
        for i,row in enumerate(self.model.rows):
            if row.key==focus:
                current = str(i)
            self.table.insert("","end",iid=str(i),values=(row.name,"☑" if row.enabled else "☐",
                row.grants+("…" if row.permissions else ""),row.version,row.available))
        if self.model.rows:
            self.table.selection_set(current)
            self.table.see(current)
        self.note.configure(text=self.model.caption+"\n"+self.model.status)
        self.update_buttons()

    def update_buttons(self):
        row = self.selected()
        self.details.configure(text=row.details if row else "")
        self.language.configure(state="disabled" if self.model.pending else "readonly")
        for key,title in TOP+BOTTOM:
            self.buttons[key].configure(text=self.model.title(key,title,row),
                state="normal" if self.model.enabled(key,row) else "disabled")

    def safe(self,fn):
        try:
            fn()
        except Exception as exc:
            self.render()
            messagebox.showerror(self.tr("Error"),str(exc),parent=self.window)

    def background(self,operation):
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(operation)
        self.model.pending = True
        self.update_buttons()
        self.note.configure(text=self.tr("Checking…"))
        def poll():
            if not future.done():
                self.window.after(100,poll)
                return
            executor.shutdown()
            self.model.pending = False
            self.safe(lambda:self.model.finish_check(future.result()))
            self.render()
        poll()

    def close(self):
        if not self.model.pending:
            self.window.destroy()

    def choose(self,save):
        opts = dict(parent=self.window,filetypes=[("ZIP","*.zip")])
        if save:
            return filedialog.asksaveasfilename(**opts,initialfile="plugin-template.zip",defaultextension=".zip")
        return filedialog.askopenfilename(**opts)

    def confirm(self,text):
        return messagebox.askyesno(self.tr("Confirm"),text,parent=self.window,default="no")

    def info(self,text):
        messagebox.showinfo(self.window.title(),text,parent=self.window)

    def subdialog(self, title):
        w = tk.Toplevel(self.window)
        w.title(self.tr(title))
        w.transient(self.window)
        w.bind("<Escape>", lambda _: w.destroy())
        return w

    def repositories(self, primary, lines):
        w = self.subdialog("Repositories…")
        ttk.Label(w, text=primary).pack(anchor="w", padx=12, pady=10)
        ttk.Label(w, text=self.tr("Additional GitHub repositories, one URL per line")).pack(anchor="w", padx=12)
        field = tk.Text(w, width=70, height=8, wrap="none")
        field.insert("1.0", lines)
        field.pack(fill="both", expand=True, padx=12, pady=8)
        result = None

        def commit():
            nonlocal result
            result = field.get("1.0", "end-1c")
            w.destroy()

        ttk.Button(w, text=self.tr("Save"), command=commit).pack(side="right", padx=12, pady=8)
        ttk.Button(w, text=self.tr("Cancel"), command=w.destroy).pack(side="right")
        w.grab_set()
        self.window.wait_window(w)
        return result

    def author(self, selection):
        from ..interface_model.plugin_author import AREAS, MODES, INSTRUCTIONS
        w = self.subdialog("Create your own plugin")
        top = ttk.Frame(w)
        top.pack(fill="x", padx=12, pady=12)
        mode = tk.IntVar(w, 0)
        for i, name in enumerate(MODES):
            ttk.Radiobutton(top, text=self.tr(name), variable=mode, value=i,
                            command=lambda: refresh()).pack(side="left", padx=4)
        language = ttk.Combobox(top, values=("English", "Русский"), width=12, state="readonly")
        language.current(int(selection.language == "ru"))
        language.pack(side="right")
        ttk.Label(top, text=self.tr("SDK language")).pack(side="right", padx=6)
        hint = ttk.Label(w)
        hint.pack(fill="x", padx=12)
        grid = ttk.Frame(w)
        grid.pack(fill="x", padx=12, pady=10)
        grid.columnconfigure((0, 1), weight=1)
        values, boxes = {}, {}
        for i, key in enumerate([*AREAS, "full"]):
            values[key] = tk.BooleanVar(w)
            box = boxes[key] = ttk.Checkbutton(grid, variable=values[key], command=lambda k=key: toggle(k))
            box.grid(row=i % 5, column=i // 5, sticky="w", padx=5, pady=4)
        actions = ttk.Frame(w)
        actions.pack(fill="x", padx=12, pady=10)
        count = ttk.Label(actions)
        count.pack(side="left")

        def to_clipboard():
            text = selection.prompt()
            w.clipboard_clear()
            w.clipboard_append(text)

        def export():
            path = filedialog.asksaveasfilename(parent=w, initialfile="XRD-SDK.zip", defaultextension=".zip",
                filetypes=[("ZIP","*.zip"),("Markdown","*.md"),("JSON","*.json"),("Prompt","*.txt")])
            if path:
                selection.save(path)
                w.destroy()

        ttk.Button(actions, text=self.tr("Close"), command=w.destroy).pack(side="right")
        save = ttk.Button(actions, text=self.tr("Save SDK…"), command=lambda: self.safe(export))
        save.pack(side="right", padx=4)
        copy = ttk.Button(actions, text=self.tr("Copy prompt and SDK"), command=lambda: self.safe(to_clipboard))

        def refresh():
            selection.mode = "human" if mode.get() else "ai"
            ru = language.current() == 1
            selection.language = "ru" if ru else "en"
            hint.configure(text=self.tr(INSTRUCTIONS[mode.get()]))
            for key, names in AREAS.items():
                boxes[key].configure(text=names[ru])
                values[key].set(key in selection.selected)
            boxes["full"].configure(text=self.tr("All sections"))
            values["full"].set(len(selection.selected) == len(AREAS))
            count.configure(text=f"{len(selection.selected)} / {len(AREAS)}")
            for button in (copy, save):
                button.configure(state="normal" if selection.selected else "disabled")
            if mode.get():
                copy.pack_forget()
            else:
                copy.pack(side="right")

        def toggle(key):
            selection.toggle(key, values[key].get())
            refresh()

        language.bind("<<ComboboxSelected>>", lambda _: refresh())
        refresh()
        w.grab_set()
        self.window.wait_window(w)
