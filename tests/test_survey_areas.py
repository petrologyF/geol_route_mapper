# -*- coding: utf-8 -*-
"""Named survey areas: register on the map, choose above the tabs, keep, delete."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsGeometry, QgsProject, QgsRectangle, QgsWkbTypes  # noqa: E402
from qgis.PyQt import sip  # noqa: E402
from qgis.PyQt.QtCore import QSettings  # noqa: E402

from geol_route_mapper.core import areas  # noqa: E402

# Inside the test DEM (X -44000..-43000, Y 27500..28500, EPSG:6676).
RECT = QgsRectangle(-43800, 27700, -43500, 28000)
OTHER = QgsRectangle(-43900, 27600, -43800, 27700)
TRIANGLE = "Polygon ((-43900 27600, -43100 27600, -43500 28400, -43900 27600))"


class _AreaCase(unittest.TestCase):
    def setUp(self):
        coords.TestDockLatLon.setUp(self)
        previous = QSettings().value(areas.SETTINGS_KEY, "")
        self.addCleanup(QSettings().setValue, areas.SETTINGS_KEY, previous)
        QSettings().setValue(areas.SETTINGS_KEY, "")
        self._kept_backups = set(_shared_backups())
        self.addCleanup(self._drop_new_backups)
        getattr(areas, "take_notices", list)()
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget

        self.canvas = QgsMapCanvas()
        self.canvas.setDestinationCrs(self.dem.crs())
        iface = MagicMock()
        iface.mapCanvas.return_value = self.canvas
        self.dock = GeolRouteMapperDockWidget(iface)
        self.addCleanup(sip.delete, self.dock)
        self.dock.dem_combo.setLayer(self.dem)

    def _names(self, shared=False):
        return [entry[0] for entry in areas.list_areas() if entry[1] == shared]

    def _drop_new_backups(self):
        settings = QSettings()
        for key in set(_shared_backups()) - self._kept_backups:
            settings.remove(f"{SETTINGS_GROUP}/{key}")

    def _new_backups(self, shared):
        if shared:
            found = _shared_backups()
            return {k: v for k, v in found.items() if k not in self._kept_backups}
        project = QgsProject.instance()
        keys = [k for k in project.entryList(areas.SCOPE, "") if k.startswith(areas.KEY + "_broken")]
        return {k: project.readEntry(areas.SCOPE, k, "")[0] for k in keys}


SETTINGS_GROUP = "GeolRouteMapper"


def _shared_backups():
    """Values moved aside from the shared areas, by key inside the settings group."""
    settings = QSettings()
    settings.beginGroup(SETTINGS_GROUP)
    found = {k: settings.value(k) for k in settings.childKeys() if k.startswith("areas_broken")}
    settings.endGroup()
    return found


class TestAreaStore(_AreaCase):
    def test_project_and_shared_areas_are_kept_apart(self):
        areas.save_area("north", (1, 2, 3, 4), "EPSG:6676")
        areas.save_area("camp", (5, 6, 7, 8), "EPSG:6676", shared=True, polygon_wkt=TRIANGLE)
        self.assertEqual(
            areas.list_areas(),
            [
                ("north", False, [1.0, 2.0, 3.0, 4.0], "EPSG:6676", None),
                ("camp", True, [5.0, 6.0, 7.0, 8.0], "EPSG:6676", TRIANGLE),
            ],
        )
        QgsProject.instance().clear()
        self.assertEqual(self._names(), [])
        self.assertEqual(self._names(shared=True), ["camp"])
        areas.remove_area("camp", shared=True)
        self.assertEqual(areas.list_areas(), [])

    def test_broken_shared_text_is_moved_aside_and_told_once(self):
        QSettings().setValue(areas.SETTINGS_KEY, "not json")
        self.assertEqual(areas.list_areas(), [])
        self.assertEqual(list(self._new_backups(shared=True).values()), ["not json"])
        (notice,) = areas.take_notices()
        self.assertIn(next(iter(self._new_backups(shared=True))), notice)
        self.assertEqual(areas.take_notices(), [])
        areas.save_area("north", (1, 2, 3, 4), "EPSG:6676", shared=True)
        self.assertEqual(self._names(shared=True), ["north"])
        self.assertEqual(areas.take_notices(), [])
        self.assertEqual(list(self._new_backups(shared=True).values()), ["not json"])

    def test_a_shared_value_that_is_not_a_table_is_moved_aside(self):
        QSettings().setValue(areas.SETTINGS_KEY, "[1, 2]")
        self.assertEqual(areas.list_areas(), [])
        self.assertEqual(list(self._new_backups(shared=True).values()), ["[1, 2]"])

    def test_a_second_broken_value_does_not_overwrite_the_first(self):
        QSettings().setValue(areas.SETTINGS_KEY, "first")
        areas.list_areas()
        QSettings().setValue(areas.SETTINGS_KEY, "second")
        areas.list_areas()
        self.assertEqual(sorted(self._new_backups(shared=True).values()), ["first", "second"])
        self.assertEqual(len(areas.take_notices()), 2)

    def test_broken_project_text_is_moved_aside_in_the_project(self):
        QgsProject.instance().writeEntry(areas.SCOPE, areas.KEY, "{broken")
        self.assertEqual(areas.list_areas(), [])
        self.assertEqual(list(self._new_backups(shared=False).values()), ["{broken"])
        self.assertEqual(self._new_backups(shared=True), {})
        self.assertEqual(len(areas.take_notices()), 1)
        areas.save_area("north", (1, 2, 3, 4), "EPSG:6676")
        self.assertEqual(self._names(), ["north"])
        self.assertEqual(list(self._new_backups(shared=False).values()), ["{broken"])

    def test_entries_missing_their_values_are_skipped_and_kept_aside(self):
        good = {"extent": [1, 2, 3, 4], "crs": "EPSG:6676"}
        bad = {
            "no crs": {"extent": [1, 2, 3, 4]},
            "no extent": {"crs": "EPSG:6676"},
            "short extent": {"extent": [1, 2, 3], "crs": "EPSG:6676"},
            "text extent": {"extent": [1, 2, "x", 4], "crs": "EPSG:6676"},
            "number crs": {"extent": [1, 2, 3, 4], "crs": 6676},
            "number polygon": {"extent": [1, 2, 3, 4], "crs": "EPSG:6676", "polygon_wkt": 5},
            "not a table": 5,
            "": good,
        }
        QSettings().setValue(areas.SETTINGS_KEY, json.dumps(dict(bad, north=good)))
        self.assertEqual(areas.list_areas(), [("north", True, [1, 2, 3, 4], "EPSG:6676", None)])
        (kept,) = self._new_backups(shared=True).values()
        self.assertEqual(json.loads(kept), bad)
        (notice,) = areas.take_notices()
        self.assertIn("no crs", notice)
        self.assertEqual(json.loads(QSettings().value(areas.SETTINGS_KEY)), {"north": good})
        areas.list_areas()
        self.assertEqual(areas.take_notices(), [])
        self.assertEqual(len(self._new_backups(shared=True)), 1)

    def test_the_dock_tells_the_person_once(self):
        QSettings().setValue(areas.SETTINGS_KEY, "not json")
        with patch("geol_route_mapper.ui.area_library.notify_user") as told:
            self.dock._reload_areas()
            self.dock._reload_areas()
        told.assert_called_once()
        self.assertIn("areas_broken", told.call_args[0][2])


class TestAreaHeader(_AreaCase):
    def test_the_picker_sits_above_the_tabs_and_starts_with_no_area(self):
        dock = self.dock
        self.assertFalse(dock.tabs.isAncestorOf(dock.area_combo))
        self.assertTrue(dock.widget().isAncestorOf(dock.area_combo))
        self.assertEqual(dock.area_combo.currentText(), "指定なし")
        self.assertIsNone(dock.area_combo.currentData())
        for selector in dock._selectors():
            self.assertIsNone(selector.extent)

    def test_choosing_an_area_sets_every_range(self):
        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        self.assertEqual(dock.area_combo.currentText(), "north")
        for selector in (dock.bm_range, dock.ex_range):
            self.assertEqual(selector.extent, (RECT, "EPSG:6676"))
            self.assertIsNone(selector.polygon)

    def test_a_polygon_area_gives_its_polygon_to_every_range(self):
        dock = self.dock
        dock.add_area(
            "camp", (RECT, "EPSG:6676"), shared=True, polygon=QgsGeometry.fromWkt(TRIANGLE)
        )
        self.assertEqual(dock.area_combo.currentText(), "camp（共有）")
        for selector in dock._selectors():
            self.assertEqual(selector.extent[0], QgsGeometry.fromWkt(TRIANGLE).boundingBox())
            self.assertAlmostEqual(QgsGeometry.fromWkt(selector.polygon[0]).area(), 320000.0)

    def test_no_area_leaves_the_ranges_as_they_are(self):
        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        dock.bm_range.set_extent((QgsRectangle(-43900, 27600, -43800, 27700), "EPSG:6676"))
        self.assertEqual(dock.area_combo.currentText(), "north")  # a hand edit keeps it
        dock._select_area("指定なし")
        self.assertEqual(dock.bm_range.extent[0], QgsRectangle(-43900, 27600, -43800, 27700))
        self.assertEqual(dock.ex_range.extent[0], RECT)



def _area_outline():
    """The survey area's outline in the "Target range" guide layer, or None."""
    from geol_route_mapper.core import map_layers
    from geol_route_mapper.ui.area_library import AREA_FRAME_KEY

    layer = map_layers.managed_layer(map_layers.RANGE_PROPERTY)
    found = [] if layer is None else [f for f in layer.getFeatures() if f["key"] == AREA_FRAME_KEY]
    return found[0] if found else None


