# -*- coding: utf-8 -*-
"""Tests for the unified Tab 2 workflow: map-click entry, CSV import, and reference rows."""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_persistence_and_picking as base  # noqa: E402  (starts QGIS)

from qgis.gui import QgsCollapsibleGroupBox  # noqa: E402
from qgis.PyQt.QtWidgets import QMessageBox  # noqa: E402

from geol_route_mapper.core.api import GeolRouteMapperAPI  # noqa: E402
from geol_route_mapper.core.boundary_rows import KIND_ATTITUDE, KIND_BOUNDARY  # noqa: E402
from geol_route_mapper.core.outcrop_entry import (  # noqa: E402
    EntryMemory,
    build_entry,
    parse_attitude_text,
    unique_labels,
)
from geol_route_mapper.core.outcrop_import import (  # noqa: E402
    PointFile,
    guess_fields,
    read_outcrops,
    sample_dem,
    shift_to_table_basis,
)


class OutcropEntryCoreTest(unittest.TestCase):
    def test_parse_attitude_text_supports_japanese_rhr_and_fullwidth(self):
        self.assertEqual(parse_attitude_text("N30E 50W"), (210.0, 50.0))
        self.assertEqual(parse_attitude_text("Ｎ３０Ｅ　５０Ｗ"), (210.0, 50.0))
        self.assertEqual(parse_attitude_text("３０／５０"), (30.0, 50.0))
        with self.assertRaises(ValueError):
            parse_attitude_text("")

    def test_build_entry_rules_and_memory(self):
        boundary = build_entry(KIND_BOUNDARY, "A/B", "", 420.0)
        self.assertIsNone(boundary["strike"])
        self.assertIsNone(boundary["dip"])
        with self.assertRaises(ValueError):
            build_entry(KIND_ATTITUDE, "A", "", 420.0)
        with self.assertRaises(ValueError):
            build_entry(KIND_ATTITUDE, "A", "30/40", None)

        memory = EntryMemory()
        memory.remember(boundary)
        self.assertEqual((memory.kind, memory.label), (KIND_BOUNDARY, "A/B"))
        self.assertEqual(unique_labels(["A", "A/B", "B"], memory.label), ["A/B", "A", "B"])


class CsvDirectImportTest(unittest.TestCase):
    setUp = base.TestPersistenceAndPicking.setUp

    def test_csv_utf8_and_cp932_with_japanese_path_and_api_json(self):
        folder = os.path.join(self.tmp, "露頭 データ")
        os.makedirs(folder, exist_ok=True)
        for name, encoding in (("utf8_points.csv", "utf-8-sig"), ("sjis_points.csv", "cp932")):
            path = os.path.join(folder, name)
            csv_text = (
                "x,y,elevation,strike,dip,label\n"
                "-43495,28000,,30,40,A/B\n"
                "-43395,28000,960,45,25,1\n"
                "0,0,,10,20,A\n"
            )
            with open(path, "wb") as handle:
                handle.write(csv_text.encode(encoding))

            with PointFile(path, self.dem.crs().authid()) as source:
                fields = guess_fields([f.name() for f in source.layer.fields()])
                outcrops, skipped = read_outcrops(
                    source.layer,
                    source.layer.getFeatures(),
                    self.dem.crs(),
                    fields,
                    "rhr",
                    elevation_of=lambda x, y: sample_dem(self.dem, x, y, self.dem.crs()),
                )
            self.assertEqual(len(outcrops), 2)
            self.assertEqual(outcrops[0][2], 950.0)
            self.assertEqual(outcrops[0][5:], (KIND_BOUNDARY, "A/B"))
            self.assertEqual(outcrops[1][5:], (KIND_ATTITUDE, "1"))
            self.assertEqual(len(skipped), 1)

        _, dock = base.TestPersistenceAndPicking._dock(self)
        api = GeolRouteMapperAPI(MagicMock(dock_widget=dock))
        with patch_ui("notify_user"):
            result = api.import_outcrops(path=os.path.join(folder, "sjis_points.csv"), dem=self.dem)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["skipped_count"], 1)
        json.dumps(result)

    def test_shift_to_table_basis_protects_geotrail_from_declination(self):
        rows = [(-43495.0, 28000.0, 950.0, 355.0, 30.0, KIND_ATTITUDE, "A")]
        shifted = shift_to_table_basis(rows, 8.0)
        self.assertAlmostEqual(shifted[0][3], 3.0)


