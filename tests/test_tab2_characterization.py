# -*- coding: utf-8 -*-
"""Pins how Tab 2 is built and what a run records, so that it can be reorganised safely."""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsProject  # noqa: E402
from qgis.PyQt.QtWidgets import QGroupBox, QLabel  # noqa: E402
from qgis.gui import QgsCollapsibleGroupBox  # noqa: E402

HEADERS = ["X (m)", "Y (m)", "Z (m)", "走向", "傾斜 (°)", "使用", "種別", "区分"]
# DEM coordinate rows: x, y, z (900 + column), strike, dip, kind, label (columns 0-4, 6, 7).
BOUNDARY_ROWS = (
    {0: "-43795", 1: "28000", 2: "905", 6: "boundary", 7: "A/B"},
    {0: "-43195", 1: "28300", 2: "905", 6: "boundary", 7: "A/B"},
    {0: "-43695", 1: "28400", 2: "910", 3: "30", 4: "20", 6: "attitude", 7: "A"},
    {0: "-43395", 1: "27900", 2: "930", 3: "32", 4: "21", 6: "attitude", 7: "B"},
)


class TestTab2Characterization(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp  # 100 x 100 DEM, z = 900 + column

    def _dock(self):
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui import main_dock

        self.canvas = QgsMapCanvas()
        self.canvas.setDestinationCrs(self.dem.crs())
        iface = MagicMock()
        iface.mapCanvas.return_value = self.canvas
        dock = main_dock.GeolRouteMapperDockWidget(iface)
        dock.st_dem_combo.setLayer(self.dem)
        dock.st_coord_mode.setCurrentIndex(1)  # DEM coordinates
        return dock

    def _run_capturing(self, dock):
        with patch_ui("notify_user"), patch.object(
            type(dock), "_execute_structure_trial", return_value="Trial_01_X"
        ) as execute:
            dock._on_run_structure_model()
        self.assertEqual(execute.call_count, 1)
        return execute.call_args

    def test_the_input_tab_is_built_in_three_steps_with_the_boundary_model_first(self):
        dock = self._dock()
        self.assertEqual([dock.st_subtabs.tabText(i) for i in range(dock.st_subtabs.count())], ["入力・作図", "仮説比較"])
        scroll = dock.st_subtabs.widget(0)
        titles = [box.title() for box in scroll.widget().findChildren(QGroupBox) if box.parent() is scroll.widget()]
        self.assertEqual(titles, ["1. 露頭データ", "2. 層・境界と露頭表", "3. モデル"])
        self.assertTrue(dock.st_radio_curved.isChecked())
        self.assertTrue(dock.pl_method_panel.isHidden())
        self.assertFalse(dock.cv_method_panel.isHidden())
        self.assertEqual(dock.st_contour_interval.value(), 10.0)
        headers = [dock.cv_table.horizontalHeaderItem(c).text() for c in range(dock.cv_table.columnCount())]
        self.assertEqual(headers, HEADERS)
        dock.st_radio_planar.setChecked(True)
        self.assertFalse(dock.pl_method_panel.isHidden())
        self.assertTrue(dock.cv_method_panel.isHidden())

    def test_the_steps_keep_their_order_and_nothing_is_disabled(self):
        dock = self._dock()
        step = lambda widget: widget.parent()  # noqa: E731  (the group box that holds it)
        order = [dock.cv_pick_btn, dock.cv_table, dock.st_radio_curved]
        tops = [step(w).mapTo(dock.st_subtabs.widget(0).widget(), step(w).rect().topLeft()).y() for w in order]
        self.assertEqual(tops, sorted(tops))
        for widget in (dock.cv_pick_btn, dock.im_toggle_btn, dock.cv_table, dock.st_row_filter, dock.st_radio_planar,
                       dock.st_radio_curved, dock.bd_target, dock.st_run_btn):
            self.assertTrue(widget.isEnabled(), widget)

    def test_the_closed_parts_start_closed_and_the_hints_are_short(self):
        dock = self._dock()
        self.assertTrue(dock._detail_box.isCollapsed())
        self.assertTrue(dock.st_strat_box.isCollapsed())
        self.assertTrue(dock.im_panel.isHidden())
        self.assertFalse(dock.im_toggle_btn.isChecked())
        row_attitude = [b for b in dock.findChildren(QgsCollapsibleGroupBox) if b.title().startswith("選択行")]
        self.assertTrue(row_attitude and row_attitude[0].isCollapsed())
        hints = [label for label in dock.st_subtabs.widget(0).widget().findChildren(QLabel) if label.objectName() == "hint"]
        self.assertLessEqual(len(hints), 2)

    def test_the_import_panel_opens_and_closes_with_its_button(self):
        dock = self._dock()
        self.assertEqual((dock.im_toggle_btn.text(), dock.im_toggle_btn.isChecked()), ("データから読込", False))
        dock.im_toggle_btn.click()
        self.assertFalse(dock.im_panel.isHidden())
        self.assertEqual((dock.im_toggle_btn.text(), dock.im_toggle_btn.isChecked()), ("データから読込", True))
        self.assertEqual([b.title() for b in dock.findChildren(QgsCollapsibleGroupBox) if b.title() == "データから読込"], [])
        dock.im_toggle_btn.click()
        self.assertTrue(dock.im_panel.isHidden())
        self.assertEqual((dock.im_toggle_btn.text(), dock.im_toggle_btn.isChecked()), ("データから読込", False))

    def test_the_detail_title_shows_the_declination_and_the_interval(self):
        dock = self._dock()
        self.assertEqual(dock._detail_box.title(), "詳細設定（偏角 0°・間隔 10 m）")
        dock.st_declination.setValue(7.5)
        self.assertEqual(dock._detail_box.title(), "詳細設定（偏角 W7.5°・間隔 10 m）")
        dock.st_declination.setValue(-3.0)
        dock.st_contour_interval.setValue(2.5)
        self.assertEqual(dock._detail_box.title(), "詳細設定（偏角 E3°・間隔 2.5 m）")
        dock.bm_contour_interval.setValue(20)
        dock.st_sync_interval_btn.click()
        self.assertEqual(dock._detail_box.title(), "詳細設定（偏角 E3°・間隔 20 m）")
        self.assertEqual([w.parent() is dock._detail_box for w in (dock.st_coord_mode, dock.st_declination, dock.st_contour_interval)], [True] * 3)

    def test_the_table_columns_are_x_y_z_strike_dip_use_kind_label(self):
        dock = self._dock()
        row = dock._append_row({0: "1", 1: "2", 2: "3", 3: "4", 4: "5", 6: "boundary", 7: "A/B"})
        self.assertEqual([dock._cell(row, c) for c in (0, 1, 2, 3, 4, 6, 7)], ["1", "2", "3", "4", "5", "boundary", "A/B"])
        self.assertTrue(dock._row_enabled(row))
        self.assertEqual(dock.cv_table.columnCount(), 8)

    def test_a_planar_run_hands_over_the_trial_data_and_records_the_correction(self):
        dock = self._dock()
        dock.st_radio_planar.setChecked(True)
        dock.st_declination.setValue(7.5)
        dock._append_row({0: "-43495", 1: "28000", 2: "950", 3: "30", 4: "40"})
        dock._refresh_reference()
        call = self._run_capturing(dock)
        dem, trial = call.args
        self.assertEqual(dem.id(), self.dem.id())
        self.assertEqual(call.kwargs, {"save_json": True})
        self.assertEqual(
            sorted(trial), ["azimuth_correction_deg", "contour_interval", "declination_west_deg", "mode", "model_name", "params", "stratigraphy", "style"]
        )
        self.assertEqual((trial["mode"], trial["model_name"], trial["contour_interval"]), ("planar", "Planar", 10.0))
        self.assertEqual(trial["style"], {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"})
        self.assertEqual(sorted(trial["params"]), ["dip_deg", "origin_latlon", "strike_deg", "x0", "y0", "z0"])
        self.assertEqual((trial["params"]["x0"], trial["params"]["z0"]), (-43495.0, 950.0))
        self.assertEqual(trial["declination_west_deg"], 7.5)
        self.assertEqual(trial["stratigraphy"], {"units": [], "contacts": []})  # a plane has no units
        self.assertAlmostEqual(trial["azimuth_correction_deg"], -7.5 + 0.29, delta=0.1)

    def test_a_boundary_run_hands_over_every_row_and_the_choices(self):
        dock = self._dock()
        for cells in BOUNDARY_ROWS:
            dock._append_row(cells)
        dock._refresh_reference()
        dock.st_contour_interval.setValue(20.0)
        trial = self._run_capturing(dock).args[1]
        self.assertEqual((trial["mode"], trial["model_name"], trial["contour_interval"]), ("boundary", "A_B", 20.0))
        params = trial["params"]
        self.assertEqual(
            sorted(params),
            ["attitude_labels", "control_points_latlon", "integration", "outcrops", "smoothness", "suppress_outliers", "target_boundary"],
        )
        self.assertEqual(params["target_boundary"], "A/B")
        self.assertEqual(params["attitude_labels"], ["A", "B"])
        self.assertEqual((params["smoothness"], params["integration"], params["suppress_outliers"]), ("standard", "line", True))
        self.assertEqual(len(params["outcrops"]), 4)
        # each row ends with its 1-based table row number
        self.assertEqual(
            [r[5:] for r in params["outcrops"]],
            [["boundary", "A/B", 1], ["boundary", "A/B", 2], ["attitude", "A", 3], ["attitude", "B", 4]],
        )
        self.assertEqual(len(params["control_points_latlon"]), 4)
        self.assertEqual([u["label"] for u in trial["stratigraphy"]["units"]], ["A", "B"])
        self.assertEqual([(c["label"], c["relation"]) for c in trial["stratigraphy"]["contacts"]], [("A/B", "conformable")])

    def test_the_surface_method_combo_reaches_the_run_and_comes_back_on_reload(self):
        dock = self._dock()
        for cells in BOUNDARY_ROWS:
            dock._append_row(cells)
        dock._refresh_reference()
        dock.bd_integration.setCurrentIndex(dock.bd_integration.findData("poisson"))
        trial = self._run_capturing(dock).args[1]
        self.assertEqual(trial["params"]["integration"], "poisson")
        dock.bd_integration.setCurrentIndex(dock.bd_integration.findData("line"))
        dock._restore_boundary_choice("A/B", ["A", "B"], "standard", True, trial["params"]["integration"])
        self.assertEqual(dock.bd_integration.currentData(), "poisson")
        dock._restore_boundary_choice("A/B", ["A", "B"], "standard", True, None)  # an older trial
        self.assertEqual(dock.bd_integration.currentData(), "line")

    def test_a_run_registers_the_group_the_properties_the_json_and_the_run_record(self):
        project = QgsProject.instance()
        dock = self._dock()
        trials = os.path.join(self.tmp, "trials")
        dock.st_radio_planar.setChecked(True)
        dock._append_row({0: "-43495", 1: "28000", 2: "950", 3: "30", 4: "40"})
        dock._refresh_reference()
        with patch_ui("notify_user"), patch_ui("default_trials_dir", lambda: trials):
            dock._on_run_structure_model()
        name = "Trial_01_Planar"
        group = project.layerTreeRoot().findGroup(name)
        self.assertIsNotNone(group)
        self.assertEqual(
            [node.layer().name() for node in group.findLayers()],
            [f"{p}_{name}" for p in ("Outcrops", "Geologic_Boundary", "Stratum_Contours")],
        )
        from geol_route_mapper.core import trial_groups
        from geol_route_mapper.ui.common import OUTCROPS_KEY
        from geol_route_mapper.ui.extra_tools import TRIAL_KEY

        self.assertTrue(group.customProperty(trial_groups.SUMMARY_KEY))
        stored = json.loads(group.customProperty(TRIAL_KEY))
        self.assertEqual((stored["mode"], stored["executed_by"], stored["crs"]), ("planar", "ui", "EPSG:6676"))
        self.assertEqual(len(json.loads(group.customProperty(OUTCROPS_KEY))), 1)
        self.assertEqual(sorted(dock._trial_rasters[name]), ["crs", "dem", "stratum"])
        self.assertEqual(sorted(dock._last_trial), ["json_path", "outlier_checks", "side_check", "warnings", "worst_misfit_m"])
        saved = json.load(open(dock._last_trial["json_path"], encoding="utf-8"))
        self.assertEqual((saved["group_name"], saved["model_name"], saved["mode"]), (name, "Planar", "planar"))
        self.assertEqual(saved["dem_source"], self.dem.source())
        self.assertEqual(os.path.basename(dock._last_trial["json_path"]), "trial_01.json")
        self.assertEqual(dock._active_trial, name)


if __name__ == "__main__":
    unittest.main()
