# -*- coding: utf-8 -*-
"""Roads drawn by class, after the GSI Maps (地理院地図) road style: trails thin and dashed."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_persistence_and_picking as base  # noqa: E402,F401  (starts QGIS)

from osgeo import gdal, ogr, osr  # noqa: E402
from qgis.core import (  # noqa: E402
    QgsCoordinateReferenceSystem,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
    QgsRenderContext,
    QgsVectorLayer,
)

from geol_route_mapper.core import roads  # noqa: E402


def _layer(fields, rows):
    """Line layer with ``fields`` (``name:type``) and one feature per row of attributes."""
    uri = "LineString?crs=EPSG:6676" + "".join(f"&field={f}" for f in fields)
    layer = QgsVectorLayer(uri, "Roads_test", "memory")
    features = []
    for row in rows:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(0, 0), QgsPointXY(10, 10)]))
        feature.setAttributes(list(row))
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    return layer


def _symbols(layer):
    """Symbols the layer's renderer draws for each feature, in feature order."""
    renderer = layer.renderer().clone()
    context = QgsRenderContext()
    context.expressionContext().appendScopes(
        QgsExpressionContextUtils.globalProjectLayerScopes(layer)
    )
    renderer.startRender(context, layer.fields())
    try:
        found = []
        for feature in layer.getFeatures():
            context.expressionContext().setFeature(feature)
            # copies: the renderer owns its symbols and is gone after this call
            found.append([s.clone() for s in renderer.symbolsForFeature(feature, context)])
        return found
    finally:
        renderer.stopRender(context)


def _line(symbols):
    """The single line symbol layer drawn for one feature."""
    assert len(symbols) == 1, symbols
    symbol = symbols[0]
    assert symbol.symbolLayerCount() == 1
    return symbol.symbolLayer(0)


class GsiRoadClassTest(unittest.TestCase):
    def setUp(self):
        # trail, narrow road, 5.5-13 m road, 19.5 m+ road, tunnel, road edge (ZL17), unknown
        self.layer = _layer(
            ["ft_code:integer", "rnk_width:integer"],
            [(2721, 0), (2701, 0), (2701, 2), (2701, 4), (2704, 1), (2201, None), (9999, None)],
        )
        roads.style_roads(self.layer)
        self.drawn = _symbols(self.layer)

    def test_each_class_is_a_rule_that_can_be_restyled(self):
        renderer = self.layer.renderer()
        self.assertEqual(renderer.type(), "RuleRenderer")
        labels = [rule.label() for rule in renderer.rootRule().children()]
        self.assertGreaterEqual(len(labels), 5)
        self.assertEqual(len(labels), len(set(labels)))

    def test_trail_is_thinner_and_dashed(self):
        trail, narrow, wide = (_line(self.drawn[i]) for i in (0, 1, 2))
        self.assertLess(trail.width(), narrow.width())
        self.assertLess(narrow.width(), wide.width())
        self.assertTrue(trail.useCustomDashPattern())
        self.assertFalse(narrow.useCustomDashPattern())
        self.assertFalse(wide.useCustomDashPattern())

    def test_widths_follow_the_gsi_style(self):
        # GSI std.json ZL15 stops in CSS px (1 px = 25.4 / 96 mm)
        px = 25.4 / 96
        for index, width_px in ((0, 1), (1, 1.5), (2, 3), (3, 9), (4, 0.5)):
            self.assertAlmostEqual(_line(self.drawn[index]).width(), width_px * px, places=3)

    def test_tunnel_is_dashed(self):
        self.assertTrue(_line(self.drawn[4]).useCustomDashPattern())

    def test_road_edges_are_hidden_but_kept_as_a_rule(self):
        self.assertEqual(self.drawn[5], [])
        inactive = [r for r in self.layer.renderer().rootRule().children() if not r.active()]
        self.assertEqual(len(inactive), 1)

    def test_unknown_code_falls_back_to_the_single_grey_line(self):
        line = _line(self.drawn[6])
        self.assertEqual((line.color().name(), round(line.width(), 2)), ("#555555", 0.35))
        self.assertFalse(line.useCustomDashPattern())

    def test_colours_stay_grey(self):
        for symbols in self.drawn:
            for symbol in symbols:
                self.assertEqual(symbol.color().name(), "#555555")
        self.assertEqual(self.layer.opacity(), 1.0)


