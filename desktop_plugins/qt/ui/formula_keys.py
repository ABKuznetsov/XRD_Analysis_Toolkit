"""Enable subscript and superscript input only in label editors."""
import sys
from PySide6.QtCore import Qt, QEvent, QObject
from PySide6.QtWidgets import QInputDialog, QLineEdit
from ..interface_model.formula_keys import index_character, index_hint


class IndexKeys(QObject):
    def __init__(self, field, prefs):
        super().__init__(field)
        self.prefs = prefs

    def eventFilter(self, field, event):
        if event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        mods &= ~Qt.KeyboardModifier.ShiftModifier
        mac = sys.platform == "darwin"
        command = mac and mods == Qt.KeyboardModifier.ControlModifier
        if not command and mods != Qt.KeyboardModifier.AltModifier:
            return False
        key = event.key()
        char = index_character(chr(key) if 0 < key < 128 else event.text(),
                               shift=shift, command=command, prefs=self.prefs,
                               mac_code=event.nativeVirtualKey() if mac else None)
        if not char:
            return False
        event.accept()
        if event.type() == QEvent.Type.KeyPress:
            if hasattr(field, "insertPlainText"):
                field.insertPlainText(char)
            else:
                field.insert(char)
        return True


def bind_indices(field, prefs=None):
    field.installEventFilter(IndexKeys(field, prefs))
    field.setToolTip(index_hint(prefs))


def ask_label(parent, title, prompt, initial):
    prefs = parent.controller.host.preferences
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(prompt + "\n" + index_hint(prefs))
    dialog.setTextValue(initial)
    bind_indices(dialog.findChild(QLineEdit), prefs)
    accepted = dialog.exec()
    value = dialog.textValue() if accepted else None
    dialog.deleteLater()
    return value
