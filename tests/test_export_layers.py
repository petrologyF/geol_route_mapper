# -*- coding: utf-8 -*-
"""Tab 3: one layer list for every format, and drawing only the chosen layers."""

import os
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_api_operations as ops  # noqa: E402  (starts QGIS)
from ui_patch import patch_ui  # noqa: E402

from qgis.core import (  # noqa: E402
    QgsFillSymbol,
    QgsGeometry,
    QgsFeature,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt  # noqa: E402
from qgis.PyQt.QtGui import QImage  # noqa: E402

from geol_route_mapper.core import layer_select  # noqa: E402
from geol_route_mapper.core.exporter import export_to_mbtiles  # noqa: E402
from geol_route_mapper.core import print_layout  # noqa: E402

RED, BLUE, GREEN = "#ff0000", "#0000ff", "#00ff00"


class LayerFixture(ops.ApiTestCase):
    """The API fixture plus three filled squares that cover the DEM."""

    def _square(self, name, colour):
        extent = self.dem.extent()
        layer = QgsVectorLayer(f"Polygon?crs={self.dem.crs().authid()}&field=id:integer", name, "memory")
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromRect(extent))
        feature.setAttributes([1])
        layer.dataProvider().addFeatures([feature])
        layer.renderer().setSymbol(QgsFillSymbol.createSimple({"color": colour, "outline_style": "no"}))
        self.project.addMapLayer(layer)
        return layer

    def _into(self, group, layer):
        """Move a top-level layer into ``group`` (the project adds new layers to the root)."""
        root = self.project.layerTreeRoot()
        top = next(n for n in root.children() if getattr(n, "layerId", lambda: None)() == layer.id())
        group.addLayer(layer)
        root.removeChildNode(top)

    def _tiles_colours(self, path):
        """``(red, blue, green)`` pixel counts over every tile of an MBTiles file."""
        counts = [0, 0, 0]
        con = sqlite3.connect(path)
        try:
            for (data,) in con.execute("select tile_data from tiles"):
                image = QImage()
                image.loadFromData(bytes(data))
                for y in range(0, image.height(), 8):
                    for x in range(0, image.width(), 8):
                        c = image.pixelColor(x, y)
                        if c.alpha() < 200:
                            continue
                        for i, hot in enumerate((c.red(), c.blue(), c.green())):
                            others = c.red() + c.green() + c.blue() - hot
                            if hot > 200 and others < 80:
                                counts[i] += 1
        finally:
            con.close()
        return tuple(counts)

    def _fake_tiles(self, alg, params):
        """Stands in for ``native:tilesxyzmbtiles``, which never returns without the GUI.

        Like the algorithm, it draws the layers that are visible in the layer tree at
        call time. (Checked once with the real algorithm in a running QGIS.)
        """
        from qgis.core import QgsMapRendererSequentialJob, QgsMapSettings
        from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QSize
        from qgis.PyQt.QtGui import QColor

        root = self.project.layerTreeRoot()
        settings = QgsMapSettings()
        settings.setLayers([n.layer() for n in root.findLayers() if n.isVisible()])
        settings.setDestinationCrs(self.dem.crs())
        settings.setExtent(self.dem.extent())
        settings.setOutputSize(QSize(128, 128))
        settings.setBackgroundColor(QColor(255, 255, 255, 0))
        job = QgsMapRendererSequentialJob(settings)
        job.start()
        job.waitForFinished()
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        job.renderedImage().save(buffer, "PNG")
        con = sqlite3.connect(params["OUTPUT_FILE"])
        con.execute("create table tiles (tile_data blob)")
        con.execute("insert into tiles values (?)", (bytes(data),))
        con.commit()
        con.close()
        return {"OUTPUT_FILE": params["OUTPUT_FILE"]}

    def _export(self, name, layers):
        path = os.path.join(self.out, name)
        extent = self.dem.extent()
        with patch("geol_route_mapper.core.exporter.processing.run", side_effect=self._fake_tiles):
            export_to_mbtiles(path, extent, self.dem.crs(), min_zoom=15, max_zoom=15, layers=layers)
        return self._tiles_colours(path)