class UnifiedTab2UiTest(unittest.TestCase):
    setUp = base.TestPersistenceAndPicking.setUp
    _dock = base.TestPersistenceAndPicking._dock

    def test_ui_has_no_duplicates_and_import_box_is_collapsed(self):
        _, dock = self._dock()
        for removed in ("pl_lat", "pl_lon", "pl_x0", "pl_pick_btn", "cv_import_layer"):
            self.assertFalse(hasattr(dock, removed), removed)
        self.assertTrue(dock.im_panel.isHidden())  # opened by the "データから読込" button
        self.assertEqual([b for b in dock.findChildren(QgsCollapsibleGroupBox) if b.title() == "データから読込"], [])

    def test_pick_deactivate_resets_toggle_and_planar_reference_handles_boundary(self):
        _, dock = self._dock()
        dock.st_coord_mode.setCurrentIndex(1)
        dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "40", 6: "境界", 7: "A/B"})
        dock._append_row({0: "-43400", 1: "28000", 2: "960", 3: "45", 4: "25", 6: "姿勢", 7: "A"})
        dock._set_row_enabled(1, False)
        dock._refresh_reference()
        self.assertEqual(dock.pl_reference.count(), 1)
        self.assertIn("境界 A/B", dock.pl_reference.itemText(0))

        with patch_ui("notify_user"):
            dock._start_pick()
            self.assertTrue(dock.cv_pick_btn.isChecked())
            dock._on_pick_deactivated()
            self.assertFalse(dock.cv_pick_btn.isChecked())

        with patch.object(dock, "_ask_replace", return_value=False) as ask:
            ok = dock._show_planar_trial(
                {"x0": -43300, "y0": 28000, "z0": 970, "strike_deg": 60, "dip_deg": 20},
                self.dem.crs(),
                policy="append",
            )
            self.assertTrue(ok)
            ask.assert_not_called()

        with patch.object(dock, "_ask_replace", return_value=None) as ask:
            ok = dock._show_planar_trial(
                {"x0": -43300, "y0": 28000, "z0": 970, "strike_deg": 60, "dip_deg": 20},
                self.dem.crs(),
                policy="ask",
            )
            self.assertFalse(ok)
            ask.assert_called_once()


