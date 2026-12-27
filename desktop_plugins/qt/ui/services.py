"""Qt bindings for settings, diagnostics and the shared task history."""
from dataclasses import asdict
import json
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget,
)
from ..catalog import diagnostics
from ..core import storage
from ..interface_model.shortcuts import Shortcut, validate
from ..interface_model.standard import COMMANDS
from ..settings import Preferences


class SettingsDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.host = owner.controller.host
        self.setWindowTitle("Настройки программы")
        self.resize(540, 460)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.fields, self.keys = {}, {}
        current = asdict(self.host.settings.read())
        for title, items in (
            ("Вид", {"language": "Код языка приложения", "text_scale": "Текст, %",
                      "button_scale": "Кнопки, %", "table_scale": "Таблицы, %"}),
            ("Графики", {"grid": "Сетка", "line_width": "Толщина линии", "accent": "Цвет (#RRGGBB)",
                         "export_width": "Ширина рисунка, мм", "export_dpi": "Разрешение, dpi"}),
        ):
            form = self.form(title)
            for name, label in items.items():
                value = current[name]
                if type(value) is bool:
                    editor = QCheckBox()
                    editor.setChecked(value)
                    self.fields[name] = editor.isChecked
                else:
                    editor = QLineEdit(str(value))
                    self.fields[name] = lambda e=editor, cast=type(value): cast(e.text().strip())
                form.addRow(label, editor)
        keys = self.host.settings.shortcuts(COMMANDS)
        form = self.form("Клавиши")
        for cmd in COMMANDS:
            editor = QLineEdit(keys[cmd.id])
            form.addRow(cmd.label, editor)
            self.keys[cmd.id] = editor.text
        form = self.form("Хранилище")
        self.disk = QLabel("Размеры вычисляются по запросу.")
        self.disk.setWordWrap(True)
        form.addRow(self.disk)
        self.scan_button = QPushButton("Проверить профиль")
        self.scan_button.clicked.connect(self.scan)
        form.addRow(self.scan_button)
        self.cleanup = QPushButton("Очистить отмеченные категории…")
        self.cleanup.clicked.connect(self.clean)
        self.cleanup.setDisabled(True)
        self.cleanup_boxes = {}
        for key, name in (("old-logs", "Журналы старше недели"), ("font-cache", "Кэш шрифтов")):
            box = QCheckBox(name)
            self.cleanup_boxes[key] = box
            form.addRow(box)
        form.addRow(self.cleanup)
        layout.addWidget(QLabel("Настройки интерфейса вступят в силу при следующем запуске."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def form(self, title):
        page = QWidget()
        self.tabs.addTab(page, title)
        return QFormLayout(page)

    def save(self):
        try:
            values = Preferences(**{name: read() for name, read in self.fields.items()})
            keys = {name: read() for name, read in self.keys.items()}
            validate([Shortcut(c.id, c.label, c.shortcut) for c in COMMANDS], keys)
            self.host.settings.update(**asdict(values))
            self.host.settings.shortcuts(COMMANDS, keys)
        except (ValueError, TypeError, OSError) as exc:
            QMessageBox.warning(self, "Настройки", str(exc))
            return
        self.accept()

    def scan(self):
        self.report = storage.inventory(self.host.maintenance.profile)
        self.disk.setText("\n".join(f"{key}   {storage.size_text(n)}" for key, n in self.report.totals.items())
                          or "Профиль пуст.")
        self.cleanup.setEnabled(bool(self.report.files))
        for key, box in self.cleanup_boxes.items():
            box.setEnabled(key in dict(self.report.options()))
            box.setChecked(False)

    def clean(self):
        chosen = {k for k, box in self.cleanup_boxes.items() if box.isChecked()}
        plan = self.report.plan(chosen)
        if not plan:
            return
        preview = "\n".join(str(i.path.relative_to(self.report.profile)) for i in plan[:8])
        size = storage.size_text(sum(i.size for i in plan))
        question = f"Удалить файлов · {len(plan)} ({size})?\n{preview}"
        if QMessageBox.question(self, "Подтвердите очистку", question,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            outcome = storage.clean(self.host.maintenance.profile, self.report, chosen)
            self.scan()
            QMessageBox.information(self, "Хранилище", f"Удалено · {outcome['count']}   Пропущено · {outcome['skipped']}")


def inspect_service(owner, title, mode):
    from PySide6.QtCore import QTimer
    host = owner.controller.host
    dialog = QDialog(owner)
    dialog.setWindowTitle(title)
    dialog.resize(640, 450)
    layout = QVBoxLayout(dialog)
    text = QPlainTextEdit(readOnly=True)
    layout.addWidget(text)

    def refresh():
        if mode == "tasks":
            rows = [f"{t.label}   ·   {t.status.value}   {t.progress.message}" for t in host.tasks()]
            text.setPlainText("\n".join(rows) or "Заданий пока нет.")
        else:
            body = diagnostics(host) if mode == "diagnostics" else host.methods()
            text.setPlainText(json.dumps(body, ensure_ascii=False, indent=2))

    refresh()
    timer = QTimer(dialog)
    if mode == "tasks":
        timer.timeout.connect(refresh)
        timer.start(500)
    dialog.exec()
    timer.stop()
    dialog.deleteLater()
