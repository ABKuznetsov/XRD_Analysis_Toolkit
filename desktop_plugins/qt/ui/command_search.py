"""Show shared search results and trigger the existing authorized control."""
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QListWidget, QMessageBox, QPushButton, QVBoxLayout

from ..interface_model.command_search import find_commands


class SearchDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.host = owner.controller.host
        self.setWindowTitle("Поиск команд")
        self.resize(540, 420)
        self.query = QLineEdit()
        self.query.setPlaceholderText("Название, параметр или описание")
        self.query.setClearButtonEnabled(True)
        self.list = QListWidget()
        self.pin = QPushButton("Закрепить")
        self.run = QPushButton("Выполнить")
        self.pin.setAutoDefault(False)
        self.run.setDefault(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.query)
        layout.addWidget(self.list)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addWidget(self.pin)
        buttons.addStretch(1)
        buttons.addWidget(self.run)
        self.list.currentRowChanged.connect(self.sync)
        self.query.textChanged.connect(self.refresh)
        self.pin.clicked.connect(self.toggle)
        self.run.clicked.connect(self.activate)
        self.list.itemActivated.connect(self.activate)
        self.refresh()

    def refresh(self):
        self.list.clear()
        hits = find_commands(self.host.describe_interface(), self.host.read_view(), self.query.text(),
                             pins=self.host.settings.pins())
        self.hits = [h for h in hits if h.id in self.owner.controls and self.owner.controls[h.id].isEnabled()]
        for hit in self.hits:
            self.list.addItem(("★  " if hit.pinned else "") + hit.label + ("     " + hit.shortcut if hit.shortcut else ""))
        self.list.setCurrentRow(0)
        self.sync()

    def sync(self):
        index = self.list.currentRow()
        self.pin.setEnabled(index >= 0)
        self.run.setEnabled(index >= 0)
        self.pin.setText("Открепить" if index >= 0 and self.hits[index].pinned else "Закрепить")
        self.run.setText("К параметрам" if index >= 0 and self.fields() else "Выполнить")

    def fields(self):
        key = self.hits[self.list.currentRow()].id
        return self.owner.editors.get(key.removeprefix("action:")) if key.startswith("action:") else None

    def toggle(self):
        hit = self.hits[self.list.currentRow()]
        try:
            self.host.settings.pin(hit.id, not hit.pinned)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Команды", str(exc))
        self.refresh()

    def activate(self):
        index = self.list.currentRow()
        if index < 0:
            return
        hit = self.hits[index]
        fields = self.fields()
        self.accept()
        if fields:
            self.owner.tabs.setCurrentIndex(0)
            field = next(iter(fields.values())).__self__
            self.owner.tabs.widget(0).ensureWidgetVisible(field)
            field.setFocus()
        else:
            self.owner.controls[hit.id].trigger()