class AttitudeModesTest(unittest.TestCase):
    """The GeoTrail-style input modes and the dialog that uses them."""

    def test_modes_give_the_same_plane(self):
        from geol_route_mapper.core.outcrop_entry import (
            MODE_DIPDIR, MODE_JP, MODE_RHR, MODE_TEXT, compose_attitude,
        )

        texts = [
            compose_attitude(MODE_JP, {"angle": "30", "side": "W", "dip": "50", "direction": "NE"}),
            compose_attitude(MODE_RHR, {"strike": "330", "dip": "50"}),
            compose_attitude(MODE_DIPDIR, {"azimuth": "60", "dip": "50"}),
            compose_attitude(MODE_TEXT, {"text": "N30W 50NE"}),
        ]
        self.assertEqual({parse_attitude_text(t) for t in texts}, {(330.0, 50.0)})

    def test_blank_and_half_filled(self):
        from geol_route_mapper.core.outcrop_entry import MODE_JP, MODE_RHR, compose_attitude

        self.assertEqual(compose_attitude(MODE_RHR, {}), "")  # a boundary may have none
        with self.assertRaises(ValueError):
            compose_attitude(MODE_RHR, {"strike": "30"})
        with self.assertRaises(ValueError):
            compose_attitude(MODE_JP, {"angle": "30", "side": "E", "dip": "50"})  # no direction
        self.assertEqual(
            compose_attitude(MODE_JP, {"angle": "30", "side": "E", "dip": "0"}), "N30E 0"
        )

    def test_a_refusal_is_written_once_not_in_both_the_reading_line_and_the_error_box(self):
        from geol_route_mapper.ui.outcrop_entry_dialog import OutcropEntryDialog

        dialog = OutcropEntryDialog(None, EntryMemory(), ["A", "B", "A/B"], 860.0, "36.0, 138.0")
        dialog.kind_buttons["attitude"].click()
        dialog.label.setCurrentText("A")
        dialog.jp_angle.setText("30")
        dialog.jp_dip.setText("50")  # no direction chosen: the reading line already says so
        dialog._accept()
        self.assertIsNone(dialog.entry)
        message = dialog.reading.text()
        self.assertTrue(message)
        self.assertTrue(dialog.error.isHidden())
        # nothing typed: the reading line shows the hint, so the box carries the reason
        other = OutcropEntryDialog(None, EntryMemory(), ["A", "B", "A/B"], 860.0, "36.0, 138.0")
        other.kind_buttons["attitude"].click()
        other.label.setCurrentText("A")
        other._accept()
        self.assertIsNone(other.entry)
        self.assertFalse(other.error.isHidden())
        self.assertNotIn(other.error.text(), other.reading.text())

    def test_dialog_offers_only_fitting_directions_and_remembers_mode(self):
        from geol_route_mapper.ui.outcrop_entry_dialog import OutcropEntryDialog

        memory = EntryMemory()
        dialog = OutcropEntryDialog(None, memory, ["A", "B", "A/B"], 860.0, "36.0, 138.0")
        self.assertTrue(any(
            dialog.jp_dirs.itemAt(i).widget() is not None and "入れると" in getattr(dialog.jp_dirs.itemAt(i).widget(), "text", lambda: "")()
            for i in range(dialog.jp_dirs.count())
        ))
        dialog.jp_angle.setText("30")
        dialog.jp_dip.setText("50")
        directions = [
            dialog.jp_dirs.itemAt(i).widget().text()
            for i in range(dialog.jp_dirs.count())
            if dialog.jp_dirs.itemAt(i).widget() is not None and hasattr(dialog.jp_dirs.itemAt(i).widget(), "isCheckable")
        ]
        self.assertEqual(sorted(directions), ["NW", "SE"])
        for i in range(dialog.jp_dirs.count()):
            widget = dialog.jp_dirs.itemAt(i).widget()
            if widget is not None and hasattr(widget, "isCheckable"):
                self.assertFalse(widget.isHidden(), widget.text())
        dialog.kind_buttons["boundary"].click()
        self.assertTrue(all(
            not dialog.chips.itemAt(i).widget().isHidden()
            for i in range(dialog.chips.count()) if dialog.chips.itemAt(i).widget() is not None
        ))
        dialog.kind_buttons["attitude"].click()
        dialog.label.setCurrentText("A")
        dialog._accept()
        self.assertIsNone(dialog.entry)  # direction not chosen yet
        dialog.jp_dirs.itemAt(1).widget().click()
        dialog._accept()
        self.assertEqual(dialog.entry["kind"], KIND_ATTITUDE)
        self.assertEqual(dialog.entry["dip"], 50.0)
        self.assertEqual(memory.mode, "jp")


