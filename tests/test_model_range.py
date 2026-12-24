# -*- coding: utf-8 -*-
"""The model range of the structure tab: chosen on the map, kept in the trial and the project."""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsProject, QgsRectangle  # noqa: E402
from qgis.PyQt.QtWidgets import QTableWidgetItem  # noqa: E402

from geol_route_mapper.core import trials as trials_mod  # noqa: E402

RANGE = QgsRectangle(-43800, 27700, -43400, 28100)  # inside the DEM X -44000..-43000, Y 27500..28500


class TestModelRange(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp

    def _dock(self):
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui import main_dock

        canvas = QgsMapCanvas()
        canvas.setDestinationCrs(self.dem.crs())
        iface = MagicMock()
        iface.mapCanvas.return_value = canvas
        dock = main_dock.GeolRouteMapperDockWidget(iface)
        dock.dem_combo.setLayer(self.dem)
        dock.st_coord_mode.setCurrentIndex(1)  # X/Y in the DEM CRS
        dock.st_radio_planar.setChecked(True)
        for column, text in enumerate(("-43500", "28000", "950", "30", "40")):
            dock.cv_table.setItem(0, column, QTableWidgetItem(text))
        dock._refresh_reference()
        return dock

    def _run(self, dock):
        trials = os.path.join(self.tmp, "trials")
        messages = []
        with patch_ui("notify_user", lambda *a, **k: messages.append(a[2])), patch_ui(
            "default_trials_dir", lambda: trials
        ):
            dock._on_run_structure_model()
        self.assertIn("作成・保存しました", messages[-1])
        name = sorted(f for f in os.listdir(trials) if f.endswith(".json"))[-1]
        return trials_mod.load_trial_json(os.path.join(trials, name))

    def _layers(self, dock):
        group = dock._active_trial
        return [
            QgsProject.instance().mapLayersByName(f"{prefix}_{group}")[0]
            for prefix in ("Stratum_Contours", "Geologic_Boundary")
        ]

    def test_selector_in_structure_tab_defaults_to_whole_dem(self):
        from qgis.PyQt.QtWidgets import QPushButton

        from geol_route_mapper.ui.range_selector import RangeSelector

        dock = self._dock()
        self.assertIsInstance(dock.st_range, RangeSelector)
        self.assertIsNone(dock.st_range.extent)
        self.assertTrue(dock.st_range.label.text().startswith("モデル範囲: DEM 全体"))
        texts = [b.text() for b in dock.st_range.findChildren(QPushButton)]
        self.assertIn("ベースマップと同じ", texts)
        self.assertIn(dock.st_range, dock._selectors())

        data = self._run(dock)  # no range: no behaviour change
        self.assertNotIn("extent", data)
        contours, _ = self._layers(dock)
        self.assertLess(contours.extent().xMinimum(), -43900)

    def test_range_clips_the_trial_and_is_recorded_and_recalled(self):
        dock = self._dock()
        dock._start_rect_pick(dock.st_range)
        dock._on_rect_selected(QgsRectangle(RANGE))
        self.assertTrue(dock.st_range.label.text().startswith("モデル範囲: 指定済み"))

        data = self._run(dock)
        self.assertEqual(data["extent"], [-43800, 27700, -43400, 28100])
        for layer in self._layers(dock):
            self.assertGreater(layer.featureCount(), 0, layer.name())
            extent = layer.extent()
            self.assertGreaterEqual(extent.xMinimum(), RANGE.xMinimum() - 0.1, layer.name())
            self.assertLessEqual(extent.xMaximum(), RANGE.xMaximum() + 0.1, layer.name())
            self.assertGreaterEqual(extent.yMinimum(), RANGE.yMinimum() - 0.1, layer.name())
            self.assertLessEqual(extent.yMaximum(), RANGE.yMaximum() + 0.1, layer.name())

        # Recalling the trial (or reloading its JSON) puts the range back.
        dock.st_range.set_extent(None)
        dock._apply_trial_data_to_ui(data, table_policy="append")
        self.assertIsNotNone(dock.st_range.extent)
        rect, authid = dock.st_range.extent
        self.assertEqual(rect, RANGE)
        self.assertEqual(authid, "EPSG:6676")
        # A trial without a range sets the whole DEM again.
        dock._apply_trial_data_to_ui({k: v for k, v in data.items() if k != "extent"}, table_policy="append")
        self.assertIsNone(dock.st_range.extent)

    def test_range_in_another_crs_is_moved_to_the_model_crs(self):
        from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform

        dock = self._dock()
        to_wgs84 = QgsCoordinateTransform(
            self.dem.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
        )
        dock.st_range.set_extent((to_wgs84.transformBoundingBox(RANGE), "EPSG:4326"))
        data = self._run(dock)
        xmin, ymin, xmax, ymax = data["extent"]
        self.assertAlmostEqual(xmin, RANGE.xMinimum(), delta=5)
        self.assertAlmostEqual(ymax, RANGE.yMaximum(), delta=5)
        self.assertEqual(data["crs"], "EPSG:6676")

    def test_range_is_kept_with_the_project_and_old_projects_load(self):
        from geol_route_mapper.ui.field_inputs import KEY, SCOPE

        dock = self._dock()
        dock.st_range.set_extent((QgsRectangle(RANGE), "EPSG:6676"))
        dock._save_inputs()
        dock._reset_inputs()
        self.assertIsNone(dock.st_range.extent)
        dock._restore_inputs()
        self.assertEqual(dock.st_range.extent, (RANGE, "EPSG:6676"))

        # A project saved before the model range existed has two ranges.
        stored, _ = QgsProject.instance().readEntry(SCOPE, KEY, "")
        state = json.loads(stored)
        state["ranges"] = state["ranges"][:2]
        QgsProject.instance().writeEntry(SCOPE, KEY, json.dumps(state))
        dock._reset_inputs()
        dock._restore_inputs()
        self.assertIsNone(dock.st_range.extent)


if __name__ == "__main__":
    unittest.main()
