"""Qt workbench. Actions and data are supplied by the active application."""
from pathlib import Path
from html import escape

from PySide6.QtCore import QSettings, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QTableView, QPushButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..interface_model.desktop import Desktop
from ..interface_model.signal_form import SIGNAL_ACTIONS, SignalForm, signal_callback
from .chart import Chart, Table
from .formula_keys import ask_label, bind_indices
from ..interface_model.plot_legend import COLORS
from .system_theme import SystemThemeObserver
from .theme import apply_window_theme, is_dark_theme


def label(text, role="sectionTitle"):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setProperty("uiRole", role)
    widget.setWordWrap(True)
    return widget


def swatch(color):
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(3, 3, 10, 10)
    return QIcon(pixmap)


class Window(QMainWindow):
    def __init__(self, session):
        super().__init__()
        self.txt = session.text
        self.ui_text = []
        self.controller = Desktop(session, self)
        self.interface = self.controller.spec
        self.spec = self.interface.workspace
        self.workbench = self.controller.workbench
        screen = self.screen().availableGeometry()
        self.resize(min(1440, screen.width()), min(820, screen.height()))
        self.setMinimumSize(820, 510)
        self.controls, self.items, self.editors = {}, {}, {}
        self.targets_by_key = {}
        self.batch_buttons = {}
        self.ready = False
        self.settings = QSettings(str(session.settings_path("desktop.ini")),
                                  QSettings.Format.IniFormat)
        prefs = session.preferences
        self.dark = is_dark_theme(self) if prefs.theme == "system" else prefs.theme == "dark"
        apply_window_theme(self, self.dark)
        self.theme = SystemThemeObserver(self)
        self.theme.changed.connect(lambda *_: self.apply_theme(session.preferences.theme))
        self.main = QSplitter(Qt.Orientation.Horizontal)
        self.main.setChildrenCollapsible(False)
        self.setCentralWidget(self.main)
        if self.interface.icon:
            self.setWindowIcon(QIcon(self.interface.icon))
        self.toolbar = self.addToolBar(self.txt('Project'))
        self.toolbar.setMovable(False)
        self.toolbar.setStyleSheet("QToolBar { padding: 4px; spacing: 3px; border: 0; }")
        self.menus = {m.id: self.menuBar().addMenu(m.label) for m in self.interface.menus}
        file_menu, edit = self.menus["menu.project"], self.menus["menu.edit"]
        self.imported_layout = False
        for cmd in self.interface.commands:
            key, text, shortcut = cmd.id, cmd.label, cmd.shortcut
            source = "menu." + cmd.menu
            item = self.menus[source].addAction(text)
            item.triggered.connect(self.controller.callback(source, key))
            if shortcut:
                item.setShortcut(shortcut)
                if self.spec and self.interface.accepts("project", key):
                    item.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            if not self.workbench and self.interface.accepts("toolbar", key):
                self.toolbar_button(item, key)
            self.controls[key] = item
        self.recent_menu = self.ui_menu(file_menu, 'Recent projects')
        self.save_result = self.ui_action(file_menu, 'Export latest result…', self.export_result)
        self.recent_menu.aboutToShow.connect(self.rebuild_recent)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText(self.txt('Select data in the project tree.'))
        if self.spec:
            self.build_workspace(edit, file_menu)
        else:
            self.main.addWidget(self.details)
        self.build_inspector()
        self.catalog = None
        if self.interface.catalog:
            from .qt_catalog import CatalogView
            self.catalog = CatalogView(self)
        if not self.workbench:
            self.toolbar.addSeparator()
        self.cancel = self.ui_caption(QPushButton(), 'Cancel task')
        self.cancel.clicked.connect(self.controller.cancel)
        if self.workbench:
            from .qt_workbench import toolbar
            toolbar(self)
        else:
            self.cancel_action = self.toolbar.addWidget(self.cancel)
        self.main.setStretchFactor(1 if self.spec else 0, 1)
        self.reset_layout()
        layout = session.settings.layout()
        self._initial_layout = layout
        self.build_helpers()
        if self.workbench:
            from .qt_workbench import setup_layout
            setup_layout(self, layout)
        if self.workbench:
            from .qt_live import resize_controls, sync_graph_controls
            resize_controls(self, prefs)
            sync_graph_controls(self)
        self.status(f"{self.interface.title}  ·  {self.interface.version}")
        self.controller.refresh()
        if session.issues:
            self.status(" · ".join(session.issues))

    def ui_caption(self, widget, key):
        """Bind only application-owned text. User labels never go through the translator."""
        self.ui_text.append((widget.setText, key))
        widget.setText(self.txt(key))
        return widget

    def ui_menu(self, parent, key):
        menu = parent.addMenu(self.txt(key))
        self.ui_text.append((menu.setTitle, key))
        return menu

    def ui_action(self, parent, key, callback=None):
        action = parent.addAction(self.txt(key))
        if callback is not None:
            action.triggered.connect(callback)
        self.ui_text.append((action.setText, key))
        return action

    def apply_interface_settings(self, previous, prefs):
        from .qt_live import apply_interface
        apply_interface(self, previous, prefs)

    def showEvent(self, event):
        super().showEvent(event)
        saved = self._initial_layout
        if saved is None:
            return
        self._initial_layout = None
        from ..interface_model.layout import workspace_sizes
        defaults = {"main": self.spec.sizes if self.spec else (840, 320),
                    "center": self.spec.center_sizes if self.spec else (), "composition": (260, 390)}
        for key, splitter in self.splitters():
            values = saved.get(key)
            if values is None and self.settings.contains(key):
                if splitter.restoreState(self.settings.value(key)):
                    values = splitter.sizes()
                    if self.workbench:
                        splitter.setHandleWidth(7 if self.tools["layout"].isChecked() else 1)
            length = splitter.width() if key == "main" else splitter.height()
            available = length - (splitter.count() - 1) * splitter.handleWidth()
            if available >= splitter.count():
                splitter.setSizes(workspace_sizes(key, values, defaults[key], available))
        if self.workbench:
            from .qt_workbench import restore_columns
            restore_columns(self, saved)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "workbench", None):
            from .qt_workbench import adapt_toolbar
            adapt_toolbar(self)

    def toolbar_button(self, item, key):
        tool = self.toolbar.addAction(item.text())
        tool.setToolTip(item.toolTip())
        tool.triggered.connect(self.controller.callback("toolbar", key))
        item.changed.connect(lambda: tool.setEnabled(item.isEnabled()))
        self.targets_by_key[key] = self.toolbar.widgetForAction(tool)

    def apply_theme(self, mode):
        dark = is_dark_theme(self) if mode == "system" else mode == "dark"
        if dark == self.dark:
            return
        self.dark = dark
        apply_window_theme(self, dark)
        if self.workbench:
            from .qt_workbench import restyle
            restyle(self)
        elif self.spec:
            self.chart.restyle()

    def splitters(self):
        yield "main", self.main
        if self.spec:
            yield "center", self.center
        if self.workbench:
            yield "composition", self.catalog.composition

    def rebuild_recent(self):
        menu = self.recent_menu
        menu.clear()
        recent = self.controller.host.recent
        for path in recent.read():
            item = menu.addAction(path.replace("&", "&&"))
            item.triggered.connect(lambda checked=False, p=path: self.controller.open_recent(p))
        if menu.isEmpty():
            menu.addAction(self.txt('No recent projects')).setEnabled(False)
        else:
            menu.addSeparator()
            menu.addAction(self.txt('Clear list'), recent.clear)

    def store_layout(self):
        if not self.imported_layout:
            values = {key: splitter.sizes() for key, splitter in self.splitters()}
            values = {k: v for k, v in values.items() if all(v)}
            if self.workbench:
                from .qt_workbench import capture_layout
                values.update(capture_layout(self))
            self.controller.host.settings.save_layout(values)

    def update_message(self, text, question=False):
        box = QMessageBox(self)
        box.setWindowTitle(self.txt("Updates"))
        box.setTextFormat(Qt.PlainText)
        box.setText(text)
        if question:
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def plugin_center(self, check=False):
        from .tools import Tools
        dialog = Tools(self)
        if check:
            dialog.check()
        dialog.exec()
        dialog.deleteLater()

    def apply_graph_settings(self, prefs):
        self.chart.preferences = prefs
        if self.workbench:
            from .qt_live import sync_graph_controls
            sync_graph_controls(self)
        self.redraw()
        self.show_grid()
        self.sync_point(self.controller.current)

    def transfer_settings(self, load):
        host = self.controller.host
        dialog = QFileDialog.getOpenFileName if load else QFileDialog.getSaveFileName
        path = dialog(self, self.txt('Application settings'), "", "JSON (*.json)")[0]
        if not path:
            return
        try:
            if load:
                if QMessageBox.question(self, self.txt('Import settings'),
                        self.txt('Replace settings, shortcuts, panel layout and presets?'),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
                host.settings.import_bundle(path, self.interface)
                self.imported_layout = True
                from ..interface_model.program_settings import ProgramSettings
                ProgramSettings.refresh(self)
                self.status(self.txt('Settings loaded.'))
            else:
                self.store_layout()
                host.settings.export_bundle(path, self.interface)
                self.status(self.txt('Settings saved.'))
        except (OSError, ValueError) as exc:
            self.error(str(exc))

    def reset_layout(self):
        if self.spec:
            self.main.setSizes(self.spec.sizes)
            self.center.setSizes(self.spec.center_sizes)
            if self.workbench:
                self.catalog.composition.setSizes([260, 390])
                for grid in (self.catalog.results, self.catalog.selected):
                    for i, size in enumerate(grid.default_widths):
                        grid.setColumnWidth(i, size)
        else:
            self.main.setSizes([840, 320])

    def build_workspace(self, edit, file_menu):
        sidebar = QWidget()
        sidebar.setMinimumWidth(180 if self.workbench else 150)
        if self.workbench:
            sidebar.setObjectName("projectSidebar")
            sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        left = QVBoxLayout(sidebar)
        if self.workbench:
            from .qt_workbench import sidebar as build_sidebar
            build_sidebar(self, left)
        self.tree_title = label(self.spec.tree_title)
        left.addWidget(self.tree_title)
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.txt('Find in project'))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_tree)
        left.addWidget(self.search)
        if self.workbench:
            self.search.hide()
            self.ui_action(edit, 'Find in project', lambda: (self.search.show(), self.search.setFocus())).setShortcut("Ctrl+F")
        if self.workbench:
            from .qt_workbench import ProjectTree
            self.tree = ProjectTree(self)
        else:
            self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        for cmd in self.interface.commands_for("project"):
            if cmd.shortcut:
                self.tree.addAction(self.controls[cmd.id])
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setIndentation(14)
        self.tree.itemSelectionChanged.connect(self.select_tree)
        if not self.workbench:
            self.tree.currentItemChanged.connect(self.select_tree)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.context_menu)
        if self.workbench:
            self.tree.setObjectName("projectTree")
            self.tree.setIndentation(13)
            self.tree.itemChanged.connect(self.check_tree)
            self.tree.itemDoubleClicked.connect(self.open_project_entry)
        if self.workbench and self.workbench.note_action:
            from .qt_workbench import Notes
            self.note_editor = Notes(self, left)
        else:
            left.addWidget(self.tree)
        self.main.addWidget(sidebar)
        self.center = QSplitter(Qt.Orientation.Vertical)
        self.center.setChildrenCollapsible(False)
        self.main.addWidget(self.center)
        top = QWidget()
        box = QVBoxLayout(top)
        bar = QHBoxLayout()
        self.heading = label(self.txt('Plot'))
        bar.addWidget(self.heading, 1)
        self.grid = self.ui_caption(QCheckBox(), 'Grid')
        self.grid.setChecked(self.controller.current.grid)
        bar.addWidget(self.grid)
        self.compare = QCheckBox(self.txt('Compare'))
        bar.addWidget(self.compare)
        fit = self.fit_button = self.ui_caption(QPushButton(), 'Fit')
        for title, factor in (("−", 0.8), ("+", 1.25)):
            b = QPushButton(title)
            b.setFixedWidth(32)
            b.clicked.connect(lambda _, scale=factor: self.chart.zoom(scale))
            bar.addWidget(b)
        bar.addWidget(fit)
        if self.workbench:
            self.navigation = QWidget()
            self.navigation.setLayout(bar)
            self.navigation.hide()
        else:
            box.addLayout(bar)
        self.stack = QStackedWidget()
        self.chart = Chart(self.spec)
        self.chart.layout_state = self.controller.labels
        self.chart.workbench = self.workbench
        self.chart.preferences = self.controller.host.preferences
        self.chart.picked.connect(self.pick_row)
        if self.workbench:
            from .qt_workbench import CanvasFrame
            self.canvas_frame = CanvasFrame(self.chart, self.controller.plot_options)
            self.stack.addWidget(self.canvas_frame)
        else:
            self.stack.addWidget(self.chart)
        self.welcome = QWidget()
        self.intro = QVBoxLayout(self.welcome)
        self.intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.intro.setSpacing(12)
        self.intro.addWidget(self.ui_caption(label(""), 'Start a project'))
        self.intro.addWidget(self.ui_caption(label("", "muted"), 'Open a project or import data.'))
        self.intro.addWidget(self.ui_caption(QPushButton(clicked=lambda: self.controller.dispatch("open")), 'Open project…'))
        self.stack.addWidget(self.welcome)
        box.addWidget(self.stack, 1)
        controls = self.spec.plot_controls
        if self.workbench:
            from .qt_workbench import plot_controls
            plot_controls(self, box)
        elif controls:
            options = QHBoxLayout()
            for key, title in vars(controls).items():
                if key == "offset":
                    options.addWidget(QLabel(title))
                    field = QSpinBox()
                    field.setRange(0, 200)
                    field.setValue(self.controller.plot_options.offset)
                    field.valueChanged.connect(lambda value: self.plot_option("offset", value))
                else:
                    field = QCheckBox(title)
                    field.setChecked(getattr(self.controller.plot_options, key))
                    field.toggled.connect(lambda value, k=key: self.plot_option(k, value))
                options.addWidget(field)
            box.addLayout(options)
        self.legend = label("", "muted")
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        box.addWidget(self.legend)
        self.readout = label("", "muted")
        self.readout.setMinimumHeight(20)
        if self.workbench:
            self.readout.setWordWrap(False)
            self.readout.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.statusBar().addPermanentWidget(self.readout)
            self.chart.readout.connect(self.plot_readout)
        else:
            self.chart.readout.connect(self.readout.setText)
            box.addWidget(self.readout)
        fit.clicked.connect(self.chart.fit)
        self.grid.toggled.connect(lambda checked: self.controller.toggle("grid", checked))
        self.compare.toggled.connect(lambda checked: self.controller.toggle("compare", checked))
        self.center.addWidget(top)
        self.bottom = QTabWidget()
        self.table = Table(self.spec)
        self.table.selectionModel().currentRowChanged.connect(self.point_changed)
        self.bottom.addTab(self.table, self.spec.table_title)
        self.bottom.addTab(self.details, self.txt('Project data'))
        from .results import Results
        self.results = Results(self.txt)
        self.bottom.addTab(self.results, self.txt('Results'))
        if self.workbench:
            from .qt_workbench import activity_panel
            self.center.addWidget(activity_panel(self))
        else:
            self.center.addWidget(self.bottom)
        self.center.setStretchFactor(0, 3)
        self.center.setStretchFactor(1, 1)
        self.controls["copy"] = self.ui_action(edit, 'Copy row', self.copy_row)
        self.controls["copy"].setShortcut("Ctrl+C")
        view = self.view_menu = self.ui_menu(self.menuBar(), 'View')
        self.ui_action(view, 'Zoom in', lambda: self.chart.zoom(1.25)).setShortcuts(["Ctrl++", "Ctrl+="])
        self.ui_action(view, 'Zoom out', lambda: self.chart.zoom(.8)).setShortcut("Ctrl+-")
        self.ui_action(view, 'Fit', self.chart.fit).setShortcut("Ctrl+0")
        self.ui_action(view, 'Reset panel sizes', self.reset_layout)
        self.ui_action(view, 'Full screen', self.fullscreen).setShortcut("F11")
        if not self.workbench:
            self.toolbar.addSeparator()
        for key, text, callback in (("figure", 'Export image', self.export_figure),
                                    ("csv", 'Export CSV', self.export_csv)):
            self.controls[key] = self.ui_action(file_menu, text, callback)
            if not self.interface.catalog:
                self.toolbar.addAction(self.controls[key])

    def fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def build_inspector(self):
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(235)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setUsesScrollButtons(True)
        self.main.addWidget(self.tabs)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body.setObjectName("processingBody")
        scroll.setObjectName("processingScroll")
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        self.tabs.addTab(scroll, self.spec.inspector_title if self.spec else self.txt('Actions'))
        self.action_groups = {}
        if self.interface.groups:
            self.forms = scroll
            self.group_picker = picker = QComboBox()
            picker.addItems(self.interface.groups)
            layout.addWidget(picker)
            self.selection_info = label("", "muted")
            layout.addWidget(self.selection_info)
            pages = QStackedWidget()
            layout.addWidget(pages)
            for name in self.interface.groups:
                page = QWidget()
                self.action_groups[name] = QVBoxLayout(page)
                self.action_groups[name].setContentsMargins(0, 0, 0, 0)
                pages.addWidget(page)
            picker.currentIndexChanged.connect(pages.setCurrentIndex)
            if self.interface.catalog:
                picker.setCurrentText(self.spec.inspector_title)
        main_layout = layout
        from .command_search import SearchDialog
        menu = self.menus["menu.actions"]
        self.ui_action(menu, 'Find command…', lambda: SearchDialog(self).exec()).setShortcut("Ctrl+K")
        menu.addSeparator()
        for source, menu in self.menus.items():
            for action in self.interface.actions_for(source):
                key = "action:" + action.id
                item = menu.addAction(action.label)
                if self.workbench and action.id == self.interface.catalog.search:
                    item.triggered.connect(lambda: self.catalog.trigger(self.interface.catalog.search))
                else:
                    item.triggered.connect(self.action_callback(source, action))
                if action.shortcut:
                    item.setShortcut(action.shortcut)
                item.setToolTip(action.description)
                self.controls[key] = item
        self.intro_buttons = {}
        for action in self.interface.actions_for("toolbar"):
            key = "action:" + action.id
            item = self.controls[key]
            if not self.workbench and (not self.interface.catalog or action.placement != "example"):
                self.toolbar_button(item, key)
            if self.spec and action.placement in ("import", "example"):
                button = self.intro_buttons[action.id] = QPushButton(action.label)
                if action.placement == "import":
                    button.setProperty("uiRole", "primary")
                button.clicked.connect(self.action_callback("toolbar", action))
                item.changed.connect(lambda i=item, b=button: b.setEnabled(i.isEnabled()))
                self.intro.addWidget(button)
        self.form_labels = {}
        for action in self.interface.actions_for("parameters"):
            item = self.controls["action:" + action.id]
            run = self.action_callback("parameters", action)
            layout = self.action_groups.get(action.group, main_layout)
            title = label(action.label)
            layout.addWidget(title)
            description = None
            if action.description:
                description = label(action.description, "muted")
                layout.addWidget(description)
            form = QFormLayout()
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            fields = {}
            captions = {}
            model = SignalForm(action, self.controller.host.settings)
            parameters = model.fields if action.id in SIGNAL_ACTIONS else action.parameters
            for spec in (() if action.editor or action.id == "xrd.resolve_alignment" else parameters):
                if spec.kind in {"file", "directory", "table"}:
                    continue
                if spec.kind == "text":
                    editor = QLineEdit(spec.default)
                    editor.setMaxLength(spec.limit)
                    if spec.scientific_label:
                        bind_indices(editor, self.controller.host.preferences)
                    fields[spec.id] = editor.text
                elif spec.kind == "choice":
                    editor = QComboBox()
                    for value in spec.choices:
                        editor.addItem(self.txt(value), value)
                    editor.setCurrentIndex(editor.findData(spec.default))
                    fields[spec.id] = editor.currentData
                else:
                    editor = QSpinBox() if spec.kind == "integer" else QDoubleSpinBox()
                    if spec.kind == "number":
                        editor.setDecimals(8)
                    editor.setMinimumWidth(80)
                    editor.setRange(spec.minimum, spec.maximum)
                    editor.setSingleStep(spec.step)
                    editor.setValue(spec.default)
                    fields[spec.id] = editor.value
                captions[spec.id] = QLabel(spec.label)
                form.addRow(captions[spec.id], editor)
            self.editors[action.id] = fields
            layout.addLayout(form)
            apply = QPushButton(action.label)
            self.form_labels[action.id] = title, description, apply, captions
            apply.setProperty("uiRole", "primary")
            apply.setProperty("helpKey", "action:" + action.id)
            apply.clicked.connect(run)
            item.changed.connect(lambda i=item, b=apply: b.setEnabled(i.isEnabled()))
            layout.addWidget(apply)
            if action.preview or action.batch or any(p.kind in ("integer", "number", "choice") for p in action.parameters):
                tools = QHBoxLayout()
                layout.addLayout(tools)
                if action.preview:
                    preview = self.ui_caption(QPushButton(), 'Preview')
                    preview.clicked.connect(self.action_callback("parameters", action, preview=True))
                    item.changed.connect(lambda i=item, b=preview: b.setEnabled(i.isEnabled()))
                    tools.addWidget(preview)
                if action.batch:
                    batch = self.ui_caption(QPushButton(), 'Apply to selected')
                    batch.clicked.connect(self.action_callback("parameters", action, batch=True))
                    self.batch_buttons["action:" + action.id] = batch
                    tools.addWidget(batch)
                if fields and model.supports_presets:
                    preset = self.ui_caption(QPushButton(), 'Presets')
                    preset.clicked.connect(lambda _, k=action.id: self.preset(next(a for a in self.interface.actions if a.id == k)))
                    layout.addWidget(preset)
            layout.addSpacing(14)
        for group in self.action_groups.values():
            group.addStretch()
        main_layout.addStretch()
        if self.spec:
            self.summary = QPlainTextEdit()
            self.summary.setReadOnly(True)
            self.tabs.addTab(self.summary, self.txt('Properties'))
        self.panel_views = {}
        for panel in self.interface.panels:
            widget = QPlainTextEdit()
            widget.setReadOnly(True)
            self.tabs.addTab(widget, panel.label)
            self.panel_views[panel] = widget
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        if self.workbench:
            from PySide6.QtWidgets import QDialog
            self.journal = QDialog(self)
            self.journal.setWindowTitle(self.txt("History log"))
            self.journal.resize(510,460)
            QVBoxLayout(self.journal).addWidget(self.log)
            self.ui_action(self.menus["menu.project"], "History log", self.journal.show)
        else:
            self.tabs.addTab(self.log, self.txt('History log'))

    def preset(self, action):
        model = SignalForm(action, self.controller.host.settings)
        choices = model.presets()
        selected, ok = QInputDialog.getItem(self, self.txt('Presets'), action.label,
                                             [self.txt('Save current…'), self.txt('Defaults'), *choices], 0, False)
        if not ok:
            return
        fields = self.editors[action.id]
        if selected == self.txt('Save current…'):
            name, ok = QInputDialog.getText(self, self.txt('Presets'), self.txt('Name'))
            if ok:
                try:
                    model.save(name, {key: get() for key, get in fields.items()})
                except (OSError, ValueError) as exc:
                    self.error(self.txt(str(exc)))
            return
        for spec in action.parameters:
            editor = fields[spec.id].__self__
            value = choices.get(selected, {}).get(spec.id, spec.default)
            if spec.kind == "choice":
                editor.setCurrentIndex(editor.findData(value))
            else:
                editor.setValue(value)

    def confirm_preview(self, text):
        plot = self.controller.client.preview_plot()
        if plot:
            from PySide6.QtWidgets import QDialog
            import pyqtgraph as pg
            dialog = QDialog(self)
            dialog.setWindowTitle(self.txt("Apply result?"))
            dialog.resize(780, 520)
            layout = QVBoxLayout(dialog)
            graph = pg.PlotWidget(background="white")
            for side, key in (("bottom", "xlabel"), ("left", "ylabel")):
                graph.getAxis(side).setTextPen("#364453")
                graph.getAxis(side).setPen("#364453")
                graph.setLabel(side, plot[key], color="#364453")
            graph.showGrid(x=True, y=True, alpha=.2)
            graph.addLegend(labelTextColor="#364453", brush=(255, 255, 255, 195))
            for curve in plot["curves"]:
                graph.plot(curve["x"], curve["y"], name=escape(curve["label"]),
                           pen=pg.mkPen(curve["color"], width=1.4))
            layout.addWidget(graph, 3)
            report = QPlainTextEdit(text)
            report.setReadOnly(True)
            layout.addWidget(report, 1)
            buttons = QHBoxLayout()
            buttons.addStretch()
            cancel, apply = QPushButton(self.txt("Cancel")), QPushButton(self.txt("Apply"))
            cancel.setDefault(True)
            cancel.clicked.connect(dialog.reject)
            apply.clicked.connect(dialog.accept)
            buttons.addWidget(cancel)
            buttons.addWidget(apply)
            layout.addLayout(buttons)
            try:
                return dialog.exec() == QDialog.DialogCode.Accepted
            finally:
                dialog.deleteLater()
        return QMessageBox.question(self, self.txt('Apply result?'), text) == QMessageBox.StandardButton.Yes

    def confirm_alignment(self, text, decided):
        if QApplication.activeModalWidget() or not self.isVisible():
            return False
        dialog = QMessageBox(self)
        dialog.setWindowTitle(self.txt("Confirm peak alignment"))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(text)
        proceed = dialog.addButton(self.txt("Continue"), QMessageBox.ButtonRole.AcceptRole)
        reject = dialog.addButton(self.txt("Reject"), QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(self.txt("Cancel"), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(reject)
        dialog.setEscapeButton(cancel)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        def finish(_):
            button = dialog.clickedButton()
            decided("accept" if button is proceed else "reject" if button is reject else None)
        dialog.finished.connect(finish)
        dialog.open()
        return True

    def action_callback(self, source, action, **options):
        def read_fields():
            values = {k: read() for k, read in self.editors.get(action.id, {}).items()}
            if self.catalog and action.id == self.catalog.model.spec.search and self.tabs.currentWidget() == self.catalog.page:
                values.update(self.catalog.model.search_values(self.catalog.query.text()))
                values.update({k: v.currentText() for k, v in self.catalog.options.items()})
            return values
        if action.id in SIGNAL_ACTIONS:
            return signal_callback(self.controller, action, source, read_fields, **options)
        return self.controller.callback(source, "action:" + action.id, values=read_fields, **options)

    def set_series(self, rows, selected):
        unchanged = self.ready and list(self.items.values()) == rows
        if (rows and unchanged and not self.controller.plot_changed and self.chart.item.get("id") == selected
                and (not self.workbench or self.tree_snapshot[1] == self.catalog.model.work.series_names(self.controller.current))):
            return
        self.ready = True
        self.items = {row["id"]: row for row in rows}
        snapshot = self.controller.current.project_tree
        if self.workbench:
            snapshot = (snapshot, self.catalog.model.work.series_names(self.controller.current))
        if getattr(self, "tree_snapshot", None) != snapshot:
            self.tree_snapshot = snapshot
            self.rebuild_tree(rows, selected)
        elif not self.workbench and self.tree.currentItem() is not self.nodes.get(selected):
            with QSignalBlocker(self.tree):
                self.tree.setCurrentItem(self.nodes.get(selected))
        self.filter_tree()
        for i, (key, node) in enumerate(() if self.workbench else self.nodes.items()):
            color = self.controller.host.preferences.accent if key == selected else COLORS[1 + i % (len(COLORS)-1)]
            node.setIcon(0, swatch(color))
        item = self.items.get(selected, {})
        self.stack.setCurrentIndex(0 if item or self.workbench else 1)
        if self.workbench:
            self.plot_readout("")
            self.normalize.setEnabled(bool(item))
        else:
            self.heading.setText(item.get("presentation", {}).get("heading") or item.get("name", self.txt('Workspace')))
        self.fit_button.setEnabled(bool(item))
        if self.controller.points_changed:
            self.table.points.reset_item(item)
        self.bottom.setTabText(self.bottom.indexOf(self.table), f"{self.spec.table_title}  ·  {len(item.get('x', []))}")
        if self.workbench and self.bottom.currentWidget() is self.table:
            self.candidate_list_label.setText(self.bottom.tabText(self.bottom.currentIndex()))
        if self.catalog:
            self.catalog.update(item or {"presentation":self.controller.empty})
            if self.workbench:
                from .qt_workbench import structure_list
                with QSignalBlocker(self.tree):
                    structure_list(self, item or {"presentation":self.controller.empty})
        else:
            self.summary.setPlainText(self.controller.client.describe_item(item))
        if self.action_groups:
            self.selection_info.setText(item.get("presentation", {}).get("details", ""))
        self.legend.setText("   ".join(
            f'<span style="color:{c["color"]}">━ {escape(c["label"])}</span>'
            for c in item.get("presentation", {}).get("curves", [])))
        self.legend.setVisible(not self.workbench and self.controller.plot_options.layers and bool(self.legend.text()))
        if self.controller.plot_changed:
            self.redraw()

    def rebuild_tree(self, rows, selected):
        with QSignalBlocker(self.tree):
            self.nodes = {}
            self.tree.clear()
            if self.workbench:
                from .qt_workbench import tree
                self.structure_nodes = {}
                tree(self, self.controller.current)
                return
            groups = {}
            for row in rows:
                meta = row.get("metadata", {})
                kind = str(meta.get("group") or (self.txt('Derived') if meta.get("parent") else
                                                  self.txt('Maps') if "z" in row else self.txt('Series')))
                if kind not in groups:
                    group = groups[kind] = QTreeWidgetItem(self.tree, [kind])
                    group.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    group.setExpanded(True)
                node = QTreeWidgetItem(groups[kind], [row["name"]])
                self.nodes[row["id"]] = node
                if meta.get("parent"):
                    source = self.items.get(str(meta["parent"]), {})
                    node.setToolTip(0, self.txt('Source · ') + source.get("name", str(meta["parent"])))
                node.setData(0, Qt.ItemDataRole.UserRole, row["id"])
                if row["id"] == selected:
                    self.tree.setCurrentItem(node)

    def check_tree(self, item, *_):
        name = item.data(0, Qt.ItemDataRole.UserRole+3)
        if name is not None:
            self.catalog.model.work.check_series(name)
            return
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if key and (item.checkState(0) == Qt.CheckState.Checked) != (key in self.controller.current.checked_ids):
            self.controller.check(key)

    def open_project_entry(self, item, *_):
        if item.data(0, Qt.ItemDataRole.UserRole) in self.nodes:
            self.controller.project_command("rename")
            return
        index = item.data(0, Qt.ItemDataRole.UserRole+2)
        if index is not None:
            commands = self.catalog.model.work.project_commands(index, primary=True)
            if commands:
                commands[0][1]()

    def filter_tree(self):
        text = self.search.text().casefold()
        if self.workbench:
            for node in self.nodes.values():
                node.setHidden(text not in node.text(0).casefold())
            return
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            for j in range(group.childCount()):
                node = group.child(j)
                node.setHidden(text not in node.text(0).casefold())

    def select_tree(self, *_):
        ids = tuple(k for k, node in self.nodes.items() if node.isSelected())
        node = self.tree.currentItem()
        if self.workbench:
            model = self.catalog.model.work
            groups = [name for name, group in self.structure_nodes.items() if group.isSelected()]
            if len(groups) == 1 and not ids:
                model.select_series(groups[0])
                return
            model.active_series = None
            if groups:
                wanted = set(ids).union(*(model.members(name) for name in groups))
                ids = tuple(key for key in self.nodes if key in wanted)
        active = node.data(0, Qt.ItemDataRole.UserRole) if node else None
        if ids:
            self.controller.select(ids, active if active in ids else ids[0])
        else:
            self.sync_workspace(self.controller.current)

    def sync_workspace(self, view):
        with QSignalBlocker(self.tree):
            group = None
            if self.workbench:
                model = self.catalog.model.work
                group = self.structure_nodes.get(model.selected_series(view))
                for name, parent in self.structure_nodes.items():
                    if parent.childCount():
                        code = model.series_check(name, view.checked_ids)
                        parent.setCheckState(0, Qt.CheckState(code))
                    parent.setSelected(group is parent)
            current = group if group is not None else self.nodes.get(view.selection)
            if self.tree.currentItem() is not current:
                self.tree.setCurrentItem(current)
            selected = set(view.selected_ids) if group is None else set()
            for key, node in self.nodes.items():
                if self.workbench:
                    node.setCheckState(0, Qt.CheckState.Checked if key in view.checked_ids else Qt.CheckState.Unchecked)
                if node.isSelected() != (key in selected):
                    node.setSelected(key in selected)
        with QSignalBlocker(self.compare), QSignalBlocker(self.grid):
            self.compare.setChecked(view.compare)
            if self.workbench:
                self.compare.setText(self.catalog.model.work.labels["compare" if view.compare else "single"])
            self.grid.setChecked(view.grid)
        if self.workbench and self.chart.multi != view.compare:
            self.redraw()
        self.show_grid()
        self.sync_point(view)

    def sync_point(self, view):
        if view.point is not None:
            if self.table.currentIndex().row() != view.point:
                with QSignalBlocker(self.table.selectionModel()):
                    self.table.selectRow(view.point)
                    self.table.scrollTo(self.table.points.index(view.point, 0))
            self.chart.select(view.point)

    def sync_zero(self, enabled, checked):
        with QSignalBlocker(self.zero):
            self.zero.setChecked(checked)
            self.zero.setEnabled(enabled)

    def plot_option(self, key, value):
        if self.workbench and key == "zero":
            return self.controller.display_zero(value)
        if key == "alignment":
            self.controller.labels.reset()
        self.controller.plot_options.change(key, value)
        if key == "aspect":
            self.canvas_frame.arrange()
            return
        if key in ("normalize", "offset", "zero", "layers"):
            self.chart.zoomed = False
        self.redraw()
        self.sync_point(self.controller.current)
        self.legend.setVisible(not self.workbench and self.controller.plot_options.layers and bool(self.legend.text()))

    def preview_axis(self, delta):
        if delta is not None and not hasattr(self, "_axis_positions"):
            from dataclasses import replace
            active = self.controller.current.selection
            opts = replace(self.controller.plot_options, raw_axis=active, observed=True, peak_labels=False,
                           difference=False, sticks=True)
            visible = set(self.controller.display_ids()) | {active}
            self._axis_range = self.chart.getViewBox().viewRange(), getattr(self.chart, "zoomed", False)
            self.chart.zoomed = True
            rows = {r["id"]:r for r in opts.transform(list(self.items.values()), visible)}
            self.chart.draw(rows, active, visible)
            self.chart.select(self.controller.current.point)
            self.catalog.draw_marks()
            moving = [*self.chart.axis_items, self.chart.marker, self.chart.mark_points]
            self._axis_positions = [(item, item.pos()) for item in moving if item is not None]
        if delta is None:
            if hasattr(self, "_axis_positions"):
                del self._axis_positions
                self.redraw()
                (x, y), self.chart.zoomed = self._axis_range
                self.chart.getViewBox().setRange(xRange=x, yRange=y, padding=0)
                self.sync_point(self.controller.current)
            return
        for item, origin in self._axis_positions:
            item.setPos(origin.x() - delta, origin.y())

    def redraw(self):
        view = self.controller.current
        rows = self.items
        if self.spec.plot_controls:
            rows = {r["id"]:r for r in self.controller.plot_options.transform(list(rows.values()), self.controller.display_ids())}
        options = self.controller.plot_options
        self.chart.multi, self.chart.phase_mode = view.compare, options.phase_mode
        self.chart.empty = options.reference_plot(self.controller.empty, self.txt)
        self.chart.draw(rows, view.selection, set(self.controller.display_ids()))
        if self.workbench:
            self.catalog.draw_marks()
        if not self.items and not self.workbench:
            self.readout.clear()

    def plot_readout(self, text):
        # A reference mixture has no measured data point to report.
        if not self.items:
            text = self.controller.empty.get("heading", "")
        self.readout.setText(text)

    def show_grid(self):
        show = self.grid.isChecked() and "z" not in self.chart.item
        if self.workbench:
            self.chart.set_graph_grid(show)
        else:
            self.chart.showGrid(x=show, y=show, alpha=.28)

    def point_changed(self, index, _):
        if index.isValid():
            self.controller.point(index.row())

    def pick_row(self, row):
        self.controller.point(row, "plot")

    def copy_row(self):
        row = self.table.currentIndex().row()
        if row >= 0:
            QApplication.clipboard().setText("\t".join(str(col[row]) for col in self.table.points.columns))

    def context_menu(self, pos):
        node = self.tree.itemAt(pos)
        if self.workbench and node and node.data(0, Qt.ItemDataRole.UserRole+2) is not None:
            menu = QMenu(self)
            for title, callback in self.catalog.model.work.project_commands(node.data(0, Qt.ItemDataRole.UserRole+2)):
                menu.addAction(title, callback)
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return
        if node and node.parent() and node.flags() & Qt.ItemFlag.ItemIsSelectable:
            if not node.isSelected():
                self.tree.setCurrentItem(node)
            menu = QMenu(self)
            for cmd in self.interface.commands_for("project"):
                action = menu.addAction(cmd.label, self.controller.callback("project", cmd.id))
                action.setEnabled(self.controller.client.state(cmd.id).enabled)
            menu.addSeparator()
            menu.addAction(self.controls["csv"])
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def show_series_summary(self, table):
        from .series_summary import show
        show(self, table)

    def ask_name(self, command, initial):
        title, prompt = (self.txt('Name'), self.txt('New name')) if command == "rename" else (
            self.txt('Series'), self.txt('Series name (empty to ungroup)'))
        return ask_label(self, title, prompt, initial)

    def context_input(self, role, title, value):
        if role == "rename":
            name = ask_label(self, title, self.txt("Phase name"), value)
            return {"display_name":name} if name and name.strip() else None
        if role == "color":
            from PySide6.QtWidgets import QColorDialog
            color = QColorDialog.getColor(QColor(value), self, title)
            return {"color":color.name()} if color.isValid() else None
        target = QFileDialog.getSaveFileName(self,title,Path(value).name+".cif","CIF (*.cif)")[0]
        return {"name":Path(target).name,"directory":str(Path(target).parent)} if target else None

    def confirm_removal(self, name):
        return QMessageBox.question(self, self.txt('Delete'), f"Удалить набор «{name}»?") == QMessageBox.StandardButton.Yes

    def export_figure(self):
        from ..plot_export.preferences import read_publication_preferences, save_publication_preferences
        profile = self.controller.host.maintenance.profile
        prefs = self.controller.host.settings.read()
        _, directory = read_publication_preferences(profile)
        path, fmt = QFileDialog.getSaveFileName(self, self.txt('Export image'), directory, "SVG (*.svg);;PDF (*.pdf);;PNG (*.png);;JPG (*.jpg)")
        if path:
            if not Path(path).suffix:
                path += "." + fmt.split()[0].lower()
            try:
                self.chart.export(path, prefs.export_width, prefs.export_dpi)
                save_publication_preferences(profile, self.chart.last_export, Path(path).parent)
                self.status(f"Сохранено · {path}")
            except Exception as exc:
                self.error(str(exc))

    def export_result(self):
        from ..io.result_file import export_results
        path = QFileDialog.getSaveFileName(self, self.txt('Export calculation and input'), "", "JSON (*.json)")[0]
        if path:
            try:
                export_results(path, self.controller.host.read_run())
                self.status(f"Сохранено · {path}")
            except (OSError, ValueError) as exc:
                self.error(str(exc))

    def export_csv(self):
        path = QFileDialog.getSaveFileName(self, self.txt('Export table'), "", "CSV (*.csv)")[0]
        if path and self.controller.send("export_csv", source="table", path=path):
            self.status(f"Сохранено · {path}")

    def render(self, title, enabled, contents, busy):
        self.setWindowTitle(title)
        if self.catalog:
            self.catalog.render(enabled, busy)
        if self.spec:
            self.tree.setDisabled(busy)
            for key in ("figure", "csv", "copy"):
                enabled[key] = bool(self.items or key=="figure" and self.controller.empty.get("reference_layers"))
        for key, control in self.controls.items():
            control.setEnabled(not busy and enabled.get(key, True))
        for key, button in self.batch_buttons.items():
            state = self.controller.client.state(key, batch=True)
            button.setEnabled(state.enabled)
            button.setToolTip(state.reason)
        self.save_result.setEnabled(not busy and "method_runs" in contents)
        self.recent_menu.setEnabled(not busy)
        self.cancel_action.setVisible(busy)
        if self.workbench:
            for key in ("open", "new", "save", "import", "mark", "reset", "fit", "identify", "options"):
                live = key in ("new","open","save","import","identify","options") or bool(self.items)
                if key=="fit" and self.controller.empty.get("reference_layers"):
                    live = True
                self.tools[key].setEnabled(live and not busy and enabled.get(key, True))
            for i, b in enumerate(self.order_buttons):
                b.setEnabled(bool(self.items or (not i and self.workbench.series_action)) and not busy)
        if self.spec:
            self.welcome.setEnabled(not busy)
            self.table.setDisabled(busy)
            self.grid.setEnabled(self.controller.client.state("grid").enabled)
            self.compare.setEnabled(self.controller.client.state("compare").enabled)
            self.chart.setDisabled(busy)
        for panel, widget in self.panel_views.items():
            widget.setPlainText(contents.get(panel.section, self.txt('No results yet.')))
        if self.spec:
            self.results.set_records(contents.get("results", ""))
            self.bottom.setTabVisible(self.bottom.indexOf(self.results), bool(self.results.tables))
        if getattr(self, "_detail_contents", None) != contents:
            self._detail_contents = contents
            self.details.setPlainText("\n\n".join(f"{key}\n{value}" for key, value in contents.items())
                                      or self.txt('No additional project data.'))
        self.update_lesson()
        self.log.setPlainText("\n".join(f"{e.revision}  {e.action_id or e.kind}" for e in reversed(self.controller.current.events)))

    def reveal(self, section):
        if self.catalog and section == "entry_cards":
            self.summary.setPlainText(self.catalog.model.data.get("entry_card", ""))
            self.tabs.setCurrentWidget(self.summary)
            return
        if self.catalog and section == "candidates":
            self.bottom.setCurrentWidget(self.catalog.results)
            return
        if self.spec:
            self.bottom.setCurrentWidget(self.results if section == "results" and self.results.tables else self.details)
        for panel, widget in self.panel_views.items():
            if panel.section == section:
                self.tabs.setCurrentWidget(widget)

    def build_helpers(self):
        from .context_help import ContextHelpController
        self.topics = self.controller.host.help_topics()
        self.help_button = self.tools["help"] if self.workbench else QPushButton(self.txt("What's this?"))
        self.help_button.setCheckable(True)
        if not self.workbench:
            self.toolbar.addWidget(self.help_button)
        self.helper = ContextHelpController(self)
        self.help_button.toggled.connect(self.helper.set_enabled)
        self.targets = {}
        for key, action in self.controls.items():
            button = self.targets_by_key.get(key) or self.toolbar.widgetForAction(action)
            if button:
                self.targets[key] = button
        self.targets["parameters"] = self.tabs
        if self.spec:
            self.targets.update(project=self.tree, plot=self.chart, table=self.table,
                                compare=self.compare, grid=self.grid)
        for key, widget in self.targets.items():
            widget.setProperty("helpKey", key)
        from .services import SettingsDialog, inspect_service
        if self.workbench:
            from ..interface_model.plugin_center import MENU as PLUGINS, plugin_tools
            self.plugins_menu = self.ui_menu(self.menuBar(), PLUGINS[0])
            manage = self.ui_action(self.plugins_menu, PLUGINS[1], lambda:self.plugin_center())
            self.tools["plugins"].clicked.connect(manage.trigger)
            entries = plugin_tools(self.controller.host,self.interface)
            if entries:
                tools = self.ui_menu(self.plugins_menu, PLUGINS[2])
                for action in entries:
                    tools.addAction(self.controls["action:"+action.id])
            if self.interface.panels:
                panels = self.ui_menu(self.plugins_menu, PLUGINS[3])
                for panel in self.interface.panels:
                    panels.addAction(panel.label).triggered.connect(lambda _,p=panel:self.reveal(p.section))
        service = self.ui_menu(self.menuBar(), 'Tools')
        if not self.workbench:
            service.addAction(self.txt('Settings…'), lambda: SettingsDialog(self).exec())
            service.addAction(self.txt('Export settings…'), lambda: self.transfer_settings(False))
            service.addAction(self.txt('Import settings…'), lambda: self.transfer_settings(True))
        for title, mode in (('Tasks', "tasks"), ('Diagnostics', "diagnostics"), ('Methods', "methods")):
            self.ui_action(service, title, lambda checked=False, t=title, m=mode: inspect_service(self, self.txt(t), m))
        if not self.workbench:
            service.addAction(self.txt('Plugin Center…'), lambda: self.plugin_center())
        if self.workbench:
            from .qt_settings import ProgramDialog
            from ..interface_model.program_settings import MENU
            self.settings_menu = self.ui_menu(self.menuBar(), MENU[0])
            item = self.ui_action(self.settings_menu, MENU[1])
            item.setMenuRole(item.MenuRole.NoRole)
            item.setShortcut(MENU[2])
            def open_settings(checked=False, page="interface"):
                dialog = ProgramDialog(self, page)
                try:
                    dialog.exec()
                finally:
                    dialog.deleteLater()
            item.triggered.connect(open_settings)
            self.tools["settings"].clicked.connect(item.trigger)
            self.tools["hotkeys"].clicked.connect(lambda: open_settings(page="shortcuts"))
        help_menu = self.ui_menu(self.menuBar(), 'Help')
        self.ui_action(help_menu, "What's this?", self.help_button.click).setShortcut("F1")
        self.ui_action(help_menu, 'How to use', self.help)
        self.ui_action(help_menu, 'Tutorial', self.show_lesson)
        if self.workbench:
            from . import qt_database_guide
            self.ui_action(help_menu, qt_database_guide.db.TITLE, lambda: qt_database_guide.show(self))
        self.lesson = QWidget()
        layout = QVBoxLayout(self.lesson)
        self.lesson_title = label("")
        self.lesson_text = label("", "muted")
        layout.addWidget(self.lesson_title)
        layout.addWidget(self.lesson_text)
        for key, text in (("previous", 'Back'), ("next", 'Next'), ("skip", 'Skip'), ("pause", 'Pause')):
            button = self.ui_caption(QPushButton(), text)
            button.clicked.connect(lambda checked=False, k=key: self.lesson_step(k))
            layout.addWidget(button)
            if key == "pause":
                self.pause = button
        layout.addStretch()
        if self.workbench:
            from PySide6.QtWidgets import QDialog
            self.tutorial = QDialog(self)
            self.tutorial.setWindowTitle(self.txt("Tutorial"))
            self.tutorial.resize(360,310)
            QVBoxLayout(self.tutorial).addWidget(self.lesson)
            self.tutorial.finished.connect(self.update_lesson)
        else:
            self.lesson_tab = self.tabs.addTab(self.lesson, self.txt('Tutorial'))
            self.tabs.currentChanged.connect(self.update_lesson)

    def show_lesson(self):
        if self.workbench:
            self.tutorial.show()
        else:
            self.tabs.setCurrentIndex(self.lesson_tab)
        self.update_lesson()

    def lesson_step(self, action):
        try:
            if self.controller.host.guide.move(action, self.controller.current):
                self.tutorial.hide() if self.workbench else self.tabs.setCurrentIndex(0)
                self.status(self.txt('Tutorial completed'))
            self.update_lesson()
        except OSError as exc:
            self.error(str(exc))

    def update_lesson(self, *_):
        if (not self.tutorial.isVisible() if self.workbench else self.tabs.currentIndex() != self.lesson_tab):
            self.helper.highlight.hide()
            return
        guide = self.controller.host.guide
        step = guide.step
        self.lesson_title.setText(f"{guide.index+1}/{len(guide.steps)}  ·  {step.title}")
        self.pause.setText(self.txt('Resume') if guide.paused else self.txt('Pause'))
        ready = guide.ready(self.controller.current)
        self.lesson_text.setText(step.task + (self.txt('\n\nStep completed') if ready else self.txt('\n\nYou can skip this step.')))
        target = self.targets.get(step.target)
        if target and not guide.paused and step.target != "parameters":
            self.helper.highlight.point(target, target.rect())
        else:
            self.helper.highlight.hide()

    def help(self):
        QMessageBox.information(self, self.txt('Workspace'),
            "Выберите объект в дереве. Щёлкните на графике или в таблице для выбора точки. "
            "Двойной щелчок вернёт полный масштаб. Параметры справа относятся к активному набору. "
            "Через меню проекта можно сохранить изменения и вернуться к предыдущей версии."
            if self.spec else self.txt('Use the actions on the right. Save changes via File.'))

    def ask_recovery(self, label):
        button = QMessageBox.StandardButton
        reply = QMessageBox.question(self, self.txt('Recovery'),
            f"Восстановить документ в отдельном проекте?\n{label}\n"
            "«Нет» удалит рабочую копию. «Отмена» оставит её до следующего запуска.",
            button.Yes | button.No | button.Cancel, button.Cancel)
        return {button.Yes: True, button.No: False}.get(reply)

    def confirm(self, *_):
        button = QMessageBox.StandardButton
        reply = QMessageBox.question(self, self.txt('Project'), self.txt('Save changes before closing?'),
                                     button.Save | button.Discard | button.Cancel, button.Cancel)
        return {button.Save: True, button.Discard: False}.get(reply)

    def pick_path(self, save):
        suffix = self.interface.suffix
        dialog = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
        path = dialog(self, self.txt('Project'), "", f"Проекты (*{suffix})")[0]
        return path + suffix if save and path and not path.lower().endswith(suffix.lower()) else path

    def pick_revision(self, versions):
        labels = {v.label: v.number for v in versions}
        choice, ok = QInputDialog.getItem(self, self.txt('History'), self.txt('Open revision'), list(labels), 0, False)
        return labels.get(choice) if ok else None

    def edit_record(self, form):
        from .qt_record import edit_record
        return edit_record(self, form)

    def ask(self, spec):
        if getattr(spec, "scientific_label", False):
            return ask_label(self, self.txt("Parameters"), spec.label, str(spec.default))
        if spec.kind == "table":
            from .table_import import ImportDialog
            path = QFileDialog.getOpenFileName(self, spec.label, "", f"Таблицы ({spec.pattern})")[0]
            if path:
                wizard = ImportDialog(path, self)
                if wizard.exec():
                    return wizard.options
            return None
        if spec.kind == "directory":
            return QFileDialog.getExistingDirectory(self, spec.label) or None
        if spec.kind == "file":
            return QFileDialog.getOpenFileName(self, spec.label, "", f"{self.txt('Files')} ({spec.pattern})")[0] or None
        if spec.kind == "choice":
            value, ok = QInputDialog.getItem(self, self.txt('Parameters'), spec.label, [self.txt(v) for v in spec.choices],
                                              spec.choices.index(spec.default), False)
            if ok:
                value = next(v for v in spec.choices if self.txt(v) == value)
        else:
            value, ok = QInputDialog.getText(self, self.txt('Parameters'), spec.label, text=str(spec.default))
        return value if ok else None

    def later(self, callback):
        QTimer.singleShot(50, self, callback)

    def error(self, text):
        QMessageBox.warning(self, self.txt('Error'), text)

    def show_activity(self, activity):
        from .qt_workbench import show_activity
        show_activity(self, activity)

    def status(self, text):
        self.statusBar().showMessage(text)

    def closeEvent(self, event):
        if not self.controller.may_close():
            event.ignore()
            return
        for key, splitter in self.splitters():
            self.settings.setValue(key, splitter.saveState())
        self.settings.sync()
        try:
            self.store_layout()
        except (OSError, ValueError) as exc:
            self.status(str(exc))
        self.controller.host.discard_draft()
        event.accept()


def launch(session):
    app = QApplication.instance() or QApplication([])
    app.setApplicationName(session.describe_interface().title)
    window = Window(session)
    from ..startup_handshake import StartupHandshake
    signal = StartupHandshake.from_environment()
    signal.mark_prepared()
    signal.wait_until_show(app.processEvents)
    window.show()
    window.controller.ready()
    signal.mark_ready()
    if window.workbench:
        from .qt_database_guide import schedule
        schedule(window)
    return app.exec()