class TestAreaOnTheMap(_AreaCase):
    def test_the_area_row_is_the_first_row_of_the_dock(self):
        from qgis.PyQt.QtWidgets import QFormLayout

        form = self.dock.widget().layout().itemAt(0).layout()
        self.assertIsInstance(form, QFormLayout)
        self.assertEqual(form.itemAt(0, QFormLayout.LabelRole).widget().text(), "調査範囲:")

    def test_choosing_an_area_outlines_it_and_zooms_to_it(self):
        self.canvas.setExtent(QgsRectangle(-60000, 10000, -59000, 11000))
        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        outline = _area_outline()
        self.assertIsNotNone(outline)
        self.assertEqual(outline.geometry().boundingBox(), RECT)
        self.assertIn("north", outline["title"])
        centre = self.canvas.extent().center()
        self.assertAlmostEqual(centre.x(), RECT.center().x(), delta=1.0)
        self.assertAlmostEqual(centre.y(), RECT.center().y(), delta=1.0)

    def test_a_polygon_area_is_outlined_with_its_shape(self):
        self.dock.add_area(
            "camp", (RECT, "EPSG:6676"), shared=False, polygon=QgsGeometry.fromWkt(TRIANGLE)
        )
        self.assertAlmostEqual(_area_outline().geometry().area(), 320000.0)

    def test_no_area_or_deleting_takes_the_outline_away(self):
        from geol_route_mapper.ui import area_library

        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        self.dock._select_area("指定なし")
        self.assertIsNone(_area_outline())
        self.dock._select_area("north")
        self.assertIsNotNone(_area_outline())
        with patch.object(
            area_library.QMessageBox, "question", return_value=area_library.QMessageBox.Yes
        ):
            self.dock._on_remove_area()
        self.assertIsNone(_area_outline())

    def test_the_outline_is_a_guide_that_is_not_exported(self):
        from geol_route_mapper.core import map_layers

        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        layer = map_layers.managed_layer(map_layers.RANGE_PROPERTY)
        self.assertTrue(map_layers.is_guide(layer))
        self.assertEqual(layer.providerType(), "memory")


