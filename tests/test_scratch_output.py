# -*- coding: utf-8 -*-
"""One check box makes the basemap, trials and compositions as scratch (memory) layers."""

import glob
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_persistence_and_picking as picking  # noqa: E402  (starts QGIS)
import test_composition as tc  # noqa: E402
import test_composition_progress as progress_tests  # noqa: E402
from test_api_operations import no_dialogs  # noqa: E402

from qgis.core import (  # noqa: E402
    QgsFeature,
    QgsGeometry,
    QgsLineSymbol,
    QgsPointXY,
    QgsProject,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QCoreApplication  # noqa: E402

from geol_route_mapper.core import basemap_generator  # noqa: E402
from geol_route_mapper.core.persistence import is_temporary  # noqa: E402
from geol_route_mapper.ui import composition_panel  # noqa: E402


def _lines(name, count):
    layer = QgsVectorLayer("LineString?crs=EPSG:6676&field=ELEV:double", name, "memory")
    features = []
    for i in range(count):
        feature = QgsFeature(layer.fields())
        feature.setGeometry(
            QgsGeometry.fromPolylineXY([QgsPointXY(i, 0), QgsPointXY(i, 10)])
        )
        feature.setAttributes([float(10 * i)])
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    return layer


def _group_layers(name):
    group = QgsProject.instance().layerTreeRoot().findGroup(name)
    assert group is not None, name
    return [node.layer() for node in group.findLayers()]


class TestScratchCopies(unittest.TestCase):
    def test_copy_keeps_features_name_style_and_properties_in_memory(self):
        from geol_route_mapper.core.persistence import scratch_copies

        source = _lines("Contours", 3)
        source.setRenderer(
            QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": "#00AA55"}))
        )
        source.setCustomProperty("geol_route_mapper/contour_role", "index")
        (copy,) = scratch_copies([source])
        self.assertEqual(copy.providerType(), "memory")
        self.assertEqual(copy.name(), "Contours")
        self.assertEqual(copy.featureCount(), 3)
        self.assertEqual(copy.crs().authid(), "EPSG:6676")
        self.assertEqual(copy.renderer().symbol().color().name().upper(), "#00AA55")
        self.assertEqual(copy.customProperty("geol_route_mapper/contour_role"), "index")

    def test_a_filtered_layer_keeps_only_its_features(self):
        from geol_route_mapper.core.persistence import scratch_copies

        source = _lines("Contours", 4)
        self.assertTrue(source.setSubsetString('"ELEV" >= 20'))
        (copy,) = scratch_copies([source])
        self.assertEqual(copy.featureCount(), 2)

    def test_none_and_invalid_layers_are_left_out_like_when_saving(self):
        from geol_route_mapper.core.persistence import scratch_copies

        invalid = QgsVectorLayer("missing.gpkg", "x", "ogr")
        self.assertEqual(scratch_copies([None, invalid]), [])


class TestScratchBox(unittest.TestCase):
    setUp = picking.TestPersistenceAndPicking.setUp  # 100 x 100 DEM in self.tmp
    _dock = picking.TestPersistenceAndPicking._dock

    def _saved_project(self):
        project = QgsProject.instance()
        self.assertTrue(project.write(os.path.join(self.tmp, "survey.qgz")))
        return project, os.path.join(self.tmp, "survey_geol")

    def test_box_is_off_by_default_and_saved_with_the_project(self):
        from geol_route_mapper.ui.field_inputs import SAVED_WIDGETS

        project, _ = self._saved_project()
        _, dock = self._dock()
        self.assertFalse(dock.scratch_output.isChecked())
        self.assertIn("scratch_output", SAVED_WIDGETS)
        self.assertTrue(dock.scratch_output.toolTip())
        dock.scratch_output.setChecked(True)
        self.assertTrue(project.write())
        project.clear()
        self.assertFalse(dock.scratch_output.isChecked())  # a new project starts clean
        self.assertTrue(project.read(os.path.join(self.tmp, "survey.qgz")))
        self.assertTrue(dock.scratch_output.isChecked())

    def test_trial_is_drawn_as_scratch_layers_without_any_file(self):
        _, folder = self._saved_project()
        _, dock = self._dock()
        trials = os.path.join(self.tmp, "trials")
        dock.scratch_output.setChecked(True)
        messages = []
        with patch_ui("notify_user", lambda *a, **k: messages.append(a[2])), patch_ui(
            "default_trials_dir", lambda: trials
        ):
            dock.st_radio_planar.setChecked(True)
            dock.st_coord_mode.setCurrentIndex(1)
            dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "40"})
            dock._refresh_reference()
            dock._on_run_structure_model()
        self.assertIn("一時スクラッチ", messages[-1])
        self.assertNotIn("保存しました", messages[-1])
        layers = _group_layers("Trial_01_Planar")
        self.assertEqual(len(layers), 3)
        for layer in layers:
            self.assertEqual(layer.providerType(), "memory", layer.name())
            self.assertTrue(layer.isValid() and layer.featureCount() > 0, layer.name())
        self.assertFalse(os.path.exists(folder))  # no GeoPackage, no trial JSON
        self.assertFalse(os.path.exists(trials))
        self.assertIsNone(dock._last_trial["json_path"])

    def _generate(self, dock):
        messages = []
        with patch_ui("notify_user", lambda *a, **k: messages.append(a[2])), patch.object(
            basemap_generator, "fetch_osm_roads", lambda *a, **k: None
        ):
            dock._on_generate_basemap()
        return messages

    def test_basemap_is_made_of_scratch_layers_and_writes_no_file(self):
        project, folder = self._saved_project()
        _, dock = self._dock()
        dock.bm_dem_combo.setLayer(self.dem)
        dock.bm_fetch_roads.setChecked(False)
        dock.scratch_output.setChecked(True)
        before = set(glob.glob(os.path.join(tempfile.gettempdir(), "geol_contours_*")))
        messages = self._generate(dock)
        self.assertIn("一時スクラッチ", messages[-1])
        QCoreApplication.processEvents()
        layers = _group_layers("Basemap")
        self.assertTrue(layers)
        for layer in layers:
            self.assertEqual(layer.providerType(), "memory", layer.name())
            self.assertTrue(layer.isValid() and layer.featureCount() > 0, layer.name())
            self.assertTrue(basemap_generator.contour_role(layer), layer.name())
        self.assertFalse(os.path.exists(folder))
        # The contour files were only a step: their temporary folders are gone again.
        after = set(glob.glob(os.path.join(tempfile.gettempdir(), "geol_contours_*")))
        self.assertEqual(after - before, set())

    def test_basemap_rasters_go_to_a_temporary_folder(self):
        _, folder = self._saved_project()
        _, dock = self._dock()
        dock.bm_dem_combo.setLayer(self.dem)
        dock.bm_fetch_roads.setChecked(False)
        dock.bm_fill_nodata.setChecked(True)
        dock.scratch_output.setChecked(True)
        used = {}

        def fill(dem, distance, output_dir=None, iface=None):
            used["folder"] = output_dir
            return dem

        with patch.object(basemap_generator, "fill_nodata", fill):
            self._generate(dock)
        self.assertTrue(is_temporary(used["folder"]), used["folder"])
        self.assertFalse(os.path.exists(folder))

    def test_without_the_box_the_basemap_is_still_saved(self):
        _, folder = self._saved_project()
        _, dock = self._dock()
        dock.bm_dem_combo.setLayer(self.dem)
        dock.bm_fetch_roads.setChecked(False)
        self._generate(dock)
        self.assertTrue(os.path.isfile(os.path.join(folder, "basemap.gpkg")))
        for layer in _group_layers("Basemap"):
            self.assertNotEqual(layer.providerType(), "memory", layer.name())


