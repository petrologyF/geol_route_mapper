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

    def test_three_buttons_state_label_and_map_frame(self):
        from qgis.PyQt.QtWidgets import QLineEdit, QPushButton

        _, dock = self._dock()
        box = dock.bm_range
        texts = [b.accessibleName() for b in box.findChildren(QPushButton)]
        self.assertEqual(texts[:3], ["地図で指定", "今の表示範囲", "全体"])
        self.assertEqual(box.findChildren(QLineEdit), [])  # no coordinate boxes
        self.assertEqual(
            box.label.text(), "範囲: DEM 全体"
        )
        self.assertIsNone(_outline(box))

        # Drag: the tool reports a rectangle and the frame appears.
        dock._start_rect_pick(box)
        dock._on_rect_selected(QgsRectangle(-43800, 27700, -43500, 28000))
        self.assertEqual(box.extent[0], QgsRectangle(-43800, 27700, -43500, 28000))
        self.assertEqual(box.label.text(), "範囲: 指定済み（約 0.3 km × 0.3 km）")
        self.assertIsNotNone(_outline(box))

        # The map view.
        canvas = dock.iface.mapCanvas()
        canvas.setExtent(QgsRectangle(-44000, 27500, -42000, 28500))
        box.use_canvas_extent()
        self.assertEqual(box.extent[0], canvas.extent())
        self.assertRegex(box.label.text(), r"^範囲: 指定済み（約 2\.0 km × \d\.\d km）$")

        # Back to the whole DEM: the label resets and the frame goes.
        box.set_extent(None)
        self.assertIsNone(box.extent)
        self.assertIn("DEM 全体", box.label.text())
        self.assertIsNone(_outline(box))

        dock._start_rect_pick(dock.ex_range)
        dock._on_rect_selected(QgsRectangle(-43900, 27600, -43700, 27800))
        self.assertIsNotNone(dock.ex_range.extent)
        self.assertTrue(dock.ex_range.label.text().startswith("範囲: 指定済み"))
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


if __name__ == "__main__":
    unittest.main()
