# -*- coding: utf-8 -*-
"""Typed / dragged processing ranges (T-046)."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import QgsProject, QgsRectangle  # noqa: E402


def _outline(box):
    """The outline of ``box`` in the "Target range" layer, or None."""
    from geol_route_mapper.core import map_layers

    layer = map_layers.managed_layer(map_layers.RANGE_PROPERTY)
    found = [] if layer is None else [f for f in layer.getFeatures() if f["key"] == box.frame_key]
    return found[0].geometry() if found else None


def choose(selector, text):
    """Pick ``text`` in the range list as a person would (``activated`` fires every time)."""
    index = selector.choice.findText(text)
    assert index >= 0, text
    selector.choice.setCurrentIndex(index)
    selector.choice.activated.emit(index)


class TestRange(unittest.TestCase):
    setUp = coords.TestDockLatLon.setUp  # X -44000..-43000, Y 27500..28500

    def _dock(self):
        from qgis.gui import QgsMapCanvas

        from geol_route_mapper.ui import main_dock

        canvas = QgsMapCanvas()
        canvas.setDestinationCrs(self.dem.crs())
        iface = MagicMock()
        iface.mapCanvas.return_value = canvas
        dock = main_dock.GeolRouteMapperDockWidget(iface)
        for combo in (dock.bm_dem_combo, dock.st_dem_combo, dock.ex_mb_dem_combo):
            combo.setLayer(self.dem)
        return main_dock, dock

    def test_choice_list_state_label_and_map_frame(self):
        from qgis.PyQt.QtWidgets import QLineEdit, QPushButton

        _, dock = self._dock()
        box = dock.bm_range
        self.assertEqual(box.findChildren(QPushButton), [])  # one list, no buttons
        self.assertEqual(box.findChildren(QLineEdit), [])  # no coordinate boxes
        self.assertEqual(
            box.label.text(), "対象範囲: DEM 全体（広い場合は範囲を絞ると高速です）"
        )
        self.assertIsNone(_outline(box))

        # Drag: the tool reports a rectangle and the frame appears.
        dock._start_rect_pick(box)
        dock._on_rect_selected(QgsRectangle(-43800, 27700, -43500, 28000))
        self.assertEqual(box.extent[0], QgsRectangle(-43800, 27700, -43500, 28000))
        self.assertEqual(box.label.text(), "対象範囲: 指定済み（約 0.3 km × 0.3 km）")
        self.assertIsNotNone(_outline(box))

        # The map view.
        canvas = dock.iface.mapCanvas()
        canvas.setExtent(QgsRectangle(-44000, 27500, -42000, 28500))
        box.use_canvas_extent()
        self.assertEqual(box.extent[0], canvas.extent())
        self.assertRegex(box.label.text(), r"^対象範囲: 指定済み（約 2\.0 km × \d\.\d km）$")

        # Back to the whole DEM: the label resets and the frame goes.
        box.set_extent(None)
        self.assertIsNone(box.extent)
        self.assertIn("DEM 全体", box.label.text())
        self.assertIsNone(_outline(box))

        dock._start_rect_pick(dock.ex_range)
        dock._on_rect_selected(QgsRectangle(-43900, 27600, -43700, 27800))
        self.assertIsNotNone(dock.ex_range.extent)
        self.assertTrue(dock.ex_range.label.text().startswith("出力する範囲: 指定済み"))
        # a guide only: neither printed nor exported
        from geol_route_mapper.core import layer_select, map_layers

        guide = map_layers.managed_layer(map_layers.RANGE_PROPERTY)
        self.assertNotIn(guide, layer_select.visible_layers(QgsProject.instance()))
        dock._refresh_export_list()
        self.assertNotIn(guide.id(), [layer.id() for _, layer, _ in dock._export_entries()])

    def test_basemap_is_limited_to_the_range(self):
        from geol_route_mapper.core import basemap_generator

        main_dock, dock = self._dock()
        dock.bm_fetch_roads.setChecked(False)
        dock.bm_range.set_extent(
            (QgsRectangle(-43800, 27700, -43500, 28000), "EPSG:6676")
        )
        messages = []
        with patch_ui("notify_user", lambda *a, **k: messages.append(a[2])
        ), patch.object(basemap_generator, "fetch_osm_roads", lambda *a, **k: None), patch_ui("default_trials_dir", lambda: os.path.join(self.tmp, "trials")
        ):
            dock._on_generate_basemap()
        self.assertIn("生成しました", messages[-1])
        layers = QgsProject.instance().mapLayers().values()
        made = [layer for layer in layers if layer.id() != self.dem.id()]
        self.assertTrue(made)
        for layer in made:
            extent = layer.extent()
            # Two DEM cells (10 m) of margin are kept around the rectangle.
            self.assertGreaterEqual(extent.xMinimum(), -43821, layer.name())
            self.assertLessEqual(extent.xMaximum(), -43479, layer.name())


class TestRangeChoice(unittest.TestCase):
    """The ways of setting a range are one drop-down list, like the DEM list."""

    setUp = coords.TestDockLatLon.setUp
    _dock = TestRange._dock

    def _items(self, selector):
        return [selector.choice.itemText(i) for i in range(selector.choice.count())]

    def test_the_items_and_their_order(self):
        _, dock = self._dock()
        self.assertEqual(self._items(dock.bm_range), ["調査範囲", "地図で指定", "今の表示範囲", "全体"])
        self.assertEqual(
            self._items(dock.ex_range),
            ["調査範囲", "地図で指定", "今の表示範囲", "全体", "ベースマップと同じ"],
        )
        for selector in (dock.bm_range, dock.ex_range):
            self.assertEqual(selector.choice.currentText(), "調査範囲")  # the starting item
            self.assertIsNone(selector.extent)  # the whole DEM until an area is chosen

    def test_choosing_the_map_starts_a_drag_each_time(self):
        from geol_route_mapper.ui.map_tools import RectangleTool

        _, dock = self._dock()
        box = dock.bm_range
        choose(box, "地図で指定")
        first = dock._rect_tool
        self.assertIsInstance(first, RectangleTool)
        self.assertIs(dock._rect_target, box)
        choose(box, "地図で指定")  # the same item again: a new drag
        self.assertIsInstance(dock._rect_tool, RectangleTool)
        self.assertIsNot(dock._rect_tool, first)
        self.assertEqual(box.choice.currentText(), "調査範囲")  # nothing is set until the drag ends
        dock._on_rect_selected(QgsRectangle(-43800, 27700, -43500, 28000))
        self.assertEqual(box.extent[0], QgsRectangle(-43800, 27700, -43500, 28000))
        self.assertEqual(box.choice.currentText(), "地図で指定")

    def test_the_map_view_and_the_whole_dem(self):
        _, dock = self._dock()
        box = dock.ex_range
        canvas = dock.iface.mapCanvas()
        canvas.setExtent(QgsRectangle(-44000, 27500, -42000, 28500))
        choose(box, "地図で指定")
        choose(box, "今の表示範囲")  # ends the drag that was waiting
        self.assertIsNone(dock._rect_tool)
        self.assertEqual(box.extent[0], canvas.extent())
        self.assertEqual(box.choice.currentText(), "今の表示範囲")
        canvas.setExtent(QgsRectangle(-43900, 27600, -43400, 28100))
        choose(box, "今の表示範囲")  # again, after moving the map
        self.assertEqual(box.extent[0], canvas.extent())
        choose(box, "全体")
        self.assertIsNone(box.extent)
        self.assertEqual(box.choice.currentText(), "全体")

    def test_a_choice_that_sets_nothing_leaves_the_list_as_it_was(self):
        _, dock = self._dock()
        box = dock.ex_range
        dock.iface.mapCanvas().setExtent(QgsRectangle(-44000, 27500, -42000, 28500))
        choose(box, "今の表示範囲")
        with patch("geol_route_mapper.ui.area_library.notify_user") as told:
            choose(box, "調査範囲")  # no survey area chosen above the tabs
        told.assert_called_once()
        self.assertEqual(box.choice.currentText(), "今の表示範囲")
        with patch_ui("notify_user") as told:
            choose(box, "ベースマップと同じ")  # no basemap made in this project yet
        told.assert_called_once()
        self.assertEqual(box.choice.currentText(), "今の表示範囲")

    def test_a_range_set_elsewhere_shows_how_it_was_set(self):
        _, dock = self._dock()
        box = dock.bm_range
        dock.iface.mapCanvas().setExtent(QgsRectangle(-44000, 27500, -42000, 28500))
        choose(box, "今の表示範囲")
        dock.dem_combo.layerChanged.emit(self.dem)  # the same range again
        self.assertEqual(box.choice.currentText(), "今の表示範囲")
        dock._restore_ranges([[-43800, 27700, -43500, 28000, "EPSG:6676"], None])
        self.assertEqual(box.choice.currentIndex(), -1)  # a saved range: not one of the items
        self.assertEqual(dock.ex_range.choice.currentText(), "調査範囲")  # back to the starting item

    def test_switching_the_dem_keeps_the_item_of_the_whole_dem(self):
        from qgis.core import QgsRasterLayer

        _, dock = self._dock()
        other = QgsRasterLayer(self.dem.source(), "dem_other")
        QgsProject.instance().addMapLayer(other)
        for box in dock._selectors():
            choose(box, "全体")
        dock.dem_combo.setLayer(other)  # every range is set again, unchanged
        dock.dem_combo.setLayer(self.dem)
        for box in dock._selectors():
            self.assertIsNone(box.extent)
            self.assertEqual(box.choice.currentText(), "全体")

    def test_the_starting_item_comes_back_for_the_whole_dem(self):
        _, dock = self._dock()
        box = dock.bm_range
        choose(box, "全体")
        dock._reset_inputs()  # a new project
        self.assertEqual(box.choice.currentText(), "調査範囲")
        box.set_extent((QgsRectangle(-43800, 27700, -43500, 28000), "EPSG:6676"), choice="地図で指定")
        dock._restore_ranges([None, None])  # from a drawn range back to the whole DEM
        self.assertIsNone(box.extent)
        self.assertEqual(box.choice.currentText(), "調査範囲")

    def test_every_item_has_a_fixed_key(self):
        _, dock = self._dock()
        for box, last in ((dock.bm_range, []), (dock.ex_range, ["basemap"]), (dock.st_range, ["basemap"])):
            keys = [box.choice.itemData(i) for i in range(box.choice.count())]
            self.assertEqual(keys, ["area", "map", "canvas", "whole"] + last)
        choose(dock.ex_range, "全体")
        self.assertEqual(dock.ex_range.shown_key, "whole")


if __name__ == "__main__":
    unittest.main()