class TestScratchComposition(tc.CompositionCase):
    def setUp(self):
        super().setUp()
        self.load(tc.fs.UnconformityCase())
        self.addCleanup(self.dock.scratch_output.setChecked, False)
        self.dock.scratch_output.setChecked(True)
        self.folder = os.path.join(self.tmp.name, "project_geol")

    def _records(self):
        return sorted(glob.glob(os.path.join(self.folder, "**", "*.json"), recursive=True))

    def test_composition_from_the_button_is_scratch_and_writes_no_record(self):
        progress_tests.FakeDialog.cancel_at, progress_tests.FakeDialog.seen = None, []
        with patch.object(composition_panel, "QProgressDialog", progress_tests.FakeDialog), patch.object(
            self.dock, "_confirm_composition", return_value=True
        ):
            self.dock._on_compose_clicked()
        layers = _group_layers("Composite_01")
        self.assertTrue(layers)
        for layer in layers:
            self.assertEqual(layer.providerType(), "memory", layer.name())
            self.assertTrue(layer.isValid() and layer.featureCount() > 0, layer.name())
        self.assertEqual(self._records(), [])
        self.assertEqual(glob.glob(os.path.join(self.folder, "*.gpkg")), [])
        self.assertIsNone(self.dock._last_composition["composition_path"])

    def test_the_api_still_writes_files_with_the_box_on(self):
        with no_dialogs():
            result = self.assert_ok(
                self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local", save_json=True)
            )
            trial = self.assert_ok(
                self.api.run_planar_model(
                    dem="FoldDEM", x0=1000.0, y0=1000.0, z0=900.0, strike_deg=0.0, dip_deg=10.0, save_json=True
                )
            )
        self.assertTrue(os.path.isfile(result["composition_path"]))
        self.assertTrue(os.path.isfile(trial["json_path"]))
        for name in (result["group_name"], trial["group_name"]):
            for layer in _group_layers(name):
                self.assertNotEqual(layer.providerType(), "memory", layer.name())


if __name__ == "__main__":
    unittest.main()