class TestAreaRegister(_AreaCase):
    def _register(self, shape, name, scope_index=0):
        from geol_route_mapper.ui import area_library

        answers = [(shape, True), (area_library.SCOPES[scope_index], True)]
        dialogs = patch.multiple(
            area_library.QInputDialog,
            getItem=MagicMock(side_effect=answers),
            getText=MagicMock(return_value=(name, True)),
        )
        return area_library, dialogs

    def test_a_dragged_rectangle_becomes_a_named_area(self):
        _, dialogs = self._register("矩形", "north")
        with dialogs:
            self.dock._on_add_area()
            self.assertIsNotNone(self.dock._rect_tool)
            self.dock._on_rect_selected(RECT)
        self.assertIsNone(self.dock._rect_tool)
        self.assertEqual(
            areas.list_areas(),
            [("north", False, [-43800.0, 27700.0, -43500.0, 28000.0], "EPSG:6676", None)],
        )
        self.assertEqual(self.dock.area_combo.currentText(), "north")
        self.assertEqual(self.dock.ex_range.extent, (RECT, "EPSG:6676"))

    def test_a_drawn_polygon_is_kept_with_its_shape(self):
        _, dialogs = self._register("多角形", "camp", scope_index=1)
        with dialogs:
            self.dock._on_add_area()
            self.dock._on_polygon_selected(QgsGeometry.fromWkt(TRIANGLE))
        (name, shared, extent, authid, wkt), = areas.list_areas()
        self.assertEqual((name, shared, authid), ("camp", True, "EPSG:6676"))
        self.assertEqual(extent, [-43900.0, 27600.0, -43100.0, 28400.0])
        self.assertAlmostEqual(QgsGeometry.fromWkt(wkt).area(), 320000.0)
        self.assertIsNotNone(self.dock.bm_range.polygon)

    def _answer_overwrite(self, choice):
        """Patch the overwrite question to press ``choice``; the texts asked go to ``asked``."""
        from geol_route_mapper.ui import area_library

        asked = []

        def press(box):
            asked.append(box.text())
            [button] = [b for b in box.buttons() if b.text() == choice]
            button.click()

        return asked, patch.object(area_library.QMessageBox, "exec_", press)

    def test_the_same_name_asks_and_overwrites(self):
        self.dock.add_area("north", (OTHER, "EPSG:6676"), shared=False)
        _, dialogs = self._register("矩形", "north")
        asked, answer = self._answer_overwrite("上書きする")
        with dialogs, answer:
            self.dock._on_add_area()
            self.dock._on_rect_selected(RECT)
        self.assertEqual(len(asked), 1)
        self.assertIn("north", asked[0])
        self.assertEqual(
            areas.list_areas(),
            [("north", False, [-43800.0, 27700.0, -43500.0, 28000.0], "EPSG:6676", None)],
        )
        self.assertEqual(self.dock.ex_range.extent, (RECT, "EPSG:6676"))

    def test_the_same_name_can_be_given_up_and_nothing_is_saved(self):
        self.dock.add_area("north", (OTHER, "EPSG:6676"), shared=False)
        _, dialogs = self._register("矩形", "north")
        asked, answer = self._answer_overwrite("やめる")
        with dialogs, answer:
            self.dock._on_add_area()
            self.dock._on_rect_selected(RECT)
        self.assertEqual(len(asked), 1)
        self.assertEqual(areas.list_areas()[0][2], [-43900.0, 27600.0, -43800.0, 27700.0])
        self.assertEqual(self.dock.ex_range.extent, (OTHER, "EPSG:6676"))

    def test_the_same_name_in_the_other_store_is_not_asked(self):
        self.dock.add_area("north", (OTHER, "EPSG:6676"), shared=True)
        _, dialogs = self._register("矩形", "north")
        asked, answer = self._answer_overwrite("やめる")
        with dialogs, answer:
            self.dock._on_add_area()
            self.dock._on_rect_selected(RECT)
        self.assertEqual(asked, [])
        self.assertEqual([(e[0], e[1]) for e in areas.list_areas()], [("north", False), ("north", True)])
        self.assertEqual(self.dock.area_combo.currentText(), "north")

    def test_an_empty_name_registers_nothing_and_leaves_the_ranges(self):
        _, dialogs = self._register("矩形", "  ")
        with dialogs:
            self.dock._on_add_area()
            self.dock._on_rect_selected(RECT)
        self.assertEqual(areas.list_areas(), [])
        self.assertIsNone(self.dock.bm_range.extent)

    def test_a_drawn_range_of_a_tab_still_goes_to_that_tab(self):
        from geol_route_mapper.ui import area_library

        with patch.object(area_library.QInputDialog, "getItem", return_value=("矩形", True)):
            self.dock._on_add_area()
        self.dock._start_rect_pick(self.dock.bm_range)  # the tab's own button wins
        self.dock._on_rect_selected(RECT)
        self.assertEqual(self.dock.bm_range.extent, (RECT, "EPSG:6676"))
        self.assertEqual(areas.list_areas(), [])


