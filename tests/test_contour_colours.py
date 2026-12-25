# -*- coding: utf-8 -*-
"""Chosen colours: basemap contours (one colour, width and opacity by class) and a trial's lines."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)
import test_basemap_style as basemap_tests  # noqa: E402

from qgis.core import QgsProject, QgsVectorLayer  # noqa: E402
from qgis.PyQt import sip  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402
from qgis.PyQt.QtWidgets import QFormLayout  # noqa: E402

from geol_route_mapper.core import basemap_generator as bg  # noqa: E402
from geol_route_mapper.core import trial_style as ts  # noqa: E402
from geol_route_mapper.core.trials import load_trial_json  # noqa: E402

BLUE = "#1565C0"
GREEN = "#00AA55"
NAVY = "#1144EE"


def _line_colours(layer):
    """The colour of the last symbol layer of every symbol (the line over any casing)."""
    renderer = layer.renderer()
    if hasattr(renderer, "rootRule"):
        symbols = [rule.symbol() for rule in renderer.rootRule().children()]
    else:
        symbols = [renderer.symbol()]
    return [s.symbolLayer(s.symbolLayerCount() - 1).color().name().upper() for s in symbols]


def _symbol(layer):
    symbol = layer.renderer().symbol()
    return symbol.color().name().upper(), round(symbol.opacity(), 3)


class ContourStyleTest(unittest.TestCase):
    def test_without_a_choice_the_greys_stay(self):
        self.assertEqual(bg.DEFAULT_CONTOUR_COLOUR, "#666666")
        greys = {"index": ("#666666", 1.0), "main": ("#999999", 1.0), "aux": ("#ADADAD", 1.0)}
        for colour in (None, "", "not a colour", "#666666"):
            self.assertEqual(bg.contour_styles(colour), greys, colour)

    def test_one_colour_keeps_its_hue_and_fades_by_opacity(self):
        styles = bg.contour_styles(BLUE)
        self.assertEqual({colour for colour, _ in styles.values()}, {BLUE})
        self.assertEqual(styles["index"][1], 1.0)
        self.assertGreater(styles["main"][1], styles["aux"][1])
        self.assertGreater(styles["aux"][1], 0.0)

    def test_the_grey_on_white_looks_like_the_old_greys(self):
        # 255 - (255 - 102) * opacity gives the old main and auxiliary greys
        for role, grey in (("main", 0x99), ("aux", 0xAD)):
            self.assertAlmostEqual(255 - (255 - 0x66) * bg.ROLE_OPACITY[role], grey, delta=0.5)

    def test_a_layer_is_styled_with_the_colour_width_and_opacity_of_its_class(self):
        styles = bg.contour_styles(BLUE)
        for role in ("index", "main", "aux"):
            layer = basemap_tests._contour_layer([50.0])
            bg.style_contour_layer(layer, role, colour=BLUE)
            self.assertEqual(_symbol(layer), (BLUE, round(styles[role][1], 3)))
            self.assertEqual(layer.renderer().symbol().width(), bg.ROLE_STYLES[role][1])


class GeneratedColourTest(unittest.TestCase):
    setUpClass = basemap_tests.GeneratedBasemapTest.setUpClass
    setUp = basemap_tests.GeneratedBasemapTest.setUp

    def test_the_basemap_is_drawn_in_the_chosen_colour(self):
        QgsProject.instance().clear()
        self.addCleanup(QgsProject.instance().clear)
        folder = os.path.join(self.tmp, "out")
        bg.generate_basemap(self.dem, bg.BasemapOptions(fetch_roads=False, contour_colour=BLUE), folder)
        nodes = QgsProject.instance().layerTreeRoot().findGroup("Basemap").findLayers()
        styles = bg.contour_styles(BLUE)
        self.assertEqual(
            [_symbol(n.layer()) for n in nodes],
            [(BLUE, round(styles[role][1], 3)) for role in ("index", "main", "aux")],
        )

    def test_without_a_colour_the_basemap_stays_grey(self):
        self.assertEqual(bg.BasemapOptions().contour_colour, "#666666")
        layers = bg.generate_contours(self.dem, interval=10.0, index_interval=50.0, aux_interval=1.0)
        self.assertEqual(
            [_symbol(l) for l in layers], [("#666666", 1.0), ("#999999", 1.0), ("#ADADAD", 1.0)]
        )


class ExportOpacityTest(unittest.TestCase):
    def test_the_export_carries_the_opacity_of_the_line(self):
        from geol_route_mapper.core import exporter

        layer = basemap_tests._contour_layer([50.0])
        bg.style_contour_layer(layer, "main", colour=BLUE)
        clone = exporter._clone_with_style_attributes(layer)
        feature = next(clone.getFeatures())
        self.assertEqual(feature["stroke_color"].upper(), BLUE)
        self.assertAlmostEqual(feature["stroke_opacity"], bg.ROLE_OPACITY["main"], places=3)

    def test_an_opaque_line_exports_opacity_one(self):
        from geol_route_mapper.core import exporter

        layer = basemap_tests._contour_layer([50.0])
        bg.style_contour_layer(layer, "main")
        feature = next(exporter._clone_with_style_attributes(layer).getFeatures())
        self.assertEqual(feature["stroke_color"].upper(), "#999999")
        self.assertEqual(feature["stroke_opacity"], 1.0)


class TrialStyleTest(unittest.TestCase):
    def _lines(self, values=(900.0,)):
        layer = QgsVectorLayer("LineString?crs=EPSG:6676&field=STRAT_ELEV:double", "c", "memory")
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY

        features = []
        for value in values:
            feature = QgsFeature(layer.fields())
            feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(0, 0), QgsPointXY(1, 1)]))
            feature.setAttributes([value])
            features.append(feature)
        layer.dataProvider().addFeatures(features)
        return layer

    def test_defaults_are_unchanged(self):
        layer = ts.style_stratum_contours(self._lines([900.0, 910.0]))
        self.assertEqual(_line_colours(layer), ["#7B1FA2", "#B98FCB"])
        self.assertEqual(_line_colours(ts.style_boundary(self._lines())), ["#D32F2F"])

    def test_the_chosen_colours_are_used(self):
        layer = ts.style_stratum_contours(self._lines([900.0, 910.0]), GREEN)
        self.assertEqual(_line_colours(layer), [GREEN, GREEN])
        index, minor = [rule.symbol().opacity() for rule in layer.renderer().rootRule().children()]
        self.assertEqual(index, 1.0)
        self.assertLess(minor, 1.0)  # the thin lines fade by opacity, not by colour
        self.assertEqual(layer.labeling().settings().format().color().name().upper(), GREEN)
        self.assertEqual(_line_colours(ts.style_stratum_contours(self._lines(), GREEN)), [GREEN])
        self.assertEqual(_line_colours(ts.style_boundary(self._lines(), NAVY)), [NAVY])

    def test_trial_colours_read_the_style_with_defaults(self):
        self.assertEqual(ts.trial_colours({}), ("#7B1FA2", "#D32F2F"))
        self.assertEqual(
            ts.trial_colours({"style": {"contour_color": GREEN, "boundary_color": "bad"}}), (GREEN, "#D32F2F")
        )


class TrialColourDockTest(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp  # 100 x 100 DEM, z = 900 + column

    def _dock(self):
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui import main_dock

        self.canvas = QgsMapCanvas()
        self.canvas.setDestinationCrs(self.dem.crs())
        iface = MagicMock()
        iface.mapCanvas.return_value = self.canvas
        dock = main_dock.GeolRouteMapperDockWidget(iface)
        self.addCleanup(sip.delete, dock)
        dock.st_dem_combo.setLayer(self.dem)
        dock.st_coord_mode.setCurrentIndex(1)  # DEM coordinates
        dock.st_radio_planar.setChecked(True)
        return dock

    def _run(self, dock, z0):
        dock.cv_table.clearContents()
        dock._append_row({0: "-43495", 1: "28000", 2: str(z0), 3: "30", 4: "40"})
        dock._refresh_reference()
        dock._on_run_structure_model()
        group = dock._trial_group(dock._active_trial)
        self.assertIsNotNone(group)
        return group

    @staticmethod
    def _layer(group, prefix):
        return [n.layer() for n in group.findLayers() if n.layer().name().startswith(prefix)][0]

    def test_buttons_sit_in_their_tabs_with_the_old_colours(self):
        dock = self._dock()
        self.assertEqual(dock.bm_contour_colour.color().name().upper(), "#666666")
        self.assertEqual(dock.st_contour_colour.color().name().upper(), "#7B1FA2")
        self.assertEqual(dock.st_boundary_colour.color().name().upper(), "#D32F2F")
        form = dock.bm_aux_interval.parentWidget().layout()
        self.assertIsInstance(form, QFormLayout)
        aux_row = form.getWidgetPosition(dock.bm_aux_interval)[0]
        self.assertEqual(form.getWidgetPosition(dock.bm_contour_colour)[0], aux_row + 1)
        self.assertIs(dock.st_contour_colour.parent(), dock._detail_box)
        self.assertEqual(dock._basemap_options().contour_colour, "#666666")
        dock.bm_contour_colour.setColor(QColor(BLUE))
        self.assertEqual(dock._basemap_options().contour_colour, BLUE)

    def test_a_trial_is_drawn_saved_and_reloaded_with_its_colours(self):
        dock = self._dock()
        trials = os.path.join(self.tmp, "trials")
        with patch_ui("notify_user"), patch_ui("default_trials_dir", lambda: trials):
            dock.st_contour_colour.setColor(QColor(GREEN))
            dock.st_boundary_colour.setColor(QColor(NAVY))
            group = self._run(dock, 950)
            self.assertEqual(_line_colours(self._layer(group, "Geologic_Boundary_")), [NAVY])
            self.assertEqual(_line_colours(self._layer(group, "Stratum_Contours_"))[0], GREEN)
            saved = load_trial_json(os.path.join(trials, sorted(os.listdir(trials))[-1]))
            self.assertEqual(saved["style"], {"boundary_color": NAVY, "contour_color": GREEN})

            # Reloading brings the trial's colours back to the buttons and draws with them.
            dock.st_contour_colour.setColor(QColor("#000000"))
            dock.st_boundary_colour.setColor(QColor("#000000"))
            self.assertTrue(dock._apply_trial_data_to_ui(saved, table_policy="append"))
            self.assertEqual(dock.st_contour_colour.color().name().upper(), GREEN)
            self.assertEqual(dock.st_boundary_colour.color().name().upper(), NAVY)
            dock.st_boundary_colour.setColor(QColor("#000000"))
            name = dock._execute_structure_trial(self.dem, saved, save_json=False)
            self.assertEqual(_line_colours(self._layer(dock._trial_group(name), "Geologic_Boundary_")), [NAVY])

            # A trial saved before the colours were chosen keeps the old ones.
            del saved["style"]
            dock._apply_trial_data_to_ui(saved, table_policy="append")
            self.assertEqual(dock.st_boundary_colour.color().name().upper(), "#D32F2F")

    def test_after_comparing_each_boundary_gets_its_own_colour_back(self):
        dock = self._dock()
        trials = os.path.join(self.tmp, "trials")
        with patch_ui("notify_user"), patch_ui("default_trials_dir", lambda: trials):
            dock.st_boundary_colour.setColor(QColor(NAVY))
            first = self._run(dock, 950)
            dock.st_boundary_colour.setColor(QColor(GREEN))
            second = self._run(dock, 960)
            dock._paint_comparison([first, second])
            dock._end_comparison()
        self.assertEqual(_line_colours(self._layer(first, "Geologic_Boundary_")), [NAVY])
        self.assertEqual(_line_colours(self._layer(second, "Geologic_Boundary_")), [GREEN])


class ColourProjectTest(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.addCleanup(QgsProject.instance().clear)

    def test_the_colours_are_kept_with_the_project(self):
        from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget

        project = QgsProject.instance()
        dock = GeolRouteMapperDockWidget(MagicMock())
        self.addCleanup(sip.delete, dock)
        dock.bm_contour_colour.setColor(QColor(BLUE))
        dock.st_contour_colour.setColor(QColor(GREEN))
        dock.st_boundary_colour.setColor(QColor(NAVY))
        path = os.path.join(self.folder, "p.qgz")
        self.assertTrue(project.write(path))

        project.clear()
        self.assertEqual(dock.bm_contour_colour.color().name().upper(), "#666666")
        self.assertEqual(dock.st_boundary_colour.color().name().upper(), "#D32F2F")

        self.assertTrue(project.read(path))
        self.assertEqual(dock.bm_contour_colour.color().name().upper(), BLUE)
        self.assertEqual(dock.st_contour_colour.color().name().upper(), GREEN)
        self.assertEqual(dock.st_boundary_colour.color().name().upper(), NAVY)
        stored = json.loads(project.readEntry("geol_route_mapper", "inputs", "")[0])
        self.assertEqual(stored["widgets"]["bm_contour_colour"], BLUE)


if __name__ == "__main__":
    unittest.main()
