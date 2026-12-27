"""Tk editor viewport."""


def tk_diagram(master, form, editor, before):
    import tkinter as tk
    from tkinter import ttk
    panel = tk.Canvas(master,width=450,height=184,background="#f6f8fb",highlightthickness=0)
    panel.pack(before=before)
    rotation = ttk.Scale(master, from_=-180, to=180, value=32)
    rotation.pack(before=before, fill="x")
    def draw(*_):
        if not panel.winfo_exists():
            return
        edges,sites = form.drawing(form.records,editor.picker.current(),
            {k:f.get() for k,f in editor.fields.items()},rotation.get())
        panel.delete("all")
        for a,b in edges:
            panel.create_line(*a,*b,fill="#8194ac",width=1.2)
        for x,y,label,color,index,active in sites:
            r = 8 if active else 6
            tag = panel.create_oval(x-r,y-r,x+r,y+r,fill=color,width=2,outline="#172944" if active else "white")
            panel.create_text(x+9,y,text=label,anchor="w",fill="#15293e")
            if index is not None:
                def select(_, i=index):
                    editor.picker.current(i)
                    editor.load()
                    draw()
                panel.tag_bind(tag,"<Button-1>",select)
    rotation.configure(command=draw)
    editor.picker.bind("<<ComboboxSelected>>",draw,add="+")
    for field in editor.fields.values():
        field.bind("<KeyRelease>",draw,add="+")
    draw()
