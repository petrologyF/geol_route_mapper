# -*- coding: utf-8 -*-
"""Survey area library, road source preference, and contour thinning."""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from qgis.core import QgsGeometry, QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QSettings

try:
    from test_structure_modeler import _create_v_valley_dem
except ImportError:
    from tests.test_structure_modeler import _create_v_valley_dem

from geol_route_mapper.core import areas, basemap_generator
from geol_route_mapper.core.timing import StepClock
from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget


class TestAreaLibrary(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        previous = QSettings().value(areas.SETTINGS_KEY, "")
        self.addCleanup(QSettings().setValue, areas.SETTINGS_KEY, previous)
        QSettings().setValue(areas.SETTINGS_KEY, "")
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.dock = GeolRouteMapperDockWidget(MagicMock())
        self.addCleanup(sip.delete, self.dock)

    def test_one_choice_sets_every_range_and_survives_reopening(self):
        dock = self.dock
        dock.add_area("north", (QgsRectangle(1, 2, 3, 4), "EPSG:6676"), shared=False)
        for selector in dock._selectors():
            self.assertEqual(selector.extent[0], QgsRectangle(1, 2, 3, 4))
        path = os.path.join(self.folder, "p.qgz")
        self.assertTrue(QgsProject.instance().write(path))
        QgsProject.instance().clear()
        self.assertIsNone(dock.rg_range.extent)
        self.assertEqual(dock.area_combo.findText("north"), -1)
        self.assertTrue(QgsProject.instance().read(path))
        self.assertEqual(dock.area_combo.currentText(), "north")
        self.assertEqual(dock.ex_range.extent[1], "EPSG:6676")

    def test_shared_areas_reach_other_projects_and_manual_edits_unselect(self):
        self.dock.add_area("camp", (QgsRectangle(1, 2, 3, 4), "EPSG:6676"), shared=True)
        QgsProject.instance().clear()
        self.assertGreaterEqual(self.dock.area_combo.findText("camp（共有）"), 0)
        self.dock._select_area("camp（共有）")
        self.dock.rg_range.set_extent(None)
        self.assertEqual(self.dock.area_combo.currentIndex(), -1)
        areas.remove_area("camp", shared=True)
        self.assertEqual(areas.list_areas(), [])

    def test_named_area_keeps_polygon_geometry(self):
        polygon = QgsGeometry.fromPolygonXY(
            [[QgsPointXY(1, 2), QgsPointXY(3, 2), QgsPointXY(2, 4), QgsPointXY(1, 2)]]
        )
        self.dock.add_area(
            "triangle",
            (polygon.boundingBox(), "EPSG:6676"),
            shared=False,
            polygon=polygon,
        )
        self.assertTrue(all(s.polygon.equals(polygon) for s in self.dock._selectors()))
        self.assertTrue(QgsProject.instance().write(os.path.join(self.folder, "polygon.qgz")))
        QgsProject.instance().clear()
        self.assertTrue(QgsProject.instance().read(os.path.join(self.folder, "polygon.qgz")))
        self.assertTrue(self.dock.bm_range.polygon.equals(polygon))


class TestRoadsAndSpeed(unittest.TestCase):
    def test_gsi_is_tried_before_osm(self):
        layer = MagicMock()
        with patch.object(basemap_generator, "fetch_gsi_roads", return_value=layer), patch.object(
            basemap_generator, "_query_overpass"
        ) as overpass, patch.object(basemap_generator, "_style_roads", lambda x: x):
            result = basemap_generator.fetch_osm_roads(MagicMock(), prefer_gsi=True)
        self.assertIs(result, layer)
        overpass.assert_not_called()

    def test_contours_are_thinned(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "dem.tif")
        _create_v_valley_dem(path)
        dem = QgsRasterLayer(path, "dem")
        layer = basemap_generator.generate_contours(dem, interval=10.0)
        self.assertIn("_simplified", layer.source())
        self.assertGreater(layer.featureCount(), 0)

    def test_clock_reports_slow_steps_and_total(self):
        ticks = iter([0.0, 2.0, 2.01])
        clock = StepClock(lambda: next(ticks))
        clock.lap("a")
        clock.lap("b")
        self.assertEqual(clock.text(), "a 2.0 / 計 2.0 秒")


if __name__ == "__main__":
    unittest.main()
