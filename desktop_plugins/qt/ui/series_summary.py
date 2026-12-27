"""Modal project summary using the same read-only grid and exports as reports."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .results import Results, Rows


class _SummaryRows(Rows):
    def __init__(self, table):
        super().__init__(table.headers, table.rows)
        self.table = table

    def search(self, query):
        visible = list(self.table.indices(query))
        self.beginResetModel()
        self.indices = visible
        self.endResetModel()

    def data(self, index, role):
        if role == Qt.ItemDataRole.DisplayRole and index.isValid():
            return self.table.display(self.indices[index.row()], index.column())


def show(window, table):
    tr = window.txt
    dialog = QDialog(window, objectName="seriesSummary")
    dialog.setWindowTitle(table.title)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    area = window.screen().availableGeometry()
    dialog.resize(min(1260, int(area.width() * .92)), min(650, int(area.height() * .85)))
    layout = QVBoxLayout(dialog)
    results = Results(tr)
    results.choice.hide()
    layout.addWidget(results, 1)
    model = _SummaryRows(table)
    view = results.view
    view.setModel(model)
    view.setSelectionMode(view.SelectionMode.ExtendedSelection)
    view.setHorizontalScrollMode(view.ScrollMode.ScrollPerPixel)
    view.setWordWrap(False)
    view.setAlternatingRowColors(True)
    header = view.horizontalHeader()
    header.setResizeContentsPrecision(100)
    view.resizeColumnsToContents()
    for i in range(len(table.headers)):
        minimum = 150 if i < 2 else 90
        view.setColumnWidth(i, max(minimum, min(view.columnWidth(i) + 10, 340)))
    header.setStretchLastSection(True)
    results.buttons[1].setText(tr("Export CSV…"))
    copy = QShortcut(QKeySequence.StandardKey.Copy, view)
    copy.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    copy.activated.connect(results.buttons[0].click)

    footer = QHBoxLayout()
    count = QLabel()
    footer.addWidget(count)
    footer.addStretch()
    close = QPushButton(tr("Close"))
    close.clicked.connect(dialog.accept)
    footer.addWidget(close)
    layout.addLayout(footer)
    for button in [*results.buttons, close]:
        button.setAutoDefault(False)

    def refresh():
        count.setText(f"{model.rowCount()} / {len(table.rows)}")
        for button in results.buttons:
            button.setEnabled(bool(model.rowCount()))

    model.modelReset.connect(refresh)
    model.search("")
    results.search.setFocus()
    dialog.exec()