class TestAreaDeleteAndProject(_AreaCase):
    def test_delete_asks_and_goes_back_to_no_area(self):
        from geol_route_mapper.ui import area_library

        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        with patch.object(
            area_library.QMessageBox, "question", return_value=area_library.QMessageBox.No
        ):
            dock._on_remove_area()
        self.assertEqual(self._names(), ["north"])
        with patch.object(
            area_library.QMessageBox, "question", return_value=area_library.QMessageBox.Yes
        ):
            dock._on_remove_area()
        self.assertEqual(self._names(), [])
        self.assertEqual(dock.area_combo.currentText(), "指定なし")
        self.assertEqual(dock.area_combo.count(), 1)

    def test_the_choice_and_project_areas_come_back_with_the_project(self):
        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        dock.add_area(
            "camp", (RECT, "EPSG:6676"), shared=True, polygon=QgsGeometry.fromWkt(TRIANGLE)
        )
        path = os.path.join(self.folder, "p.qgz")
        self.assertTrue(QgsProject.instance().write(path))
        QgsProject.instance().clear()
        self.assertEqual(dock.area_combo.findText("north"), -1)
        self.assertGreaterEqual(dock.area_combo.findText("camp（共有）"), 0)
        self.assertEqual(dock.area_combo.currentText(), "指定なし")
        self.assertTrue(QgsProject.instance().read(path))
        self.assertGreaterEqual(dock.area_combo.findText("north"), 0)
        self.assertEqual(dock.area_combo.currentText(), "camp（共有）")
        self.assertIsNotNone(dock.ex_range.polygon)  # the polygon is kept with the range
        self.assertAlmostEqual(QgsGeometry.fromWkt(dock.ex_range.polygon[0]).area(), 320000.0)

    def test_how_each_range_was_set_comes_back_with_the_project(self):
        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        other = QgsRectangle(-43900, 27600, -43800, 27700)
        dock.ex_range.set_extent((other, "EPSG:6676"), choice="地図で指定")
        path = os.path.join(self.folder, "p.qgz")
        self.assertTrue(QgsProject.instance().write(path))
        QgsProject.instance().clear()
        self.assertTrue(QgsProject.instance().read(path))
        self.assertEqual(dock.bm_range.choice.currentText(), "調査範囲")
        self.assertEqual(dock.ex_range.extent[0], other)
        self.assertEqual(dock.ex_range.choice.currentText(), "地図で指定")

    def test_how_each_range_was_set_is_saved_by_a_fixed_key(self):
        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        dock.ex_range.set_extent((OTHER, "EPSG:6676"), choice="地図で指定")
        self.assertEqual(dock._input_state()["range_choices"], ["area", "map"])

    def test_a_project_that_saved_the_item_texts_still_opens(self):
        """Projects of the first version of the list saved the texts of the items."""
        import json

        from geol_route_mapper.ui.field_inputs import KEY, SCOPE

        dock = self.dock
        dock.ex_range.set_extent((OTHER, "EPSG:6676"), choice="地図で指定")
        state = dock._input_state()
        state["range_choices"] = ["全体", "地図で指定"]
        QgsProject.instance().writeEntry(SCOPE, KEY, json.dumps(state, ensure_ascii=False))
        dock._reset_inputs()
        dock._restore_inputs()
        self.assertEqual(dock.bm_range.choice.currentText(), "全体")
        self.assertEqual(dock.ex_range.extent[0], OTHER)
        self.assertEqual(dock.ex_range.choice.currentText(), "地図で指定")



