# -*- coding: utf-8 -*-
"""DEM selection (T-049), review record (T-050) and line colours (T-051)."""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from osgeo import gdal  # noqa: E402
from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer  # noqa: E402

from geol_route_mapper.core import basemap_generator  # noqa: E402


class TestReviewAndDem(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp

    def _raster(self, name, kind=gdal.GDT_Byte, bands=1):
        path = os.path.join(self.tmp, f"{name}.tif")
        ds = gdal.GetDriverByName("GTiff").Create(path, 10, 10, bands, kind)
        ds.SetGeoTransform((-44000, 10, 0, 28500, 0, -10))
        ds = None
        return QgsRasterLayer(path, name)

    def test_only_dems_are_offered(self):
        from geol_route_mapper.ui import main_dock

        early = self._raster("hillshade", gdal.GDT_Float32)
        QgsProject.instance().addMapLayer(early)
        dock = main_dock.GeolRouteMapperDockWidget(MagicMock())
        late = [self._raster("shade"), self._raster("photo", bands=3)]
        QgsProject.instance().addMapLayers(late)
        combo = dock.dem_combo
        self.assertEqual([combo.layer(i).name() for i in range(combo.count())], ["dem6676"])
        self.assertIs(dock.st_dem_combo, dock.bm_dem_combo)

    def test_contours_use_pale_greys_never_black(self):
        layer = QgsVectorLayer("LineString?crs=EPSG:6676&field=ELEV:double", "c", "memory")
        colours = set()
        for role in ("index", "main"):
            basemap_generator.style_contour_layer(layer, role)
            colours.add(layer.renderer().symbol().color().name())
        self.assertEqual(colours, {"#666666", "#999999"})


if __name__ == "__main__":
    unittest.main()
