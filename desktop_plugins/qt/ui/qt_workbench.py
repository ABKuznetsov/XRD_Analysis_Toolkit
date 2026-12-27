"""Qt rendering of the catalog workbench controls."""
from PySide6.QtCore import Qt, QSignalBlocker, QSize
from PySide6.QtGui import QActionGroup, QIcon, QShortcut, QKeySequence
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel,
    QMenu, QPushButton, QSizePolicy, QSlider, QToolButton, QTreeWidget, QTreeWidgetItem, QWidget)
from ..interface_model.catalog_workbench import display_rectangle
from .wrapping_layout import WrappingLayout


class CanvasFrame(QWidget):
    def __init__(self, chart, options):
        super().__init__()
        self.setMinimumSize(240, 136)
        self.chart, self.options = chart, options
        chart.setParent(self)

    def arrange(self):
        self.chart.setGeometry(*display_rectangle(self.width(), self.height(), self.options.aspect))

    def resizeEvent(self, event):
        self.arrange()


def sidebar(w, layout):
    labels = dict(w.controller.workbench.labels)
    layout.setContentsMargins(6, 6, 0, 4)
    add = QPushButton(labels["add"])
    add.setStyleSheet("QPushButton{border:1px solid #0eaa91;}")
    add.clicked.connect(w.controller.callback("catalog", "action:"+w.controller.workbench.series_action) if w.controller.workbench.series_action else w.controller.callback("project", "group"))
    layout.addWidget(add)
    row = w.order_row = QHBoxLayout()
    row.setSpacing(4)
    w.order_label = QLabel(labels["order"])
    row.addWidget(w.order_label)
    layout.addLayout(row)
    w.order_buttons = [add]
    for key in ("up", "down"):
        button = QPushButton(labels[key])
        button.setStyleSheet("QPushButton{padding:6px 4px;}")
        button.clicked.connect(lambda _, k=key: w.catalog.model.work.move(k))
        row.addWidget(button)
        w.order_buttons.append(button)


