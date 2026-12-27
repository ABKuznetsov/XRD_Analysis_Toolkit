"""Native controls for the shared program settings session."""
from PySide6.QtCore import Qt, QSize, QSignalBlocker, QTimer
from PySide6.QtGui import QIcon, QPixmap, QPainter, QFont, QColor, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSlider,
    QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)
from ..interface_model import shortcuts
from ..interface_model.program_settings import ProgramSettings


class ShortcutEdit(QLineEdit):
    def __init__(self, value):
        super().__init__()
        self.setReadOnly(True)
        self.setPlaceholderText("—")
        self.record(value)

    def record(self, value):
        self.sequence = value
        self.setText(shortcuts.display(value))

    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        if key == Qt.Key.Key_Escape:
            return super().keyPressEvent(event)
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            return self.record("")
        name = "Space" if key == Qt.Key.Key_Space else QKeySequence(key).toString()
        value = shortcuts.stroke(name, ctrl=bool(mods & Qt.KeyboardModifier.ControlModifier),
                                 alt=bool(mods & Qt.KeyboardModifier.AltModifier),
                                 shift=bool(mods & Qt.KeyboardModifier.ShiftModifier))
        if value:
            self.record(value)


class GraphNumber(QDoubleSpinBox):
    """Keep small tick spacings editable without padding every value with zeros."""
    def textFromValue(self, value):
        return super().textFromValue(value).rstrip("0").rstrip(self.locale().decimalPoint())


