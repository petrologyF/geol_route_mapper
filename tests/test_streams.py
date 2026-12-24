# -*- coding: utf-8 -*-
"""Streams for the basemap from a DEM, with NumPy only (no GRASS, no Processing)."""

import ast
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_persistence_and_picking as base  # noqa: E402  (starts QGIS)

import numpy as np  # noqa: E402
from osgeo import gdal, ogr, osr  # noqa: E402
from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer  # noqa: E402

from geol_route_mapper.core import basemap_generator as bg  # noqa: E402
from geol_route_mapper.core import streams  # noqa: E402

ORIGIN_X, ORIGIN_Y = 500000.0, 3900000.0
NODATA = -9999.0


def valley(rows=60, cols=41, side=1.0, down=0.2):
    """A V-shaped valley along the middle column, falling towards row 0 (the north edge).

    The sides are steep enough that their cells drain straight to the floor.
    """
    r, c = np.mgrid[0:rows, 0:cols]
    return side * np.abs(c - cols // 2) + down * r


def write_dem(folder, z, name="dem.tif", cell=1.0):
    path = os.path.join(folder, name)
    rows, cols = z.shape
    ds = gdal.GetDriverByName("GTiff").Create(path, cols, rows, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((ORIGIN_X, cell, 0.0, ORIGIN_Y + rows * cell, 0.0, -cell))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32654)
    ds.SetProjection(srs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(NODATA)
    band.WriteArray(np.where(np.isnan(z), NODATA, z).astype("float32"))
    ds.FlushCache()
    ds = None
    return path


def read_lines(path):
    ds = ogr.Open(path)
    layer = ds.GetLayer(0)
    lines = []
    for feature in layer:
        geometry = feature.GetGeometryRef()
        lines.append([geometry.GetPoint_2D(i) for i in range(geometry.GetPointCount())])
    ds = None
    return lines


class _Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="geol_stream_test_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def run_streams(self, z, threshold_ha=0.01, min_slope=0.0, cell=1.0):
        dem = write_dem(self.tmp, z, cell=cell)
        out = os.path.join(self.tmp, f"streams_{len(os.listdir(self.tmp))}.gpkg")
        count = streams.extract_streams(dem, out, threshold_ha=threshold_ha, min_slope=min_slope)
        lines = read_lines(out)
        self.assertEqual(count, len(lines))
        return lines


class StreamGeometryTest(_Folder):
    def test_a_v_shaped_valley_gives_one_stream_along_its_floor(self):
        z = valley()
        lines = self.run_streams(z, threshold_ha=0.01)  # 100 m2 = 100 cells
        self.assertEqual(len(lines), 1, lines)
        centre_x = ORIGIN_X + 20.5
        for x, _ in lines[0]:
            self.assertAlmostEqual(x, centre_x, delta=0.01)
        ys = [y for _, y in lines[0]]  # row 0, the outlet, is the north edge
        self.assertGreater(max(ys) - min(ys), 40.0)  # most of the valley
        self.assertAlmostEqual(max(ys), ORIGIN_Y + 59.5, delta=0.01)  # it reaches the outlet row

    def test_a_pit_on_the_valley_floor_is_filled_and_the_flow_passes_it(self):
        z = valley()
        z[28:33, 19:22] -= 4.0  # a closed hollow in the floor
        receivers, accumulation = streams.flow_accumulation(z, np.ones(z.shape, bool))
        outlet = 0 * z.shape[1] + 20
        self.assertEqual(accumulation[outlet], z.size)  # every cell drains through the outlet
        lines = self.run_streams(z, threshold_ha=0.01)
        ys = sorted(y for line in lines for _, y in line)
        self.assertAlmostEqual(ys[-1], ORIGIN_Y + 59.5, delta=0.01)
        self.assertLess(ys[0], ORIGIN_Y + 20.0)  # from upstream (south) of the pit

    def test_cells_flatter_than_the_minimum_slope_are_dropped(self):
        z = valley(down=0.5)
        gentle = valley(side=0.01, down=0.01)
        z[:30] = gentle[:30]  # gentle plain in the north
        z[30:] = valley()[30:] - valley()[30, 20] + gentle[29, 20] + 0.01
        steep_only = self.run_streams(z, threshold_ha=0.005, min_slope=2.0)
        self.assertTrue(steep_only)
        for line in steep_only:
            for _, y in line:
                self.assertLess(y, ORIGIN_Y + 30)  # rows 30.. (the steep south)
        everywhere = self.run_streams(z, threshold_ha=0.005, min_slope=0.0)
        self.assertGreater(max(y for line in everywhere for _, y in line), ORIGIN_Y + 50)

    def test_nodata_cells_get_no_stream(self):
        z = valley()
        z[25:36, 15:26] = np.nan
        lines = self.run_streams(z, threshold_ha=0.005)
        self.assertTrue(lines)
        for line in lines:
            for x, y in line:
                row = int(ORIGIN_Y + 60 - y)
                col = int(x - ORIGIN_X)
                self.assertFalse(np.isnan(z[row, col]), (row, col))

    def test_threshold_is_an_area_so_the_cell_size_does_not_change_the_network(self):
        z = valley()
        fine = self.run_streams(z, threshold_ha=0.01, cell=1.0)  # 100 cells
        coarse = self.run_streams(z * 10.0, threshold_ha=1.0, cell=10.0)  # 100 cells too
        self.assertEqual(len(fine), len(coarse))
        self.assertEqual({x for x, _ in coarse[0]}, {ORIGIN_X + 205.0})  # the middle of the floor cells

    def test_no_stream_cell_gives_an_empty_file(self):
        self.assertEqual(self.run_streams(valley(), threshold_ha=10.0), [])

    def test_a_bad_threshold_is_refused(self):
        dem = write_dem(self.tmp, valley())
        with self.assertRaisesRegex(ValueError, "閾値"):
            streams.extract_streams(dem, os.path.join(self.tmp, "s.gpkg"), threshold_ha=0.0)


class FlowRoutingTest(unittest.TestCase):
    def test_rough_terrain_with_pits_and_flats_drains_to_the_edge(self):
        rng = np.random.default_rng(3)
        z = np.round(rng.normal(0.0, 1.0, (80, 90)) + np.linspace(0, 5, 90), 0)  # many pits and flats
        valid = np.ones(z.shape, bool)
        valid[30:40, 30:45] = False
        z[~valid] = np.nan
        receivers, accumulation = streams.flow_accumulation(z, valid)
        rows, cols = z.shape
        index = np.arange(z.size)
        exits = (receivers == index) & valid.ravel()
        self.assertEqual(int(accumulation[exits].sum()), int(valid.sum()))  # nothing is lost in a pit
        moving = (receivers != index) & valid.ravel()
        dr = np.abs(receivers[moving] // cols - index[moving] // cols)
        dc = np.abs(receivers[moving] % cols - index[moving] % cols)
        self.assertTrue(((dr <= 1) & (dc <= 1)).all())  # always to a neighbour
        self.assertTrue(valid.ravel()[receivers[moving]].all())  # never into NoData
        # An exit touches the edge or NoData.
        r, c = index[exits] // cols, index[exits] % cols
        padded = np.pad(valid, 1, constant_values=False)
        touches = np.zeros(r.shape, bool)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                touches |= ~padded[r + 1 + dy, c + 1 + dx]
        self.assertTrue(touches.all())


class CoreRuleTest(unittest.TestCase):
    def test_the_stream_module_uses_numpy_gdal_and_the_standard_library_only(self):
        tree = ast.parse(open(streams.__file__, encoding="utf-8").read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or "").split(".")[0])
        self.assertTrue(names <= {"heapq", "math", "os", "numpy", "osgeo", ""}, names)


class StreamBasemapTest(_Folder):
    def setUp(self):
        super().setUp()
        project = QgsProject.instance()
        project.clear()
        self.dem = QgsRasterLayer(write_dem(self.tmp, valley(rows=120, cols=81)), "valley")
        self.assertTrue(self.dem.isValid())

    def names(self):
        group = QgsProject.instance().layerTreeRoot().findGroup("Basemap")
        return [n.layer().name() for n in group.findLayers()]

    def test_streams_are_off_by_default(self):
        options = bg.BasemapOptions(fetch_roads=False)
        self.assertFalse(options.streams)
        self.assertEqual((options.stream_threshold, options.stream_min_slope), (5.0, 2.0))
        bg.generate_basemap(self.dem, options, os.path.join(self.tmp, "out"))
        self.assertNotIn("Streams", self.names())

    def test_streams_go_between_roads_and_contours_with_a_thin_blue_grey_line(self):
        roads_layer = QgsVectorLayer("LineString?crs=EPSG:32654&field=id:integer", "Roads_OSM", "memory")
        options = bg.BasemapOptions(streams=True, stream_threshold=0.05, stream_min_slope=0.0)
        with patch.object(bg, "fetch_osm_roads", return_value=roads_layer):
            result = bg.generate_basemap(self.dem, options, os.path.join(self.tmp, "out"))
        names = self.names()
        self.assertEqual(names[:2], ["Roads_OSM", "Streams"])
        self.assertTrue(names[2].startswith("Contours"))
        self.assertFalse(result.streams_missing)
        layer = QgsProject.instance().mapLayersByName("Streams")[0]
        self.assertGreater(layer.featureCount(), 0)
        self.assertIn(os.path.join(self.tmp, "out"), layer.source())  # saved with the basemap
        symbol = layer.renderer().symbol()
        self.assertEqual((symbol.color().name(), symbol.width()), (bg.STREAM_COLOUR.lower(), bg.STREAM_WIDTH))
        self.assertIn("geol_streams_", bg.SCRATCH_PREFIXES)

    def test_no_stream_found_is_reported_and_no_layer_is_added(self):
        options = bg.BasemapOptions(fetch_roads=False, streams=True, stream_threshold=1000.0)
        result = bg.generate_basemap(self.dem, options, os.path.join(self.tmp, "out"))
        self.assertTrue(result.streams_missing)
        self.assertNotIn("Streams", self.names())


class StreamPanelTest(unittest.TestCase):
    setUp = base.TestPersistenceAndPicking.setUp
    _dock = base.TestPersistenceAndPicking._dock

    def test_panel_defaults_saving_and_options(self):
        from geol_route_mapper.ui.field_inputs import SAVED_WIDGETS

        _, dock = self._dock()
        self.assertFalse(dock.bm_extract_streams.isChecked())
        self.assertEqual(dock.bm_stream_threshold.value(), 5.0)
        self.assertEqual(dock.bm_stream_min_slope.value(), 2.0)
        self.assertFalse(dock.bm_stream_threshold.isEnabled())
        for name in ("bm_extract_streams", "bm_stream_threshold", "bm_stream_min_slope"):
            self.assertIn(name, SAVED_WIDGETS)
        dock.bm_extract_streams.setChecked(True)
        self.assertTrue(dock.bm_stream_min_slope.isEnabled())
        dock.bm_stream_threshold.setValue(12.5)
        dock.bm_stream_min_slope.setValue(3.0)
        options = dock._basemap_options()
        self.assertEqual(
            (options.streams, options.stream_threshold, options.stream_min_slope), (True, 12.5, 3.0)
        )


if __name__ == "__main__":
    unittest.main()
