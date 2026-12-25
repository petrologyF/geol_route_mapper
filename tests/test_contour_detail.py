# -*- coding: utf-8 -*-
"""High-detail contours: the lines keep every vertex the contour run makes."""

import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_api_operations as ops  # noqa: E402  (starts QGIS)

from osgeo import gdal, osr  # noqa: E402
from qgis.core import QgsRasterLayer  # noqa: E402

from geol_route_mapper.core import basemap_generator as bg  # noqa: E402
from geol_route_mapper.ui import field_inputs  # noqa: E402


def _vertices(layers):
    return sum(
        feature.geometry().constGet().vertexCount()
        for layer in layers
        for feature in layer.getFeatures()
    )


class DetailedContourTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="geol_detail_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        path = os.path.join(self.tmp, "hills.tif")
        ds = gdal.GetDriverByName("GTiff").Create(path, 150, 150, 1, gdal.GDT_Float32)
        ds.SetGeoTransform((500000.0, 1.0, 0.0, 3900150.0, 0.0, -1.0))
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(32654)
        ds.SetProjection(srs.ExportToWkt())
        y, x = np.mgrid[0:150, 0:150].astype("float32")
        hills = 50.0 + 20.0 * np.sin(x / 9.0) * np.cos(y / 11.0) + 0.3 * np.sin(x * 1.7 + y)
        ds.GetRasterBand(1).WriteArray(hills)
        ds.GetRasterBand(1).SetNoDataValue(-9999)
        ds = None
        self.dem = QgsRasterLayer(path, "hills")
        self.assertTrue(self.dem.isValid())

    def _contours(self, **kwargs):
        layers = bg.generate_contours(self.dem, interval=5, index_interval=25, **kwargs)
        self.addCleanup(lambda: shutil.rmtree(os.path.dirname(layers[0].source().split("|")[0]), True))
        return layers

    def test_detailed_lines_keep_more_vertices_than_the_default(self):
        thinned = _vertices(self._contours())
        detailed = _vertices(self._contours(detailed=True))
        self.assertGreater(detailed, thinned)

    def test_the_default_stays_thinned(self):
        self.assertFalse(bg.BasemapOptions().detailed_contours)
        self.assertEqual(_vertices(self._contours()), _vertices(self._contours(detailed=False)))

    def test_the_choice_is_saved_with_the_project(self):
        self.assertIn("bm_detailed_contours", field_inputs.SAVED_WIDGETS)


class DetailedContourPanelTest(ops.ApiTestCase):
    def test_the_box_is_off_and_feeds_the_options(self):
        dock = self.plugin.dock_widget
        self.assertFalse(dock.bm_detailed_contours.isChecked())
        self.assertIn("高精度", dock.bm_detailed_contours.text())
        self.assertFalse(dock._basemap_options().detailed_contours)
        dock.bm_detailed_contours.setChecked(True)
        self.assertTrue(dock._basemap_options().detailed_contours)

    def test_the_api_sets_the_box(self):
        dock = self.plugin.dock_widget
        with ops.no_dialogs():
            self.assert_ok(
                self.api.generate_basemap(
                    dem="TestDEM", fetch_roads=False, aux_interval=0, detailed_contours=True
                )
            )
        self.assertTrue(dock.bm_detailed_contours.isChecked())
        self.assertIn("detailed_contours", ops.OPERATIONS["generate_basemap"]["args"])


if __name__ == "__main__":
    unittest.main()