class ProjectTree(QTreeWidget):
    """Only the project command changes order. Never let Qt move rows locally."""
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setDragDropMode(self.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        for signal, value in ((self.itemExpanded, True), (self.itemCollapsed, False)):
            signal.connect(lambda item, opened=value: window.controller.expand_series(
                item.data(0, Qt.ItemDataRole.UserRole+3), opened))

    def scrollTo(self, index, hint=QTreeWidget.ScrollHint.EnsureVisible):
        # A current index below a folded series must not implicitly unfold it.
        if index.parent().isValid() and not self.isExpanded(index.parent()):
            return
        super().scrollTo(index, hint)

    def dropEvent(self, event):
        pos = event.position().toPoint()
        target = self.itemAt(pos)
        if event.source() is not self or target is None:
            return event.ignore()
        series = target.data(0, Qt.ItemDataRole.UserRole+3)
        key = target.data(0, Qt.ItemDataRole.UserRole)
        if key:
            series = target.parent().text(0)
        if not series:
            return event.ignore()
        self.window.catalog.model.work.drop(series, key, pos.y() > self.visualItemRect(target).center().y())
        # Core will rebuild the tree. An accepted Move would also delete the source in Qt.
        event.ignore()


def tree(w, view):
    w.project_structures = None
    model = w.catalog.model.work
    for name, entries in model.tree_rows(view).items():
        group = QTreeWidgetItem(w.tree, [name])
        group.setData(0, Qt.ItemDataRole.UserRole+3, name)
        group.setExpanded(name in w.controller.expanded)
        w.structure_nodes[name] = group
        for key, title in entries:
            node = QTreeWidgetItem(group, [title])
            w.nodes[key] = node
            node.setData(0, Qt.ItemDataRole.UserRole, key)
            node.setToolTip(0, title)
            node.setCheckState(0, Qt.CheckState.Checked if key in view.checked_ids else Qt.CheckState.Unchecked)


def structure_list(w, item):
    titles = item.get("presentation", {}).get("catalog", {}).get("project_titles", [])
    if getattr(w, "project_structures", None) is None:
        w.project_structures = QTreeWidgetItem(w.tree, [w.txt("Project phases")])
        w.project_structures.setFlags(Qt.ItemFlag.ItemIsEnabled)
        w.project_structures.setExpanded(True)
    project = w.project_structures
    project.setHidden(not titles)
    if titles != [project.child(i).text(0) for i in range(project.childCount())]:
        project.takeChildren()
        for i, title in enumerate(titles):
            entry = QTreeWidgetItem(project, [title])
            entry.setFlags(Qt.ItemFlag.ItemIsEnabled)
            entry.setData(0, Qt.ItemDataRole.UserRole+2, i)


def plot_controls(w, box):
    spec = w.controller.workbench
    labels = dict(spec.labels)
    options = w.controller.plot_options
    fields = w.spec.plot_controls
    box.setContentsMargins(3, 4, 2, 3)
    controls = w.plot_bar = QWidget()
    controls.setObjectName("plotControlBar")
    controls.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    controls.setStyleSheet("QPushButton,QComboBox{padding:0 7px;min-height:0;} QComboBox{padding-right:22px;}")
    flow = WrappingLayout(controls, 5)
    box.addWidget(controls)
    def section():
        group = QWidget()
        line = QHBoxLayout(group)
        line.setContentsMargins(0,0,0,0)
        line.setSpacing(3)
        flow.addWidget(group)
        return line
    def toggle(text, key):
        b = QPushButton(text)
        b.setCheckable(True)
        b.setChecked(getattr(options, key))
        b.toggled.connect(lambda checked: w.plot_option(key, checked))
        section().addWidget(b)
        return b

    w.compare = QPushButton(labels["single"])
    w.compare.setCheckable(True)
    section().addWidget(w.compare)
    row = section()
    w.aspect_label = QLabel(labels["aspect"])
    row.addWidget(w.aspect_label)
    w.aspect = QComboBox()
    w.aspect.addItems(spec.aspects)
    w.aspect.setMinimumWidth(77)
    w.aspect.currentTextChanged.connect(lambda value: w.plot_option("aspect", value))
    row.addWidget(w.aspect)
    w.normalize = toggle(fields.normalize, "normalize")
    row = section()
    w.offset_label = QLabel(fields.offset)
    row.addWidget(w.offset_label)
    slider = w.offset = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0,150)
    slider.setFixedWidth(79)
    slider.setValue(options.offset)
    row.addWidget(slider)
    percent = w.offset_percent = QLabel(f"{slider.value()}%")
    percent.setMinimumWidth(35)
    row.addWidget(percent)
    slider.valueChanged.connect(lambda v: percent.setText(f"{v}%"))
    slider.valueChanged.connect(lambda v: w.plot_option("offset", v))
    w.zero = toggle(labels["zero"], "zero")
    w.zero.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    w.zero.customContextMenuRequested.connect(w.controller.edit_display_zero)
    w.zero.setToolTip(w.txt('Shift the scale and markers by the fitted zero. Data stay unchanged.'))
    w.monochrome = toggle(fields.monochrome, "monochrome")
    row = section()
    row.setSpacing(0)
    w.alignment_buttons = {}
    for key in ("L", "M", "R"):
        b = w.alignment_buttons[key] = QPushButton(key)
        b.setCheckable(True)
        b.setAutoExclusive(True)
        b.setChecked(key == options.alignment)
        b.clicked.connect(lambda _, k=key: w.plot_option("alignment", k))
        row.addWidget(b)


def sync_plot_actions(w):
    for key, action in w.plot_actions.items():
        if key != "grid":
            with QSignalBlocker(action):
                action.setChecked(getattr(w.controller.plot_options, key))


