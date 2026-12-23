"""Outcrops added, edited and removed through the API keep the table and layer in step."""
import os
import tempfile
import unittest

import test_api_operations as ops

from qgis.core import QgsProject, QgsVectorFileWriter, QgsVectorLayer

from geol_route_mapper.core import map_layers


class OutcropApiTest(ops.ApiTestCase):
    def _layer_rows(self):
        layer = map_layers.managed_layer(map_layers.ENTERED_PROPERTY)
        if layer is None:
            return []
        return sorted((f["row"], f["label"], f["dip"] if f["dip"] else 0) for f in layer.getFeatures())

    def test_add_update_delete(self):
        first = self.assert_ok(self.api.add_outcrop(50, 60, strike_deg=30, dip_deg=20, label="A"))
        self.assert_ok(self.api.add_outcrop(120, 130, label="A/B"))
        self.assertEqual(first["outcrop"]["kind"], "attitude")
        self.assertIsNotNone(first["outcrop"]["z"])
        self.assertEqual(self._layer_rows(), [(1, "A", 20), (2, "A/B", 0)])

        changed = self.assert_ok(self.api.update_outcrop(first["row"], dip_deg=45))
        self.assertEqual((changed["outcrop"]["strike_deg"], changed["outcrop"]["dip_deg"]), (30.0, 45.0))
        moved = self.assert_ok(self.api.update_outcrop(1, x=80, y=90))
        self.assertAlmostEqual(moved["outcrop"]["x"], 80, places=1)
        self.assertEqual(self._layer_rows()[0], (1, "A", 45))
        off = self.assert_ok(self.api.update_outcrop(1, enabled=False))
        self.assertFalse(off["outcrop"]["enabled"])
        self.assertEqual(len(self._layer_rows()), 1)

        self.assertEqual(self.assert_ok(self.api.delete_outcrop(1))["remaining"], 1)
        self.assertEqual(self._layer_rows(), [(1, "A/B", 0)])
        self.assertEqual(self.api.get_state()["boundary_choice"]["targets"], ["A/B"])
        self.assert_ok(self.api.delete_outcrop(1))
        self.assertEqual(self.assert_ok(self.api.list_outcrops())["outcrops"], [])
        self.assertEqual(self.api.get_state()["boundary_choice"]["targets"], [])

    def test_bad_input_changes_nothing(self):
        self.assert_failed(self.api.add_outcrop(50, 60, strike_deg=30, label="A"), "invalid_argument")
        self.assert_failed(self.api.add_outcrop(9999, 9999, label="A/B"), "invalid_argument")
        self.assert_failed(self.api.add_outcrop(50, 60, label="A"), "invalid_argument")  # no attitude
        self.assert_failed(self.api.delete_outcrop(99), "invalid_argument")
        self.assertEqual(self.assert_ok(self.api.list_outcrops())["outcrops"], [])


    def test_bad_rows_and_numbers_are_refused(self):
        self.assertFalse(self.api.add_outcrop(float("nan"), 0.0, z=1.0)["ok"])
        self.assertFalse(self.api.delete_outcrop(True)["ok"])
        self.assertFalse(self.api.update_outcrop(1, enabled=False)["ok"])

    def test_a_layer_made_permanent_keeps_following(self):
        self.assert_ok(self.api.add_outcrop(50, 60, strike_deg=30, dip_deg=20, label="A"))
        memory = map_layers.managed_layer(map_layers.ENTERED_PROPERTY)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = os.path.join(folder, "outcrops.gpkg")
            options = QgsVectorFileWriter.SaveVectorOptions()
            options.driverName = "GPKG"
            QgsVectorFileWriter.writeAsVectorFormatV3(memory, path, QgsProject.instance().transformContext(), options)
            memory.setDataSource(path, memory.name(), "ogr")
            self.assert_ok(self.api.add_outcrop(120, 130, label="A/B"))
            self.assertEqual(self._layer_rows(), [(1, "A", 20), (2, "A/B", 0)])
            layer = map_layers.managed_layer(map_layers.ENTERED_PROPERTY)
            field = layer.fields().indexFromName("symbol_strike")
            self.assertAlmostEqual(next(f[field] for f in layer.getFeatures() if f["label"] == "A"), 30.0, delta=0.1)
            # made permanent once more, then emptied: the saved file keeps its rows
            saved = os.path.join(folder, "kept.gpkg")
            QgsVectorFileWriter.writeAsVectorFormatV3(layer, saved, QgsProject.instance().transformContext(), options)
            layer.setDataSource(saved, layer.name(), "ogr")
            self.assert_ok(self.api.delete_outcrop(2))
            layer.setDataSource(saved, layer.name(), "ogr")
            self.assert_ok(self.api.delete_outcrop(1))
            self.assertEqual(QgsVectorLayer(saved, "kept", "ogr").featureCount(), 2)
            QgsProject.instance().clear()

    def test_entered_outcrops_are_in_the_legend(self):
        from geol_route_mapper.core import map_legend

        self.assert_ok(self.api.add_outcrop(50, 60, strike_deg=30, dip_deg=20, label="A"))
        layer = map_layers.managed_layer(map_layers.ENTERED_PROPERTY)
        self.assertEqual(map_legend.legend_entries(QgsProject.instance(), [layer])["symbols"], ["dipping"])

if __name__ == "__main__":
    unittest.main()
