# -*- coding: utf-8 -*-
"""Persistent outputs (T-034) and map picking / DEM elevations (T-036)."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_patch import patch_ui  # noqa: E402
import test_coordinates_and_trials as coords  # noqa: E402  (starts QGIS)

from qgis.core import (  # noqa: E402
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QCoreApplication, Qt  # noqa: E402

from geol_route_mapper.core import basemap_generator  # noqa: E402
from geol_route_mapper.core.outcrop_import import read_outcrops, sample_dem  # noqa: E402


class TestPersistenceAndPicking(unittest.TestCase):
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
        return main_dock, dock

    def test_sampling_and_import_without_elevation(self):
        crs = self.dem.crs()
        self.assertEqual(sample_dem(self.dem, -43495, 28000, crs), 950.0)
        self.assertIsNone(sample_dem(self.dem, 0, 0, crs))

        layer = QgsVectorLayer("Point?crs=EPSG:6676&field=strike:string&field=dip:string", "p", "memory")
        features = []
        for x in (-43495, 0):
            feature = QgsFeature(layer.fields())
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, 28000)))
            feature.setAttributes(["30", "20"])
            features.append(feature)
        layer.dataProvider().addFeatures(features)
        outcrops, skipped = read_outcrops(
            layer, layer.getFeatures(), crs,
            {"elevation": None, "strike": "strike", "dip": "dip"}, "rhr",
            elevation_of=lambda x, y: sample_dem(self.dem, x, y, crs),
        )
        self.assertEqual([o[2] for o in outcrops], [950.0])
        self.assertEqual(len(skipped), 1)

    def test_picking_fills_planar_and_table(self):
        main_dock, dock = self._dock()
        from geol_route_mapper.core.outcrop_entry import build_entry

        def fake_dialog(_parent, _memory, _labels, z, _where):
            dlg = MagicMock()
            dlg.exec_.return_value = 1
            dlg.entry = build_entry("attitude", "A", "30/40", float(z))
            return dlg

        with patch_ui("notify_user"), patch(
            "geol_route_mapper.ui.outcrop_picker.OutcropEntryDialog", side_effect=fake_dialog
        ):
            dock._start_pick()
            dock._on_pick_clicked(QgsPointXY(-43495, 28000))
            dock._on_pick_clicked(QgsPointXY(-43395, 28000))
            self.assertEqual([dock._cell(r, 2) for r in range(2)], ["950.00", "960.00"])
            self.assertAlmostEqual(dock._planar_reference()[0], -43495, delta=0.05)
            self.assertTrue(dock.cv_pick_btn.isChecked())
            dock._end_pick()
            self.assertFalse(dock.cv_pick_btn.isChecked())
            self.assertIsNone(dock._pick_tool)

            dock.cv_table.item(0, 2).setText("")
            dock._fill_elevations()
            self.assertEqual(dock._cell(0, 2), "950.00")

    def test_outputs_are_saved_beside_the_project(self):
        project = QgsProject.instance()
        project_path = os.path.join(self.tmp, "survey.qgz")
        self.assertTrue(project.write(project_path))
        main_dock, dock = self._dock()
        trials = os.path.join(self.tmp, "trials")
        messages = []
        with patch_ui("notify_user", lambda *a, **k: messages.append(a[2])
        ), patch_ui("default_trials_dir", lambda: trials):
            # Docks left by other tests may have saved their mode into this project.
            dock.st_radio_planar.setChecked(True)
            dock.st_coord_mode.setCurrentIndex(1)
            dock._append_row({0: "-43500", 1: "28000", 2: "950", 3: "30", 4: "40"})
            dock._refresh_reference()
            dock._on_run_structure_model()
        self.assertIn("作成・保存", messages[-1])
        self.assertTrue(project.write())
        project.clear()
        self.assertTrue(project.read(project_path))
        group = project.layerTreeRoot().findGroup("Trial_01_Planar")
        layers = [node.layer() for node in group.findLayers()]
        self.assertEqual(len(layers), 3)
        folder = os.path.join(self.tmp, "survey_geol")
        for layer in layers:
            self.assertTrue(layer.isValid(), layer.name())
            self.assertEqual(
                os.path.normcase(os.path.dirname(layer.source().split("|")[0])),
                os.path.normcase(folder),
            )
            self.assertNotEqual(layer.providerType(), "memory")
        self.assertTrue(os.path.isfile(os.path.join(folder, "trials", "trial_01.json")))
        self.assertFalse(os.path.exists(os.path.join(trials, "trial_01.json")))

    def test_basemap_is_saved_beside_the_project(self):
        project = QgsProject.instance()
        self.assertTrue(project.write(os.path.join(self.tmp, "survey.qgz")))
        main_dock, dock = self._dock()
        dock.bm_dem_combo.setLayer(self.dem)
        dock.bm_fetch_roads.setChecked(False)
        messages = []
        with patch_ui("notify_user", lambda *a, **k: messages.append(a[2])
        ), patch.object(basemap_generator, "fetch_osm_roads", lambda *a, **k: None):
            dock._on_generate_basemap()
            dock._on_generate_basemap()  # regeneration must not overwrite files
        self.assertIn("生成しました", messages[-1])
        folder = os.path.join(self.tmp, "survey_geol")
        for name in ("basemap.gpkg", "basemap_2.gpkg"):
            self.assertTrue(os.path.isfile(os.path.join(folder, name)), name)
        QCoreApplication.processEvents()  # removed layers are dropped later
        made = [l for l in project.mapLayers().values() if l.id() != self.dem.id()]
        self.assertEqual(len(made), 3)  # three contour layers once; the first run's are removed
        for layer in made:
            self.assertTrue(layer.isValid(), layer.name())
            self.assertIn("survey_geol", layer.source())
        contours = [l for l in made if l.name().startswith("Contours")]
        self.assertEqual([l.name() for l in contours if l.labelsEnabled()], ["Contours_50m"])


if __name__ == "__main__":
    unittest.main()