def plot_context(w):
    menu = QMenu(w.chart)
    controller = w.controller
    opts = controller.plot_options
    for key, title in controller.workbench.plot_context(controller.current.compare):
        if not key:
            menu.addSeparator()
        elif key == "phase_mode":
            sub = menu.addMenu(title)
            group = QActionGroup(sub)
            for mode, name in controller.workbench.phase_modes():
                action = sub.addAction(name)
                group.addAction(action)
                action.setCheckable(True)
                action.setChecked(mode == opts.phase_mode)
                action.triggered.connect(lambda _, m=mode:controller.plot_command("phase_mode",m))
        elif key in ("export","fit"):
            menu.addAction(title, w.export_figure if key == "export" else w.chart.fit)
        elif key in ("show","hide","clear"):
            menu.addAction(title).triggered.connect(lambda _, k=key:controller.plot_command(k))
        else:
            action = menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(getattr(opts,key))
            action.toggled.connect(lambda checked,k=key:controller.plot_command(k,checked))
    return menu


def toolbar(w):
    spec = w.controller.workbench
    catalog = w.catalog
    w.tools = {}
    menu = w.ui_menu(w.view_menu, "Plot settings")
    w.plot_actions = {}
    menu.aboutToShow.connect(lambda:sync_plot_actions(w))
    for name, text in spec.plot_menu:
        a = w.plot_actions[name] = menu.addAction(text)
        a.setCheckable(True)
        if name == "grid":
            a.setChecked(w.grid.isChecked())
            a.toggled.connect(w.grid.setChecked)
            w.grid.toggled.connect(a.setChecked)
        else:
            a.setChecked(getattr(w.controller.plot_options, name))
            a.toggled.connect(lambda value, k=name: w.controller.plot_command(k, value))
    menu.addSeparator()
    if spec.point_actions:
        model = catalog.model.work
        w.point_edit = menu.addAction(model.labels["point_edit"])
        w.point_edit.setCheckable(True)
        w.point_edit.setEnabled(False)
        def editing(enabled):
            if enabled:
                w.tools["mark"].setChecked(False)
            model.edit_mode(enabled)
            w.chart.editing = model.editing
        w.point_edit.toggled.connect(editing)
        w.chart.edited.connect(lambda *args: model.edit_point(w.chart.item, *args))
        def select_peaks(clear):
            if model.select_peaks(clear):
                w.tools["mark"].setChecked(not clear)
                catalog.draw_marks()
        w.select_peaks = menu.addAction(model.labels["select_peaks"], lambda: select_peaks(False))
        w.clear_peaks = menu.addAction(model.labels["clear_peaks"], lambda: select_peaks(True))
    if "action:xrd.zero" in w.controls:
        menu.addAction(w.controls["action:xrd.zero"])
    w.ui_action(menu, "Show full pattern",w.chart.fit)
    w.ui_action(menu, "Export image…", w.export_figure)
    menu.addAction(w.controls["action:xrd.clear_overlay"])
    w.chart.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    def popup(pos):
        if catalog.model.work.marking or catalog.model.work.editing:
            return
        context = plot_context(w)
        try:
            context.exec(w.chart.viewport().mapToGlobal(pos))
        finally:
            context.deleteLater()
    w.chart.customContextMenuRequested.connect(popup)
    menu = w.layout_menu = w.ui_menu(w.view_menu, "Edit layout")
    for title, widget in (('Project', w.main.widget(0)), ('Candidates',w.bottom), ('Inspector',w.tabs)):
        a = w.ui_action(menu, title)
        a.setCheckable(True)
        a.setChecked(True)
        a.toggled.connect(widget.setVisible)
    w.ui_action(menu, 'Reset layout', w.reset_layout)
    for i, group in enumerate(spec.toolbar):
        if i == 2:
            space = QWidget()
            space.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            w.toolbar.addWidget(space)
        frame = QFrame()
        frame.setObjectName("tools")
        row = QHBoxLayout(frame)
        row.setContentsMargins(3,3,3,3)
        row.setSpacing(1)
        for key, title, icon, compact in group:
            b = w.tools[key] = QToolButton()
            b.setToolTip(title)
            b.setAccessibleName(title)
            b.setText(title)
            if icon:
                b.setProperty("iconSource",spec.icon(icon))
                if not compact:
                    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            elif key == "hotkeys":
                b.setText("⌨ " + title)
            else:
                b.setArrowType(Qt.ArrowType.DownArrow)
            row.addWidget(b)
            if key in ("new","open","save"):
                b.clicked.connect(w.controller.callback("toolbar", key))
                w.targets_by_key[key] = b
            if key in ("import", "options"):
                menu = QMenu(b)
                b.setMenu(menu)
                b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                if key == "import":
                    for k in ("data.import","data.folder","xrd.cif","xrd.reference","xrd.merge","data.demo"):
                        menu.addAction(w.controls["action:"+k])
                else:
                    w.ui_action(menu, 'Search settings', lambda: catalog.open_group(w.txt('Search')))
                    menu.addAction(w.controls["action:"+spec.instrument])
                    w.ui_action(menu, 'Refinement and Le Bail', lambda: catalog.open_group(w.txt('Phases')))
        w.toolbar.addWidget(frame)
    tools = w.tools
    tools["identify"].clicked.connect(lambda: catalog.trigger(catalog.model.spec.search))
    tools["database"].clicked.connect(lambda: catalog.open_group(w.txt('Libraries')))
    tools["fit"].clicked.connect(w.chart.fit)
    tools["reset"].clicked.connect(catalog.model.work.reset_processing)
    tools["mark"].setCheckable(True)
    tools["mark"].toggled.connect(catalog.mark_mode)
    tools["mark"].setToolTip(catalog.model.work.labels["mark"])
    w.escape_marks = QShortcut(QKeySequence("Esc"), w)
    w.escape_marks.activated.connect(lambda: tools["mark"].setChecked(False))
    if spec.point_actions:
        w.escape_marks.activated.connect(lambda: w.point_edit.setChecked(False))
    w.chart.marked.connect(catalog.mark)
    w.cancel_action = w.toolbar.addWidget(w.cancel)
    restyle(w)