class ProgramDialog(QDialog):
    def __init__(self, owner, initial="interface"):
        super().__init__(owner)
        self.owner = owner
        self.model = model = ProgramSettings(owner.controller.host)
        self.display_model = model
        self.txt = tr = model.tr
        self.captions, self.fields, self.editors = [], {}, {}
        self.notes = {}
        self.graph_boxes = {}
        self.swatches = []
        self.changes = QTimer(self)
        self.changes.setSingleShot(True)
        self.changes.timeout.connect(self.apply_preview)
        self._geometry = [(splitter, splitter.sizes()) for _, splitter in owner.splitters()]
        self._widths = {table: [table.columnWidth(i) for i in range(table.model().columnCount())]
                        for table in (owner.catalog.results, owner.catalog.selected)} if owner.workbench else {}
        self.setWindowTitle(model.title)
        self.resize(925, 644)
        self.setMinimumSize(720, 460)
        self.setStyleSheet("QFrame#card{border-radius:8px;}"
                           "QListWidget{background:transparent;border:0} QListWidget::item{padding:5px;border-radius:5px}"
                           "QListWidget::item:selected{background:#ac2849;color:white}")
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        sidebar = self.sidebar = QFrame(objectName="card")
        sidebar.setFixedWidth(212)
        left = QVBoxLayout(sidebar)
        body.addWidget(sidebar)
        self.search = QLineEdit(placeholderText=tr("Find settings"))
        self.search.setClearButtonEnabled(True)
        left.addWidget(self.search)
        self.nav = QListWidget()
        self.nav.setIconSize(QSize(23, 23))
        left.addWidget(self.nav)
        right = QVBoxLayout()
        body.addLayout(right, 1)
        self.heading = QLabel()
        self.heading.setStyleSheet("font-size:21px;font-weight:600;padding:5px")
        right.addWidget(self.heading)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.readers, self.scales = {}, {}
        for page in model.pages:
            icon = QPixmap(48, 48)
            icon.setDevicePixelRatio(2)
            icon.fill(Qt.GlobalColor.transparent)
            painter = QPainter(icon)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(page.color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(0, 0, 24, 24, 5, 5)
            painter.setFont(QFont("Arial", 13))
            painter.setPen(QColor("white"))
            painter.drawText(0, 0, 24, 24, Qt.AlignmentFlag.AlignCenter, page.symbol)
            painter.end()
            item = QListWidgetItem(QIcon(icon), tr(page.title), self.nav)
            item.setSizeHint(QSize(170, 39))
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            self.stack.addWidget(area)
            content = QWidget(objectName="settingsPage")
            content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            area.setWidget(content)
            layout = QVBoxLayout(content)
            card = QFrame(objectName="card")
            layout.addWidget(card)
            form = self.form(card)
            if page.hint and page.id != "interface":
                form.addRow(self.caption(self.note(""), page.hint))
            if page.id == "plot":
                self.graph_group = QComboBox(objectName="graphGroup")
                form.addRow(self.graph_group)
            for field in model.fields[page.id]:
                if page.id == "plot" and field.group not in self.graph_boxes:
                    self.graph_group.addItem(tr(field.group), field.group)
                    box = self.graph_boxes[field.group] = QFrame(objectName="card")
                    form = self.form(box)
                    layout.addWidget(box)
                self.fields[field.key] = QLabel(tr(field.label))
                form.addRow(self.fields[field.key], self.editor(field, page.id))
                if field.key == "frontend":
                    form.addRow(self.caption(self.note(""), page.hint))
            if page.id == "plot":
                self.graph_group.currentIndexChanged.connect(self.open_group)
                self.open_group()
                reset = self.caption(QPushButton(), "Reset graph settings")
                reset.setObjectName("resetGraph")
                reset.setAutoDefault(False)
                reset.clicked.connect(self.reset_graph)
                layout.addWidget(reset)
            if page.id == "interface":
                reset = self.caption(QPushButton(), "Reset to 100%")
                reset.setAutoDefault(False)
                reset.clicked.connect(lambda: [spin.setValue(100) for spin in self.scales.values()])
                form.addRow("", reset)
                self.preview(layout)
            if page.id == "storage":
                self.storage = QVBoxLayout()
                form.addRow(self.storage)
            for i, text in enumerate(model.notes.get(page.id, ())):
                widget = self.notes[page.id, i] = self.note(text)
                form.addRow(widget)
            for key, title in model.actions.get(page.id, ()):
                button = self.caption(QPushButton(), title)
                button.setAutoDefault(False)
                button.clicked.connect(lambda _, k=key: self.save(k))
                if key == "instrument":
                    button.setEnabled(owner.controller.client.state("action:"+owner.workbench.instrument).enabled)
                layout.addWidget(button)
            layout.addStretch()
        self.search.textChanged.connect(self.filter)
        self.nav.currentRowChanged.connect(self.open_page)
        self.nav.setCurrentRow(next(i for i,p in enumerate(model.pages) if p.id == initial))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        for name in ("Save", "Cancel"):
            self.caption(buttons.button(getattr(QDialogButtonBox.StandardButton, name)), name)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self.scale_navigation()

    @staticmethod
    def form(container):
        form = QFormLayout(container)
        form.setContentsMargins(18, 18, 18, 18)
        form.setVerticalSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        return form

    def caption(self, widget, key):
        self.captions.append((widget, key))
        widget.setText(self.txt(key))
        return widget

    def open_group(self):
        for key, box in self.graph_boxes.items():
            box.setVisible(key == self.graph_group.currentData())

    def reset_graph(self):
        for key, value in self.model.graph_defaults().items():
            widget = self.editors[key]
            if isinstance(widget, QComboBox):
                widget.setCurrentIndex(widget.findData(value))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(value)
            elif isinstance(widget, QLineEdit):
                widget.setText(value)
            else:
                widget.setValue(value)
        self.changes.start(0)

    def note(self, text):
        widget = QLabel(self.txt(text))
        widget.setWordWrap(True)
        widget.setTextFormat(Qt.TextFormat.PlainText)
        return widget

    def editor(self, f, page):
        if f.kind == "scale":
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            slider = QSlider(Qt.Orientation.Horizontal)
            spin = self.scales[f.key] = QSpinBox()
            for widget in (slider, spin):
                widget.setRange(75, 150)
                widget.setValue(f.value)
                layout.addWidget(widget)
            spin.setSuffix(" %")
            spin.setMinimumWidth(100)
            slider.valueChanged.connect(spin.setValue)
            spin.valueChanged.connect(slider.setValue)
            spin.valueChanged.connect(lambda: self.changes.start(0))
            widget, read = row, spin.value
        elif f.kind == "shortcut":
            widget = ShortcutEdit(f.value)
            read = lambda: widget.sequence
        elif f.choices:
            widget = QComboBox()
            for key, text in f.choices:
                widget.addItem(text, key)
            widget.setCurrentIndex(widget.findData(f.value))
            if page == "plot" or f.key in ("theme", "language"):
                widget.currentIndexChanged.connect(lambda: self.changes.start(0))
            read = widget.currentData
        elif type(f.value) is bool:
            widget = QCheckBox()
            widget.setChecked(f.value)
            if page == "plot":
                widget.toggled.connect(lambda: self.changes.start(0))
            read = widget.isChecked
        elif page == "plot" and type(f.value) in (float, int):
            from ..interface_model.graph_settings import OPTIONS
            opt = OPTIONS[f.key]
            if type(f.value) is int:
                widget = QSpinBox()
            else:
                widget = GraphNumber()
                widget.setDecimals(10)
                widget.setSingleStep(.01 if opt.limits[1] <= 1 else .1)
            widget.setRange(*opt.limits)
            widget.setValue(f.value)
            widget.valueChanged.connect(lambda: self.changes.start(0))
            read = widget.value
        else:
            widget = QLineEdit(str(f.value))
            read = widget.text
            if page == "plot":
                widget.textChanged.connect(lambda: self.changes.start(65))
                if f.kind != "color":
                    from .formula_keys import bind_indices
                    bind_indices(widget, self.model.prefs)
        widget.setObjectName(f.key)
        self.editors[f.key] = widget
        self.readers[f.key] = read
        if f.kind == "color":
            return self.color_row(widget)
        return widget

    def color_row(self, editor):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(editor, 1)
        swatch = QPushButton()
        self.swatches.append(swatch)
        swatch.setAutoDefault(False)
        swatch.setFixedSize(42, 28)
        swatch.setAccessibleName(self.txt("Choose color"))
        swatch.setToolTip(self.txt("Choose color"))
        line.addWidget(swatch)

        def paint():
            color = QColor(editor.text())
            background = color.name() if color.isValid() else "transparent"
            swatch.setStyleSheet(f"QPushButton{{background:{background};border:1px solid #8794a2}}")

        def choose():
            previous = editor.text()
            dialog = QColorDialog(QColor(previous), self)
            dialog.setWindowTitle(self.txt("Choose color"))
            dialog.currentColorChanged.connect(lambda color: editor.setText(color.name()))
            if dialog.exec():
                editor.setText(dialog.selectedColor().name())
            else:
                editor.setText(previous)
            dialog.deleteLater()

        swatch.clicked.connect(choose)
        editor.textChanged.connect(paint)
        paint()
        return row

    def preview(self, layout):
        card = QFrame(objectName="card")
        layout.addWidget(card)
        line = QHBoxLayout(card)
        for (key, spin), widget in zip(self.scales.items(), (self.caption(QLabel(), "Example"),
                                      self.caption(QPushButton(), "Fit"), QLabel("Si   ·   28.44°   ·   14 820 a.u."))):
            line.addWidget(widget)
            def update(value, w=widget):
                w.setStyleSheet(f"font-size:{round(13 * value / 100)}px")
            spin.valueChanged.connect(update)
            update(spin.value())
            if key == "button_scale":
                widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def filter(self, query):
        pages = self.display_model.pages
        current = self.nav.currentRow()
        matches, selected = self.display_model.filter_pages(query, pages[current].id if current >= 0 else "")
        for i, page in enumerate(pages):
            self.nav.item(i).setHidden(page not in matches)
        self.nav.setCurrentRow(pages.index(selected) if selected else -1)
        if selected and selected.id == "plot" and query.strip():
            for field in self.display_model.fields["plot"]:
                words = " ".join((field.label, self.txt(field.label), field.group, self.txt(field.group))).casefold()
                if all(token in words for token in query.casefold().split()):
                    self.graph_group.setCurrentIndex(self.graph_group.findData(field.group))
                    break

    def scale_navigation(self):
        scale = self.model.host.preferences.text_scale / 100
        self.sidebar.setFixedWidth(round(max(196, 212 * scale)))
        for i in range(self.nav.count()):
            item = self.nav.item(i)
            item.setSizeHint(QSize(self.sidebar.width() - 42, max(36, round(39 * scale))))
            item.setToolTip(item.text())
        self.heading.setStyleSheet(f"font-size:{round(21 * scale)}px;font-weight:600;padding:5px")

    def apply_preview(self):
        previous = self.model.host.preferences
        prefs = self.model.preview(self.owner, {key: read() for key, read in self.readers.items()})
        if prefs is None:
            return
        if previous.language != prefs.language:
            self.retranslate()
        if previous.text_scale != prefs.text_scale or previous.language != prefs.language:
            self.scale_navigation()
        if previous.table_scale != prefs.table_scale or previous.language != prefs.language:
            for table, widths in self._widths.items():
                metrics = table.horizontalHeader().fontMetrics()
                for i, label in enumerate(table.data_rows.names):
                    table.setColumnWidth(i, max(widths[i], metrics.horizontalAdvance(label) + 18))

    def retranslate(self):
        # Load fresh descriptor labels only. The original model owns the draft
        # and the cancellation snapshot until Save or Cancel.
        self.display_model = translated = ProgramSettings(self.model.host)
        self.txt = tr = translated.tr
        self.setWindowTitle(translated.title)
        self.search.setPlaceholderText(tr("Find settings"))
        for widget, key in self.captions:
            widget.setText(tr(key))
        for button in self.swatches:
            button.setAccessibleName(tr("Choose color"))
            button.setToolTip(tr("Choose color"))
        for i, page in enumerate(translated.pages):
            self.nav.item(i).setText(tr(page.title))
            for f in translated.fields[page.id]:
                self.fields[f.key].setText(tr(f.label))
                if f.choices:
                    editor = self.editors[f.key]
                    with QSignalBlocker(editor):
                        for k, text in f.choices:
                            editor.setItemText(editor.findData(k), text)
            for j, text in enumerate(translated.notes.get(page.id, ())):
                if (page.id, j) in self.notes:
                    self.notes[page.id, j].setText(tr(text))
        for i in range(self.graph_group.count()):
            self.graph_group.setItemText(i, tr(self.graph_group.itemData(i)))
        if self.model.report is not None:
            self.scan()
        self.open_page(self.nav.currentRow())

    def open_page(self, index):
        page = self.model.pages[index]
        self.heading.setText(self.txt(page.title if index >= 0 else "No settings found"))
        self.stack.setVisible(index >= 0)
        if index >= 0:
            self.stack.setCurrentIndex(index)
            if page.id == "storage" and not self.model.report:
                self.scan()

    def scan(self):
        while self.storage.count():
            self.storage.takeAt(0).widget().deleteLater()
        self.storage.addWidget(self.note("\n".join(self.model.scan())))
        for key, size in self.model.report.options():
            title = self.model.cleanup_title(key, size)
            button = QPushButton(title)
            button.clicked.connect(lambda _, k=key, t=title: self.clean(k, t))
            self.storage.addWidget(button)

    def clean(self, key, title):
        if QMessageBox.question(self, self.txt("Storage"), self.model.confirmation(key, title), defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.model.clean(key)
            self.scan()

    def save(self, action=""):
        self.changes.stop()
        try:
            if action == "import":
                self.reject()
                self.owner.transfer_settings(True)
                return
            values = {key: read() for key, read in self.readers.items()}
            self.model.commit(self.owner, values, action)
            self.accept()
        except (ValueError, TypeError, OSError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))

    def reject(self):
        self.changes.stop()
        self.model.cancel(self.owner)
        for splitter, sizes in self._geometry:
            if any(sizes):
                splitter.setSizes(sizes)
        for table, widths in self._widths.items():
            for i, size in enumerate(widths):
                table.setColumnWidth(i, size)
        super().reject()