class TestAreaExport(_AreaCase):
    """The chosen survey area goes to the map and to a GeoPackage."""

    def test_a_rectangle_area_becomes_one_named_polygon(self):
        layer = areas.area_layer("north", (1, 2, 3, 4), "EPSG:6676")
        self.assertTrue(layer.isValid())
        self.assertEqual(layer.crs().authid(), "EPSG:6676")
        features = list(layer.getFeatures())
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0]["name"], "north")
        self.assertEqual(features[0].geometry().boundingBox(), QgsRectangle(1, 2, 3, 4))
        self.assertAlmostEqual(features[0].geometry().area(), 4.0)

    def test_a_polygon_area_keeps_its_shape(self):
        layer = areas.area_layer("camp", (0, 0, 10, 10), "EPSG:6676", TRIANGLE)
        self.assertAlmostEqual(next(layer.getFeatures()).geometry().area(), 320000.0)

    def test_a_whisker_on_a_saved_outline_is_cut_off(self):
        # makeValid gives a polygon and a line here; the polygon must stay.
        spiked = (
            "Polygon((-43900 27600, -43300 27600, -43300 28000, -43100 28000,"
            " -43300 28000, -43300 28400, -43900 28400, -43900 27600))"
        )
        made = QgsGeometry.fromWkt(spiked).makeValid()
        self.assertEqual(QgsWkbTypes.flatType(made.wkbType()), QgsWkbTypes.GeometryCollection)
        layer = areas.area_layer("spur", (0, 0, 10, 10), "EPSG:6676", spiked)
        geometry = next(layer.getFeatures()).geometry()
        self.assertTrue(geometry.isGeosValid())
        self.assertAlmostEqual(geometry.area(), 480000.0)
        self.assertEqual(geometry.boundingBox(), QgsRectangle(-43900, 27600, -43300, 28400))

    def test_the_chosen_area_is_saved_and_added_to_the_map(self):
        from geol_route_mapper.ui import area_library

        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        path = os.path.join(self.folder, "north")  # the extension is added
        with patch.object(
            area_library.QFileDialog, "getSaveFileName", return_value=(path, "")
        ) as dialog:
            self.dock._on_export_area()
        self.assertTrue(dialog.call_args[0][2].endswith("north.gpkg"))
        self.assertTrue(os.path.exists(path + ".gpkg"))
        found = QgsProject.instance().mapLayersByName("north")
        self.assertEqual(len(found), 1)
        self.assertIn("north.gpkg", found[0].source())
        self.assertEqual(found[0].featureCount(), 1)
        self.assertEqual(found[0].crs().authid(), "EPSG:6676")

    def _export_as(self, path, choice=None):
        """Export with the file dialog giving ``path``; a question is answered with ``choice``."""
        from geol_route_mapper.ui import area_library

        asked = []

        def press(box):
            asked.append((box.text(), box.defaultButton().text()))
            [button] = [b for b in box.buttons() if b.text() == choice]
            button.click()

        with patch.object(area_library.QFileDialog, "getSaveFileName", return_value=(path, "")), \
                patch.object(area_library.QMessageBox, "exec_", press):
            self.dock._on_export_area()
        return asked

    def test_an_added_extension_asks_before_writing_into_a_file_that_exists(self):
        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        path = os.path.join(self.folder, "north")
        # The file dialog itself asked about "north.gpkg": no second question.
        self.assertEqual(self._export_as(path + ".gpkg"), [])
        self.assertEqual(len(QgsProject.instance().mapLayersByName("north")), 1)
        before = os.path.getmtime(path + ".gpkg")
        asked = self._export_as(path, "やめる")
        self.assertEqual(len(asked), 1)
        self.assertIn("north.gpkg", asked[0][0])
        self.assertEqual(asked[0][1], "やめる")  # the default is to stop
        self.assertEqual(os.path.getmtime(path + ".gpkg"), before)
        self.assertEqual(len(QgsProject.instance().mapLayersByName("north")), 1)
        self.assertEqual(len(self._export_as(path, "上書きする")), 1)
        self.assertEqual(len(QgsProject.instance().mapLayersByName("north")), 2)

    def test_an_added_extension_for_a_new_file_asks_nothing(self):
        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        path = os.path.join(self.folder, "north")
        self.assertEqual(self._export_as(path), [])
        self.assertTrue(os.path.exists(path + ".gpkg"))

    def test_the_saved_layer_is_added_unticked_so_it_is_not_printed(self):
        from geol_route_mapper.core import layer_select

        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        self._export_as(os.path.join(self.folder, "north.gpkg"))
        [saved] = QgsProject.instance().mapLayersByName("north")
        node = QgsProject.instance().layerTreeRoot().findLayer(saved.id())
        self.assertFalse(node.itemVisibilityChecked())
        self.assertNotIn(saved, layer_select.visible_layers(QgsProject.instance()))
        # Tab 3 still offers it, for a person who wants it in the print.
        self.dock._refresh_export_list()
        self.assertIn(saved.id(), [layer.id() for _, layer, _ in self.dock._export_entries()])
        self.dock._check_visible_layers()
        self.assertNotIn(saved.id(), self.dock._ticked_ids())

    def test_no_area_or_cancel_writes_nothing(self):
        from geol_route_mapper.ui import area_library

        bar = self.dock.iface.messageBar.return_value
        bar.reset_mock()
        with patch.object(area_library.QFileDialog, "getSaveFileName") as dialog:
            self.dock._on_export_area()
        dialog.assert_not_called()
        self.assertIn("選んでください", bar.pushMessage.call_args[0][1])
        self.dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        with patch.object(
            area_library.QFileDialog, "getSaveFileName", return_value=("", "")
        ):
            self.dock._on_export_area()
        self.assertEqual(QgsProject.instance().mapLayersByName("north"), [])

    def test_the_header_has_an_export_button(self):
        from qgis.PyQt.QtWidgets import QPushButton

        texts = [b.text() for b in self.dock.widget().findChildren(QPushButton)]
        self.assertIn("出力", texts)