def adapt_toolbar(w):
    if not hasattr(w, "tools"):
        return
    # Reserve room for all icons, then show as many translated titles as fit.
    # The frames and the toolbar padding take 48 pixels in the workbench style.
    available = w.width() - 48
    titles = []
    for i, group in enumerate(w.controller.workbench.toolbar):
        for key, title, icon, compact in group:
            button = w.tools[key]
            available -= 21 + button.iconSize().width()
            if key == "hotkeys" or (icon and not compact):
                priority = 0 if key == "identify" else 1 if i < 2 else 3 if key == "hotkeys" else 2
                titles.append((priority, key, title))
    for _, key, title in sorted(titles, key=lambda x: x[0]):
        button = w.tools[key]
        width = button.fontMetrics().horizontalAdvance(title) + 10
        show = available >= width
        if show:
            available -= width
        if key == "hotkeys":
            button.setText("⌨ " + title if show else "⌨")
        else:
            style = Qt.ToolButtonStyle.ToolButtonTextBesideIcon if show else Qt.ToolButtonStyle.ToolButtonIconOnly
            if button.toolButtonStyle() != style:
                button.setToolButtonStyle(style)


def activity_panel(w):
    """Keep a single candidate header. Its title also switches the lower table."""
    from PySide6.QtWidgets import QVBoxLayout
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    bar = w.candidate_status_bar = QFrame(objectName="candidateSearchStatus")
    line = QHBoxLayout(bar)
    line.setContentsMargins(8, 0, 8, 0)
    line.setSpacing(8)
    title = w.candidate_list_label = QToolButton()
    title.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(title)
    title.setMenu(menu)
    detail = w.candidate_search_detail_label = QLabel()
    detail.setTextFormat(Qt.TextFormat.PlainText)
    detail.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    detail.setMinimumHeight(28)
    detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    line.addWidget(title)
    line.addWidget(detail, 1)
    layout.addWidget(bar)
    layout.addWidget(w.bottom, 1)
    w.bottom.tabBar().hide()

    def refresh():
        menu.clear()
        for i in range(w.bottom.count()):
            if w.bottom.isTabVisible(i):
                a = menu.addAction(w.bottom.tabText(i))
                a.setCheckable(True)
                a.setChecked(w.bottom.currentIndex() == i)
                a.triggered.connect(lambda _, n=i: w.bottom.setCurrentIndex(n))

    menu.aboutToShow.connect(refresh)
    w.bottom.currentChanged.connect(lambda i: title.setText(w.bottom.tabText(i)))
    title.setText(w.bottom.tabText(w.bottom.currentIndex()))
    return panel


