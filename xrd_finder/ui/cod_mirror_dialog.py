"""Edit the preferred COD server and refresh the shared mirror list."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from xrd_finder.services.cod_mirrors import (
    cod_mirror_bases,
    preferred_cod_mirror,
    refresh_cod_mirrors,
    set_preferred_cod_mirror,
)
from xrd_finder.ui.screen_bound_dialog import ScreenBoundDialog


class CodMirrorDialog(ScreenBoundDialog):
    def __init__(self, service, run_task, parent=None):
        super().__init__(parent)
        self.service = service
        self.run_task = run_task
        self.setWindowTitle("COD mirrors")
        self.resize(550, 170)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Preferred COD mirror"))
        self.address = QComboBox()
        self.address.setObjectName("codMirrorAddress")
        self.address.setEditable(True)
        self.address.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.address.lineEdit().setPlaceholderText("https://server.example/cod")
        self.address.setToolTip("Choose Automatic, select a mirror or enter a COD base address.")
        layout.addWidget(self.address)

        self.current = QLabel()
        self.current.setTextFormat(Qt.TextFormat.PlainText)
        self.current.setWordWrap(True)
        layout.addWidget(self.current)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        actions = QHBoxLayout()
        self.test_button = QPushButton("Test mirror")
        self.test_button.clicked.connect(self._test)
        self.refresh_button = QPushButton("Refresh list")
        self.refresh_button.clicked.connect(self._refresh)
        self.save_button = QPushButton("Save")
        self.save_button.clicked.connect(self._save)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.close)
        for button in (self.test_button, self.refresh_button, self.save_button, close_button):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)

        self._populate(preferred_cod_mirror())

    def showEvent(self, event):
        if self.address.isEnabled():
            self._populate(preferred_cod_mirror())
            self.status.clear()
        super().showEvent(event)

    def _value(self) -> str:
        value = self.address.currentText().strip()
        return "" if value == "Automatic" else value

    def _populate(self, value: str) -> None:
        self.address.clear()
        self.address.addItems(["Automatic", *cod_mirror_bases()])
        self.address.setCurrentText(value or "Automatic")
        self.current.setText(f"Current server: {self.service.active_base_url}")

    def _save(self) -> None:
        try:
            set_preferred_cod_mirror(self._value())
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self._populate(preferred_cod_mirror())
        self.status.setText("COD mirror preference saved.")

    def _test(self) -> None:
        value = self._value()
        self._start(
            "Testing COD mirror…",
            lambda: self.service.test_mirror(value),
            lambda base: f"Search and CIF download passed on {base}.",
        )

    def _refresh(self) -> None:
        def finish(mirrors):
            self._populate(self._value())
            if not mirrors:
                return "The update manifest contains no COD mirror list."
            return f"Mirror list refreshed. {len(mirrors)} published addresses loaded."

        self._start("Refreshing the COD mirror list…", lambda: refresh_cod_mirrors(force=True), finish)

    def _start(self, message, work, result_message) -> None:
        controls = (self.address, self.test_button, self.refresh_button, self.save_button)
        for control in controls:
            control.setEnabled(False)
        self.status.setText(message)

        def finish(text):
            for control in controls:
                control.setEnabled(True)
            self.status.setText(text)

        self.run_task(
            "COD mirrors", message, work,
            lambda result: finish(result_message(result)),
            lambda error, _details: finish(error),
        )
