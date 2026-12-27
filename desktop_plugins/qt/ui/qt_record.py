"""Qt renderer for a record editor."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPushButton, QTabWidget, QVBoxLayout, QWidget)


class ProfileSelector(QWidget):
    """Manage reusable profiles while keeping the measurement in the record dialog."""

    def __init__(self, dialog, library, tr, read, populate):
        super().__init__(dialog)
        self.library, self.tr = library, tr
        self.read, self.populate = read, populate
        self.selected = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(tr("Profile")))
        self.combo = QComboBox(objectName="profileSelector")
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(24)
        row.addWidget(self.combo, 1)
        button = QPushButton(tr("Profiles…"), objectName="profilesButton")
        button.setAutoDefault(False)
        menu = QMenu(button)
        button.setMenu(menu)
        row.addWidget(button)
        menu.addAction(tr("New profile…"), lambda: self.run("new"))
        menu.addAction(tr("Save to my profiles"), lambda: self.run("save"))
        menu.addSeparator()
        menu.addAction(tr("Import profile from file…"), lambda: self.run("import"))
        menu.addAction(tr("Export profile to file…"), lambda: self.run("export"))
        menu.addSeparator()
        self.remove = menu.addAction(tr("Delete saved profile"), lambda: self.run("delete"))
        self.remove.setEnabled(False)
        self.combo.currentIndexChanged.connect(lambda: self.run("select"))
        self.run("current")

    def run(self, command):
        try:
            self._run(command)
        except (ValueError, OSError) as exc:
            with QSignalBlocker(self.combo):
                self.combo.setCurrentIndex(self.selected)
            QMessageBox.warning(self, self.tr("Profile"), str(exc))

    def _run(self, command):
        tr, library = self.tr, self.library
        file_filter = tr("Instrument profile (*.json)")
        name = self.combo.currentData()
        if command == "export":
            path, _ = QFileDialog.getSaveFileName(self, tr("Export instrument profile"),
                                                  "instrument_profile.json", file_filter)
            if path:
                library.export_file(path if Path(path).suffix else path + ".json", self.read())
            return
        if command == "import":
            path, _ = QFileDialog.getOpenFileName(self, tr("Import instrument profile"), "", file_filter)
            if not path:
                return
            name = library.import_file(path)
        elif command == "save":
            name = library.save(self.read())
        elif command == "delete":
            if not name or not library.can_delete(name):
                return
            if QMessageBox.question(self, tr("Delete saved profile"),
                                    tr("Delete saved profile “{name}”?").format(name=name),
                                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            library.delete(name)
            name = None
        elif command == "new":
            name = None

        names = library.names()
        removable = bool(name and library.can_delete(name))
        values = library.new() if command == "new" else library.load(name)
        with QSignalBlocker(self.combo):
            self.combo.clear()
            self.combo.addItem(tr("Current project profile"))
            if command == "new":
                self.combo.addItem(tr("New profile"))
            for entry in names:
                self.combo.addItem(entry, entry)
            self.selected = self.combo.findData(name) if name else int(command == "new")
            self.combo.setCurrentIndex(self.selected)
        self.remove.setEnabled(removable)
        self.populate(values)


def edit_record(parent, form):
    dialog = QDialog(parent)
    dialog.setWindowTitle(form.action.label)
    dialog.setMinimumWidth(490)
    layout = QVBoxLayout(dialog)
    description = QLabel(form.action.description)
    description.setWordWrap(True)
    layout.addWidget(description)
    picker = QComboBox()
    picker.addItems([record["label"] for record in form.records])
    layout.addWidget(picker)
    if form.library and len(form.records) == 1:
        picker.hide()
        dialog.setWindowTitle(form.action.label + " · " + form.records[0]["label"])
    tabs = QTabWidget()
    tabs.setVisible(bool(form.pages))
    layout.addWidget(tabs)
    fields, controls, hints = {}, {}, {}
    for title, parameters in form.pages:
        page = QWidget()
        tabs.addTab(page, title)
        grid = QFormLayout(page)
        grid.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for p in parameters:
            if form.preview_axis and p.id == form.axis:
                widget = QDoubleSpinBox()
                widget.setDecimals(7)
                widget.setRange(p.minimum, p.maximum)
                widget.setSingleStep(p.step)
                widget.valueChanged.connect(form.preview_axis)
                fields[p.id] = (lambda value, w=widget: w.setValue(float(value)), lambda w=widget: str(w.value()))
                reset = QPushButton(parent.txt("Reset correction"))
                reset.clicked.connect(lambda _, w=widget: w.setValue(0.))
                target = QDoubleSpinBox()
                target.setObjectName("reference")
                target.setDecimals(7)
                target.setRange(0., 180.)
                target.setSingleStep(.01)
                target.setValue(form.point)
                align = QPushButton(parent.txt("Align selected point"))
                def adjust(_, w=widget):
                    value = form.align(target.value())
                    if w.minimum() <= value <= w.maximum():
                        w.setValue(value)
                    else:
                        QMessageBox.warning(dialog, form.action.label, parent.txt("Correction outside ±125°."))
                align.clicked.connect(adjust)
                grid.addRow(parent.txt("Observed 2θ, °"), QLabel(f"{form.point:.7f}"))
                grid.addRow(parent.txt("Reference 2θ, °"), target)
                grid.addRow(align, reset)
            elif p.kind == "choice":
                widget = QComboBox()
                for value in p.choices:
                    widget.addItem(parent.txt(value), value)
                fields[p.id] = (lambda value, w=widget: w.setCurrentIndex(w.findData(value)), widget.currentData)
            else:
                widget = QLineEdit()
                if getattr(p, "scientific_label", False):
                    from .formula_keys import bind_indices
                    bind_indices(widget, parent.controller.host.preferences)
                widget.setMaxLength(getattr(p, "limit", 64))
                fields[p.id] = (widget.setText, widget.text)
            widget.setObjectName(p.id)
            grid.addRow(p.label, widget)
            controls[p.id] = (grid, widget)
        if form.draft and parameters:
            hint = QLabel()
            hint.setObjectName(parameters[0].id + "_notes")
            hint.setWordWrap(True)
            hint.setMinimumWidth(410)
            grid.addRow(hint)
            hints[parameters[0].id] = hint

    if form.preview_axis:
        dialog.move(parent.mapToGlobal(parent.rect().topLeft()))
    active = None

    def read_fields():
        return {k: read() for k, (_, read) in fields.items()}

    def update_draft(changed=None):
        draft = form.draft(form.baseline(active), read_fields(), changed)
        for key, value in draft.updates.items():
            with QSignalBlocker(controls[key][1]):
                fields[key][0](value)
        for key, (grid, widget) in controls.items():
            grid.setRowVisible(widget, key not in draft.hidden)
        for key, hint in hints.items():
            hint.setText(draft.notes.get(key, ""))
            hint.setVisible(bool(hint.text()))

    def populate(values):
        for key, value in values.items():
            if form.draft:
                with QSignalBlocker(controls[key][1]):
                    fields[key][0](value)
            else:
                fields[key][0](value)
        if form.draft:
            update_draft()

    def load(index):
        nonlocal active
        if active == index:
            return
        if active is not None and form.values(active) != read_fields():
            picker.setCurrentIndex(active)
            QMessageBox.information(dialog, form.action.label, parent.txt("Apply or cancel the current edits first."))
            return
        active = index
        populate(form.values(index))

    def apply():
        try:
            dialog.changes = form.changes(picker.currentIndex(), read_fields())
        except ValueError as exc:
            QMessageBox.warning(dialog, form.action.label, str(exc))
            return
        dialog.accept()

    picker.setCurrentIndex(form.initial_index)
    picker.currentIndexChanged.connect(load)
    load(form.initial_index)
    if form.library:
        profiles = ProfileSelector(dialog, form.library, parent.txt, read_fields, populate)
        layout.insertWidget(layout.indexOf(tabs), profiles)
        tip = QLabel(parent.txt("Saving a profile updates only the library. Click OK to apply it to measurements."))
        tip.setWordWrap(True)
        layout.insertWidget(layout.indexOf(tabs), tip)
    if form.draft:
        for key, (_, widget) in controls.items():
            signal = widget.currentIndexChanged if isinstance(widget, QComboBox) else widget.textChanged
            signal.connect(lambda _, k=key: update_draft(k))
    if form.drawing:
        from .qt_diagram import qt_diagram
        qt_diagram(parent, form, picker, fields, layout)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText(parent.txt("OK"))
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(parent.txt("Cancel"))
    buttons.accepted.connect(apply)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    try:
        return dialog.changes if dialog.exec() else None
    finally:
        dialog.deleteLater()
