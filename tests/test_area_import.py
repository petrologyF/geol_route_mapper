# -*- coding: utf-8 -*-
"""Survey areas read back from a file or a map layer."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_survey_areas import _AreaCase  # noqa: E402  (starts QGIS)

from qgis.core import (  # noqa: E402
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)

from geol_route_mapper.core import areas  # noqa: E402
from geol_route_mapper.core.utils import make_field  # noqa: E402
from geol_route_mapper.ui import area_library  # noqa: E402

# Inside the test DEM (X -44000..-43000, Y 27500..28500, EPSG:6676):
# two squares, the first with a hole.
HOLED_TWO_PARTS = (
    "MultiPolygon(((-43900 27600, -43500 27600, -43500 28000, -43900 28000, -43900 27600),"
    "(-43800 27700, -43600 27700, -43600 27900, -43800 27900, -43800 27700)),"
    "((-43400 28100, -43100 28100, -43100 28400, -43400 28400, -43400 28100)))"
)
SQUARE = "Polygon((-43900 27600, -43100 27600, -43100 28400, -43900 28400, -43900 27600))"
# Crosses itself at (-43500 28000): two triangles of 160000 m2 once repaired.
BOWTIE = "Polygon((-43900 27600, -43100 28400, -43100 27600, -43900 28400, -43900 27600))"
# Every vertex on one line: no area is left to repair.
FLAT = "Polygon((-43900 27600, -43500 27600, -43100 27600, -43900 27600))"
# A square (600 x 800 m) whose outline runs out to (-43100 28000) and back
# along the same line: a whisker.
SPIKED = (
    "Polygon((-43900 27600, -43300 27600, -43300 28000, -43100 28000,"
    " -43300 28000, -43300 28400, -43900 28400, -43900 27600))"
)
# Two parts that overlap between X -43500 and -43300: 640000 m2 once joined.
OVERLAPPING = (
    "MultiPolygon(((-43900 27600, -43300 27600, -43300 28400, -43900 28400, -43900 27600)),"
    "((-43500 27600, -43100 27600, -43100 28400, -43500 28400, -43500 27600)))"
)


def _polygons(rows, crs="EPSG:6676", name_field=True, layer_name="areas_in"):
    layer = QgsVectorLayer("MultiPolygon", layer_name, "memory")
    layer.setCrs(QgsCoordinateReferenceSystem(crs) if isinstance(crs, str) else crs)
    if name_field:
        layer.dataProvider().addAttributes([make_field("name", "string")])
        layer.updateFields()
    features = []
    for name, wkt in rows:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromWkt(wkt))
        if name_field:
            feature["name"] = name
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    return layer


class TestAreasFromLayer(_AreaCase):
    def test_each_polygon_becomes_one_area_named_by_its_name_column(self):
        layer = _polygons([("north", SQUARE), ("", HOLED_TWO_PARTS)])
        found = areas.areas_from_layer(layer)
        self.assertEqual([entry[0] for entry in found], ["north", "areas_in_2"])
        name, extent, authid, wkt = found[1]
        self.assertEqual(authid, "EPSG:6676")
        self.assertEqual(extent, (-43900.0, 27600.0, -43100.0, 28400.0))
        # The hole and the second part are kept: 400*400 - 200*200 + 300*300.
        self.assertAlmostEqual(QgsGeometry.fromWkt(wkt).area(), 210000.0)

    def test_without_a_name_column_the_layer_name_is_used(self):
        layer = _polygons([(None, SQUARE)], name_field=False, layer_name="camp")
        self.assertEqual(areas.areas_from_layer(layer)[0][0], "camp_1")

    def test_a_name_that_reads_as_false_is_still_used(self):
        layer = _polygons([("0", SQUARE), ("  ", SQUARE), (None, SQUARE)])
        names = [entry[0] for entry in areas.areas_from_layer(layer)]
        self.assertEqual(names, ["0", "areas_in_2", "areas_in_3"])

    def test_a_number_in_the_name_column_is_used_even_when_it_is_zero(self):
        for kind, value, expected in (("integer", 0, "0"), ("double", 0.0, "0.0")):
            layer = QgsVectorLayer(f"Polygon?crs=EPSG:6676&field=name:{kind}", "nums", "memory")
            features = []
            for name in (value, None):
                feature = QgsFeature(layer.fields())
                feature.setGeometry(QgsGeometry.fromWkt(SQUARE))
                feature["name"] = name
                features.append(feature)
            layer.dataProvider().addFeatures(features)
            names = [entry[0] for entry in areas.areas_from_layer(layer)]
            self.assertEqual(names, [expected, "nums_2"], kind)

    def test_a_broken_outline_is_repaired_and_one_that_cannot_be_is_left_out(self):
        layer = _polygons([("ok", SQUARE), ("bow", BOWTIE), ("flat", FLAT)])
        found = areas.areas_from_layer(layer)
        self.assertEqual([entry[0] for entry in found], ["ok", "bow"])
        first = next(layer.getFeatures()).geometry()
        self.assertEqual(found[0][3], first.asWkt())  # a valid polygon is kept as it is
        repaired = QgsGeometry.fromWkt(found[1][3])
        self.assertTrue(repaired.isGeosValid())
        self.assertAlmostEqual(repaired.area(), 320000.0)
        self.assertEqual(found[1][1], (-43900.0, 27600.0, -43100.0, 28400.0))
        notices = areas.take_notices()
        self.assertEqual(len(notices), 1)
        self.assertIn("1 件は直して", notices[0])
        self.assertIn("1 件は直せない", notices[0])

    def _repaired_from_a_collection(self, wkt):
        """The area found for ``wkt``, after checking that makeValid gives a collection."""
        layer = _polygons([("ok", SQUARE), ("broken", wkt)])
        broken = list(layer.getFeatures())[1].geometry()
        self.assertFalse(broken.isGeosValid())
        self.assertEqual(
            QgsWkbTypes.flatType(broken.makeValid().wkbType()), QgsWkbTypes.GeometryCollection
        )
        found = areas.areas_from_layer(layer)
        self.assertEqual([entry[0] for entry in found], ["ok", "broken"])
        notices = areas.take_notices()
        self.assertEqual(len(notices), 1)
        self.assertIn("1 件は直して", notices[0])
        self.assertNotIn("直せない", notices[0])
        kept = QgsGeometry.fromWkt(found[1][3])
        self.assertEqual(kept.type(), QgsWkbTypes.PolygonGeometry)
        self.assertTrue(kept.isGeosValid())
        return found[1], kept

    def test_a_whisker_on_the_outline_is_cut_off_and_the_polygon_kept(self):
        entry, kept = self._repaired_from_a_collection(SPIKED)
        self.assertAlmostEqual(kept.area(), 480000.0)
        self.assertEqual(entry[1], (-43900.0, 27600.0, -43300.0, 28400.0))

    def test_overlapping_parts_are_kept_as_one_polygon(self):
        entry, kept = self._repaired_from_a_collection(OVERLAPPING)
        self.assertAlmostEqual(kept.area(), 640000.0)
        self.assertEqual(entry[1], (-43900.0, 27600.0, -43100.0, 28400.0))

    def test_valid_polygons_give_no_notice(self):
        areas.areas_from_layer(_polygons([("ok", SQUARE), ("holed", HOLED_TWO_PARTS)]))
        self.assertEqual(areas.take_notices(), [])

    def test_a_layer_of_outlines_that_cannot_be_repaired_is_refused(self):
        with self.assertRaises(RuntimeError) as raised:
            areas.areas_from_layer(_polygons([("flat", FLAT)]))
        self.assertIn("直せない", str(raised.exception))

    def test_a_crs_without_an_epsg_code_is_refused_with_a_reason(self):
        crs = QgsCoordinateReferenceSystem.fromProj(
            "+proj=tmerc +lat_0=36 +lon_0=139.9 +k=0.9999 +x_0=0 +y_0=0 +ellps=GRS80 +units=m"
        )
        self.assertTrue(crs.isValid())
        self.assertEqual(crs.authid(), "")
        with self.assertRaises(RuntimeError) as raised:
            areas.areas_from_layer(_polygons([("x", SQUARE)], crs=crs))
        self.assertIn("EPSG", str(raised.exception))

    def test_lines_are_refused(self):
        layer = QgsVectorLayer("LineString", "lines", "memory")
        layer.setCrs(QgsCoordinateReferenceSystem("EPSG:6676"))
        with self.assertRaises(RuntimeError):
            areas.areas_from_layer(layer)


class TestImportAreas(_AreaCase):
    def test_an_exported_file_comes_back_as_the_same_area(self):
        dock = self.dock
        dock.add_area(
            "north", (QgsRectangle(1, 2, 3, 4), "EPSG:6676"), shared=False,
            polygon=QgsGeometry.fromWkt(HOLED_TWO_PARTS),
        )
        path = os.path.join(self.folder, "north.gpkg")
        with patch.object(area_library.QFileDialog, "getSaveFileName", return_value=(path, "")):
            dock._on_export_area()
        areas.remove_area("north")
        dock._reload_areas()
        answers = [(area_library.IMPORT_SOURCES[0], True), (area_library.SCOPES[1], True)]
        with patch.object(area_library.QFileDialog, "getOpenFileName", return_value=(path, "")), \
                patch.object(area_library.QInputDialog, "getItem", side_effect=answers):
            dock._on_import_area()
        self.assertEqual(self._names(shared=True), ["north"])
        self.assertEqual(dock.area_combo.currentText(), "north（共有）")
        extent, polygon = dock._survey_area()
        self.assertEqual(extent[1], "EPSG:6676")
        self.assertAlmostEqual(QgsGeometry.fromWkt(polygon[0]).area(), 210000.0)
        self.assertIsNotNone(dock.bm_range.polygon)  # applied like a registered area

    def test_a_geopackage_with_several_layers_asks_which_one(self):
        from geol_route_mapper.core.persistence import write_layers

        path = os.path.join(self.folder, "two.gpkg")
        write_layers([_polygons([("a", SQUARE)], layer_name="first"),
                      _polygons([("b", SQUARE)], layer_name="second")], path)
        answers = [(area_library.IMPORT_SOURCES[0], True), ("second", True),
                   (area_library.SCOPES[0], True)]
        with patch.object(area_library.QFileDialog, "getOpenFileName", return_value=(path, "")), \
                patch.object(area_library.QInputDialog, "getItem", side_effect=answers):
            self.dock._on_import_area()
        self.assertEqual(self._names(), ["b"])

    def test_a_map_layer_can_be_chosen(self):
        layer = _polygons([("a", SQUARE), ("b", HOLED_TWO_PARTS)], layer_name="drawn")
        QgsProject.instance().addMapLayer(layer)
        answers = [(area_library.IMPORT_SOURCES[1], True), ("drawn", True),
                   (area_library.SCOPES[0], True)]
        with patch.object(area_library.QInputDialog, "getItem", side_effect=answers):
            self.dock._on_import_area()
        self.assertEqual(self._names(), ["a", "b"])
        self.assertEqual(self.dock.area_combo.currentText(), "b")

    def test_the_range_guide_layer_is_not_offered(self):
        self.dock.add_area("north", (QgsRectangle(-43900, 27600, -43100, 28400), "EPSG:6676"),
                           shared=False)  # the outline goes to the "Target range" guide
        QgsProject.instance().addMapLayer(_polygons([("a", SQUARE)], layer_name="drawn"))
        offered = {}

        def answer(parent, title, label, items, *args):
            offered[label] = list(items)
            return items[0], True

        with patch.object(area_library.QInputDialog, "getItem", side_effect=answer):
            self.dock._pick_import_layer()
        self.assertEqual(offered["取り込むレイヤ:"], ["drawn"])

    def test_the_same_name_asks_each_time(self):
        for name in ("a", "b", "c"):
            self.dock.add_area(name, (QgsRectangle(1, 2, 3, 4), "EPSG:6676"), shared=False)
        layer = _polygons([("a", SQUARE), ("b", SQUARE), ("c", SQUARE)])
        answers = [
            (area_library.SCOPES[0], True),
            (area_library.CONFLICT_CHOICES[0], True),  # rename a -> a_2
            (area_library.CONFLICT_CHOICES[1], True),  # overwrite b
            (area_library.CONFLICT_CHOICES[2], True),  # keep c as it was
        ]
        with patch.object(area_library.QInputDialog, "getItem", side_effect=answers):
            self.dock._import_areas(layer)
        stored = {entry[0]: entry[2] for entry in areas.list_areas()}
        self.assertEqual(sorted(stored), ["a", "a_2", "b", "c"])
        self.assertEqual(stored["a"], [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(stored["b"], [-43900.0, 27600.0, -43100.0, 28400.0])
        self.assertEqual(stored["c"], [1.0, 2.0, 3.0, 4.0])

    def test_a_refused_layer_tells_why_and_saves_nothing(self):
        crs = QgsCoordinateReferenceSystem.fromProj(
            "+proj=tmerc +lat_0=36 +lon_0=139.9 +k=0.9999 +x_0=0 +y_0=0 +ellps=GRS80 +units=m"
        )
        bar = self.dock.iface.messageBar.return_value
        bar.reset_mock()
        with patch.object(area_library.QInputDialog, "getItem") as dialog:
            self.dock._import_areas(_polygons([("x", SQUARE)], crs=crs))
        dialog.assert_not_called()
        self.assertIn("EPSG", bar.pushMessage.call_args[0][1])
        self.assertEqual(areas.list_areas(), [])

    def test_repaired_and_left_out_outlines_are_told_once(self):
        layer = _polygons([("bow", BOWTIE), ("flat", FLAT)])
        told = []
        with patch.object(area_library.QInputDialog, "getItem",
                          return_value=(area_library.SCOPES[0], True)), \
                patch.object(area_library, "notify_user", lambda *a, **k: told.append(a[2])):
            self.dock._import_areas(layer)
        self.assertEqual(self._names(), ["bow"])
        self.assertEqual(len([m for m in told if "直して" in m]), 1)

    def test_cancel_saves_nothing(self):
        layer = _polygons([("a", SQUARE)])
        with patch.object(area_library.QInputDialog, "getItem", return_value=("", False)):
            self.dock._import_areas(layer)
        self.assertEqual(areas.list_areas(), [])

    def test_the_header_has_an_import_button(self):
        from qgis.PyQt.QtWidgets import QPushButton

        texts = [b.text() for b in self.dock.widget().findChildren(QPushButton)]
        self.assertIn("取込", texts)


if __name__ == "__main__":
    unittest.main()
