"""Scientific label input for Tk dialogs and inline fields."""
from tkinter import simpledialog, ttk
from ..interface_model.formula_keys import index_character, index_hint


def bind_indices(field, prefs=None):
    aqua = field.tk.call("tk", "windowingsystem") == "aqua"

    def insert(event, command):
        if event.state & 4:  # Control, including AltGr
            return
        char = index_character(event.keysym, shift=bool(event.state & 1), command=command,
                               prefs=prefs, mac_code=(event.keycode >> 24) & 255 if aqua else None)
        if char:
            if field.tag_ranges("sel") if field.winfo_class() == "Text" else field.selection_present():
                field.delete("sel.first", "sel.last")
            field.insert("insert", char)
            return "break"

    field.bind("<Option-KeyPress>" if aqua else "<Alt-KeyPress>", lambda event: insert(event, False))
    if aqua:
        field.bind("<Command-KeyPress>", lambda event: insert(event, True))


def ask_label(parent, title, prompt, initial, prefs):
    class LabelDialog(simpledialog.Dialog):
        def body(self, master):
            ttk.Label(master, text=prompt).pack(anchor="w")
            self.entry = ttk.Entry(master, width=44)
            self.entry.pack(fill="x", pady=6)
            self.entry.insert(0, initial)
            self.entry.selection_range(0, "end")
            self.entry.icursor("end")
            bind_indices(self.entry, prefs)
            ttk.Label(master, text=index_hint(prefs)).pack(anchor="w")
            return self.entry

        def apply(self):
            self.result = self.entry.get()

    return LabelDialog(parent, title).result