class InputMarksTest(unittest.TestCase):
    """T marks of the outcrops being entered, and of a point layer of readings."""

    setUp = base.TestPersistenceAndPicking.setUp
    _dock = base.TestPersistenceAndPicking._dock

    def test_marks_follow_the_table_and_skip_unused_rows(self):
        _, dock = self._dock()
        dock.st_coord_mode.setCurrentIndex(1)
        dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "20", 6: "姿勢", 7: "A"})
        dock._append_row({0: "-43400", 1: "28100", 2: "960", 6: "境界", 7: "A/B"})
        dock._append_row({0: "-43300", 1: "28200", 2: "970", 3: "10", 4: "20", 6: "姿勢", 7: "B"})
        dock._set_row_enabled(2, False)
        marks = dock._entered_marks()
        self.assertEqual([m["label"] for m in marks], ["A", "A/B"])
        self.assertAlmostEqual(marks[0]["strike"], 30.0, delta=1.0)  # grid convergence is small
        self.assertIsNone(marks[1]["strike"])  # a boundary without an attitude is a dot
        dock.st_declination.setValue(8.0)  # the symbol turns the way the model turns it
        self.assertAlmostEqual(dock._entered_marks()[0]["strike"], 22.0, delta=1.0)

    def test_one_layer_follows_adding_editing_and_deleting_rows(self):
        from qgis.core import QgsProject
        from qgis.PyQt.QtWidgets import QTableWidgetItem
        from geol_route_mapper.core import map_layers

        def rows():
            layers = [l for l in QgsProject.instance().mapLayers().values()
                      if l.customProperty(map_layers.ENTERED_PROPERTY)]
            self.assertLessEqual(len(layers), 1)
            return layers and sorted((f["row"], f["label"], f["strike"], f["dip"]) for f in layers[0].getFeatures())

        _, dock = self._dock()
        dock.st_coord_mode.setCurrentIndex(1)
        dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "20", 6: "姿勢", 7: "A"})
        dock._append_row({0: "-43400", 1: "28100", 2: "960", 6: "境界", 7: "A/B"})
        dock._on_input_edited()
        self.assertEqual([(r[0], r[1]) for r in rows()], [(1, "A"), (2, "A/B")])
        self.assertEqual(rows()[0][2:], (30.0, 20.0))  # as measured
        layer = map_layers.managed_layer(map_layers.ENTERED_PROPERTY)
        node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
        node.setItemVisibilityChecked(False)
        dock.cv_table.setItem(0, 4, QTableWidgetItem("45"))
        self.assertEqual(rows()[0][3], 45.0)
        self.assertFalse(node.itemVisibilityChecked())  # the person's choice stays
        dock.cv_table.selectRow(0)
        dock.cv_table.setCurrentCell(0, 0)
        dock._remove_selected_table_row()
        self.assertEqual([(r[0], r[1]) for r in rows()], [(1, "A/B")])
        dock._clear_table()
        self.assertFalse(rows())

    def test_a_new_trial_folds_readings_the_outcrop_layer_already_shows(self):
        from qgis.core import QgsProject, QgsVectorLayer
        from geol_route_mapper.core import structure_modeler as sm

        _, dock = self._dock()
        dock.st_coord_mode.setCurrentIndex(1)
        dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "20", 6: "姿勢", 7: "A"})
        dock._on_input_edited()
        marks = QgsVectorLayer("Point?crs=EPSG:6676&field=flag:string", "Attitudes_Trial_01_A", "memory")
        lines = QgsVectorLayer("LineString?crs=EPSG:6676", "lines", "memory")
        group = sm.register_hypothesis_group("Trial_01_A", lines, None, extra_layers=[marks])
        self.assertFalse(group.findLayer(marks.id()).itemVisibilityChecked())
        root = QgsProject.instance().layerTreeRoot()
        self.assertEqual(root.children()[0].name(), "Outcrops")  # the outcrop layer stays on top

    def test_style_input_layer_adds_symbol_strike_rules_and_map_tip(self):
        from qgis.core import QgsVectorLayer
        from geol_route_mapper.core.outcrop_points import style_input_layer

        layer = QgsVectorLayer(
            "Point?crs=EPSG:6676&field=name:string&field=kind:string&field=label:string"
            "&field=strike:double&field=dip:double", "t", "memory",
        )
        style_input_layer(layer)
        self.assertGreaterEqual(layer.fields().indexFromName("symbol_strike"), 0)
        # no features yet, so only the boundary rule and the fallback
        self.assertEqual(len(layer.renderer().rootRule().children()), 2)
        self.assertIn("label", layer.mapTipTemplate())

    def test_readings_layer_turns_with_the_declination_like_the_trial_marks(self):
        from qgis.core import QgsExpressionContextUtils, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsVectorLayer
        from geol_route_mapper.core.azimuth import azimuth_correction
        from geol_route_mapper.core.outcrop_points import CORRECTION_VARIABLE, style_input_layer

        _, dock = self._dock()
        layer = QgsVectorLayer(
            "Point?crs=EPSG:6676&field=name:string&field=kind:string&field=label:string"
            "&field=strike:double&field=dip:double", "readings", "memory",
        )
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(0, 0)))
        feature.setAttributes(["a", "attitude", "A", 30.0, 20.0])
        layer.dataProvider().addFeatures([feature])
        style_input_layer(layer)
        QgsProject.instance().addMapLayer(layer)
        dock.st_declination.setValue(8.0)
        symbol_strike = next(layer.getFeatures())["symbol_strike"]
        scope = QgsExpressionContextUtils.projectScope(QgsProject.instance())
        correction = scope.variable(CORRECTION_VARIABLE)
        self.assertAlmostEqual(correction, azimuth_correction(8.0, 0, 0, dock._model_crs()), delta=0.5)
        self.assertAlmostEqual(symbol_strike, 30.0 + correction, places=6)
        self.assertLess(symbol_strike, 30.0)  # west declination turns the mark to the left
        dock.st_declination.setValue(0.0)
        self.assertAlmostEqual(next(layer.getFeatures())["symbol_strike"], 30.0, delta=1.0)
        QgsProject.instance().removeMapLayer(layer.id())

    def test_label_colour_tells_unit_and_boundary(self):
        from geol_route_mapper.core.outcrop_points import label_colour

        self.assertEqual(label_colour("A"), "#0072B2")
        self.assertEqual(label_colour("B"), "#009E73")
        self.assertEqual(label_colour("A/B"), "#111111")
        self.assertEqual(label_colour("A", "boundary"), "#111111")
        self.assertNotEqual(label_colour("C"), label_colour("A"))
        self.assertEqual(label_colour("沢"), label_colour("沢"))  # stable


