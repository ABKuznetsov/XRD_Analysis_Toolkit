"""Interactive Qt graph and map with a shared row selection."""
from functools import lru_cache
from pathlib import Path
from html import escape
from ..workspace import column_labels
from ..interface_model.plot_controls import EXPERIMENTAL_LAYERS
from ..interface_model.plot_legend import LabelLayout, pattern_color, pattern_legend, series_labels, caption_positions, marker_symbols

import numpy as np
from ..interface_model.zoom import scale_interval, magnification, wheel_factor, rectangle_zoom, xrd_range
from ..interface_model.graph_settings import style as graph_style, measured_bounds, reference_bounds
from .graph_axes import Axis
from PySide6.QtWidgets import QRubberBand
from PySide6.QtCore import QRect
from PySide6.QtGui import QFont, QPainterPath
from PySide6.QtCore import QEvent, QAbstractTableModel, QModelIndex, QRectF, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView
import pyqtgraph as pg

from ..plot_model import CanvasLayer, CanvasItemTag, PlotCurve, PlotPen
from .qt_export import PlotExportOptions, freeze_canvas, tag_canvas_item
from ..publication_export_controller import PublicationExportController
from .plot_model_renderer import render_plot_items
from .theme import theme_colors


@lru_cache(maxsize=64)
def _sector(index, count):
    """Equal phase shares around the same peak, starting at twelve o'clock."""
    path = QPainterPath()
    bounds = QRectF(-.5, -.5, 1., 1.)
    span = 360. / count
    start = 90. + index * span
    if count == 2:
        path.arcMoveTo(bounds, start)
    else:
        path.moveTo(0., 0.)
    path.arcTo(bounds, start, span)
    path.closeSubpath()
    return path


class Points(QAbstractTableModel):
    def __init__(self, spec):
        super().__init__()
        self.spec = spec
        self.labels = []
        self.columns = []

    def reset_item(self, item):
        self.beginResetModel()
        self.labels = column_labels(self.spec, item)
        self.columns = [item[key] for key in ("x", "y", "z") if key in item]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self.columns[0]) if self.columns and not parent.isValid() else 0

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index, role):
        if role == Qt.ItemDataRole.DisplayRole and index.isValid():
            return str(self.columns[index.column()][index.row()])
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignCenter

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole:
            return self.labels[section] if orientation == Qt.Orientation.Horizontal else str(section + 1)


class Table(QTableView):
    def __init__(self, spec):
        super().__init__()
        self.points = Points(spec)
        self.setModel(self.points)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setDefaultSectionSize(26)
        self.setShowGrid(False)


