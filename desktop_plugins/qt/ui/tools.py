"""Qt renderer for the desktop plugin center."""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import Qt, QTimer, QSignalBlocker
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QWidget)
from ..interface_model.plugin_center import PluginCenter, TOP, BOTTOM, WIDTHS, COLUMNS


class Tools(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        from ..interface_model.program_settings import ProgramSettings
        self.model = PluginCenter(owner.controller.host,"qt", on_language=lambda: ProgramSettings.refresh(owner))
        self.txt = self.model.tr
        self.resize(970,490)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        layout.addLayout(top)
        self.buttons = {}
        self.actions(top,TOP)
        top.addStretch()
        self.language = QComboBox()
        self.language.addItems(["English","Русский"])
        self.language.activated.connect(lambda i:self.safe(lambda:self.choose_language(i)))
        if self.model.service.packs:
            self.language_label = QLabel()
            top.addWidget(self.language_label)
            self.language.setMinimumWidth(130)
            top.addWidget(self.language)
        self.table = QTableWidget(0,len(COLUMNS))
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        for i,width in enumerate(WIDTHS):
            self.table.setColumnWidth(i,width)
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        layout.addWidget(self.table)
        self.details = QLabel()
        self.details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.details)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.actions(actions,BOTTOM)
        self.note = QLabel()
        for label in (self.details,self.note):
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.note)
        self.render()

    def actions(self, layout, items):
        for key,title in items:
            if key=="close":
                layout.addStretch()
            b = self.buttons[key] = QPushButton(self.txt(title))
            b.setAutoDefault(False)
            b.clicked.connect(lambda _,k=key:self.invoke(k))
            layout.addWidget(b)

    def invoke(self, key, index=None):
        if index is not None:
            self.table.selectRow(index)
        self.safe(lambda:self.model.run(key,self.selected(),self))

    def check(self):
        self.invoke("check")

    def choose_language(self, index):
        self.model.language(bool(index))
        self.render("xrd.ru")

    def selected(self):
        index = self.table.currentRow()
        return self.model.rows[index] if 0 <= index < len(self.model.rows) else None

    def render(self, focus=None):
        self.setWindowTitle(self.txt("Plugin Center"))
        if self.model.service.packs:
            self.language_label.setText(self.txt("Language"))
        self.language.setCurrentIndex(int(self.model.russian))
        with QSignalBlocker(self.table):
            self.table.setHorizontalHeaderLabels(list(map(self.txt,COLUMNS)))
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.model.rows))
            current = 0
            for i,row in enumerate(self.model.rows):
                if row.key==focus:
                    current = i
                for j,value in enumerate((row.name,"",row.grants,row.version,row.available)):
                    cell = QTableWidgetItem(value)
                    if j:
                        cell.setTextAlignment(Qt.AlignCenter)
                    cell.setToolTip(row.details)
                    self.table.setItem(i,j,cell)
                holder = QWidget()
                box = QHBoxLayout(holder)
                box.setContentsMargins(0,0,0,0)
                check = QCheckBox()
                check.setAccessibleName(row.name)
                check.setChecked(row.enabled)
                check.setEnabled(self.model.enabled("toggle",row))
                check.clicked.connect(lambda _,n=i:self.invoke("toggle",n))
                box.addWidget(check,0,Qt.AlignCenter)
                self.table.setCellWidget(i,1,holder)
                if row.permissions:
                    button = QPushButton(row.grants+"…")
                    button.clicked.connect(lambda _,n=i:self.invoke("permissions",n))
                    self.table.setCellWidget(i,2,button)
            if self.model.rows:
                self.table.selectRow(current)
        self.note.setText(self.model.caption+"\n"+self.model.status)
        self.update_buttons()

    def update_buttons(self):
        row = self.selected()
        self.details.setText(row.details if row else "")
        self.table.setEnabled(not self.model.pending)
        self.language.setEnabled(not self.model.pending)
        for key,title in TOP+BOTTOM:
            self.buttons[key].setText(self.model.title(key,title,row))
            self.buttons[key].setEnabled(self.model.enabled(key,row))

    def safe(self, fn):
        try:
            fn()
        except Exception as exc:
            self.render()
            QMessageBox.warning(self,self.txt("Error"),str(exc))

    def background(self, operation):
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(operation)
        self.model.pending = True
        self.update_buttons()
        self.note.setText(self.txt("Checking…"))
        def poll():
            if not future.done():
                QTimer.singleShot(100,self,poll)
                return
            executor.shutdown()
            self.model.pending = False
            self.safe(lambda:self.model.finish_check(future.result()))
            self.render()
        poll()

    def reject(self):
        if not self.model.pending:
            super().reject()

    def choose(self, save):
        if save:
            return QFileDialog.getSaveFileName(self,self.txt("Create your own plugin"),"plugin-template.zip","ZIP (*.zip)")[0]
        return QFileDialog.getOpenFileName(self,self.txt("Plugin"),"","ZIP (*.zip)")[0]

    def confirm(self, text):
        box = QMessageBox(QMessageBox.Question,self.txt("Confirm"),text,QMessageBox.Yes|QMessageBox.No,self)
        box.setTextFormat(Qt.PlainText)
        box.setDefaultButton(QMessageBox.No)
        return box.exec()==QMessageBox.Yes

    def info(self, text):
        box = QMessageBox(QMessageBox.Information,self.windowTitle(),text,QMessageBox.Ok,self)
        box.setTextFormat(Qt.PlainText)
        box.exec()

    def repositories(self, primary, lines):
        from PySide6.QtWidgets import QInputDialog
        text, accepted = QInputDialog.getMultiLineText(self, self.txt("Repositories…"),
            primary + "\n\n" + self.txt("Additional GitHub repositories, one URL per line"), lines)
        return text if accepted else None

    def author(self, selection):
        from PySide6.QtWidgets import QApplication, QGridLayout, QRadioButton
        from ..interface_model.plugin_author import AREAS, MODES, INSTRUCTIONS

        dialog = QDialog(self)
        dialog.setWindowTitle(self.txt("Create your own plugin"))
        layout = QVBoxLayout(dialog)
        top = QHBoxLayout()
        layout.addLayout(top)
        modes = [QRadioButton(self.txt(name)) for name in MODES]
        modes[0].setChecked(True)
        for button in modes:
            top.addWidget(button)
        top.addStretch()
        top.addWidget(QLabel(self.txt("SDK language")))
        language = QComboBox()
        language.addItems(["English", "Русский"])
        language.setCurrentIndex(int(selection.language == "ru"))
        top.addWidget(language)
        dialog.setMinimumWidth(610)
        hint = QLabel()
        hint.setWordWrap(True)
        hint.setMinimumHeight(2 * hint.fontMetrics().lineSpacing())
        layout.addWidget(hint)
        grid = QGridLayout()
        layout.addLayout(grid)
        boxes = {}
        for i, key in enumerate([*AREAS, "full"]):
            box = boxes[key] = QCheckBox()
            grid.addWidget(box, i % 5, i // 5)
            box.clicked.connect(lambda checked, k=key: toggle(k, checked))
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        count = QLabel()
        buttons.addWidget(count)
        buttons.addStretch()
        copy = QPushButton(self.txt("Copy prompt and SDK"))
        save = QPushButton(self.txt("Save SDK…"))
        close = QPushButton(self.txt("Close"))
        for button in (copy, save, close):
            button.setAutoDefault(False)
            buttons.addWidget(button)

        def refresh():
            human = modes[1].isChecked()
            selection.mode = "human" if human else "ai"
            ru = language.currentIndex() == 1
            selection.language = "ru" if ru else "en"
            hint.setText(self.txt(INSTRUCTIONS[human]))
            for key, names in AREAS.items():
                boxes[key].setText(names[ru])
                boxes[key].setChecked(key in selection.selected)
            boxes["full"].setText(self.txt("All sections"))
            boxes["full"].setChecked(len(selection.selected) == len(AREAS))
            count.setText(f"{len(selection.selected)} / {len(AREAS)}")
            save.setEnabled(bool(selection.selected))
            copy.setEnabled(bool(selection.selected))
            copy.setVisible(not human)

        def toggle(key, checked):
            selection.toggle(key, checked)
            refresh()

        def export():
            path = QFileDialog.getSaveFileName(dialog, self.txt("Save SDK…"), "XRD-SDK.zip",
                "ZIP (*.zip);;Markdown (*.md);;JSON (*.json);;Prompt (*.txt)")[0]
            if path:
                selection.save(path)
                dialog.accept()

        copy.clicked.connect(lambda: self.safe(lambda: QApplication.clipboard().setText(selection.prompt())))
        save.clicked.connect(lambda: self.safe(export))
        close.clicked.connect(dialog.reject)
        language.currentIndexChanged.connect(refresh)
        modes[1].toggled.connect(refresh)
        refresh()
        dialog.exec()
