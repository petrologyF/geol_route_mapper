# -*- coding: utf-8 -*-
"""Typed / dragged processing ranges (T-046)."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsGeometry, QgsPointXY, QgsProject, QgsRectangle  # noqa: E402


class TestRange(unittest.TestCase):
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

    def test_numbers_drag_and_validation(self):
        from geol_route_mapper.ui import range_selector

        _, dock = self._dock()
        box = dock.bm_range
        with patch.object(range_selector, "notify_user") as notify:
            self.assertFalse(box.apply_numbers())
            box.unit.setCurrentIndex(1)
            for edit, text in zip(box.fields, ("-43800", "27700", "-43500", "28000")):
                edit.setText(text)
            self.assertTrue(box.apply_numbers())
            self.assertEqual(box.extent[0], QgsRectangle(-43800, 27700, -43500, 28000))
            self.assertIn("300 × 300", box.label.text())

            # Same rectangle shown and re-applied in latitude/longitude.
            box.unit.setCurrentIndex(0)
            box.fields[0].setText(f"{box.fields[0].text()}, {box.fields[1].text()}")
            self.assertTrue(box.apply_numbers())
            self.assertEqual(box.extent[1], "EPSG:4326")

            box.fields[2].setText("1")
            self.assertFalse(box.apply_numbers())
            self.assertEqual(notify.call_count, 2)

        dock._start_rect_pick(dock.ex_range)
        dock._on_rect_selected(QgsRectangle(-43900, 27600, -43700, 27800))
        self.assertIsNotNone(dock.ex_range.extent)
        self.assertIsNone(dock.rg_range.extent)

    def test_basemap_is_limited_to_the_range(self):
        main_dock, dock = self._dock()
        dock.bm_fetch_roads.setChecked(False)
        dock.bm_range.set_extent(
            (QgsRectangle(-43800, 27700, -43500, 28000), "EPSG:6676")
        )
        messages = []
        with patch.object(
            main_dock, "notify_user", lambda *a, **k: messages.append(a[2])
        ), patch.object(main_dock, "extract_streams", lambda *a, **k: None), patch.object(
            main_dock, "default_trials_dir", lambda: os.path.join(self.tmp, "trials")
        ):
            dock._on_generate_basemap()
        self.assertIn("生成しました", messages[-1])
        layers = QgsProject.instance().mapLayers().values()
        made = [layer for layer in layers if layer.id() != self.dem.id()]
        self.assertTrue(made)
        for layer in made:
            extent = layer.extent()
            # Two DEM cells (10 m) of margin are kept around the rectangle.
            self.assertGreaterEqual(extent.xMinimum(), -43821, layer.name())
            self.assertLessEqual(extent.xMaximum(), -43479, layer.name())

    def test_basemap_range_can_be_drawn_as_polygon(self):
        _, dock = self._dock()
        selector = dock.bm_range
        self.assertTrue(selector.allow_polygon)
        self.assertTrue(selector.shape_label.isVisible())
        self.assertTrue(selector.shape_combo.isVisible())
        self.assertEqual(selector.shape_combo.itemText(0), "矩形")
        self.assertEqual(selector.shape_combo.itemData(0), "rectangle")
        self.assertEqual(selector.draw_mode, "rectangle")
        selector.shape_combo.setCurrentIndex(selector.shape_combo.findData("polygon"))
        polygon = QgsGeometry.fromPolygonXY(
            [[
                QgsPointXY(-43800, 27700),
                QgsPointXY(-43500, 27700),
                QgsPointXY(-43750, 28000),
                QgsPointXY(-43800, 27700),
            ]]
        )
        selector.set_polygon(polygon, "EPSG:6676")
        geometry, authid = selector.processing_geometry()
        self.assertEqual(authid, "EPSG:6676")
        self.assertTrue(geometry.equals(polygon))
        self.assertIsNotNone(selector.extent)
        self.assertIn("自由ポリゴン", selector.label.text())

        # Switching back to rectangle clears the stale polygon mask.
        selector.shape_combo.setCurrentIndex(selector.shape_combo.findData("rectangle"))
        self.assertIsNone(selector.polygon)
        geometry, _ = selector.processing_geometry()
        self.assertEqual(geometry.area(), selector.extent[0].area())

    def test_polygon_clip_is_used_for_dem(self):
        from geol_route_mapper.ui import main_dock

        _, dock = self._dock()
        selector = dock.bm_range
        polygon = QgsGeometry.fromPolygonXY(
            [[
                QgsPointXY(-43800, 27700),
                QgsPointXY(-43500, 27700),
                QgsPointXY(-43750, 28000),
                QgsPointXY(-43800, 27700),
            ]]
        )
        selector.set_polygon(polygon, "EPSG:6676")
        expected = os.path.join(self.tmp, "polygon_clip.tif")
        with patch.object(
            main_dock.processing,
            "run",
            return_value={"OUTPUT": expected},
        ) as run:
            with patch.object(main_dock, "QgsRasterLayer") as raster_layer:
                raster_layer.return_value.isValid.return_value = True
                dock._clip_layer(self.dem, selector)
        self.assertEqual(run.call_args.args[0], "gdal:cliprasterbymasklayer")
        self.assertEqual(run.call_args.args[1]["MASK"].featureCount(), 1)

    def test_polygon_range_is_saved_with_project_inputs(self):
        from geol_route_mapper.ui import main_dock

        _, dock = self._dock()
        selector = dock.bm_range
        geometry = QgsGeometry.fromPolygonXY(
            [[
                QgsPointXY(-43800, 27700),
                QgsPointXY(-43500, 27700),
                QgsPointXY(-43750, 28000),
                QgsPointXY(-43800, 27700),
            ]]
        )
        selector.set_polygon(geometry, "EPSG:6676")
        dock._save_inputs()
        selector.set_extent(None)
        dock._restore_inputs()
        self.assertIsNotNone(selector.polygon)
        self.assertTrue(selector.polygon.equals(geometry))

    def test_manual_range_edit_clears_polygon_selection(self):
        _, dock = self._dock()
        selector = dock.bm_range
        geometry = QgsGeometry.fromPolygonXY(
            [[
                QgsPointXY(-43800, 27700),
                QgsPointXY(-43500, 27700),
                QgsPointXY(-43750, 28000),
                QgsPointXY(-43800, 27700),
            ]]
        )
        selector.set_polygon(geometry, "EPSG:6676")
        selector.fields[0].setText("-43810")
        selector.fields[0].editingFinished.emit()
        self.assertIsNone(selector.polygon)


if __name__ == "__main__":
    unittest.main()
