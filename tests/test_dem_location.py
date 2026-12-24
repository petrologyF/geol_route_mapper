# -*- coding: utf-8 -*-
"""The input DEM sits in the basemap tab, directly above the DEMs to join."""

import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.PyQt import sip  # noqa: E402
from qgis.PyQt.QtWidgets import QFormLayout  # noqa: E402


class TestDemLocation(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp  # self.dem: "dem6676"

    def _dock(self):
        from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget

        dock = GeolRouteMapperDockWidget(MagicMock())
        self.addCleanup(sip.delete, dock)
        return dock

    def test_the_dem_row_is_directly_above_the_dems_to_join(self):
        dock = self._dock()
        self.assertTrue(dock.tabs.widget(0).isAncestorOf(dock.dem_combo))
        form = next(
            f for f in dock.findChildren(QFormLayout) if f.indexOf(dock.bm_extra_dems) >= 0
        )
        dem_row = form.getWidgetPosition(dock.dem_combo)[0]
        self.assertGreaterEqual(dem_row, 0)
        self.assertEqual(form.getWidgetPosition(dock.bm_extra_dems)[0], dem_row + 1)
        self.assertEqual(form.labelForField(dock.dem_combo).text(), "入力DEM:")

    def test_one_combo_serves_every_tab(self):
        dock = self._dock()
        self.assertIs(dock.bm_dem_combo, dock.dem_combo)
        self.assertIs(dock.st_dem_combo, dock.dem_combo)
        self.assertIs(dock.ex_mb_dem_combo, dock.dem_combo)

    def test_the_other_tabs_name_the_dem_in_use(self):
        dock = self._dock()
        self.assertTrue(dock.tabs.widget(1).isAncestorOf(dock.st_dem_note))
        self.assertTrue(dock.tabs.widget(2).isAncestorOf(dock.ex_dem_note))
        dock.dem_combo.setLayer(None)
        for note in (dock.st_dem_note, dock.ex_dem_note):
            self.assertIn("なし", note.text())
            self.assertIn("ベースマップ", note.text())
        dock.dem_combo.setLayer(self.dem)
        for note in (dock.st_dem_note, dock.ex_dem_note):
            self.assertIn("dem6676", note.text())


if __name__ == "__main__":
    unittest.main()
