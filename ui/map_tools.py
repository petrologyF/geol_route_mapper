# -*- coding: utf-8 -*-
"""Drag-a-rectangle map tool."""

from qgis.core import QgsGeometry, QgsRectangle, QgsWkbTypes
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor


class RectangleTool(QgsMapTool):
    """Emit ``selected(QgsRectangle)`` in canvas CRS, or ``cancelled()``."""

    selected = pyqtSignal(object)
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self._start = None
        self.band = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self.band.setColor(QColor(216, 27, 96, 200))
        self.band.setFillColor(QColor(216, 27, 96, 30))
        self.band.setWidth(2)
        self.setCursor(Qt.CrossCursor)

    def _rectangle_to(self, event):
        current = self.toMapCoordinates(event.pos())
        return QgsRectangle(
            min(self._start.x(), current.x()),
            min(self._start.y(), current.y()),
            max(self._start.x(), current.x()),
            max(self._start.y(), current.y()),
        )

    def canvasPressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._start = self.toMapCoordinates(event.pos())
            self.band.reset(QgsWkbTypes.PolygonGeometry)

    def canvasMoveEvent(self, event):
        if self._start is not None:
            self.band.setToGeometry(QgsGeometry.fromRect(self._rectangle_to(event)), None)

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.RightButton:
            self.cancelled.emit()
            return
        if event.button() != Qt.LeftButton or self._start is None:
            return
        rect = self._rectangle_to(event)
        self._start = None
        if rect.width() > 0 and rect.height() > 0:
            self.selected.emit(rect)
            return
        self.band.reset(QgsWkbTypes.PolygonGeometry)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()

    def clear(self):
        self._start = None
        self.band.reset(QgsWkbTypes.PolygonGeometry)

    def deactivate(self):
        self.clear()
        super().deactivate()


class PolygonTool(QgsMapTool):
    """Draw a polygon with clicks; finish with a double/right click or Enter."""

    selected = pyqtSignal(object)
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.points = []
        self.band = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self.band.setColor(QColor(216, 27, 96, 200))
        self.band.setFillColor(QColor(216, 27, 96, 30))
        self.band.setWidth(2)
        self.setCursor(Qt.CrossCursor)

    def _preview(self, cursor=None):
        points = list(self.points)
        if cursor is not None and (not points or points[-1] != cursor):
            points.append(cursor)
        if len(points) < 3:
            return
        ring = points + [points[0]]
        self.band.setToGeometry(QgsGeometry.fromPolygonXY([ring]), None)

    def _finish(self):
        if len(self.points) < 3:
            self.cancelled.emit()
            return
        geometry = QgsGeometry.fromPolygonXY([self.points + [self.points[0]]])
        if geometry.isEmpty() or geometry.area() <= 0 or not geometry.isGeosValid():
            self.cancelled.emit()
            return
        self.selected.emit(geometry)

    def canvasPressEvent(self, event):
        if event.button() == Qt.RightButton:
            self._finish()
        elif event.button() == Qt.LeftButton:
            point = self.toMapCoordinates(event.pos())
            if not self.points or point != self.points[-1]:
                self.points.append(point)
            self._preview()

    def canvasMoveEvent(self, event):
        self._preview(self.toMapCoordinates(event.pos()))

    def canvasDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            point = self.toMapCoordinates(event.pos())
            if not self.points or point != self.points[-1]:
                self.points.append(point)
            self._finish()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._finish()

    def clear(self):
        self.points.clear()
        self.band.reset(QgsWkbTypes.PolygonGeometry)

    def deactivate(self):
        self.clear()
        super().deactivate()
