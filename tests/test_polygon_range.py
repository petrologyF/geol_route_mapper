# -*- coding: utf-8 -*-
"""Processing ranges drawn as a polygon on the map."""

import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsGeometry, QgsPointXY, QgsRectangle  # noqa: E402

POLYGON = QgsGeometry.fromPolygonXY(
    [[QgsPointXY(-43800, 27700), QgsPointXY(-43500, 27750), QgsPointXY(-43600, 28000),
      QgsPointXY(-43800, 27700)]]
)


from test_range_selector import _outline  # noqa: E402


class TestPolygonRange(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp  # X -44000..-43000, Y 27500..28500

    def _dock(self):
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui import main_dock

        canvas = QgsMapCanvas()
        canvas.setDestinationCrs(self.dem.crs())
        iface = MagicMock()
        iface.mapCanvas.return_value = canvas
        dock = main_dock.GeolRouteMapperDockWidget(iface)
        for combo in (dock.bm_dem_combo, dock.st_dem_combo, dock.ex_mb_dem_combo):
            combo.setLayer(self.dem)
        return main_dock, dock

    def test_polygon_button_sets_bounding_box_and_keeps_polygon(self):
        from qgis.PyQt.QtWidgets import QPushButton

        from geol_route_mapper.core.utils import crs_text
        from geol_route_mapper.ui.map_tools import PolygonTool

        _, dock = self._dock()
        box = dock.ex_range  # the basemap range has the survey area in this place
        texts = [b.text() for b in box.findChildren(QPushButton)]
        self.assertEqual(texts[:4], ["地図で指定", "今の表示範囲", "全体", "多角形で指定"])
        self.assertIsNone(box.polygon)

        canvas = dock.iface.mapCanvas()
        dock._start_polygon_pick(box)
        self.assertIsInstance(dock._rect_tool, PolygonTool)
        self.assertIs(canvas.mapTool(), dock._rect_tool)
        dock._on_polygon_selected(POLYGON)
        self.assertIsNone(dock._rect_tool)

        authid = crs_text(canvas.mapSettings().destinationCrs())
        self.assertEqual(box.extent, (QgsRectangle(-43800, 27700, -43500, 28000), authid))
        wkt, polygon_authid = box.polygon
        self.assertEqual(polygon_authid, authid)
        self.assertTrue(QgsGeometry.fromWkt(wkt).equals(POLYGON))
        self.assertEqual(
            box.label.text(),
            "出力する範囲: 指定済み・多角形（約 0.3 km × 0.3 km）\n外接四角形で処理（多角形外も出力対象）",
        )
        self.assertIsNotNone(_outline(box))

        # Changing the DEM keeps the polygon.
        dock.bm_dem_combo.layerChanged.emit(self.dem)
        self.assertIsNotNone(box.polygon)

        # Any other way of choosing the range forgets the polygon.
        box.set_extent(None)
        self.assertIsNone(box.polygon)
        self.assertIn("DEM 全体", box.label.text())

        dock._start_polygon_pick(box)
        dock._on_polygon_selected(POLYGON)
        self.assertIsNotNone(box.polygon)
        dock._start_rect_pick(box)
        dock._on_rect_selected(QgsRectangle(-43900, 27600, -43700, 27800))
        self.assertIsNone(box.polygon)
        self.assertEqual(box.label.text(), "出力する範囲: 指定済み（約 0.2 km × 0.2 km）")

        dock._start_polygon_pick(box)
        dock._on_polygon_selected(POLYGON)
        canvas.setExtent(QgsRectangle(-44000, 27500, -42000, 28500))
        box.use_canvas_extent()
        self.assertIsNone(box.polygon)

    def test_cancelled_polygon_pick_leaves_the_range_alone(self):
        _, dock = self._dock()
        dock._start_polygon_pick(dock.ex_range)
        dock._rect_tool.cancelled.emit()
        self.assertIsNone(dock._rect_tool)
        self.assertIsNone(dock.ex_range.extent)
        self.assertIsNone(dock.ex_range.polygon)


class TestPickRelease(unittest.TestCase):
    """Every way out of drawing removes the rubber band and forgets the tool."""

    setUp = coords.TestDockLatLon.setUp
    _dock = TestPolygonRange._dock

    def _start(self, dock):
        dock._start_polygon_pick(dock.bm_range)
        tool = dock._rect_tool
        tool.points = [QgsPointXY(-43800, 27700)]
        return tool

    def _assert_released(self, dock, tool):
        self.assertIsNone(dock._rect_tool)
        self.assertNotIn(tool.band, dock.iface.mapCanvas().scene().items())
        self.assertIsNot(dock.iface.mapCanvas().mapTool(), tool)

    def test_each_exit_releases_the_tool(self):
        from qgis.gui import QgsMapToolPan
        from qgis.PyQt.QtWidgets import QPushButton

        _, dock = self._dock()
        canvas = dock.iface.mapCanvas()
        buttons = {b.text(): b for b in dock.bm_range.findChildren(QPushButton)}
        canvas.resize(400, 400)
        canvas.setExtent(QgsRectangle(-44000, 27500, -43000, 28500))
        pan = QgsMapToolPan(canvas)
        exits = {
            "esc": lambda: dock._rect_tool.cancelled.emit(),
            "pan": lambda: canvas.setMapTool(pan),
            "tab": lambda: dock.tabs.setCurrentIndex(1),
            "hide": lambda: (dock.show(), dock.hide()),
            "whole": buttons["全体"].click,
            "canvas extent": buttons["今の表示範囲"].click,
        }
        for name, leave in exits.items():
            with self.subTest(name):
                dock.tabs.setCurrentIndex(0)
                tool = self._start(dock)
                leave()
                self._assert_released(dock, tool)
        self.assertIsNone(dock.bm_range.polygon)

        dock.tabs.setCurrentIndex(2)
        dock._start_polygon_pick(dock.ex_range)
        tool = dock._rect_tool
        next(
            b for b in dock.ex_range.findChildren(QPushButton) if b.text() == "ベースマップと同じ"
        ).click()
        self._assert_released(dock, tool)

    def test_buttons_fit_a_405_px_dock(self):
        _, dock = self._dock()
        for selector in (dock.bm_range, dock.ex_range):
            self.assertLessEqual(selector.minimumSizeHint().width(), 380)

    def test_range_in_another_crs_than_the_dem(self):
        from qgis.core import QgsCoordinateReferenceSystem

        _, dock = self._dock()
        dock.iface.mapCanvas().setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
        dock._start_polygon_pick(dock.bm_range)
        dock._on_polygon_selected(QgsGeometry.fromRect(QgsRectangle(100, 200, 400, 600)))
        self.assertEqual(dock.bm_range.extent, (QgsRectangle(100, 200, 400, 600), "EPSG:3857"))
        self.assertEqual(dock.bm_range.polygon[1], "EPSG:3857")


class TestPolygonTool(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp

    def _tool(self):
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui.map_tools import PolygonTool

        canvas = QgsMapCanvas()
        canvas.resize(400, 400)
        canvas.setDestinationCrs(self.dem.crs())
        canvas.setExtent(QgsRectangle(-44000, 27500, -43000, 28500))
        tool = PolygonTool(canvas)
        canvas.setMapTool(tool)
        got, cancelled = [], []
        tool.selected.connect(got.append)
        tool.cancelled.connect(lambda: cancelled.append(True))
        self._keep = canvas
        return canvas, tool, got, cancelled

    @staticmethod
    def _mouse(canvas, kind, x, y, button=None):
        from qgis.gui import QgsMapMouseEvent
        from qgis.PyQt.QtCore import QEvent, QPoint, Qt

        button = Qt.LeftButton if button is None else button
        kinds = {
            "press": QEvent.MouseButtonPress,
            "release": QEvent.MouseButtonRelease,
            "double": QEvent.MouseButtonDblClick,
            "move": QEvent.MouseMove,
        }
        return QgsMapMouseEvent(canvas, kinds[kind], QPoint(x, y), button, button)

    def _click(self, canvas, tool, x, y):
        tool.canvasPressEvent(self._mouse(canvas, "press", x, y))
        tool.canvasReleaseEvent(self._mouse(canvas, "release", x, y))

    def test_clicks_and_double_click_emit_the_polygon(self):
        canvas, tool, got, cancelled = self._tool()
        pixels = [(50, 50), (300, 80), (200, 300)]
        for x, y in pixels:
            self._click(canvas, tool, x, y)
        tool.canvasMoveEvent(self._mouse(canvas, "move", 120, 200))
        tool.canvasDoubleClickEvent(self._mouse(canvas, "double", *pixels[-1]))
        self.assertEqual(len(got), 1)
        self.assertEqual(cancelled, [])
        transform = canvas.getCoordinateTransform()
        expected = [transform.toMapCoordinates(x, y) for x, y in pixels]
        ring = got[0].asPolygon()[0]
        self.assertEqual(len(ring), 4)  # closed ring of three vertices
        for point, want in zip(ring, expected + [expected[0]]):
            self.assertAlmostEqual(point.x(), want.x(), places=6)
            self.assertAlmostEqual(point.y(), want.y(), places=6)

    def test_fewer_than_three_vertices_emit_nothing(self):
        canvas, tool, got, cancelled = self._tool()
        warnings = []
        tool.rejected.connect(warnings.append)
        self._click(canvas, tool, 50, 50)
        tool.canvasDoubleClickEvent(self._mouse(canvas, "double", 300, 80))
        self.assertEqual(len(warnings), 1)
        self.assertEqual(got, [])
        self.assertEqual(cancelled, [])
        self.assertEqual(len(tool.points), 2)  # drawing goes on

    def _draw(self, pixels):
        canvas, tool, got, _ = self._tool()
        warnings = []
        tool.rejected.connect(warnings.append)
        for x, y in pixels[:-1]:
            self._click(canvas, tool, x, y)
        self._click(canvas, tool, *pixels[-1])
        tool.canvasDoubleClickEvent(self._mouse(canvas, "double", *pixels[-1]))
        return tool, got, warnings

    def test_shapes_without_a_usable_area_are_refused_and_redrawing_works(self):
        for name, pixels in (
            ("too few", [(50, 50), (300, 80)]),
            ("jitter", [(50, 50), (300, 80), (301, 81)]),
            ("collinear", [(50, 50), (150, 150), (300, 300)]),
            ("sliver", [(50, 50), (52, 54), (54, 50)]),
            ("bowtie", [(50, 50), (300, 300), (300, 50), (50, 200)]),
        ):
            with self.subTest(name):
                tool, got, warnings = self._draw(pixels)
                self.assertEqual((got, len(warnings)), ([], 1))
                self.assertIs(tool.canvas().mapTool(), tool)

    def test_repeated_and_closing_points_are_one_vertex(self):
        _, got, warnings = self._draw([(50, 50), (300, 80), (200, 300), (51, 51)])
        self.assertEqual(warnings, [])
        self.assertEqual(len(got[0].asPolygon()[0]), 4)

    def test_escape_and_right_click_clear_and_cancel(self):
        from qgis.PyQt.QtCore import QEvent, Qt
        from qgis.PyQt.QtGui import QKeyEvent

        canvas, tool, got, cancelled = self._tool()
        self._click(canvas, tool, 50, 50)
        self._click(canvas, tool, 300, 80)
        tool.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.assertEqual(tool.points, [])
        self.assertEqual(cancelled, [True])

        self._click(canvas, tool, 50, 50)
        tool.canvasReleaseEvent(self._mouse(canvas, "release", 60, 60, Qt.RightButton))
        self.assertEqual(tool.points, [])
        self.assertEqual(cancelled, [True, True])
        self.assertEqual(got, [])


class TestRangeFrames(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp
    _dock = TestPolygonRange._dock

    def test_frames_are_removed_before_the_panel_goes(self):
        _, dock = self._dock()
        for selector in (dock.bm_range, dock.ex_range):
            selector.set_extent((QgsRectangle(-43800, 27700, -43500, 28000), "EPSG:6676"))
        self.assertIsNotNone(_outline(dock.ex_range))

        dock._remove_range_frames()

        self.assertIsNone(_outline(dock.bm_range))
        self.assertIsNone(_outline(dock.ex_range))


if __name__ == "__main__":
    unittest.main()
