# -*- coding: utf-8 -*-
"""Which unit crops out where, and the polygons made from it (synthetic surfaces)."""

import os
import sys
import unittest

import numpy as np
from osgeo import osr
from qgis.core import (
    QgsExpression,
    QgsExpressionContext,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsSymbolLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_asset_features  # noqa: E402,F401  (starts QGIS, sets sys.path)

from geol_route_mapper.core import geol_polygons, outcrop_points, stratigraphy, surface_cutting  # noqa: E402

N = 80
X, Y = np.meshgrid(np.arange(N) * 10.0 + 5.0, 800.0 - (np.arange(N) * 10.0 + 5.0))
VALLEY = 300.0 + 0.6 * np.abs(X - 400.0) + 0.1 * Y  # a V-shaped valley draining south
GT = (0.0, 10.0, 0.0, 800.0, 0.0, -10.0)


def _wkt():
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(6676)
    return srs.ExportToWkt()


def _plane(z0, gx=0.0, gy=0.0):
    return lambda x, y: z0 + gx * (np.asarray(x) - 400.0) + gy * (np.asarray(y) - 400.0)


def _strat(labels, contacts):
    return stratigraphy.normalise({
        "units": [{"label": label, "order": i} for i, label in enumerate(labels)],
        "contacts": [
            {"label": name, "relation": relation, "priority": priority, "units": units}
            for name, relation, priority, units in contacts
        ],
    })


def _rows(strat, xs=(200.0, 600.0)):
    """One boundary point and one reading per contact on each side of the map."""
    rows = []
    for contact in strat["contacts"]:
        for x in xs:
            rows.append([x, 400.0, 350.0, 0.0, 10.0, "boundary", contact["label"]])
            for unit in contact["units"]:
                rows.append([x, 400.0, 350.0, 0.0, 10.0, "attitude", unit])
    return rows


def _compose(strat, surfaces, terrain=VALLEY, rows=None):
    """``compose`` with given surfaces; a surface may depend on the block (mean x of the rows)."""
    def fit(label, used, labels):
        surface = surfaces[label]
        if isinstance(surface, tuple):  # (west block, east block)
            return surface[0] if np.mean([r[0] for r in used]) < 400.0 else surface[1]
        return surface

    return surface_cutting.compose(terrain, X, Y, rows or _rows(strat), strat, fit)


class TestUnitGrid(unittest.TestCase):
    def test_one_conformable_contact(self):
        strat = _strat("AB", [("A/B", "conformable", 0, ["A", "B"])])
        contact = _plane(420.0, gx=0.2)
        grid = _compose(strat, {"A/B": contact})["unit_grid"]
        np.testing.assert_array_equal(grid, np.where(VALLEY >= contact(X, Y), 0, 1))

    def test_three_contacts_keep_their_order_across_a_valley(self):
        strat = _strat("ABCD", [
            ("A/B", "conformable", 0, ["A", "B"]), ("B/C", "conformable", 0, ["B", "C"]),
            ("C/D", "conformable", 0, ["C", "D"]),
        ])
        planes = {"A/B": _plane(480.0, gy=0.1), "B/C": _plane(420.0, gy=0.1), "C/D": _plane(360.0, gy=0.1)}
        result = _compose(strat, planes)
        expected = sum((VALLEY < planes[name](X, Y)).astype(int) for name in planes)
        np.testing.assert_array_equal(result["unit_grid"], expected)
        self.assertAlmostEqual(sum(u["share"] for u in result["unit_legend"]), 1.0, places=3)
        self.assertEqual([u["label"] for u in result["unit_legend"]], list("ABCD"))

    def test_an_unconformity_covers_the_tilted_beds(self):
        strat = _strat("CPQ", [("U", "unconformable", 1, ["C", "P"]), ("P/Q", "conformable", 0, ["P", "Q"])])
        cover, bed = _plane(450.0), _plane(420.0, gx=0.5)
        grid = _compose(strat, {"U": cover, "P/Q": bed})["unit_grid"]
        expected = np.where(VALLEY >= cover(X, Y), 0, np.where(VALLEY >= bed(X, Y), 1, 2))
        np.testing.assert_array_equal(grid, expected)
        self.assertTrue((VALLEY[bed(X, Y) > cover(X, Y)] >= 0).any())  # the bed does reach above the cover

    def test_two_unconformities_are_read_from_the_latest(self):
        strat = _strat("CPQ", [("U2", "unconformable", 2, ["C", "P"]), ("U1", "unconformable", 1, ["P", "Q"])])
        young, old = _plane(470.0), _plane(400.0, gx=0.1)
        grid = _compose(strat, {"U2": young, "U1": old})["unit_grid"]
        expected = np.where(VALLEY >= young(X, Y), 0, np.where(VALLEY >= old(X, Y), 1, 2))
        np.testing.assert_array_equal(grid, expected)

    def test_a_fault_offsets_the_contact_between_its_blocks(self):
        strat = _strat("AB", [("A/B", "conformable", 0, ["A", "B"]), ("F1", "fault", 1, [])])
        # a steep fault: the plane is far above the ground west of x = 400 and far below it east
        fault = _plane(400.0, gx=-20.0)
        blocks = (_plane(400.0), _plane(470.0))
        rows = _rows(strat) + [[x, 400.0, 350.0, 0.0, 80.0, "attitude", "F1"] for x in (200.0, 600.0)]
        grid = _compose(strat, {"A/B": blocks, "F1": fault}, rows=rows)["unit_grid"]
        above = VALLEY >= fault(X, Y)
        level = np.where(above, 470.0, 400.0)
        # the block of a row is decided by its own height against the fault surface
        west_is_below = 350.0 < fault(200.0, 400.0)
        self.assertTrue(west_is_below)
        np.testing.assert_array_equal(grid, np.where(VALLEY >= level, 0, 1))

    def test_fold_unconformity_and_fault_together(self):
        strat = _strat("CPQ", [
            ("U", "unconformable", 2, ["C", "P"]), ("P/Q", "conformable", 0, ["P", "Q"]),
            ("F1", "fault", 3, []),
        ])
        fault = _plane(400.0, gx=-20.0)
        cover = _plane(480.0)

        def fold(x, y):
            return 400.0 + 60.0 * np.cos(np.asarray(x) / 90.0)

        rows = _rows(strat) + [[x, 400.0, 350.0, 0.0, 80.0, "attitude", "F1"] for x in (200.0, 600.0)]
        result = _compose(strat, {"U": cover, "P/Q": fold, "F1": fault}, rows=rows)
        expected = np.where(VALLEY >= cover(X, Y), 0, np.where(VALLEY >= fold(X, Y), 1, 2))
        np.testing.assert_array_equal(result["unit_grid"], expected)

    def test_no_data_ground_has_no_unit(self):
        strat = _strat("AB", [("A/B", "conformable", 0, ["A", "B"])])
        terrain = VALLEY.copy()
        terrain[10:20, 10:20] = np.nan
        grid = _compose(strat, {"A/B": _plane(420.0)}, terrain=terrain)["unit_grid"]
        self.assertTrue((grid[10:20, 10:20] == -1).all())
        self.assertEqual(int((grid == -1).sum()), 100)

    def test_a_missing_contact_leaves_the_lower_units_unknown(self):
        strat = _strat("ABC", [("A/B", "conformable", 0, ["A", "B"]), ("B/C", "conformable", 0, ["B", "C"])])
        rows = [r for r in _rows(strat) if r[6] != "B/C"]
        result = _compose(strat, {"A/B": _plane(420.0)}, rows=rows)
        np.testing.assert_array_equal(result["unit_grid"], np.where(VALLEY >= 420.0, 0, -1))
        self.assertTrue(any("地層ポリゴン" in text for text in result["warnings"]))


class TestUnitPolygons(unittest.TestCase):
    def _polygons(self, grid, min_area=0.0):
        return geol_polygons.polygonize_units(grid.astype(np.int16), GT, _wkt(), min_area)

    def test_polygons_cover_the_grid_without_gaps_or_overlaps(self):
        strat = _strat("ABC", [("A/B", "conformable", 0, ["A", "B"]), ("B/C", "conformable", 0, ["B", "C"])])
        terrain = VALLEY.copy()
        terrain[:5, :5] = np.nan
        grid = _compose(strat, {"A/B": _plane(460.0, gy=0.1), "B/C": _plane(380.0)}, terrain=terrain)["unit_grid"]
        found = self._polygons(grid)
        total = sum(g.area() for _, g in found)
        self.assertAlmostEqual(total, (grid != -1).sum() * 100.0, delta=1e-6)
        for i, (_, first) in enumerate(found):
            for _, second in found[i + 1:]:
                self.assertLess(first.intersection(second).area(), 1e-6)

    def test_a_tiny_island_is_merged_into_its_neighbour(self):
        grid = np.zeros((20, 20), dtype=np.int16)
        grid[5, 5] = 1
        self.assertEqual(len(self._polygons(grid)), 2)
        self.assertEqual([order for order, _ in self._polygons(grid, 500.0)], [0])

    def test_a_small_hole_without_data_is_not_filled(self):
        grid = np.zeros((20, 20), dtype=np.int16)
        grid[5, 5] = -1
        found = self._polygons(grid, 500.0)
        self.assertEqual([order for order, _ in found], [0])
        self.assertAlmostEqual(found[0][1].area(), 399 * 100.0)

    def test_layer_attributes_and_style(self):
        grid = np.zeros((20, 20), dtype=np.int16)
        grid[:, 10:] = 1
        legend = [
            {"id": 0, "label": "A", "colour": None}, {"id": 1, "label": "B", "colour": "#123456"},
        ]
        layer = geol_polygons.create_unit_layer(grid, legend, GT, _wkt(), "EPSG:6676", "Geology_Polygons_t")
        rows = {f["unit_label"]: (f["unit_order"], f["colour"], f["area_m2"]) for f in layer.getFeatures()}
        self.assertEqual(rows["A"], (0, geol_polygons.unit_colours([{"label": "A"}])["A"], 20000.0))
        self.assertEqual(rows["B"], (1, "#123456", 20000.0))
        self.assertEqual([c.value() for c in layer.renderer().categories()], ["A", "B"])
        self.assertTrue(layer.labelsEnabled())

    def test_no_unit_at_all_makes_no_layer(self):
        grid = np.full((5, 5), -1, dtype=np.int16)
        self.assertIsNone(geol_polygons.create_unit_layer(grid, [], GT, _wkt(), "EPSG:6676", "x"))


class TestAttitudeMarks(unittest.TestCase):
    def _tick(self, dip):
        layer = outcrop_points.create_attitude_layer([], "EPSG:6676", "m")
        feature = QgsFeature(layer.fields())
        feature["strike"], feature["dip"] = 30.0, dip
        symbol = outcrop_points._attitude_symbol("#000000", 0.5, "strike")
        tick = symbol.symbolLayer(2)
        context = QgsExpressionContext()
        context.setFeature(feature)
        context.setFields(layer.fields())
        properties = tick.dataDefinedProperties()
        return [
            properties.property(key).valueAsString(context)[0]
            for key in (QgsSymbolLayer.PropertySize, QgsSymbolLayer.PropertyAngle, QgsSymbolLayer.PropertyOffset)
        ]

    def test_level_upright_and_inclined_beds_have_different_ticks(self):
        self.assertEqual(self._tick(20.0), ["2.5", "120", "0,-1.25"])
        self.assertEqual(self._tick(0.0), ["7", "90", "0,0"])
        self.assertEqual(self._tick(90.0), ["5", "120", "0,0"])


class TestSymbolColourModes(unittest.TestCase):
    """Bar and tick, centre dot, halo and dip number of each colour mode."""

    def tearDown(self):
        QgsProject.instance().clear()

    def _layer(self, rows):
        layer = QgsVectorLayer(
            "Point?crs=EPSG:6676&field=strike:double&field=dip:double&field=kind:string&field=label:string",
            "readings", "memory",
        )
        features = []
        for number, row in enumerate(rows):
            feature = QgsFeature(layer.fields())
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(number, 0)))
            feature.setAttributes(row)
            features.append(feature)
        layer.dataProvider().addFeatures(features)
        QgsProject.instance().addMapLayer(layer)
        return layer

    def _colours(self, layer, label):
        """``[halo, halo, bar, tick, dot]`` colours of the rule of ``label``."""
        rule = next(r for r in layer.renderer().rootRule().children() if r.label() == label)
        symbol = rule.symbol()
        return [symbol.symbolLayer(i).color().name().upper() for i in range(symbol.symbolLayerCount())]

    ROWS = [[30.0, 25.0, "attitude", "A"], [30.0, None, "boundary", "A/B"]]

    def test_black_dot_tells_the_unit_by_the_dot_only(self):
        layer = outcrop_points.style_input_layer(self._layer(self.ROWS), colours={"A": "#E6C229"})
        self.assertEqual(self._colours(layer, "Attitude A")[2:], ["#000000", "#000000", "#E6C229"])
        self.assertEqual(self._colours(layer, "Boundary outcrop")[4], "#111111")
        symbol = layer.renderer().rootRule().children()[1].symbol()
        for index in (0, 1):
            self.assertEqual(symbol.symbolLayer(index).strokeColor().name().upper(), "#FFFFFF")

    def test_unit_mode_darkens_a_pale_colour_and_black_mode_is_black(self):
        layer = outcrop_points.style_input_layer(self._layer(self.ROWS), mode="unit", colours={"A": "#FBF3B9"})
        unit = self._colours(layer, "Attitude A")[2:]
        self.assertEqual(len(set(unit)), 1)
        self.assertEqual(unit[0], outcrop_points.legible("#FBF3B9", outcrop_points.UNIT_MARK_LUMA))
        self.assertLess(QColor(unit[0]).lightness(), QColor("#FBF3B9").lightness())
        outcrop_points.style_input_layer(layer, mode="black")
        self.assertEqual(self._colours(layer, "Attitude A")[2:], ["#000000"] * 3)

    def test_the_dip_is_written_for_inclined_beds_only(self):
        rows = [[30.0, d, "attitude", "A"] for d in (0.0, 24.6, 90.0)] + [[None, None, "boundary", "A/B"]]
        layer = outcrop_points.style_input_layer(self._layer(rows))
        self.assertTrue(layer.labelsEnabled())
        expression = QgsExpression(layer.labeling().settings().fieldName)
        context = QgsExpressionContext()
        texts = []
        for feature in layer.getFeatures():
            context.setFeature(feature)
            texts.append(expression.evaluate(context))
        self.assertEqual(texts, [None, "25", None, None])

    def test_restyle_keeps_the_mode_and_redraws_only_styled_layers(self):
        styled = outcrop_points.style_input_layer(self._layer(self.ROWS))
        self._layer(self.ROWS)  # a layer the plugin never styled stays as it is
        self.assertEqual(outcrop_points.restyle_marks("black"), ["readings"])
        self.assertEqual(outcrop_points.symbol_mode(), "black")
        self.assertEqual(self._colours(styled, "Attitude A")[4], "#000000")
        with self.assertRaises(ValueError):
            outcrop_points.restyle_marks("rainbow")


if __name__ == "__main__":
    unittest.main()