class Chart(pg.PlotWidget):
    picked = Signal(int)
    marked = Signal(int, bool)
    edited = Signal(float, float, float, float, bool)
    editing = False
    marking = False
    readout = Signal(str)

    def __init__(self, spec):
        axes = ("left", "bottom", "top", "right")
        super().__init__(enableMenu=False, axisItems={side: Axis(side) for side in axes})
        self._box_start = None
        self._rubber = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._grid_enabled = None
        self._cursor_line = None
        self.getViewBox().setMouseMode(pg.ViewBox.RectMode)
        self.getViewBox().sigRangeChangedManually.connect(self._manual_range)
        self.spec = spec
        self.setMinimumSize(250, 140)
        self.hideButtons()
        self.setMouseEnabled(x=True, y=True)
        self.scene().sigMouseClicked.connect(self.clicked)
        self.scene().sigMouseMoved.connect(self.hover)
        self.layout_state = LabelLayout()
        self.captions = []
        self.phase_header = None
        self.getViewBox().sigResized.connect(self.align_labels)
        self.getViewBox().sigRangeChanged.connect(self.align_labels)
        for side in axes:
            tag_canvas_item(self.getAxis(side), layer=CanvasLayer.AXES, object_id=side)
        self.item = {}
        self.empty = {}
        self.marker = None
        self.restyle()

    def _manual_range(self, *_):
        self.zoomed = True

    def set_graph_grid(self, visible):
        self._grid_enabled = visible
        if not hasattr(self, "style_spec"):
            return
        for first, second in (("bottom", "top"), ("left", "right")):
            for side in (first, second):
                axis = self.getAxis(side)
                which = first if getattr(self.style_spec, first+"_axis_visible", True) else second
                axis.setGrid(255 if visible and side == which else False)

    def _style_axes(self, labels, work, presentation):
        s = self.style_spec
        self.setBackground(s.plot_background)
        self.setTitle(escape(s.title_text or work.title) if s.title_visible else None,
                      color=s.title_color, size=f"{s.title_font_size}pt")
        wave = presentation.get("readout", {}).get("wavelength") or self.empty.get("wavelength")
        view = self.getViewBox()
        view.setBorder(pg.mkPen(s.plot_border_color, width=s.plot_border_width)
                       if s.plot_border_visible and s.plot_border_width else None)
        view.setLimits(xMin=0., xMax=125., maxXRange=125.)
        for side in ("bottom", "left", "right", "top"):
            axis = self.getAxis(side)
            show = getattr(s, side+"_axis_visible")
            self.getPlotItem().showAxis(side, show)
            if show:
                axis.configure(s, wave, labels[1 if side in ("left", "right") else 0])
        self.set_graph_grid(s.grid if self._grid_enabled is None else self._grid_enabled)
        self._cursor_line = None
        if s.cursor_line:
            self._cursor_line = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(s.axis_color))
            tag_canvas_item(self._cursor_line, layer=CanvasLayer.CURSOR, exportable=False)
            self._cursor_line.hide()
            self.addItem(self._cursor_line, ignoreBounds=True)

    def restyle(self):
        colors = theme_colors(widget=self)
        self.setBackground(colors["panel"])
        for side in ("left", "bottom"):
            self.getAxis(side).setTextPen(colors["muted"])
            self.getAxis(side).setPen(colors["border"])

    def draw(self, items, selected, visible):
        previous = self.getViewBox().viewRange() if self.item.get("id") == selected and getattr(self, "zoomed", False) else None
        if getattr(self, "pattern_legend", None) is not None:
            self.scene().removeItem(self.pattern_legend)
            self.pattern_legend = None
        self.layout_state.drag = None
        self._box_start = None
        self._rubber.hide()
        self.captions = []
        self.phase_header = None
        self.clear()
        self.mark_points = None
        self.axis_items = []
        self.marker = None
        self.item = items.get(selected, {})
        image = "z" in self.item
        self.getViewBox().invertY(image)
        ink = theme_colors(widget=self)["muted"]
        labels = column_labels(self.spec, self.item)
        if getattr(self,"workbench",None) and labels[1] in ("Интенсивность", "Intensity"):
            labels[1] = self.spec.y_label
        presentation = self.item.get("presentation", {})
        work = getattr(self, "workbench", None)
        self.style_spec = s = graph_style(self.preferences)
        if work:
            if not self.item:
                labels = ["2θ (°)", "I / Imax (%)"]
            self._style_axes(labels, work, presentation)
            if self.item and not image:
                self._measured = measured_bounds(items.values(), selected, visible, s)
        else:
            for side, caption in zip(("bottom", "left"), labels):
                self.setLabel(side, escape(caption), color=ink)
        if not self.item:
            if work:
                self.draw_references()
                if previous is not None:
                    self.getViewBox().setRange(xRange=previous[0], yRange=previous[1], padding=0)
                    self.zoomed = True
            return
        if image:
            z = np.asarray(self.item["z"], dtype=float).reshape(self.item["shape"])
            layer = pg.ImageItem(z, axisOrder="row-major")
            layer.setRect(QRectF(-.5, -.5, z.shape[1], z.shape[0]))
            layer.setColorMap(pg.colormap.get("viridis"))
            tag_canvas_item(layer, layer=CanvasLayer.OBSERVED, owner_id=selected)
            self.addItem(layer)
        else:
            names = []
            for i, (key, item) in enumerate(items.items()):
                if "z" in item or key not in visible:
                    continue
                tag = CanvasItemTag(CanvasLayer.OBSERVED, owner_id=key, object_id=key)
                color = pattern_color(item, i, selected, self.preferences.accent)
                names.append((item, color))
                pen = PlotPen(color, s.line_width)
                style = item.get("presentation", {})
                if not style.get("show_observed", True):
                    continue
                if "observed_baseline" in style:
                    ys = np.column_stack((np.full(len(item["y"]), style["observed_baseline"]), item["y"]))
                    sticks = pg.PlotCurveItem(np.repeat(item["x"], 2), ys.ravel(), connect="pairs",
                                              pen=pg.mkPen(color, width=self.preferences.line_width))
                    tag_canvas_item(sticks, layer=CanvasLayer.OBSERVED, owner_id=key)
                    self.addItem(sticks)
                else:
                    if s.observed_draw_mode == "Line":
                        render_plot_items(self, [PlotCurve(item["x"], item["y"], tag, pen, data_item=True)])
                        observed = self.listDataItems()[-1]
                    else:
                        observed = self.plot(item["x"], item["y"], symbol="o", symbolSize=max(2., s.line_width*2),
                                             symbolBrush=color, symbolPen=None, pen=None if s.observed_draw_mode == "Scatter"
                                             else pg.mkPen(color, width=s.line_width))
                        tag_canvas_item(observed, layer=CanvasLayer.OBSERVED, owner_id=key, object_id=key)
                    if key == selected:
                        self.axis_items.append(observed)
            if work and self.multi:
                self.draw_series_labels(names)
            elif work:
                self.draw_legend(pattern_legend(names, False, self.phase_mode))
            curves = presentation.get("draw_curves",presentation.get("curves", [])) if selected in visible else []
            for i, curve in enumerate(curves):
                tag = CanvasItemTag(CanvasLayer.PROCESSED, owner_id=selected, object_id=f"curve-{i}")
                render_plot_items(self, [PlotCurve(curve.get("x", self.item["x"]), curve["y"], tag,
                    PlotPen(curve["color"], curve.get("width", 1.4)), name=escape(curve["label"]), data_item=True)])
                if curve.get("layer") in EXPERIMENTAL_LAYERS:
                    self.axis_items.append(self.listDataItems()[-1])
        self.x, self.y = (np.asarray(self.item[k], dtype=float) for k in ("x", "y"))
        for key, row in items.items():
            if key not in visible or "z" in row:
                continue
            for color, points, part, diameter in marker_symbols(row, s.marker_size):
                mx, my = zip(*points)
                if part == "unknown":
                    symbol, color, pen = "t", "#ffffff", pg.mkPen("#6f6f6f", width=1.2)
                elif part in ("left", "right") or isinstance(part, tuple):
                    index, count = part if isinstance(part, tuple) else (int(part == "right"), 2)
                    symbol = _sector(index, count)
                    pen = pg.mkPen("#ffffff", width=.9 if count == 2 else .65)
                else:
                    symbol = "d" if part == "diamond" else self.marker_symbol
                    pen = pg.mkPen("#ffffff", width=1.)
                marks = pg.ScatterPlotItem(mx, my, size=diameter, symbol=symbol, brush=color, pen=pen)
                marks.setZValue(5)
                tag_canvas_item(marks, layer=CanvasLayer.PROCESSED, owner_id=key, object_id="assignments")
                self.addItem(marks)
                if key == selected:
                    self.axis_items.append(marks)
        if selected in visible:
            lines = {}
            widths = presentation.get("stick_widths", ())
            for n, (v,a,b,color) in enumerate(presentation.get("sticks",())):
                width = widths[n] if n < len(widths) else s.stick_width
                lines.setdefault((color, width),[]).extend(((v,a),(v,b)))
            for (color, width), points in lines.items():
                xs,ys = zip(*points)
                item = pg.PlotCurveItem(np.array(xs),np.array(ys),connect="pairs",pen=pg.mkPen(color, width=width))
                tag_canvas_item(item,layer=CanvasLayer.PROCESSED,owner_id=selected)
                self.addItem(item)
            for (v,label,color), height in zip(presentation.get("labels",()), presentation.get("label_heights",())):
                text = pg.TextItem(label, color=color, anchor=(.5,1))
                text.setFont(QFont("", s.legend_font_size))
                text.setPos(v,height)
                tag_canvas_item(text,layer=CanvasLayer.PROCESSED,owner_id=selected)
                self.addItem(text,ignoreBounds=True)
        self.marker = pg.ScatterPlotItem(size=11, pen=pg.mkPen("#ffffff", width=2), brush="#ed752d")
        self.marker.setZValue(100)
        tag_canvas_item(self.marker, layer=CanvasLayer.CURSOR, exportable=False)
        self.addItem(self.marker, ignoreBounds=True)
        self.fit()
        if previous is not None:
            self.getViewBox().setRange(xRange=previous[0], yRange=previous[1], padding=0)
            self.zoomed = True

    multi = False
    phase_mode = "common"

    @property
    def marker_symbol(self):
        return {"Circle":"o", "Square":"s", "Triangle":"t1", "Diamond":"d"}[self.style_spec.marker_shape]

    def draw_series_labels(self, rows):
        symbol = {"o":"●", "s":"■", "t1":"▲", "d":"◆"}[self.marker_symbol]
        def symbols(entries):
            return " &nbsp; ".join(f'<span style="color:{tint}">{symbol}</span>&nbsp;{escape(label)}'
                                    for label, tint in entries)
        def label(html, key):
            item = pg.TextItem(html=f'<div style="font-size:{self.style_spec.legend_font_size}pt;color:#111111">{html}</div>',
                               fill=pg.mkBrush(255,255,255,218))
            item.textItem.document().setDocumentMargin(2.)
            item.layout_key = key
            item.setZValue(100)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            tag_canvas_item(item, layer=CanvasLayer.LEGEND, object_id=key)
            self.addItem(item, ignoreBounds=True)
            return item

        captions, phases = series_labels(rows, self.phase_mode, keyed=True)
        if phases:
            self.phase_header = label(symbols(phases), "common-phase-legend")
        for base, title, tint, entries, key in captions:
            html = f'<b style="color:{tint}">{escape(title)}</b>' if title else ""
            if entries:
                html += ("<br>" if html else "") + symbols(entries)
            self.captions.append((base, label(html, f"pattern-name-{key}")))
        self.align_labels()


    def draw_legend(self, entries):
        if not entries:
            return
        legend = pg.LegendItem(labelTextColor="#111111", labelTextSize=f"{self.style_spec.legend_font_size}pt", verSpacing=-2,
                               brush=pg.mkBrush(255,255,255,205))
        legend.setParentItem(self.getViewBox())
        for entry in entries:
            color = entry.color
            point = entry.symbol in ("phase","dot")
            pen = None if entry.symbol in ("dot","pattern") else pg.mkPen(color,width=2.8 if point else 1.45)
            sample = pg.PlotDataItem([0.,1.],[0.,0.],pen=pen, symbol=self.marker_symbol if point else None,
                                     symbolSize=self.style_spec.marker_size, symbolBrush=color,symbolPen=pg.mkPen(color,width=1.4))
            label = escape(entry.label)
            if entry.symbol == "pattern":
                label = f'<b style="color:{color}">{label}</b>'
            legend.addItem(sample, label)
        legend.setZValue(100)
        tag_canvas_item(legend,layer=CanvasLayer.LEGEND,object_id="pattern-legend")
        legend.layout_key = "legend"
        self.pattern_legend = legend
        self.align_labels()

    def _labels(self):
        for item in (self.phase_header, getattr(self, "pattern_legend", None),
                     *(item for _, item in self.captions)):
            if item is not None and item.isVisible():
                yield item

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not (self.marking or self.editing):
            point = self.mapToScene(event.position().toPoint())
            rect = self.getViewBox().sceneBoundingRect()
            for item in self._labels():
                box = item.sceneBoundingRect()
                if rect.contains(point) and box.contains(point):
                    self.layout_state.begin(item.layout_key, (point.x(), point.y()),
                                            (box.left()-rect.left(), box.top()-rect.top()))
                    event.accept()
                    return
            if (getattr(self, "workbench", None) and "z" not in self.item
                    and rect.contains(point) and not event.modifiers()):
                self._box_start = event.position().toPoint()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not (self.marking or self.editing):
            self._box_start = None
            self._rubber.hide()
            self.layout_state.drag = None
            self.fit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._box_start is not None:
            area = self.mapFromScene(self.getViewBox().sceneBoundingRect()).boundingRect()
            rect = QRect(self._box_start, event.position().toPoint()).normalized().intersected(area)
            self._rubber.setGeometry(rect)
            self._rubber.setVisible(max(rect.width(), rect.height()) >= 4)
            event.accept()
            return
        if self.layout_state.drag:
            point = self.mapToScene(event.position().toPoint())
            view = self.getViewBox()
            for item in self._labels():
                if item.layout_key == self.layout_state.drag[0]:
                    box = item.sceneBoundingRect()
                    self.layout_state.move((point.x(), point.y()), (view.width(), view.height()),
                                           (box.width(), box.height()))
                    self.align_labels()
                    break
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._box_start is not None and event.button() == Qt.MouseButton.LeftButton:
            self._rubber.hide()
            start = self.mapToScene(self._box_start)
            self._box_start = None
            end = self.mapToScene(event.position().toPoint())
            view = self.getViewBox()
            rect = view.sceneBoundingRect()
            box = (rect.x(), rect.y(), view.width(), view.height())
            selected = rectangle_zoom(view.viewRange(), box, start.toTuple(), end.toTuple())
            if selected:
                view.setRange(xRange=selected[0], yRange=selected[1], padding=0)
                self.zoomed = True
            elif (start-end).manhattanLength() < 5:
                index = self.nearest(end)
                if index is not None:
                    self.picked.emit(index)
            event.accept()
            return
        if self.layout_state.drag and event.button() == Qt.MouseButton.LeftButton:
            self.mouseMoveEvent(event)
            self.layout_state.drag = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def align_labels(self, *_):
        view = self.getViewBox()
        (left,right), bounds = view.viewRange()
        width, height = max(1.,view.width()), max(1.,view.height())
        dx, dy = (right-left)/width, (bounds[1]-bounds[0])/height
        anchor = {"L":0., "M":.5, "R":1.}[self.item.get("presentation",self.empty).get("alignment","R")]

        def place(label, x, y):
            box = label.boundingRect()
            x, y = self.layout_state.resolve(label.layout_key, (x, y), (width, height),
                                             (box.width(), box.height()))
            label.setPos(left+x*dx, bounds[1]-y*dy)

        header = 0
        if self.phase_header is not None:
            label = self.phase_header
            limit = max(1., width-8)
            # Keep the drag target tight around the symbols, not across the whole scan.
            if getattr(label, "wrap_limit", None) != limit:
                label.setTextWidth(-1)
                if label.boundingRect().width() > limit:
                    label.setTextWidth(limit)
                label.wrap_limit = limit
            place(label, 4, 4)
            if label.layout_key not in self.layout_state.positions:
                header = label.boundingRect().height()+7
        sizes = [(base,item.boundingRect().height()) for base,item in self.captions]
        positions = dict(caption_positions(bounds,height,header,sizes))
        for i,(_,label) in enumerate(self.captions):
            label.setVisible(i in positions or label.layout_key in self.layout_state.positions)
            if label.isVisible():
                x = 4+anchor*max(0.,width-8-label.boundingRect().width())
                place(label, x, positions.get(i, 0))
        legend = getattr(self, "pattern_legend", None)
        if legend is not None:
            origin = (12+anchor*(width-24-legend.width()),12)
            legend.setPos(*self.layout_state.resolve("legend", origin, (width,height),
                                                      (legend.width(),legend.height())))

    def show_marks(self, indices):
        if getattr(self, "mark_points", None) is None:
            if not indices or not self.item:
                return
            self.mark_points = pg.ScatterPlotItem(size=15, symbol="t", brush="#0775cb", pen="white")
            self.mark_points.setZValue(105)
            self.addItem(self.mark_points, ignoreBounds=True)
        self.mark_points.setData(self.x[indices], self.y[indices])

    def draw_references(self):
        layers = self.empty.get("reference_layers", ())
        s = self.style_spec
        for i, layer in enumerate(layers):
            color = layer["color"]
            baseline = layer["baseline"]
            if "y" in layer:
                x = np.linspace(*self.empty["plot_bounds"][0], len(layer["y"]))
                item = pg.PlotCurveItem(x, np.asarray(layer["y"])+baseline, pen=pg.mkPen(color, width=s.calculated_width if layer.get("total") else s.phase_profile_width))
            else:
                x = np.repeat(layer["x"], 2)
                y = np.zeros(len(x))
                y[1::2] = layer["intensities"]
                item = pg.PlotCurveItem(x, y+baseline, connect="pairs", pen=pg.mkPen(
                    color,width=s.reference_width if layer.get("preview") or layer.get("tick") else s.stick_width))
            tag_canvas_item(item, layer=CanvasLayer.PROCESSED, object_id=str(i))
            self.addItem(item)
        for x,y,title,color in self.empty.get("reference_labels", ()):
            label = pg.TextItem(title, color=color, anchor=(.5,1))
            label.setFont(QFont("", s.legend_font_size))
            label.setPos(x,y)
            tag_canvas_item(label,layer=CanvasLayer.LABELS)
            self.addItem(label,ignoreBounds=True)
        self.draw_legend(self.empty.get("legend_entries", ()))
        self.fit()

    def fit(self):
        view = self.getViewBox()
        if not self.item and getattr(self, "empty", {}).get("plot_bounds"):
            x, y = reference_bounds(self.empty, self.style_spec)
            view.setRange(xRange=x, yRange=y, padding=0)
        elif self.item and "z" not in self.item and getattr(self, "workbench", None):
            x, y = self._measured
            view.setRange(xRange=x, yRange=y, padding=0)
        else:
            view.autoRange(padding=.045)
        self.spans = [hi-lo for lo, hi in view.viewRange()]
        self.zoomed = False

    def zoom(self, factor, pos=None, *, x_only=False):
        if not self.item and not getattr(self, "empty", {}).get("plot_bounds"):
            return
        view = self.getViewBox()
        bounds = view.viewRange()
        if pos is None:
            anchor = [(lo+hi)/2 for lo, hi in bounds]
        else:
            scene = self.mapToScene(pos.toPoint())
            if not view.sceneBoundingRect().contains(scene):
                return
            point = view.mapSceneToView(scene)
            anchor = (point.x(), point.y())
        x, y = [scale_interval(b, a, factor, span) for b, a, span in zip(bounds, anchor, self.spans)]
        if getattr(self, "workbench", None):
            x = xrd_range(x)
        view.setRange(xRange=x, yRange=bounds[1] if x_only else y, padding=0)
        self.zoomed = True

    def gesture(self, event):
        if event.type() != QEvent.Type.NativeGesture:
            return False
        kind = event.gestureType()
        if kind == Qt.NativeGestureType.ZoomNativeGesture:
            self.zoom(magnification(event.value()), event.position())
        elif kind == Qt.NativeGestureType.SmartZoomNativeGesture:
            self.fit()
        else:
            return False
        event.accept()
        return True

    def viewportEvent(self, event):
        return self.gesture(event) or super().viewportEvent(event)

    def event(self, event):
        return self.gesture(event) or super().event(event)

    def wheelEvent(self, event):
        # A trackpad can send both high-resolution pixels and wheel ticks.
        delta = event.pixelDelta().y()/32 if not event.pixelDelta().isNull() else event.angleDelta().y()/120
        if delta:
            self.zoom(wheel_factor(delta), event.position(), x_only=True)
        event.accept()

    def select(self, row):
        if self.marker is not None and not self.item.get("presentation", {}).get("hidden") and 0 <= row < len(self.x):
            self.marker.setData([self.x[row]], [self.y[row]])
            self.readout.emit(self.describe(row))

    def describe(self, row):
        info = self.item.get("presentation", {})
        y = info.get("raw_y", self.y)[row]
        text = f"X  {self.x[row]:.6g}     Y  {y:.6g}"
        if "readout" in info:
            from ..interface_model.plot_controls import readout
            text = readout(info["readout"], self.x[row], y)
        if "z" in self.item:
            text += f"     Z  {self.item['z'][row]:.6g}"
        return text

    def nearest(self, position):
        if not self.item or not self.getViewBox().sceneBoundingRect().contains(position):
            return None
        point = self.getViewBox().mapSceneToView(position)
        if "z" in self.item:
            x, y = round(point.x()), round(point.y())
            h, w = self.item["shape"]
            return y*w+x if 0 <= x < w and 0 <= y < h else None
        dx, dy = self.getViewBox().viewPixelSize()
        return int(np.argmin(((self.x-point.x()) / dx)**2 + ((self.y-point.y()) / dy)**2))

    def clicked(self, event):
        if (self.marking or self.editing) and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            pos = event.scenePos()
            view = self.getViewBox()
            if self.item and view.sceneBoundingRect().contains(pos):
                point = view.mapSceneToView(pos)
                remove = event.button() == Qt.MouseButton.RightButton
                if self.editing:
                    self.edited.emit(point.x(), point.y(), *view.viewPixelSize(), remove)
                else:
                    self.marked.emit(int(np.argmin(abs(self.x-point.x()))), remove)
                event.accept()
        elif event.double():
            self.fit()
        elif event.button() == Qt.MouseButton.LeftButton:
            row = self.nearest(event.scenePos())
            if row is not None:
                self.picked.emit(row)

    def leaveEvent(self, event):
        if getattr(self, "_cursor_line", None) is not None:
            self._cursor_line.hide()
        self.readout.emit("")
        super().leaveEvent(event)

    def hover(self, position):
        if self._cursor_line is not None:
            view = self.getViewBox()
            self._cursor_line.setVisible(view.sceneBoundingRect().contains(position))
            self._cursor_line.setPos(view.mapSceneToView(position).x())
        row = self.nearest(position)
        self.readout.emit(self.describe(row) if row is not None else "")

    def export(self, path, width_mm=160, dpi=300):
        fmt = Path(path).suffix.lower()[1:].replace("jpeg", "jpg")
        with freeze_canvas(self) as snapshot:
            size = snapshot.canvas_size_px
            options = PlotExportOptions.for_canvas(fmt, canvas_width_px=size.width(), canvas_height_px=size.height(),
                                                   width_mm=width_mm, dpi=dpi)
            self.last_export = options
            return PublicationExportController().export(snapshot, options, path)