class MapTipsSettingTest(unittest.TestCase):
    """The plugin leaves QGIS's "Show Map Tips" as it found it."""

    class _Action:
        def __init__(self, checked):
            self.checked = checked

        def isChecked(self):
            return self.checked

        def setChecked(self, value):
            self.checked = value

    def _plugin(self, was_on):
        from geol_route_mapper.plugin_main import GeolRouteMapperPlugin

        action = self._Action(was_on)
        iface = type("Iface", (), {"actionMapTips": lambda self: action})()
        plugin = GeolRouteMapperPlugin.__new__(GeolRouteMapperPlugin)
        plugin.iface, plugin._map_tips_action = iface, None
        return plugin, action

    def test_switched_on_and_back_off_only_when_the_plugin_did_it(self):
        plugin, action = self._plugin(was_on=False)
        plugin._turn_on_map_tips()
        self.assertTrue(action.checked)
        plugin._restore_map_tips()
        self.assertFalse(action.checked)

        plugin, action = self._plugin(was_on=True)
        plugin._turn_on_map_tips()
        plugin._restore_map_tips()
        self.assertTrue(action.checked)  # the user's own choice stays


class TrialLineStyleTest(unittest.TestCase):
    def test_boundary_has_casing_and_contours_label_every_fifth(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsVectorLayer
        from geol_route_mapper.core.trial_style import contour_step, style_boundary, style_stratum_contours

        lines = QgsVectorLayer("LineString?crs=EPSG:6676&field=STRAT_ELEV:double", "c", "memory")
        for i, z in enumerate(range(500, 700, 20)):
            f = QgsFeature(lines.fields())
            f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(0, i), QgsPointXY(10, i)]))
            f["STRAT_ELEV"] = float(z)
            lines.dataProvider().addFeature(f)
        self.assertEqual(contour_step(lines), 20.0)
        style_stratum_contours(lines)
        self.assertEqual([r.label() for r in lines.renderer().rootRule().children()],
                         ["Index contour (100 m)", "Stratum contour (20 m)"])
        self.assertTrue(lines.labelsEnabled())

        boundary = QgsVectorLayer("LineString?crs=EPSG:6676", "b", "memory")
        style_boundary(boundary)
        symbol = boundary.renderer().symbol()
        self.assertEqual([symbol.symbolLayer(i).color().name().upper() for i in range(2)], ["#FFFFFF", "#D32F2F"])


class AddBelowTest(unittest.TestCase):
    def test_derived_layer_goes_right_under_its_source(self):
        from qgis.core import QgsProject, QgsVectorLayer
        from geol_route_mapper.core.dem import add_below

        project = QgsProject()
        layers = [QgsVectorLayer("Point?crs=EPSG:6676", n, "memory") for n in ("top", "dem", "bottom")]
        for layer in layers:
            project.addMapLayer(layer)
        derived = QgsVectorLayer("Point?crs=EPSG:6676", "dem_filled", "memory")
        add_below(project, derived, layers[1])
        names = [c.name() for c in project.layerTreeRoot().children()]
        self.assertEqual(names.index("dem_filled"), names.index("dem") + 1)
        self.assertTrue(project.layerTreeRoot().findLayer(derived.id()).itemVisibilityChecked())  # visible by default
        hidden = QgsVectorLayer("Point?crs=EPSG:6676", "hidden", "memory")
        add_below(project, hidden, layers[1], visible=False)
        self.assertFalse(project.layerTreeRoot().findLayer(hidden.id()).itemVisibilityChecked())
        stray = QgsVectorLayer("Point?crs=EPSG:6676", "stray", "memory")
        add_below(project, stray, None)
        self.assertEqual(project.layerTreeRoot().children()[-1].name(), "stray")