def show_activity(w, activity):
    w.current_activity = activity
    bar = w.candidate_status_bar
    if bar.property("activityState") != activity.state:
        bg, border, fg = activity.theme_colors(w.dark)
        bar.setProperty("activityState", activity.state)
        bar.setStyleSheet(f"QFrame#candidateSearchStatus{{background:{bg};border:1px solid {border};border-radius:7px;}}"
                          f"QLabel,QToolButton{{color:{fg};background:transparent;border:none;font-weight:700;}}"
                          "QToolButton{padding:3px 16px 3px 0;} QToolButton::menu-indicator{subcontrol-position:right center;}")
    if w.candidate_search_detail_label.text() != activity.detail:
        w.candidate_search_detail_label.setText(activity.detail)
        w.candidate_search_detail_label.setToolTip(activity.detail)


def restyle(w):
    from PySide6.QtGui import QPixmap, QPainter, QColor
    from ..interface_model.palette import palette, BRAND_BLUE, EDIT
    c = palette(w.dark)
    w.toolbar.setStyleSheet(f"""
        QToolBar {{background:{c['bg']}; padding:5px 7px; spacing:8px; border:1px solid {BRAND_BLUE}; border-radius:10px;}}
        QFrame#tools {{background:{c['panel']}; border:1px solid {BRAND_BLUE}; border-radius:8px;}}
        QToolButton {{padding:4px 7px; color:{c['text']}; background:transparent; border:1px solid transparent; font-weight:400;}}
        QToolButton:hover:enabled {{background:{c['hover']}; border-color:{BRAND_BLUE};}}
        QToolButton:checked {{background:#176b5b; color:white; border-color:#37b89c;}}
        QToolButton#editLayoutButton:checked {{background:{EDIT}; color:white; border-color:#d05b70;}}
        QToolButton:disabled {{color:{c['muted']}; background:transparent;}}
        QToolButton::menu-indicator {{image:none; width:0px;}}
    """)
    for button in w.tools.values():
        path = button.property("iconSource")
        if not path:
            continue
        icon = QIcon()
        for scale in (1, 2):
            source = QPixmap(path if scale == 1 else path.replace(".png", "@2x.png"))
            if source.isNull():
                continue
            for mode, state, color in ((QIcon.Normal, QIcon.Off, c["text"]),
                                       (QIcon.Normal, QIcon.On, "#ffffff"),
                                       (QIcon.Disabled, QIcon.Off, c["muted"])):
                pm = source.copy()
                pm.setDevicePixelRatio(1)
                with QPainter(pm) as painter:
                    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
                    painter.fillRect(pm.rect(), QColor(color))
                pm.setDevicePixelRatio(scale)
                icon.addPixmap(pm, mode, state)
        button.setIcon(icon)
    if hasattr(w, "current_activity"):
        w.candidate_status_bar.setProperty("activityState", None)
        show_activity(w, w.current_activity)


def capture_layout(w):
    values = {"pinned": not w.tools["layout"].isChecked()}
    for key in ("results", "selected"):
        grid = getattr(w.catalog, key)
        sizes = [grid.columnWidth(i) for i in range(grid.model().columnCount())]
        if all(sizes):
            values[key] = sizes
    return values