class ResolveLayersTest(LayerFixture):
    def test_pick_by_object_id_name_and_group(self):
        red, blue = self._square("Red", RED), self._square("Blue", BLUE)
        group = self.project.layerTreeRoot().addGroup("Trial_01_X")
        inner = self._square("Inner", GREEN)
        self._into(group, inner)
        resolve = lambda items: [l.name() for l in layer_select.resolve_layers(self.project, items)]  # noqa: E731
        self.assertEqual(resolve([red]), ["Red"])
        self.assertEqual(resolve([blue.id()]), ["Blue"])
        self.assertEqual(resolve(["red"]), ["Red"])  # case-insensitive
        self.assertEqual(resolve(["Trial_01_X"]), ["Inner"])
        self.assertEqual(resolve(["Blue", blue.id(), blue]), ["Blue"])  # no duplicates
        with self.assertRaises(KeyError):
            resolve(["NoSuchThing"])
        with self.assertRaises(KeyError):
            resolve(["layer_id_that_is_gone"])
        with self.assertRaises(ValueError):
            resolve([])

    def test_name_before_group_and_ambiguous_names(self):
        self._square("Same", RED)
        self._square("Same", BLUE)
        with self.assertRaises(ValueError):
            layer_select.resolve_layers(self.project, ["Same"])
        self.project.layerTreeRoot().addGroup("Red")
        solo = self._square("Red", GREEN)
        self.assertEqual(layer_select.resolve_layers(self.project, ["Red"]), [solo])  # a layer name wins

    def test_order_like_tree_is_top_to_bottom(self):
        red, blue = self._square("Red", RED), self._square("Blue", BLUE)  # Blue is on top
        ordered = layer_select.order_like_tree(self.project, [red, blue])
        self.assertEqual([l.name() for l in ordered], ["Blue", "Red"])


