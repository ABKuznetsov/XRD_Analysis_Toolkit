"""Show the reference guide only after the workbench has been painted."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from ..interface_model import database_guide as db


def schedule(window):
    timer = QTimer(window)
    timer.setSingleShot(True)
    def offer():
        if not window.isVisible() or window.findChild(QDialog, "databaseGuide"):
            return
        if QApplication.activeModalWidget() or window.controller.job:
            timer.start(300)
        elif db.should_offer(window):
            show(window)
        else:
            from ..interface_model.program_settings import offer_cleanup
            offer_cleanup(window)
    timer.timeout.connect(offer)
    timer.start(db.DELAY_MS)


def show(window):
    if window.findChild(QDialog, "databaseGuide"):
        return
    tr = window.txt
    dialog = QDialog(window)
    dialog.setObjectName("databaseGuide")
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.setWindowTitle(tr(db.TITLE))
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(9)

    def label(text, heading=False):
        widget = QLabel(tr(text))
        widget.setWordWrap(True)
        if heading:
            widget.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(widget)

    online = not db.offline()
    label(db.HEADING, True)
    label(db.INTRO if online else db.NO_NETWORK)
    source = QCheckBox(tr(db.SOURCE))
    source.setChecked(online)
    source.setEnabled(online)
    layout.addWidget(source)
    for title, text in db.SEARCH:
        layout.addSpacing(5)
        label(title, True)
        label(text)
    hide = QCheckBox(tr(db.HIDE))
    hide.setChecked(db.hidden(window.controller.host))
    layout.addWidget(hide)
    buttons = QHBoxLayout()
    layout.addLayout(buttons)
    manage, later, download = (QPushButton(tr(t)) for t in (db.MANAGE, db.LATER, db.GET))
    buttons.addWidget(manage)
    buttons.addStretch()
    buttons.addWidget(later)
    buttons.addWidget(download)
    later.setDefault(True)
    download.setEnabled(online and not window.controller.job)
    source.toggled.connect(lambda checked: download.setEnabled(checked and not window.controller.job))
    manage.clicked.connect(lambda: dialog.done(2))
    later.clicked.connect(dialog.reject)
    download.clicked.connect(dialog.accept)
    dialog.finished.connect(lambda code: db.finish(window, hide.isChecked(), {1:"download", 2:"manage"}.get(code)))
    dialog.setFixedWidth(530)
    dialog.adjustSize()
    dialog.open()