def restore_columns(w, saved):
    from ..interface_model.layout import column_sizes
    for key in ("results", "selected"):
        table = getattr(w.catalog, key)
        header = table.horizontalHeader()
        widths = column_sizes(saved.get(key), table.default_widths, table.viewport().width())
        for i, size in enumerate(widths):
            label = table.data_rows.names[i]
            minimum = header.fontMetrics().horizontalAdvance(label) + 18
            table.setColumnWidth(i, max(minimum, size))


def setup_layout(w, saved):
    from PySide6.QtWidgets import QHeaderView
    from ..interface_model.layout import LAYOUT_HINT
    button = w.tools["layout"]
    button.setObjectName("editLayoutButton")
    button.setToolTip(w.txt(LAYOUT_HINT))
    button.setCheckable(True)
    button.setChecked(not saved.get("pinned", False))

    def toggle(editing, save=True):
        for _, splitter in w.splitters():
            splitter.setHandleWidth(7 if editing else 1)
            for i in range(1, splitter.count()):
                splitter.handle(i).setEnabled(editing)
        mode = QHeaderView.ResizeMode.Interactive if editing else QHeaderView.ResizeMode.Fixed
        for table in (w.catalog.results, w.catalog.selected):
            table.horizontalHeader().setSectionResizeMode(mode)
        if save:
            try:
                w.store_layout()
            except (OSError, ValueError) as exc:
                w.error(str(exc))
    button.toggled.connect(toggle)
    toggle(button.isChecked(), False)


class Notes:
    """A small tree companion. The controller owns selection and persistence."""
    def __init__(self, w, layout):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QPlainTextEdit, QSplitter, QVBoxLayout, QStyle
        from .formula_keys import bind_indices
        self.window = w
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setChildrenCollapsible(False)
        layout.addWidget(self.split, 1)
        self.split.addWidget(w.tree)
        self.box = QWidget()
        self.split.addWidget(self.box)
        column = QVBoxLayout(self.box)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(3)

        def header():
            button = QToolButton()
            button.setCheckable(True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            column.addWidget(button)
            return button

        self.title = header()
        self.title.setChecked(True)
        self.owner = None
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("patternNotes")
        self.editor.setTabChangesFocus(True)
        self.editor.setMinimumHeight(40)
        self.editor.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        bind_indices(self.editor, w.controller.host.preferences)
        column.addWidget(self.editor, 3)
        self.saved = None
        self.title.toggled.connect(self.fold)
        self.icon = w.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        self.timer = QTimer(self.editor)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(w.controller.commit_notes)
        self.editor.textChanged.connect(lambda: self.timer.start(1600))
        self.split.setSizes([720, 280])
        self.fold()

    def fold(self):
        opened = self.title.isChecked()
        self.title.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
        self.editor.setVisible(opened)
        if not opened:
            if self.saved is None:
                self.saved = self.split.sizes()
            self.box.setMaximumHeight(self.title.sizeHint().height())
        elif opened and self.saved is not None:
            self.box.setMaximumHeight(16777215)
            self.split.setSizes(self.saved)
            self.saved = None

    def value(self):
        return self.editor.toPlainText()

    def caption(self, item):
        caption = self.window.txt("Notes")
        self.title.setText(caption + (" · "+item.title if item else ""))
        self.title.setToolTip(self.title.text())

    def update_note(self, item, changed, busy):
        self.editor.setReadOnly(not item or busy)
        if changed or not self.title.text():
            self.caption(item)
            text = item.text if item else ""
            owner = (item.series, item.target) if item else None
            if owner != self.owner or text != self.value():
                self.owner = owner
                self.timer.stop()
                with QSignalBlocker(self.editor):
                    self.editor.setPlainText(text)
            self.fold()

    def mark(self, groups, scans):
        w = self.window
        with QSignalBlocker(w.tree):
            for nodes, marked in ((w.structure_nodes, groups), (w.nodes, scans)):
                for key, node in nodes.items():
                    if node.icon(0).isNull() == (key in marked):
                        node.setIcon(0, self.icon if key in marked else QIcon())