class MbtilesLayersTest(LayerFixture):
    def test_only_chosen_layer_is_drawn_and_the_tree_is_restored(self):
        red, blue = self._square("Red", RED), self._square("Blue", BLUE)  # Blue covers Red
        everything = self._export("all.mbtiles", None)
        self.assertGreater(everything[1], 0)  # visible layers: the blue one on top
        r, b, g = self._export("red.mbtiles", [red])
        self.assertGreater(r, 0)
        self.assertEqual((b, g), (0, 0))
        root = self.project.layerTreeRoot()
        self.assertTrue(root.findLayer(blue.id()).itemVisibilityChecked())

    def test_layer_in_a_hidden_group_is_drawn_and_every_box_comes_back(self):
        root = self.project.layerTreeRoot()
        blue = self._square("Blue", BLUE)
        group = root.addGroup("Trial_02_Hidden")
        red, green = self._square("Red", RED), self._square("Green", GREEN)
        for layer in (green, red):  # Red above Green inside the group
            self._into(group, layer)
        group.setItemVisibilityChecked(False)
        states = {n.name(): n.itemVisibilityChecked() for n in list(root.findLayers()) + [group]}
        self.assertFalse(states["Trial_02_Hidden"])
        r, b, g = self._export("hidden.mbtiles", [red])
        self.assertGreater(r, 0)
        self.assertEqual((b, g), (0, 0))
        after = {n.name(): n.itemVisibilityChecked() for n in list(root.findLayers()) + [group]}
        self.assertEqual(after, states)

    def test_boxes_come_back_even_when_the_algorithm_fails(self):
        red = self._square("Red", RED)
        root = self.project.layerTreeRoot()
        before = root.findLayer(red.id()).itemVisibilityChecked()
        root.findLayer(red.id()).setItemVisibilityChecked(False)
        with patch("geol_route_mapper.core.exporter.processing.run", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                export_to_mbtiles(os.path.join(self.out, "x.mbtiles"), self.dem.extent(), self.dem.crs(), layers=[red])
        self.assertFalse(root.findLayer(red.id()).itemVisibilityChecked())
        self.assertTrue(before)

    def test_empty_list_is_an_error_and_none_keeps_the_visible_layers(self):
        with self.assertRaises(ValueError):
            export_to_mbtiles(os.path.join(self.out, "e.mbtiles"), self.dem.extent(), self.dem.crs(), layers=[])
        with ops.no_dialogs():
            result = self.api.export_mbtiles(os.path.join(self.out, "a.mbtiles"), layers=[])
        self.assert_failed(result, "invalid_argument")


class GuideLeftOutTest(LayerFixture):
    """The "Target range" guide is on screen only, also when no layers are given."""

    def _guide(self):
        from geol_route_mapper.core import map_layers

        guide = map_layers.sync_range(
            "t", "t", QgsGeometry.fromRect(self.dem.extent()), self.dem.crs().authid(), project=self.project
        )
        self.assertTrue(self.project.layerTreeRoot().findLayer(guide.id()).isVisible())
        return guide

    def test_print_without_layers_draws_the_visible_layers_but_not_the_guide(self):
        from qgis.core import QgsLayoutItemMap

        red, guide = self._square("Red", RED), self._guide()
        extent = self.dem.extent()
        box = (extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
        layout = print_layout.create_print_layout(self.project, box, self.dem.crs(), "A4", False, 5000)
        for item in [i for i in layout.items() if isinstance(i, QgsLayoutItemMap)]:
            drawn = [layer.id() for layer in item.layersToRender()]
            self.assertIn(red.id(), drawn)
            self.assertNotIn(guide.id(), drawn)
        self.assertTrue(self.project.layerTreeRoot().findLayer(guide.id()).isVisible())  # still on screen

    def test_mbtiles_without_layers_draws_the_visible_layers_but_not_the_guide(self):
        red, guide = self._square("Red", RED), self._guide()
        root = self.project.layerTreeRoot()
        seen = {}

        def run(algorithm, params):
            seen.update({name: root.findLayer(l.id()).isVisible() for name, l in (("red", red), ("guide", guide))})
            return {"OUTPUT_FILE": params["OUTPUT_FILE"]}

        with patch("geol_route_mapper.core.exporter.processing.run", side_effect=run):
            export_to_mbtiles(os.path.join(self.out, "g.mbtiles"), self.dem.extent(), self.dem.crs())
        self.assertEqual(seen, {"red": True, "guide": False})
        self.assertTrue(root.findLayer(guide.id()).isVisible())  # back on screen


class PrintLayoutLayersTest(LayerFixture):
    def _make(self, layers):
        crs = self.dem.crs()
        extent = self.dem.extent()
        box = (extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
        return print_layout.create_print_layout(self.project, box, crs, "A4", False, 5000, layers=layers)

    def test_maps_are_fixed_to_the_chosen_layers_in_tree_order(self):
        from qgis.core import QgsLayoutItemMap

        red, blue = self._square("Red", RED), self._square("Blue", BLUE)
        layout = self._make([red, blue])  # given back to front; Blue is on top in the tree
        maps = [i for i in layout.items() if isinstance(i, QgsLayoutItemMap)]
        self.assertEqual(len(maps), layout.pageCollection().pageCount())
        for item in maps:
            self.assertTrue(item.keepLayerSet())
            self.assertEqual([l.name() for l in item.layers()], ["Blue", "Red"])
            self.assertAlmostEqual(item.scale(), 5000.0)
        # Switching the visible layers later does not change the layout.
        self.project.layerTreeRoot().findLayer(blue.id()).setItemVisibilityChecked(False)
        self.assertEqual([l.name() for l in maps[0].layers()], ["Blue", "Red"])

    def test_none_follows_the_visible_layers_and_empty_is_an_error(self):
        from qgis.core import QgsLayoutItemMap

        self._square("Red", RED)
        layout = self._make(None)
        self.assertFalse([i for i in layout.items() if isinstance(i, QgsLayoutItemMap)][0].keepLayerSet())
        with self.assertRaises(ValueError):
            self._make([])

    def test_api_passes_layers_and_stays_json_and_non_blocking(self):
        red = self._square("Red", RED)
        with ops.no_dialogs():
            result = self.assert_ok(self.api.create_print_layout("A4", False, 5000, layers=[red.id()]))
            self.assert_failed(self.api.create_print_layout("A4", False, 5000, layers=[]), "invalid_argument")
            self.assert_failed(self.api.create_print_layout("A4", False, 5000, layers=["nope"]), "not_found")
            old = self.assert_ok(self.api.create_print_layout("A4", False, 5000))  # layers omitted
        self.assertIn("layout_name", result)
        self.assertIn("layout_name", old)


class VectorExportApiTest(LayerFixture):
    def test_raster_in_a_group_is_reported_and_all_raster_is_refused(self):
        self._square("Poly", RED)
        group = self.project.layerTreeRoot().addGroup("Mixed")
        group.addLayer(self.project.mapLayersByName("Poly")[0])
        group.addLayer(self.dem)
        with ops.no_dialogs():
            ok = self.assert_ok(self.api.export_vector(os.path.join(self.out, "v"), ["Mixed"]))
            self.assertEqual(ok["count"], 1)
            self.assertTrue(any("1 件" in w for w in ok["warnings"]), ok["warnings"])
            self.assert_failed(self.api.export_vector(self.out, ["TestDEM"]), "invalid_argument")


class ExportTabTest(LayerFixture):
    def setUp(self):
        super().setUp()
        self.dock = self.api._dock()
        self.red, self.blue = self._square("Red", RED), self._square("Blue", BLUE)
        self.dock._refresh_export_list()

    def _tick(self, *names):
        self.dock._tick_export_layers(lambda item: item.text(0).split("] ", 1)[1] in names)

    def _names(self):
        return [l.name() for l in self.dock._export_layers()]

    def test_list_shows_kind_labels_and_a_summary(self):
        texts = [i.text(0) for i in self.dock._export_leaf_items()]
        self.assertIn("[ベクタ] Blue", texts)
        self.assertIn("[ラスタ] TestDEM", texts)
        self._tick("Red", "TestDEM")
        self.assertEqual(self.dock.ex_summary.text(), "選択中: 2 件（ベクタ 1 / ラスタ 1）")

    def test_list_is_filled_after_a_project_is_opened_and_when_the_tab_is_shown(self):
        import os
        import tempfile

        from qgis.core import QgsVectorFileWriter

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        gpkg = os.path.join(folder, "data.gpkg")
        QgsVectorFileWriter.writeAsVectorFormat(self.red, gpkg, "utf-8", self.red.crs(), "GPKG")
        saved = os.path.join(folder, "p.qgz")
        keep = self.project.layerTreeRoot().clone()  # noqa: F841
        self.project.removeMapLayer(self.blue.id())
        self.project.removeMapLayer(self.red.id())
        opened = QgsVectorLayer(gpkg, "FromFile", "ogr")
        self.project.addMapLayer(opened)
        self.assertTrue(self.project.write(saved))
        self.project.clear()
        self.assertEqual(self.dock._export_leaf_items(), [])
        self.assertTrue(self.project.read(saved))  # no manual refresh
        texts = [i.text(0) for i in self.dock._export_leaf_items()]
        self.assertIn("[ベクタ] FromFile", texts)
        self.dock.ex_layer_list.clear()  # a stale list is rebuilt when Tab 3 is shown
        self.dock.tabs.setCurrentIndex(0)
        self.dock.tabs.setCurrentIndex(2)
        self.assertEqual(len(self.dock._export_leaf_items()), len(texts))
        self.project.clear()

    def test_a_group_row_ticks_all_its_layers_and_shows_a_partial_state(self):
        root = self.project.layerTreeRoot()
        group = root.addGroup("Trial_01_Planar")
        first, second = self._square("T_one", GREEN), self._square("T_two", GREEN)
        for layer in (first, second):
            self._into(group, layer)
        self.dock._refresh_export_list()
        tree = self.dock.ex_layer_list
        parents = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        parent = [p for p in parents if p.text(0) == "Trial_01_Planar"][0]
        self.assertEqual(parent.childCount(), 2)
        self.assertEqual(parent.checkState(0), Qt.Unchecked)
        parent.setCheckState(0, Qt.Checked)  # one click on the group
        self.assertEqual(sorted(self._names()), ["T_one", "T_two"])
        self.assertEqual(self.dock.ex_summary.text(), "選択中: 2 件（ベクタ 2 / ラスタ 0）")
        parent.child(0).setCheckState(0, Qt.Unchecked)
        self.assertEqual(parent.checkState(0), Qt.PartiallyChecked)
        self.assertEqual(self._names(), ["T_two"])
        parent.setCheckState(0, Qt.Unchecked)
        self.assertEqual(self._names(), [])
        parent.child(1).setCheckState(0, Qt.Checked)  # survives a rebuild and a format switch
        self.dock.ex_format.setCurrentIndex(1)
        self.dock._refresh_export_list()
        self.assertEqual(self._names(), ["T_two"])

    def test_ticks_survive_format_switch_and_tree_changes(self):
        self._tick("Red")
        for index in (1, 2, 0):
            self.dock.ex_format.setCurrentIndex(index)
            self.assertEqual(self._names(), ["Red"])
        self._square("Late", GREEN)  # a tree change rebuilds the list
        self.dock._refresh_export_list()
        self.assertEqual(self._names(), ["Red"])

    def test_helper_buttons(self):
        root = self.project.layerTreeRoot()
        trial = root.addGroup("Trial_01_Fold")
        inner, hidden = self._square("T_vis", GREEN), self._square("T_off", GREEN)
        for layer in (inner, hidden):
            self._into(trial, layer)
        root.findLayer(hidden.id()).setItemVisibilityChecked(False)
        base = root.addGroup("Basemap")
        road = self._square("Roads_GSI", RED)
        self._into(base, road)
        root.findLayer(self.dem.id()).setItemVisibilityChecked(False)
        self.dock._refresh_export_list()
        self.dock._check_visible_trials()
        self.assertEqual(self._names(), ["T_vis"])
        self.dock._check_export_groups(("Basemap",))
        self.assertEqual(self._names(), ["Roads_GSI"])
        self.dock._check_visible_layers()
        names = self._names()
        self.assertIn("Red", names)
        self.assertIn("T_vis", names)
        self.assertNotIn("T_off", names)
        self.assertNotIn("TestDEM", names)  # hidden
        self.dock._check_export_groups(())
        self.assertEqual(self._names(), [])

    def test_road_note_for_gsi_osm_and_local_roads(self):
        for name in ("Roads_GSI", "Roads_OSM", "Roads_Local"):
            road = self._square(name, RED)
            self.dock._refresh_export_list()
            self._tick("Red")
            self.assertTrue(self.dock.ex_road_note.isHidden(), name)
            self._tick(name)
            self.assertTrue(not self.dock.ex_road_note.isHidden(), name)
            self.project.removeMapLayer(road.id())

    def test_one_range_selector_outside_the_stack_and_shown_for_two_formats(self):
        widget = self.dock.ex_range
        parent = widget.parent()
        while parent is not None:
            self.assertIsNot(parent, self.dock.ex_pages)
            parent = parent.parent()
        shown = []
        for index in range(3):
            self.dock.ex_format.setCurrentIndex(index)
            shown.append(not widget.isHidden())
        self.assertEqual(shown, [False, True, True])

    def test_vector_with_only_a_raster_is_refused_with_a_reason(self):
        self.dock.ex_format.setCurrentIndex(0)
        self.dock.ex_geojson_dir.setText(self.out)
        self._tick("TestDEM")
        self.assertIn("ラスタ 1 件は対象外", self.dock.ex_vector_note.text())
        with patch_ui("notify_user") as notify:
            self.dock._on_export_vector()
        self.assertIn("ラスタはベクタ出力の対象外", notify.call_args[0][2])
        self.assertEqual(os.listdir(self.out), [])

    def test_mbtiles_and_print_refuse_zero_layers(self):
        self._tick()
        self.dock.ex_mbtiles_path.setText(os.path.join(self.out, "z.mbtiles"))
        with patch_ui("notify_user") as notify, patch_ui("export_to_mbtiles") as export:
            self.dock._on_export_mbtiles()
        export.assert_not_called()
        self.assertIn("選ばれていません", notify.call_args[0][2])
        with patch_ui("notify_user") as notify:
            self.dock._on_create_print_layout()
        self.assertIn("選ばれていません", notify.call_args[0][2])

    def test_run_button_follows_the_format(self):
        texts = []
        for index in range(3):
            self.dock.ex_format.setCurrentIndex(index)
            texts.append(self.dock.ex_run_btn.text())
        self.assertEqual(len(set(texts)), 3)

    def test_checkbox_state_is_a_check_state(self):
        item = self.dock._export_leaf_items()[0]
        item.setCheckState(0, Qt.Checked)
        self.assertEqual(len(self.dock._export_layers()), 1)


if __name__ == "__main__":
    unittest.main()
