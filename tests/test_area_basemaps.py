# -*- coding: utf-8 -*-
"""One basemap per survey area: ``Basemap_<area name>`` groups side by side."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_survey_areas import RECT, _AreaCase  # noqa: E402  (starts QGIS)

from qgis.core import QgsProject, QgsVectorLayer  # noqa: E402

from geol_route_mapper.core import basemap_generator as bg  # noqa: E402
from geol_route_mapper.core import trial_groups  # noqa: E402


def _layer(role, name):
    layer = QgsVectorLayer("LineString?crs=EPSG:6676&field=ELEV:double", name, "memory")
    bg.style_contour_layer(layer, role)
    return layer


def _contours():
    return [_layer("main", "Contours_10m"), _layer("aux", "Contours_1m")]


class TestAreaBasemapGroups(_AreaCase):
    def setUp(self):
        super().setUp()
        self.project = QgsProject.instance()
        self.root = self.project.layerTreeRoot()

    def _names(self):
        return [child.name() for child in self.root.children() if child.nodeType() == 0]

    def test_group_names(self):
        self.assertEqual(bg.basemap_group_name(None), "Basemap")
        self.assertEqual(bg.basemap_group_name("  "), "Basemap")
        self.assertEqual(bg.basemap_group_name("north"), "Basemap_north")

    def test_each_area_keeps_its_own_basemap(self):
        bg.create_basemap_groups(_contours(), name="Basemap_north")
        bg.create_basemap_groups(_contours(), name="Basemap_south")
        bg.create_basemap_groups(_contours())
        bg.create_basemap_groups(_contours())  # the unnamed one is still replaced
        names = self._names()
        self.assertEqual(sorted(names), ["Basemap", "Basemap_north", "Basemap_south"])
        for name in names:
            self.assertEqual(len(self.root.findGroup(name).findLayers()), 2)

    def test_the_same_area_is_replaced_in_place(self):
        north = bg.create_basemap_groups(_contours(), name="Basemap_north")
        bg.create_basemap_groups(_contours(), name="Basemap_south")
        self.root.insertGroup(0, "地理院地図")
        north.setItemVisibilityChecked(False)
        old_ids = {node.layerId() for node in north.findLayers()}
        before = self._names()
        again = bg.create_basemap_groups(_contours(), name="Basemap_north")
        self.assertEqual(self._names(), before)
        self.assertFalse(again.itemVisibilityChecked())
        self.assertTrue(old_ids.isdisjoint(self.project.mapLayers().keys()))
        self.assertEqual(len(again.findLayers()), 2)

    def test_imports_and_trials_still_go_above_area_basemaps(self):
        bg.create_basemap_groups(_contours(), name="Basemap_north")
        self.root.addGroup("地理院地図")
        trial_groups.add_import_group(self.root, "Imported")
        trial_groups.add_trial_group(self.root, "Trial_01_Planar")
        names = self._names()
        self.assertLess(names.index("Imported"), names.index("Basemap_north"))
        self.assertLess(names.index("Trial_01_Planar"), names.index("Imported"))
        self.assertLess(names.index("Basemap_north"), names.index("地理院地図"))

    def test_auxiliary_contours_are_printed_with_their_own_basemap(self):
        north, south = _contours(), _contours()
        bg.create_basemap_groups(north, name="Basemap_north")
        bg.create_basemap_groups(south, name="Basemap_south")
        drawn = bg.print_contour_layers(self.project, [north[0]], True)
        self.assertIn(north[1], drawn)
        self.assertNotIn(south[1], drawn)


class TestAreaBasemapRun(_AreaCase):
    def _captured_label(self):
        captured = {}

        def fake(proj_dem, options, folder, iface=None, road_picker=None):
            captured["label"] = options.group_label
            return bg.BasemapResult(timing="")

        from ui_patch import patch_ui

        with patch.object(bg, "generate_basemap", fake), patch_ui("notify_user"):
            self.dock._on_generate_basemap()
        return captured["label"]

    def test_the_chosen_area_names_the_basemap(self):
        self.dock.bm_fetch_roads.setChecked(False)
        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=True)
        self.assertEqual(self._captured_label(), "north")
        self.dock._select_area("指定なし")
        self.assertEqual(self._captured_label(), "")

    def test_a_named_run_makes_its_own_group_and_file(self):
        options = bg.BasemapOptions(fetch_roads=False, group_label="north")
        result = bg.generate_basemap(self.dem, options, self.folder)
        self.assertEqual(result.group_name, "Basemap_north")
        group = QgsProject.instance().layerTreeRoot().findGroup("Basemap_north")
        self.assertIsNotNone(group)
        sources = {node.layer().source().split("|")[0] for node in group.findLayers()}
        self.assertEqual({os.path.basename(path) for path in sources}, {"basemap_north.gpkg"})
        unnamed = bg.generate_basemap(self.dem, bg.BasemapOptions(fetch_roads=False), self.folder)
        self.assertEqual(unnamed.group_name, "Basemap")
        self.assertIsNotNone(QgsProject.instance().layerTreeRoot().findGroup("Basemap_north"))


if __name__ == "__main__":
    unittest.main()
