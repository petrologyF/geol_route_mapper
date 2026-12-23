# -*- coding: utf-8 -*-
"""Stored approximate statistics must not limit the contour levels."""

import os
import shutil
import tempfile
import unittest

from osgeo import gdal
from qgis.core import QgsRasterLayer

try:
    from test_structure_modeler import _create_v_valley_dem
except ImportError:
    from tests.test_structure_modeler import _create_v_valley_dem

from geol_route_mapper.core.basemap_generator import generate_contours


class TestContourRange(unittest.TestCase):
    def test_narrow_stored_statistics_do_not_drop_contours(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "dem.tif")
        _create_v_valley_dem(path)
        dataset = gdal.Open(path, gdal.GA_Update)
        band = dataset.GetRasterBand(1)
        low, high = band.ComputeRasterMinMax(False)
        middle = (low + high) / 2.0
        band.SetMetadata(
            {
                "STATISTICS_MINIMUM": str(middle - 1.0),
                "STATISTICS_MAXIMUM": str(middle + 1.0),
                "STATISTICS_APPROXIMATE": "YES",
            }
        )
        dataset = band = None

        interval = (high - low) / 10.0
        layers = generate_contours(QgsRasterLayer(path, "dem"), interval=interval)
        levels = [feature["ELEV"] for layer in layers for feature in layer.getFeatures()]
        self.assertLess(min(levels), low + 2 * interval)
        self.assertGreater(max(levels), high - 2 * interval)


if __name__ == "__main__":
    unittest.main()