if __name__ == "__main__":
    unittest.main()


class TestAreaChoiceOfEachRange(_AreaCase):
    OTHER = QgsRectangle(-43900, 27600, -43800, 27700)

    def _choose_area(self, selector):
        from test_range_selector import choose

        choose(selector, "調査範囲")

    def test_every_range_offers_the_survey_area_first(self):
        for selector in self.dock._selectors():
            self.assertEqual(selector.choice.itemText(0), "調査範囲")

    def test_choosing_it_puts_the_chosen_area_into_its_own_range(self):
        dock = self.dock
        dock.add_area(
            "camp", (RECT, "EPSG:6676"), shared=False, polygon=QgsGeometry.fromWkt(TRIANGLE)
        )
        for selector in dock._selectors():
            selector.set_extent((self.OTHER, "EPSG:6676"))
        self._choose_area(dock.bm_range)
        self.assertEqual(dock.bm_range.extent[0], QgsGeometry.fromWkt(TRIANGLE).boundingBox())
        self.assertIsNotNone(dock.bm_range.polygon)
        self.assertEqual(dock.bm_range.choice.currentText(), "調査範囲")
        self.assertEqual(dock.ex_range.extent[0], self.OTHER)  # the other range is left alone

    def test_with_no_area_chosen_the_range_stays_and_the_person_is_told(self):
        dock = self.dock
        dock.bm_range.set_extent((self.OTHER, "EPSG:6676"))
        with patch("geol_route_mapper.ui.area_library.notify_user") as told:
            self._choose_area(dock.bm_range)
        self.assertEqual(dock.bm_range.extent[0], self.OTHER)
        self.assertNotEqual(dock.bm_range.choice.currentText(), "調査範囲")
        told.assert_called_once()

    def test_choosing_an_area_above_the_tabs_shows_it_in_every_list(self):
        dock = self.dock
        dock.add_area("north", (RECT, "EPSG:6676"), shared=False)
        for selector in dock._selectors():
            self.assertEqual(selector.extent[0], RECT)
            self.assertEqual(selector.choice.currentText(), "調査範囲")
