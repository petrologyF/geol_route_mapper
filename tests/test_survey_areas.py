# -*- coding: utf-8 -*-
"""Named survey areas: register on the map, choose above the tabs, keep, delete."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsGeometry, QgsProject, QgsRectangle  # noqa: E402
from qgis.PyQt import sip  # noqa: E402
from qgis.PyQt.QtCore import QSettings  # noqa: E402

from geol_route_mapper.core import areas  # noqa: E402

# Inside the test DEM (X -44000..-43000, Y 27500..28500, EPSG:6676).
RECT = QgsRectangle(-43800, 27700, -43500, 28000)
TRIANGLE = "Polygon ((-43900 27600, -43100 27600, -43500 28400, -43900 27600))"


class _AreaCase(unittest.TestCase):
    def setUp(self):
        coords.TestDockLatLon.setUp(self)
        previous = QSettings().value(areas.SETTINGS_KEY, "")
        self.addCleanup(QSettings().setValue, areas.SETTINGS_KEY, previous)
        QSettings().setValue(areas.SETTINGS_KEY, "")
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

    def test_broken_stored_text_reads_as_no_areas(self):
        QSettings().setValue(areas.SETTINGS_KEY, "not json")
        self.assertEqual(areas.list_areas(), [])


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
        labels = [form.itemAt(row, QFormLayout.LabelRole).widget().text() for row in range(2)]
        self.assertEqual(labels, ["調査範囲:", "入力DEM:"])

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


class TestAreaButtonOfEachRange(_AreaCase):
    OTHER = QgsRectangle(-43900, 27600, -43800, 27700)

    def _button(self, selector):
        from qgis.PyQt.QtWidgets import QPushButton

        found = [b for b in selector.findChildren(QPushButton) if b.text() == "調査範囲"]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_every_range_offers_the_survey_area(self):
        for selector in self.dock._selectors():
            self._button(selector)

    def test_the_button_puts_the_chosen_area_into_its_own_range(self):
        dock = self.dock
        dock.add_area(
            "camp", (RECT, "EPSG:6676"), shared=False, polygon=QgsGeometry.fromWkt(TRIANGLE)
        )
        for selector in dock._selectors():
            selector.set_extent((self.OTHER, "EPSG:6676"))
        self._button(dock.bm_range).click()
        self.assertEqual(dock.bm_range.extent[0], QgsGeometry.fromWkt(TRIANGLE).boundingBox())
        self.assertIsNotNone(dock.bm_range.polygon)
        self.assertEqual(dock.ex_range.extent[0], self.OTHER)  # the other range is left alone

    def test_with_no_area_chosen_the_range_stays_and_the_person_is_told(self):
        dock = self.dock
        dock.bm_range.set_extent((self.OTHER, "EPSG:6676"))
        with patch("geol_route_mapper.ui.area_library.notify_user") as told:
            self._button(dock.bm_range).click()
        self.assertEqual(dock.bm_range.extent[0], self.OTHER)
        told.assert_called_once()

    def test_the_basemap_range_has_the_area_in_place_of_the_polygon(self):
        from qgis.PyQt.QtWidgets import QPushButton

        texts = [b.text() for b in self.dock.bm_range.findChildren(QPushButton)]
        self.assertEqual(texts, ["地図で指定", "今の表示範囲", "全体", "調査範囲"])
        self.assertIn("多角形で指定", [b.text() for b in self.dock.ex_range.findChildren(QPushButton)])
