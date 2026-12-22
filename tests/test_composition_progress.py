# -*- coding: utf-8 -*-
"""The progress callback and the cancel of a composition: nothing is left behind."""

import glob
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_composition as tc  # noqa: E402  (starts QGIS)
from test_api_operations import no_dialogs  # noqa: E402

from qgis.PyQt.QtWidgets import QApplication  # noqa: E402

from geol_route_mapper.core import composition  # noqa: E402
from geol_route_mapper.core.composition import CompositionCancelled  # noqa: E402
from geol_route_mapper.ui import composition_panel  # noqa: E402


class FakeDialog:
    """A QProgressDialog that is cancelled once ``cancel_at`` contacts are done (None: never)."""

    cancel_at = None
    seen = []

    def __init__(self, *args):
        self.value = 0

    def setWindowTitle(self, *_): pass
    def setWindowModality(self, *_): pass
    def setMinimumDuration(self, *_): pass
    def setMaximum(self, *_): pass
    def setLabelText(self, text): FakeDialog.seen.append(text)
    def close(self): pass
    def reset(self): pass
    def deleteLater(self): pass

    def setValue(self, value):
        self.value = value

    def wasCanceled(self):
        return FakeDialog.cancel_at is not None and self.value >= FakeDialog.cancel_at


def work_dirs():
    return set(glob.glob(os.path.join(tempfile.gettempdir(), "geol_comp_*")))


class TestProgress(tc.CompositionCase):
    def setUp(self):
        super().setUp()
        self.load(tc.fs.UnconformityCase())
        self.layers_before = len(self.project.mapLayers())

    def test_progress_is_reported_per_contact_and_a_false_stops_before_anything_is_saved(self):
        calls = []
        with no_dialogs():
            self.dock.run_composition_for(self.dem, save_json=False, smoothness="local", progress=lambda *a: calls.append(a[:2]) or True)
        self.assertEqual(calls, [(0, 4), (1, 4), (2, 4), (3, 4)])
        self.assertIsNotNone(self.project.layerTreeRoot().findGroup("Composite_01"))
        files_before, dirs_before = sorted(os.listdir(self.out)), work_dirs()
        layers = len(self.project.mapLayers())
        with no_dialogs(), self.assertRaises(CompositionCancelled):
            self.dock.run_composition_for(self.dem, smoothness="local", progress=lambda done, total, text: done < 2)
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_02"))
        self.assertEqual(len(self.project.mapLayers()), layers)
        self.assertEqual(sorted(os.listdir(self.out)), files_before)
        # only new folders count: a run also sweeps away stale ones left by earlier runs
        self.assertEqual(work_dirs() - dirs_before, set())
        self.assertEqual(sorted(n for n in os.listdir(self.dock._trials_dir()) if n.startswith("composition_")) if os.path.isdir(self.dock._trials_dir()) else [], [])

    def test_any_failure_while_drawing_leaves_no_group_layers_or_temp_folder(self):
        before = work_dirs()
        calls = {"n": 0}
        real = composition._contact_layers

        def second_fails(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("gdal failed")
            return real(*args, **kwargs)

        with no_dialogs(), patch.object(composition, "_contact_layers", second_fails):
            result = self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local")
        self.assertEqual((result["ok"], result["error_code"]), (False, "failed"))
        self.assertEqual((work_dirs() - before, len(self.project.mapLayers())), (set(), self.layers_before))
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_01"))

    def test_a_record_that_cannot_be_saved_is_a_warning_not_a_failure(self):
        with no_dialogs(), patch.object(composition, "save_composition_json", side_effect=OSError("disk full")):
            result = self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local"))
        self.assertIsNone(result["composition_path"])
        self.assertTrue(any("disk full" in w for w in result["warnings"]))
        self.assertIsNotNone(self.project.layerTreeRoot().findGroup("Composite_01"))

    def test_a_dem_one_pixel_wide_does_not_break_the_lattice(self):
        import numpy as np

        lattice = composition._Lattice(lambda x, y: x + y, (0.0, 1.0, 0.0, 1.0), (max(2, 1), max(2, 1)))
        self.assertEqual(np.shape(lattice(np.array([0.5]), np.array([0.5]))), (1,))


    def test_no_saved_layer_reads_a_work_folder_and_old_work_folders_are_swept(self):
        with no_dialogs():
            result = self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local", save_json=False))
        group = self.project.layerTreeRoot().findGroup(result["group_name"])
        layers = [node.layer() for node in group.findLayers()]
        self.assertTrue(layers)
        for layer in layers:
            self.assertNotIn("geol_comp_", layer.source())
            self.assertTrue(layer.isValid() and layer.featureCount() > 0, layer.name())
        import time

        with tempfile.TemporaryDirectory() as root:
            old, young, other = (os.path.join(root, n) for n in ("geol_comp_old", "geol_comp_young", "geol_struct_old"))
            for path in (old, young, other):
                os.makedirs(path)
                open(os.path.join(path, "a.txt"), "w").close()
            past = time.time() - 3600
            os.utime(old, (past, past))
            os.utime(other, (past, past))
            self.assertEqual(composition.sweep_work_dirs(600, root), 1)
            self.assertEqual(sorted(os.listdir(root)), ["geol_comp_young", "geol_struct_old"])

    def test_the_record_keeps_the_chosen_dem_not_its_reprojected_copy_and_the_copy_is_made_once(self):
        import json

        from qgis.core import QgsRasterLayer

        copy = QgsRasterLayer(self.dem.source(), "FoldDEM_utm_ab12cd")
        with no_dialogs(), patch.object(composition_panel, "ensure_projected_dem", return_value=copy) as warp:
            self.dock.plan_composition_for(self.dem, smoothness="local")
            result = self.dock.run_composition_for(self.dem, smoothness="local")
        self.assertEqual(warp.call_count, 1)
        with open(result["composition_path"], encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual((record["dem"]["name"], record["dem"]["source"]), ("FoldDEM", self.dem.source()))

    def click(self, cancel_at):
        FakeDialog.cancel_at, FakeDialog.seen = cancel_at, []
        with patch.object(composition_panel, "QProgressDialog", FakeDialog), patch.object(
            self.dock, "_confirm_composition", return_value=True
        ):
            self.dock._on_compose_clicked()
        self.assertIsNone(QApplication.overrideCursor())

    def test_the_button_shows_progress_and_a_cancel_says_so_and_adds_nothing(self):
        self.click(cancel_at=2)
        self.assertIn("中止", self.dock.st_status.text())
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_01"))
        self.assertEqual(len(self.project.mapLayers()), self.layers_before)
        self.assertTrue(FakeDialog.seen and "境界" in FakeDialog.seen[0])
        self.assertTrue(self.dock.st_compose_btn.isEnabled() and self.dock.st_recompose_btn.isEnabled())
        self.click(cancel_at=None)
        self.assertTrue(self.dock.st_compose_btn.isEnabled() and self.dock.st_recompose_btn.isEnabled())
        self.assertIsNotNone(self.project.layerTreeRoot().findGroup("Composite_01"))
        self.assertIn("Composite_01", self.dock.st_status.text())


if __name__ == "__main__":
    unittest.main()
