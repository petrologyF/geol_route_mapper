# -*- coding: utf-8 -*-
"""Changes made after the on-device review of 2026-12-04."""

import math
import unittest
from unittest.mock import MagicMock

from qgis.core import QgsProject, QgsRectangle, QgsVectorLayer
from qgis.PyQt import sip

try:
    from test_structure_modeler import _create_v_valley_dem  # noqa: F401  (starts QGIS)
except ImportError:
    from tests.test_structure_modeler import _create_v_valley_dem  # noqa: F401

from geol_route_mapper.core.attitude import (
    dip_direction_choices,
    parse_japanese_attitude,
    parts_from_rhr,
    rhr_from_parts,
)
from geol_route_mapper.core.basemap_generator import (
    CONTOUR_COLOURS,
    apply_line_style,
    apply_contour_colours,
    create_basemap_groups,
    style_contour_layer,
)
from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget


class TestJapaneseParts(unittest.TestCase):
    def test_two_choices_and_round_trip(self):
        self.assertEqual(dip_direction_choices(30, "E"), ["SE", "NW"])
        self.assertEqual(dip_direction_choices(30, "W"), ["NE", "SW"])
        self.assertEqual(dip_direction_choices(0, "E"), ["E", "W"])
        self.assertEqual(dip_direction_choices(90, "E"), ["N", "S"])
        for strike in range(0, 360, 5):
            self.assertAlmostEqual(rhr_from_parts(*parts_from_rhr(strike)), strike)

    def test_agrees_with_the_text_notation(self):
        for angle in (0, 20, 45, 70, 90):
            for side in "EW":
                for direction in dip_direction_choices(angle, side):
                    if angle in (0, 90):
                        text = f"{'NS' if angle == 0 else 'EW'} 40{direction}"
                    else:
                        text = f"N{angle}{side} 40{direction}"
                    expected = parse_japanese_attitude(text)[0]
                    got = rhr_from_parts(angle, side, direction)
                    self.assertTrue(math.isclose(got % 360, expected % 360), text)


class TestDock(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        self.dock = GeolRouteMapperDockWidget(MagicMock())
        self.addCleanup(sip.delete, self.dock)

    def test_pull_downs_and_rhr_follow_each_other(self):
        dock = self.dock
        dock.pl_strike_angle.setValue(30)
        dock.pl_strike_side.setCurrentText("E")
        dock.pl_dip_dir.setCurrentText("NW")
        self.assertAlmostEqual(dock.pl_strike.value(), 210.0)
        dock.pl_strike.setValue(30.0)
        self.assertEqual(dock.pl_strike_angle.value(), 30.0)
        self.assertEqual(dock.pl_dip_dir.currentText(), "SE")

    def test_line_style_applies_to_existing_layers(self):
        streams = QgsVectorLayer("LineString?crs=EPSG:6676", "Streams", "memory")
        contours = QgsVectorLayer("LineString?crs=EPSG:6676", "Contours_10m", "memory")
        create_basemap_groups(contours, stream_layer=streams)
        self.assertEqual(apply_line_style("淡色", 0.4), 1)
        self.assertAlmostEqual(streams.opacity(), 0.4)
        self.assertEqual(streams.renderer().symbol().color().name(), "#5b9bd5")
        self.assertAlmostEqual(contours.opacity(), 1.0)

    def test_contour_colour_applies_and_is_saved(self):
        contours = QgsVectorLayer(
            "LineString?crs=EPSG:6676&field=ELEV:double", "Contours_10m", "memory"
        )
        style_contour_layer(contours)
        create_basemap_groups(contours)
        self.assertEqual(len(CONTOUR_COLOURS), 10)

        self.dock.bm_contour_colour.setCurrentText("茶")

        expected = CONTOUR_COLOURS["茶"].lower()
        rules = contours.renderer().rootRule().children()
        self.assertEqual([r.symbol().color().name() for r in rules], [expected] * 2)
        label = contours.labeling().rootRule().children()[0].settings()
        self.assertEqual(label.format().color().name(), expected)

        self.dock._save_inputs()
        self.dock.bm_contour_colour.setCurrentIndex(0)
        self.dock._restore_inputs()
        self.assertEqual(self.dock.bm_contour_colour.currentText(), "茶")

    def test_contour_classes_accept_independent_colours(self):
        contours = QgsVectorLayer(
            "LineString?crs=EPSG:6676&field=ELEV:double", "Survey — Contours_10m", "memory"
        )
        style_contour_layer(contours)
        create_basemap_groups(contours)
        apply_contour_colours("#ff0000", "#0000ff")
        rules = contours.renderer().rootRule().children()
        self.assertEqual(
            [rule.symbol().color().name() for rule in rules], ["#ff0000", "#0000ff"]
        )
        self.assertEqual(
            contours.labeling().rootRule().children()[0].settings().format().color().name(),
            "#ff0000",
        )

    def test_basemap_output_controls_are_project_persisted(self):
        self.dock.bm_output_name.setText("Survey A")
        self.dock.bm_output_dir.setText("C:/maps")
        self.dock._save_inputs()
        self.dock.bm_output_name.clear()
        self.dock.bm_output_dir.clear()
        self.dock._restore_inputs()
        self.assertEqual(self.dock.bm_output_name.text(), "Survey A")
        self.assertEqual(self.dock.bm_output_dir.text(), "C:/maps")

    def test_model_range_can_follow_the_basemap(self):
        QgsProject.instance().writeEntry(
            "geol_route_mapper", "basemap_extent", "0,1,10,11,EPSG:6676"
        )
        self.dock._use_basemap_extent(self.dock.rg_range)
        rect, authid = self.dock.rg_range.extent
        self.assertEqual((rect, authid), (QgsRectangle(0, 1, 10, 11), "EPSG:6676"))


if __name__ == "__main__":
    unittest.main()