class ReviewFixesTest(unittest.TestCase):
    setUp = base.TestPersistenceAndPicking.setUp
    _dock = base.TestPersistenceAndPicking._dock

    def test_reference_check_boxes_leave_at_once(self):
        from qgis.PyQt.QtWidgets import QCheckBox

        _, dock = self._dock()
        for _ in range(3):
            dock._rebuild_reference_checks([("attitude", "A", True), ("attitude", "B", True)], keep_choice=False)
        self.assertEqual(sorted(b.text() for b in dock.bd_labels_box.findChildren(QCheckBox)), ["A", "B"])

    def test_boundary_reload_asks_before_replacing_a_filled_table(self):
        _, dock = self._dock()
        dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "40", 6: "姿勢", 7: "A"})
        data = {"mode": "boundary", "model_name": "m", "contour_interval": 10, "crs": self.dem.crs().authid(),
                "params": {"outcrops": [[-43000.0, 28000.0, 900.0, 10.0, 20.0, "attitude", "B"]]}}
        with patch.object(dock, "_confirm_table_replace", return_value=False) as ask:
            self.assertFalse(dock._apply_trial_data_to_ui(data))
            ask.assert_called_once()
        self.assertEqual(dock._data_row_count(), 1)
        self.assertEqual(dock._cell(0, 7), "A")  # untouched
        with patch.object(dock, "_confirm_table_replace") as ask:
            self.assertTrue(dock._apply_trial_data_to_ui(data, table_policy="append"))  # API: no dialog
            ask.assert_not_called()

    def test_dialog_drops_a_label_of_the_other_kind_and_hides_the_error(self):
        from geol_route_mapper.ui.outcrop_entry_dialog import OutcropEntryDialog

        dialog = OutcropEntryDialog(None, EntryMemory(), ["A", "B", "A/B"], 860.0, "1, 2")
        dialog.label.setCurrentText("A")
        dialog.kind_buttons[KIND_BOUNDARY].click()
        self.assertEqual(dialog.label.currentText(), "")
        dialog.error.show()
        dialog._on_attitude_edited()
        self.assertTrue(dialog.error.isHidden())


class AgreedPolicyTest(unittest.TestCase):
    setUp = base.TestPersistenceAndPicking.setUp
    _dock = base.TestPersistenceAndPicking._dock

    def test_dem_switch_offers_to_convert_projected_rows(self):
        from qgis.core import QgsCoordinateReferenceSystem

        _, dock = self._dock()
        dock.st_coord_mode.setCurrentIndex(dock.st_coord_mode.findData("projected"))
        dock._append_row({0: "-43500", 1: "28000", 2: "950"})
        before = dock._model_crs()
        for answer, changed in ((QMessageBox.No, False), (QMessageBox.Yes, True)):
            dock._table_crs = QgsCoordinateReferenceSystem("EPSG:6677")  # the table was in another system
            with patch("geol_route_mapper.ui.tab_model.QMessageBox.question", return_value=answer) as ask:
                dock._on_dem_changed()
                ask.assert_called_once()
            self.assertEqual(dock._cell(0, 0) != "-43500", changed)
            self.assertEqual(dock._table_crs, before)
        dock._table_crs = before  # same system: no question
        with patch("geol_route_mapper.ui.tab_model.QMessageBox.question") as ask:
            dock._on_dem_changed()
            ask.assert_not_called()

    def test_old_curved_reload_also_asks(self):
        _, dock = self._dock()
        dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "40", 6: "姿勢", 7: "A"})
        data = {"mode": "curved", "model_name": "m", "contour_interval": 10, "crs": self.dem.crs().authid(),
                "params": {"outcrops": [[-43000.0, 28000.0, 900.0, 10.0, 20.0]]}}
        with patch.object(dock, "_confirm_table_replace", return_value=False) as ask:
            self.assertFalse(dock._apply_trial_data_to_ui(data))
            ask.assert_called_once()

    def test_geotrail_package_unpacks_into_the_project_geol_folder(self):
        from qgis.core import QgsProject

        import tempfile

        _, dock = self._dock()
        with tempfile.TemporaryDirectory() as folder:
            project_file = os.path.join(folder, "site.qgz")
            with patch.object(QgsProject.instance(), "fileName", return_value=project_file):
                path = dock._geotrail_dir("C:/x/my_export.zip")
            self.assertEqual(
                os.path.normpath(path),
                os.path.normpath(os.path.join(folder, "site_geol", "geotrail_imports", "my_export")),
            )


if __name__ == "__main__":
    unittest.main()
