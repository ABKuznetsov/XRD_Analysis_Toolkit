"""Read-only, virtualized tables from saved method reports."""
from ..interface_model.results import result_tables
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QLineEdit,
                               QMessageBox, QPushButton, QTableView, QVBoxLayout, QWidget)
from ..io.tables import clipboard_text, export_table, matching_rows


class Rows(QAbstractTableModel):
    def __init__(self, headers, rows):
        super().__init__()
        self.headers, self.rows = headers, rows
        self.indices = list(range(len(rows)))

    def search(self, query):
        self.beginResetModel()
        self.indices = matching_rows(self.rows, query)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.indices)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def data(self, index, role):
        if role == Qt.ItemDataRole.DisplayRole and index.isValid():
            value = self.rows[self.indices[index.row()]][index.column()]
            return "" if value is None else str(value)

    def headerData(self, index, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole:
            return self.headers[index] if orientation == Qt.Orientation.Horizontal else str(self.indices[index] + 1)


class Results(QWidget):
    def __init__(self, tr=str):
        super().__init__()
        self.txt = tr
        self.previous = None
        self.tables = []
        self.choice, self.view = QComboBox(), QTableView()
        self.choice.currentIndexChanged.connect(self.select)
        box = QVBoxLayout(self)
        box.addWidget(self.choice)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.txt("Search results"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        bar.addWidget(self.search, 1)
        self.buttons = []
        for text, copy in ((self.txt("Copy"), True), ("CSV…", False)):
            button = QPushButton(text)
            self.buttons.append(button)
            button.setToolTip(self.txt("Selected rows or all filtered rows"))
            button.clicked.connect(lambda checked=False, c=copy: self.output(c))
            bar.addWidget(button)
        box.addLayout(bar)
        box.addWidget(self.view)

    def retranslate(self, tr):
        self.txt = tr
        self.search.setPlaceholderText(tr("Search results"))
        self.buttons[0].setText(tr("Copy"))
        for button in self.buttons:
            button.setToolTip(tr("Selected rows or all filtered rows"))
        if self.previous:
            for i, table in enumerate(result_tables(self.previous, tr)):
                self.choice.setItemText(i, table.title)
                rows = self.tables[i]
                rows.headers = table.headers
                rows.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(rows.headers) - 1)

    def filter(self):
        if self.view.model() is not None:
            self.view.model().search(self.search.text())

    def output(self, copy):
        model = self.view.model()
        if model is None:
            return
        selected = sorted(index.row() for index in self.view.selectionModel().selectedRows())
        indices = [model.indices[i] for i in selected] or model.indices
        if copy:
            QApplication.clipboard().setText(clipboard_text(model.headers, model.rows, indices))
        else:
            path = QFileDialog.getSaveFileName(self, self.txt("Export result"), "", "CSV (*.csv)")[0]
            if path:
                try:
                    export_table(path, model.headers, model.rows, indices=indices)
                except (ValueError, OSError) as exc:
                    QMessageBox.warning(self, self.txt("Export"), str(exc))

    def set_records(self, text):
        if text == self.previous:
            return
        self.previous = text
        self.choice.clear()
        self.tables.clear()
        self.view.setModel(None)
        for table in result_tables(text, self.txt):
            self.tables.append(Rows(table.headers, table.rows))
            self.choice.addItem(table.title)
        self.choice.setCurrentIndex(len(self.tables)-1)

    def select(self, index):
        if 0 <= index < len(self.tables):
            self.view.setModel(self.tables[index])
            self.filter()
            self.view.horizontalHeader().setStretchLastSection(True)

