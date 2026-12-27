"""Small editor viewports. Geometry and hit targets come from the application."""


def qt_diagram(parent, form, picker, fields, layout):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QPainter, QPen, QColor
    from PySide6.QtWidgets import QWidget, QSlider

    class View(QWidget):
        sites = ()
        def paintEvent(self, event):
            edges, self.sites = form.drawing(form.records, picker.currentIndex(),
                    {k: read() for k, (_,read) in fields.items()}, rotation.value())
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.fillRect(self.rect(), QColor("#f6f8fb"))
                painter.setPen(QPen(QColor("#8194ac"),1.2))
                for a,b in edges:
                    painter.drawLine(QPointF(*a),QPointF(*b))
                for x,y,label,color,_,active in self.sites:
                    painter.setPen(QPen(QColor("#172944" if active else "#ffffff"),2))
                    painter.setBrush(QColor(color))
                    r = 8 if active else 6
                    painter.drawEllipse(QPointF(x,y),r,r)
                    painter.setPen(QColor("#15293e"))
                    painter.drawText(QPointF(x+9,y+3),label)

        def mousePressEvent(self, event):
            pos = event.position()
            for x,y,_,_,index,_ in reversed(self.sites):
                if index is not None and (x-pos.x())**2+(y-pos.y())**2 <= 100:
                    picker.setCurrentIndex(index)
                    break

    rotation = QSlider(Qt.Orientation.Horizontal)
    rotation.setRange(-180,180)
    rotation.setValue(32)
    panel = View()
    panel.setObjectName("recordDiagram")
    panel.setFixedSize(450,184)
    layout.insertWidget(2,panel,0,Qt.AlignmentFlag.AlignHCenter)
    layout.insertWidget(3,rotation)
    rotation.valueChanged.connect(lambda _: panel.update())
    picker.currentIndexChanged.connect(lambda _: panel.update())
    for _, read in fields.values():
        read.__self__.textChanged.connect(lambda _: panel.update())
