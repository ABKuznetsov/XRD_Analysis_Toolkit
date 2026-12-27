"""Qt renderer for a catalog descriptor. All command payloads come from CatalogModel."""
from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QPointF, Signal
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QMenu, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView, QVBoxLayout, QWidget)
from ..interface_model.catalog_view import CatalogModel


class Rows(QAbstractTableModel):
    def __init__(self, names):
        super().__init__()
        self.names, self.rows, self.colors = names, [], []

    def reset(self, rows, colors):
        self.beginResetModel()
        self.rows, self.colors = rows, colors
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows) if not parent.isValid() else 0

    def columnCount(self, parent=QModelIndex()):
        return len(self.names) if not parent.isValid() else 0

    def headerData(self, i, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole:
            return self.names[i] if orientation == Qt.Orientation.Horizontal else str(i+1)

    def data(self, index, role):
        if index.isValid():
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
                return self.rows[index.row()][index.column()]
            if role == Qt.ItemDataRole.DecorationRole and index.column() == 0 and index.row() < len(self.colors):
                return QColor(self.colors[index.row()])


class CatalogDelegate(QStyledItemDelegate):
    """Anchor combining overlines to their base glyph even with fallback fonts."""

    def paint(self, painter, option, index):
        text = index.data() or ""
        if "\u0305" not in text:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style()
        area = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, opt, opt.widget) + 1
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        try:
            painter.setClipRect(area)
            painter.setFont(opt.font)
            painter.setPen(opt.palette.text().color())
            metrics = QFontMetricsF(opt.font)
            x = area.left() + margin
            baseline = round(area.top() + (area.height() + metrics.ascent() - metrics.descent()) / 2)
            parts = text.split("\u0305")
            plain = "".join(parts)
            painter.drawText(QPointF(x, baseline), plain)
            y = round(baseline - metrics.capHeight() - 2)
            prefix = ""
            for part in parts[:-1]:
                prefix += part
                if prefix:
                    left = x + metrics.horizontalAdvance(prefix[:-1])
                    right = x + metrics.horizontalAdvance(prefix)
                    painter.drawLine(QPointF(left, y), QPointF(right, y))
        finally:
            painter.restore()


