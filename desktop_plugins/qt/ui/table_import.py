"""An optional client for the shared, serializable ImportPlan."""
from pathlib import Path
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QLabel, QLineEdit, QSpinBox, QTableView, QVBoxLayout)
from ..data_tools import ImportPlan
from .results import Rows


class ImportDialog(QDialog):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.setWindowTitle("Импорт · " + self.path.name)
        self.resize(690, 510)
        box = QVBoxLayout(self)
        form = QFormLayout()
        box.addLayout(form)
        self.encoding, self.separator = QComboBox(), QComboBox()
        self.encoding.addItems(["utf-8-sig", "cp1251", "utf-16", "latin-1"])
        for title, sep in (("Автоматически", None), ("Табуляция", "\t"), ("Точка с запятой", ";"),
                           ("Запятая", ","), ("Пробел", " "), ("Вертикальная черта", "|")):
            self.separator.addItem(title, sep)
        if self.path.suffix.lower() != ".xlsx":
            form.addRow("Кодировка", self.encoding)
            form.addRow("Разделитель", self.separator)
        self.preview = QTableView()
        box.addWidget(self.preview)
        settings = QFormLayout()
        box.addLayout(settings)
        self.header = QCheckBox("Первая строка содержит названия")
        settings.addRow(self.header)
        self.x, self.channels = QSpinBox(), QLineEdit()
        self.x.setRange(1, 16384)
        self.channels.setPlaceholderText("Все остальные. Можно указать 2, 4, 5")
        self.x_unit, self.y_unit = QLineEdit(), QLineEdit()
        for title, widget in (("Столбец X", self.x), ("Столбцы Y", self.channels),
                              ("Единицы X", self.x_unit), ("Единицы Y", self.y_unit)):
            settings.addRow(title, widget)
        self.info = QLabel()
        self.info.setWordWrap(True)
        box.addWidget(self.info)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.encoding.currentIndexChanged.connect(self.refresh)
        self.separator.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.width_hint = 0
        self.preview.setModel(None)
        try:
            rows = ImportPlan(self.path, self.encoding.currentText(), self.separator.currentData()).preview()
            if not rows:
                raise ValueError("Нет данных.")
            self.width_hint = max(len(row) for _, row in rows)
            width = min(128, self.width_hint)
            self.model = Rows([str(i+1) for i in range(width)],
                              [row[:width] + [""] * (width-len(row)) for _, row in rows])
            self.preview.setModel(self.model)
            self.info.setText(f"Столбцов в образце · {self.width_hint}. Показано · {width}")
            try:
                float(rows[0][1][0].replace(",", "."))
                self.header.setChecked(False)
            except ValueError:
                self.header.setChecked(True)
        except Exception as exc:
            self.info.setText(str(exc))

    def submit(self):
        try:
            x = self.x.value()-1
            text = self.channels.text().strip()
            channels = [int(s)-1 for s in text.split(",")] if text else [i for i in range(self.width_hint) if i != x]
            if max([x, *channels]) >= self.width_hint:
                raise ValueError("Проверьте номера столбцов.")
            self.options = ImportPlan.from_options(dict(path=self.path, encoding=self.encoding.currentText(),
                delimiter=self.separator.currentData(), x=x, channels=channels, header=self.header.isChecked(),
                x_unit=self.x_unit.text(), y_unit=self.y_unit.text())).options()
        except ValueError as exc:
            self.info.setText(str(exc))
            return
        self.accept()