class OsmRoadClassTest(unittest.TestCase):
    def setUp(self):
        values = ["path", "footway", "steps", "bridleway", "track", "residential",
                  "primary", "motorway", "construction", None]
        self.layer = _layer(["highway:string"], [(v,) for v in values])
        roads.style_roads(self.layer)
        self.drawn = _symbols(self.layer)  # keeps the symbols of the lines alive
        self.lines = {value: _line(symbols) for value, symbols in zip(values, self.drawn)}

    def test_trails_are_thin_and_dashed(self):
        for value in ("path", "footway", "steps", "bridleway"):
            line = self.lines[value]
            self.assertTrue(line.useCustomDashPattern(), value)
            self.assertLess(line.width(), self.lines["residential"].width(), value)

    def test_car_roads_get_wider_by_class(self):
        self.assertFalse(self.lines["residential"].useCustomDashPattern())
        self.assertLessEqual(self.lines["track"].width(), self.lines["residential"].width())
        self.assertLess(self.lines["residential"].width(), self.lines["primary"].width())
        self.assertLessEqual(self.lines["primary"].width(), self.lines["motorway"].width())

    def test_unknown_or_missing_highway_falls_back(self):
        for value in ("construction", None):
            line = self.lines[value]
            self.assertEqual(round(line.width(), 2), 0.35, value)
            self.assertFalse(line.useCustomDashPattern(), value)


class LocalRoadTest(unittest.TestCase):
    def test_a_file_without_class_fields_keeps_one_line(self):
        layer = _layer(["name:string"], [("a",)])
        roads.style_roads(layer)
        self.assertEqual(layer.renderer().type(), "singleSymbol")
        line = layer.renderer().symbol().symbolLayer(0)
        self.assertEqual(round(line.width(), 2), 0.35)


class GsiTileFieldsTest(unittest.TestCase):
    """``fetch_gsi_roads`` keeps the width rank next to the feature code."""

    def test_rank_width_is_kept(self):
        tmp = tempfile.mkdtemp(prefix="geol_mvt_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        lon, lat = 138.0105, 36.2505
        x, y = roads.tile_range(lon, lat, lon, lat)[0]
        source = os.path.join(tmp, "road.geojson")
        driver = ogr.GetDriverByName("GeoJSON")
        dataset = driver.CreateDataSource(source)
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4326)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        road = dataset.CreateLayer("road", srs, ogr.wkbLineString)
        road.CreateField(ogr.FieldDefn("ftCode", ogr.OFTInteger))
        road.CreateField(ogr.FieldDefn("rnkWidth", ogr.OFTInteger))
        feature = ogr.Feature(road.GetLayerDefn())
        feature.SetField("ftCode", 2701)
        feature.SetField("rnkWidth", 2)
        feature.SetGeometry(ogr.CreateGeometryFromWkt(
            f"LINESTRING ({lon - 0.001} {lat}, {lon + 0.001} {lat})"
        ))
        road.CreateFeature(feature)
        feature = road = dataset = None
        tiles = os.path.join(tmp, "tiles")
        gdal.VectorTranslate(
            tiles, source, format="MVT",
            datasetCreationOptions=["MINZOOM=16", "MAXZOOM=16", "COMPRESS=NO"],
        )
        with open(os.path.join(tiles, "16", str(x), f"{y}.pbf"), "rb") as handle:
            data = handle.read()

        def download(url, timeout):
            return data if url.endswith(f"/16/{x}/{y}.pbf") else None

        layer = roads.fetch_gsi_roads(
            QgsRectangle(lon - 0.0005, lat - 0.0005, lon + 0.0005, lat + 0.0005),
            QgsCoordinateReferenceSystem("EPSG:4326"),
            download=download,
        )
        rows = [(f["ft_code"], f["rnk_width"]) for f in layer.getFeatures()]
        self.assertEqual(rows, [(2701, 2)])


if __name__ == "__main__":
    unittest.main()
