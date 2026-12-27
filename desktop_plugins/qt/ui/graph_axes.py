"""XRD labels and grid on the same axis items that are used for export."""
from html import escape
import pyqtgraph as pg
from PySide6.QtCore import QPointF
from PySide6.QtGui import QFont, QColor
from ..interface_model.graph_settings import axis_title, tick_levels, tick_label


class Axis(pg.AxisItem):
    graph_style = None

    def configure(self, s, wavelength, title):
        self.graph_style = s
        side = self.orientation
        self.mode = getattr(s, side+"_axis_scale", "2theta")
        self.wavelength = wavelength
        self.enableAutoSIPrefix(False)
        font = QFont()
        font.setPointSize(s.tick_font_size)
        self.setTickFont(font)
        self.setStyle(tickLength=s.tick_length, tickTextOffset=5, maxTextLevel=0,
                      showValues=getattr(s, side+"_axis_values_visible"))
        self.setPen(pg.mkPen(s.axis_color, width=s.axis_width))
        self.setTickPen(pg.mkPen(s.axis_color, width=s.axis_width))
        self.setTextPen(s.axis_color)
        self.setLabel(text=escape(axis_title(s, side, title)), color=s.axis_color,
                      **{"font-size": f"{s.label_font_size}pt"})
        self.showLabel(getattr(s, side+"_axis_label_visible"))
        self.picture = None
        self.update()

    def tickValues(self, minVal, maxVal, size):
        if self.graph_style is None:
            return super().tickValues(minVal, maxVal, size)
        axis = "x" if self.orientation in ("bottom", "top") else "y"
        return tick_levels(self.graph_style, axis, minVal, maxVal, size)

    def tickStrings(self, values, scale, spacing):
        if self.graph_style is None:
            return super().tickStrings(values, scale, spacing)
        return [tick_label(v, spacing, self.mode, self.wavelength) for v in values]

    def drawPicture(self, painter, axisSpec, tickSpecs, textSpecs):
        s = self.graph_style
        if s and self.grid is not False:
            # pyqtgraph extends a tick into a grid line. Restore a separate
            # short tick at its end so both pens and the tick length still apply.
            tick = {"bottom": (0, 1), "left": (-1, 0), "top": (0, -1), "right": (1, 0)}[self.orientation]
            lines = []
            for pen, start, end in tickSpecs:
                alpha = pen.color().alphaF()
                color = QColor(s.grid_color)
                color.setAlphaF(s.grid_alpha * alpha)
                lines.append((pg.mkPen(color, width=s.grid_width), start, end))
                if s.tick_length:
                    length = s.tick_length * (1 if alpha > .65 else .6)
                    lines.append((self.tickPen(), end, end+QPointF(tick[0]*length, tick[1]*length)))
            tickSpecs = lines
        super().drawPicture(painter, axisSpec, tickSpecs, textSpecs)