class Grid(QTableView):
    navigated = Signal(int)

    def __init__(self, names, widths=()):
        super().__init__()
        self.data_rows = Rows(names)
        self.setModel(self.data_rows)
        self.setItemDelegate(CatalogDelegate(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(True)
        self.default_widths = []
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(26)
        self.horizontalHeader().setMinimumSectionSize(42)
        self.horizontalHeader().setStretchLastSection(True)
        for i, name in enumerate(names):
            width = widths[i] if i < len(widths) else 72
            self.default_widths.append(max(width, self.horizontalHeader().fontMetrics().horizontalAdvance(name) + 22))
            self.setColumnWidth(i, self.default_widths[-1])
        self.setMinimumHeight(78)

    def keyPressEvent(self, event):
        old = self.currentIndex().row()
        super().keyPressEvent(event)
        current = self.currentIndex().row()
        if current != old and current >= 0:
            self.navigated.emit(current)

    def load(self, rows, colors=(), *, auto_select=True):
        previous = self.currentIndex().row()
        if rows != self.data_rows.rows or colors != self.data_rows.colors:
            self.data_rows.reset(rows, colors)
            if rows and auto_select:
                self.selectRow(max(0, min(previous, len(rows) - 1)))


class CatalogView:
    def __init__(self, w):
        self.w = w
        self.txt = w.txt
        self.model = model = CatalogModel(w.controller)
        spec = model.spec
        self.cells = {}
        self.buttons = []
        self.page = QScrollArea()
        self.page.setWidgetResizable(True)
        body = QWidget()
        self.page.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(5)
        if model.work:
            self.element_title = QLabel(model.work.labels["elements"])
            layout.addWidget(self.element_title)
            body.setObjectName("elementPanel")
            body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            self.page.setFrameShape(QScrollArea.Shape.NoFrame)
        grid = QGridLayout()
        grid.setSpacing(1)
        layout.addLayout(grid, 1)
        for r in range(1, 10):
            grid.setRowStretch(r, 1)
        for col in range(1, 19):
            grid.setColumnStretch(col, 1)
            number = QLabel(str(col), alignment=Qt.AlignmentFlag.AlignCenter)
            number.setStyleSheet("font-size: 10px")
            grid.addWidget(number, 0, col)
        if model.work:
            for r,t in enumerate(("P1","P2","P3","P4","P5","P6","P7","L","A"), 1):
                text = QLabel(t)
                text.setProperty("uiRole","muted")
                text.setStyleSheet("font-size:10px;font-weight:600;")
                grid.addWidget(text, r, 0 if r<8 else 3)
        self.others = QPushButton()
        self.others.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        self.others.clicked.connect(self.toggle_others)
        grid.addWidget(self.others, 2, 4, 2, 8)
        for key, r, c in spec.cells:
            b = self.cells[key] = QPushButton(key)
            b.setAccessibleName(key)
            b.setToolTip(key + " · " + model.tip)
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            b.setMinimumSize(15, 19)
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.clicked.connect(lambda _, k=key: self.toggle(k))
            b.customContextMenuRequested.connect(lambda _, k=key: self.toggle(k, True))
            grid.addWidget(b, r, c)
        self.repaint()
        if model.work:
            self.legend = QLabel(self.legend_text())
            layout.addWidget(self.legend)
            from PySide6.QtWidgets import QSplitter
            self.composition = QSplitter(Qt.Orientation.Vertical)
            self.composition.setChildrenCollapsible(False)
            self.composition.addWidget(self.page)
            lower = QScrollArea()
            lower.setWidgetResizable(True)
            lower.setFrameShape(QScrollArea.Shape.NoFrame)
            body = QWidget(objectName="elementPanel")
            body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            lower.setWidget(body)
            layout = QVBoxLayout(body)
            layout.setContentsMargins(6, 6, 6, 6)
            layout.setSpacing(5)
            self.composition.addWidget(lower)
            self.page = self.composition
        self.info = QLabel()
        self.info.setProperty("uiRole","muted")
        self.info.setStyleSheet("font-size:11px;")
        self.info.setWordWrap(True)
        self.info.setToolTip(model.tip)
        layout.addWidget(self.info)
        self.query = QLineEdit()
        self.query.setPlaceholderText(model.actions[spec.search].parameters[0].label)
        self.query.setClearButtonEnabled(True)
        self.query.returnPressed.connect(lambda: self.trigger(spec.search, lookup=True))
        layout.addWidget(self.query)
        self.options = {}
        self.flags = {}
        if model.work:
            for key, first, second, *_ in model.work.spec.filters:
                line = QHBoxLayout()
                layout.addLayout(line)
                line.setSpacing(18)
                checks = (QCheckBox(first), QCheckBox(second))
                self.flags[key] = checks
                for b in checks:
                    b.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
                    b.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
                    line.addWidget(b)
                line.addStretch()
        for param in model.choices:
            row = QHBoxLayout()
            row.addWidget(QLabel(param.label))
            picker = self.options[param.id] = QComboBox()
            picker.addItems(param.choices)
            picker.setCurrentText(param.default)
            row.addWidget(picker, 1)
            layout.addLayout(row)
        row = QHBoxLayout()
        layout.addLayout(row)
        find = self.button(spec.search, model.actions[spec.search].label, lookup=True)
        find.setStyleSheet("QPushButton:enabled{background:#087f69;color:white;font-weight:600;}")
        row.addWidget(find, 1)
        self.find = find
        clear = self.clear_button = QPushButton(model.work.labels["reset"] if model.work else self.txt('Reset filters'))
        clear.clicked.connect(self.clear)
        row.addWidget(clear, 1)
        self.selected_label = QLabel(spec.selected_title)
        layout.addWidget(self.selected_label)
        self.selected = Grid(spec.selected_columns, spec.selected_widths)
        self.selected.selectionModel().currentRowChanged.connect(self.card)
        self.selected.doubleClicked.connect(lambda idx: model.work.invoke("phase", idx.row(), "rename"))
        self.selected.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.selected.customContextMenuRequested.connect(lambda pos: self.context(pos, "phase"))
        self.selected.clicked.connect(lambda idx: self.phase_click(idx))
        layout.addWidget(self.selected, 1)
        w.tabs.insertTab(0, self.page, spec.title)
        w.tabs.setTabText(w.tabs.indexOf(w.summary), spec.detail_title)
        w.tabs.setCurrentWidget(self.page)
        self.results = Grid(spec.columns, spec.column_widths)
        w.bottom.addTab(self.results, spec.results_title)
        w.bottom.tabBar().moveTab(w.bottom.indexOf(self.results), 0)
        w.bottom.setCurrentWidget(self.results)
        self.results.doubleClicked.connect(lambda idx: self.model.trigger(spec.accept, index=idx.row()))
        from PySide6.QtGui import QKeySequence, QShortcut
        for key in ("Return", "Enter"):
            shortcut = QShortcut(QKeySequence(key), self.results)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(lambda: self.trigger(spec.accept))
        if model.work:
            self.results.horizontalHeader().setSectionsClickable(True)
            self.results.horizontalHeader().sectionClicked.connect(self.sort)
            self.results.clicked.connect(lambda idx: self.preview(idx.row()))
            self.results.navigated.connect(self.preview)
            self.results.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.results.customContextMenuRequested.connect(lambda pos:self.context(pos, "candidate"))
            return
        w.toolbar.addSeparator()
        for key, title in spec.tools:
            w.toolbar.addWidget(self.button(key, title))
        for group, title in spec.quick_groups:
            tool = w.toolbar.addAction(title)
            tool.triggered.connect(lambda _, g=group: self.open_group(g))

    def legend_text(self):
        return "   ".join(f'<span style="color:{self.model.colors[k]}">■</span> {self.txt(k.title())}'
                          for k in ("required", "optional", "excluded"))

    def retranslate(self):
        model = self.model
        self.txt = self.w.txt
        self.element_title.setText(model.work.labels["elements"])
        self.legend.setText(self.legend_text())
        self.info.setToolTip(model.tip)
        self.query.setPlaceholderText(model.actions[model.spec.search].parameters[0].label)
        self.clear_button.setText(model.work.labels["reset"])
        self.selected_label.setText(model.spec.selected_title)
        for key, button in self.cells.items():
            button.setToolTip(key + " · " + model.tip)
        for key, first, second, *_ in model.work.spec.filters:
            self.flags[key][0].setText(first)
            self.flags[key][1].setText(second)
        for grid, names in ((self.selected, model.spec.selected_columns), (self.results, model.spec.columns)):
            grid.data_rows.names = names
            grid.data_rows.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(names) - 1)
        self.repaint()
        self.draw_marks()

    def row_index(self, table):
        grid = self.results if table == "candidate" else self.selected
        rows = grid.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def sort(self, column):
        model = self.model.work
        current = model.source_index(self.row_index("candidate"))
        self.results.load(model.sort(column), auto_select=False)
        if current is not None:
            self.results.selectRow(model.order.index(current))
        header = self.results.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column, Qt.SortOrder.DescendingOrder if model.descending else Qt.SortOrder.AscendingOrder)

    def preview(self, index):
        self.w.summary.setPlainText(self.model.work.preview(index))

    def phase_click(self,index):
        if index.column()==0 and self.selected.viewport().mapFromGlobal(self.selected.cursor().pos()).x()<26:
            self.model.work.invoke("phase",index.row(),"color")
        else:
            self.card()

    def context(self, pos, table):
        grid = self.results if table == "candidate" else self.selected
        idx = grid.indexAt(pos)
        if not idx.isValid():
            return
        menu = self.row_menu(table, idx.row())
        menu.exec(grid.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def row_menu(self,table,index):
        grid = self.results if table == "candidate" else self.selected
        if self.row_index(table) != index:
            grid.selectRow(index)
        if table == "candidate" and not self.model.work.preview_text(index):
            self.preview(index)
        menu = QMenu(self.w)
        for key,title,role,enabled in self.model.work.context(table,index):
            a = menu.addAction(title)
            checked = self.model.work.checked(role, index)
            if checked is not None:
                a.setCheckable(True)
                a.setChecked(checked)
            a.setEnabled(enabled)
            a.triggered.connect(lambda _, r=role:self.model.work.invoke_selected(table,r))
        return menu

    def mark_mode(self, enabled):
        if enabled and self.model.work.spec.point_actions:
            self.w.point_edit.setChecked(False)
        self.model.work.marking = enabled
        self.w.chart.marking = enabled
        if enabled:
            self.w.tabs.setCurrentWidget(self.page)
            self.w.status(self.model.work.labels["mark"])
        self.draw_marks()

    def mark(self, index, remove):
        self.model.work.mark(index, remove)
        self.draw_marks()

    def draw_marks(self):
        model = self.model.work
        self.w.chart.show_marks(sorted(model.marks) if model.marking else [])
        self.find.setText(self.txt("Peak search")+f" ({len(model.marks)})" if model.marking
                          else self.model.actions[self.model.spec.search].label)

    def set_options(self, options):
        for key, _, _, first, second, both in self.model.work.spec.filters:
            value = options.get(key, first)
            self.flags[key][0].setChecked(value in (first, both))
            self.flags[key][1].setChecked(value in (second, both))

    def open_group(self, group):
        self.w.group_picker.setCurrentText(group)
        self.w.tabs.setCurrentWidget(self.w.forms)

    def button(self, key, title, *, lookup=False):
        button = QPushButton(title)
        button.clicked.connect(lambda: self.trigger(key, lookup=lookup))
        self.buttons.append((key, button))
        return button

    def trigger(self, key, *, lookup=False):
        spec = self.model.spec
        table = "phase" if key == spec.remove else "candidate"
        options = {k: v.currentText() for k, v in self.options.items()}
        if self.model.work and key == spec.search:
            self.model.work.search_options = {k: read() for k, read in self.w.editors.get(key, {}).items()
                                              if k in ("library", "limit", "tolerance", "composition")}
            try:
                options.update(self.model.work.parameters({k: [b.isChecked() for b in pair]
                               for k,pair in self.flags.items()}, lookup))
            except ValueError as exc:
                from ..interface_model.catalog_workbench import CandidateActivity
                self.w.show_activity(CandidateActivity("error", str(exc)))
                self.w.status(str(exc))
                return
        self.model.trigger(key, index=self.row_index(table), query=self.query.text(),
                           options=options, lookup=lookup)

    def clear(self):
        self.model.filters.clear()
        if self.model.work:
            self.set_options({"material":"Все"})
            self.model.work.marks.clear()
            self.draw_marks()
        self.query.clear()
        for p in self.model.choices:
            self.options[p.id].setCurrentText(p.default)
        self.repaint()

    def toggle(self, key, exclude=False):
        self.model.toggle(key, exclude)
        self.repaint()

    def toggle_others(self):
        self.model.toggle_others()
        self.repaint()

    def repaint(self):
        for key, b in self.cells.items():
            color = self.model.color(key)
            if b.property("cellColor") != color:
                b.setProperty("cellColor", color)
                b.setStyleSheet("QPushButton{background:" + color + ";color:white;font-size:10px;"
                    "font-weight:700;border-radius:4px;padding:0;border:1px solid transparent;}"
                    "QPushButton:hover, QPushButton:focus{border-color:white;}")
        allowing = self.model.others() == "optional"
        self.others.setText(self.txt('Allow others') if allowing else self.txt('Exclude others'))
        fill = self.model.colors["optional" if allowing else "excluded"]
        self.others.setStyleSheet("QPushButton{background:" + fill + ";color:white;font-size:11px;font-weight:600;}")
        if hasattr(self, "info"):
            self.info.setText(self.model.work.filter_summary() if self.model.work else self.model.legend)

    def card(self, *_):
        i = self.selected.currentIndex().row()
        cards = self.model.data.get("cards", [])
        card = cards[i] if 0 <= i < len(cards) else ""
        self.w.summary.setPlainText(self.description + "\n\n" + card)

    def update(self, item):
        self.description = self.w.controller.client.describe_item(item) if item.get("id") else ""
        changed = self.model.update(item)
        data = self.model.data
        if changed:
            self.query.setText(data.get("query", ""))
            if self.model.work:
                self.set_options(data.get("options", {}))
            for p in self.model.choices:
                self.options[p.id].setCurrentText(data.get("options", {}).get(p.id, p.default))
        self.repaint()
        if self.model.work:
            rows, selected = self.model.work.update_results(item, self.row_index("candidate"))
            self.results.load(rows, auto_select=False)
            if selected is not None and selected != self.row_index("candidate"):
                self.results.selectRow(selected)
            if self.model.work.sort_key is None:
                self.results.horizontalHeader().setSortIndicatorShown(False)
            self.w.tools["mark"].setChecked(self.model.work.marking)
            if self.model.work.spec.point_actions:
                self.w.point_edit.setEnabled(self.model.work.editable)
                self.w.point_edit.setChecked(self.model.work.editing)
        else:
            self.results.load(data.get("rows", []))
        self.selected.load(data.get("selected", []), data.get("colors", []))
        detail = self.model.work and self.model.work.preview_text(self.row_index("candidate"))
        if detail:
            self.w.summary.setPlainText(detail)
        else:
            self.card()

    def render(self, enabled, busy):
        for key, button in self.buttons:
            ok = enabled.get("action:" + key, True)
            if key == self.model.spec.remove:
                ok = ok and bool(self.model.data.get("selected"))
            if key == self.model.spec.accept:
                ok = ok and bool(self.model.data.get("rows"))
            button.setEnabled(ok and not busy)
