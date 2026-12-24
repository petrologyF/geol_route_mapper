# -*- coding: utf-8 -*-
"""The Python API: self-description, JSON results, no dialogs, and the operations."""

import contextlib
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_api as base  # noqa: E402  (starts QGIS)
from ui_patch import patch_ui  # noqa: E402

from osgeo import gdal, osr  # noqa: E402
from qgis.core import (  # noqa: E402
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsRasterLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtWidgets import QFileDialog, QInputDialog, QMessageBox  # noqa: E402

from geol_route_mapper.core import api as api_module  # noqa: E402
from geol_route_mapper.core import roads  # noqa: E402
from geol_route_mapper.core.api import OPERATIONS, GeolRouteMapperAPI  # noqa: E402


@contextlib.contextmanager
def no_dialogs():
    """Fail the test if anything asks the user a question."""

    def refuse(*args, **kwargs):
        raise AssertionError("a dialog was opened")

    with contextlib.ExitStack() as stack:
        for owner, names in (
            (QFileDialog, ("getOpenFileName", "getSaveFileName", "getExistingDirectory")),
            (QMessageBox, ("question", "warning", "information", "critical")),
            (QInputDialog, ("getText", "getItem", "getDouble", "getInt")),
        ):
            for name in names:
                stack.enter_context(patch.object(owner, name, side_effect=refuse))
        yield


class ApiTestCase(unittest.TestCase):
    """Shares the fixture of ``test_api`` (a dock, a project, a temp folder)."""

    @classmethod
    def setUpClass(cls):
        base.TestGeolRouteMapperAPI.setUpClass.__func__(cls)

    def setUp(self):
        base.TestGeolRouteMapperAPI.setUp(self)
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.out)
        # Nothing is written to the plugin's own folder.
        for patcher in (
            patch_ui("default_trials_dir", lambda: self.out),
            patch.object(api_module, "default_trials_dir", lambda: self.out),
        ):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)
        self.dem = self._add_dem("TestDEM")

    def _add_dem(self, name, epsg=6676, nodata_hole=False):
        path = os.path.join(self.tmp.name, f"{name}.tif")
        base._write_dem(path, epsg)
        if nodata_hole:
            ds = gdal.Open(path, gdal.GA_Update)
            band = ds.GetRasterBand(1)
            band.SetNoDataValue(-9999.0)
            data = band.ReadAsArray()
            data[8:11, 8:11] = -9999.0
            band.WriteArray(data)
            ds = band = None
        layer = QgsRasterLayer(path, name)
        self.assertTrue(layer.isValid())
        self.project.addMapLayer(layer)
        return layer

    def assert_json(self, result):
        self.assertIsInstance(result, dict)
        json.dumps(result)  # must not raise
        return result

    def assert_ok(self, result):
        self.assert_json(result)
        self.assertTrue(result["ok"], result)
        self.assertIn("warnings", result)
        return result

    def assert_failed(self, result, code):
        self.assert_json(result)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], code, result)
        self.assertTrue(result["message"] and result["next_action"])
        return result


class DescribeAndStateTest(ApiTestCase):
    def test_describe_covers_every_public_operation(self):
        desc = self.assert_ok(self.api.describe())
        public = {
            name
            for name in dir(GeolRouteMapperAPI)
            if not name.startswith("_") and callable(getattr(GeolRouteMapperAPI, name))
        } - {"load_trial_json"}
        self.assertEqual(public, set(desc["operations"]))
        self.assertEqual(set(OPERATIONS), set(desc["operations"]))
        spec = desc["operations"]["generate_basemap"]["args"]["aux_interval"]
        self.assertEqual(set(spec) & {"type", "default", "description", "unit"}, {"type", "default", "description", "unit"})
        self.assertEqual(spec["unit"], "m")
        self.assertEqual(desc["operations"]["run_planar_model"]["args"]["strike_deg"]["unit"], "deg")
        self.assertEqual(desc["operations"]["fill_nodata"]["args"]["distance"]["unit"], "px")

    def test_state_has_dem_range_layers_trials_and_saved_flag(self):
        self.api.set_dem("TestDEM")
        state = self.assert_ok(self.api.get_state())
        for key in ("dem", "extent", "declination_west_deg", "layers", "trials", "project_saved", "dem_layers", "active_trial"):
            self.assertIn(key, state)
        self.assertEqual(state["dem"]["name"], "TestDEM")
        self.assertEqual((state["dem"]["width"], state["dem"]["height"]), (20, 20))
        self.assertFalse(state["dem"]["has_nodata"])
        self.assertFalse(state["project_saved"])
        self.assertIsNone(state["extent"])
        self.assertEqual({l["name"] for l in state["layers"]}, {"TestDEM"})
        self.assertIn("visible", state["layers"][0])

    def test_check_dem_and_errors_are_dicts(self):
        self.assertTrue(self.assert_ok(self.api.check_dem("TestDEM"))["usable"])
        self.assert_failed(self.api.check_dem("NoSuchDem"), "not_found")
        self.assert_failed(self.api.set_tab(9), "invalid_argument")
        self.assert_failed(self.api.select_trial("Trial_99_x"), "not_found")
        self.assert_failed(self.api.generate_basemap(dem="TestDEM", label_mode="bogus"), "invalid_argument")

    def test_no_dock_gives_a_structured_error(self):
        orphan = GeolRouteMapperAPI(MagicMock(dock_widget=None))
        self.assert_failed(orphan.get_state(), "dock_unavailable")


class BasemapApiTest(ApiTestCase):
    def test_generate_in_a_range_puts_basemap_on_top_without_dialogs(self):
        background = QgsVectorLayer("Point?crs=EPSG:6676", "GSI 淡色地図", "memory")
        self.project.addMapLayer(background)
        with no_dialogs():
            result = self.assert_ok(
                self.api.generate_basemap(
                    dem="TestDEM", extent=[20, 20, 180, 180], fetch_roads=False,
                    index_interval=50, contour_interval=10, aux_interval=2, label_mode="main",
                )
            )
        names = [n.name() for n in self.project.layerTreeRoot().children()]
        self.assertEqual(names[:2], ["Target range", "Basemap"])  # only the range guide is above
        self.assertEqual(
            sorted(l["name"] for l in result["layers"]), ["Contours_10m", "Contours_2m", "Contours_50m"]
        )
        self.assertGreater(result["layers"][0]["feature_count"], 0)
        self.assertEqual(self.api.get_state()["extent"]["crs"], "EPSG:6676")
        # The panel shows the same values.
        dock = self.plugin.dock_widget
        self.assertEqual((dock.bm_aux_interval.value(), dock.bm_label_mode.currentData()), (2.0, "main"))
        self.assertTrue(result["timing"])

    def test_aux_off_and_bad_intervals(self):
        with no_dialogs():
            off = self.assert_ok(self.api.generate_basemap(dem="TestDEM", fetch_roads=False, aux_interval=0))
            self.assertEqual(sorted(l["name"] for l in off["layers"]), ["Contours_10m", "Contours_50m"])
            self.assert_failed(
                self.api.generate_basemap(dem="TestDEM", fetch_roads=False, aux_interval=20), "invalid_argument"
            )

    def test_streams_argument_sets_the_panel_and_tells_when_none_is_found(self):
        with no_dialogs():
            result = self.assert_ok(
                self.api.generate_basemap(
                    dem="TestDEM", fetch_roads=False, aux_interval=0,
                    streams=True, stream_threshold=10000, stream_min_slope=0,
                )
            )
        self.assertTrue(result["streams_missing"])
        self.assertTrue(any("沢" in warning for warning in result["warnings"]))
        dock = self.plugin.dock_widget
        self.assertTrue(dock.bm_extract_streams.isChecked())
        self.assertEqual((dock.bm_stream_threshold.value(), dock.bm_stream_min_slope.value()), (10000.0, 0.0))
        self.assert_failed(
            self.api.generate_basemap(dem="TestDEM", streams=True, stream_threshold=0), "invalid_argument"
        )

    def _roads_down(self):
        return contextlib.ExitStack()

    def test_road_failure_skips_or_errors_without_dialogs(self):
        down = patch.object(roads, "_query_overpass", side_effect=roads.OverpassError("down"))
        gsi = patch.object(roads, "fetch_gsi_roads", side_effect=OSError("offline"))
        with down, gsi, no_dialogs():
            skipped = self.assert_ok(self.api.generate_basemap(dem="TestDEM", fetch_roads=True, aux_interval=0))
            self.assertTrue(skipped["roads_missing"])
            self.assertTrue(skipped["warnings"])
            failed = self.assert_failed(
                self.api.generate_basemap(dem="TestDEM", fetch_roads=True, on_road_error="error"),
                "road_unavailable",
            )
            self.assertIn("fallback_road_path", failed["next_action"])
            self.assert_failed(
                self.api.generate_basemap(dem="TestDEM", on_road_error="maybe"), "invalid_argument"
            )

    def test_fallback_road_file_is_used(self):
        road_file = os.path.join(self.tmp.name, "roads.geojson")
        with open(road_file, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "type": "FeatureCollection",
                    "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::6676"}},
                    "features": [
                        {"type": "Feature", "properties": {},
                         "geometry": {"type": "LineString", "coordinates": [[10, 100], [190, 100]]}}
                    ],
                },
                handle,
            )
        down = patch.object(roads, "_query_overpass", side_effect=roads.OverpassError("down"))
        gsi = patch.object(roads, "fetch_gsi_roads", side_effect=OSError("offline"))
        with down, gsi, no_dialogs():
            result = self.assert_ok(
                self.api.generate_basemap(dem="TestDEM", fetch_roads=True, aux_interval=0, fallback_road_path=road_file)
            )
        self.assertFalse(result["roads_missing"])
        self.assertEqual([l["name"] for l in result["layers"]][0][:5], "Roads")

    def test_fill_nodata(self):
        untouched = self.assert_ok(self.api.fill_nodata("TestDEM"))
        self.assertFalse(untouched["changed"])
        self.assertTrue(untouched["warnings"])
        self._add_dem("Holey", nodata_hole=True)
        self.assertTrue(self.api.check_dem("Holey")["dem"]["has_nodata"])
        with no_dialogs():
            filled = self.assert_ok(self.api.fill_nodata("Holey", distance=5))
        self.assertTrue(filled["changed"])
        self.assertTrue(filled["filled_dem"]["name"].endswith("_filled"))
        self.assertEqual(self.plugin.dock_widget.dem_combo.currentLayer().name(), "Holey_filled")


class ExportApiTest(ApiTestCase):
    def test_export_by_group_name_layer_id_and_name(self):
        with no_dialogs():
            self.api.generate_basemap(dem="TestDEM", fetch_roads=False, aux_interval=0)
            by_group = self.assert_ok(self.api.export_vector(os.path.join(self.out, "g"), ["Basemap"]))
            self.assertEqual(by_group["count"], 2)  # index and main contours
            self.assertTrue(by_group["paths"][0].endswith(".geojson"))
            contours = next(l for l in self.api.get_state()["layers"] if l["name"].startswith("Contours"))
            by_id = self.assert_ok(self.api.export_vector(os.path.join(self.out, "i"), [contours["id"]], driver="FlatGeobuf"))
            self.assertTrue(by_id["paths"][0].endswith(".fgb"))
            by_name = self.assert_ok(self.api.export_vector(os.path.join(self.out, "n"), [contours["name"]]))
            self.assertEqual(by_name["count"], 1)
        self.assert_failed(self.api.export_vector(self.out, ["NoSuchLayerOrGroup"]), "not_found")
        self.assert_failed(self.api.export_vector(self.out, []), "invalid_argument")
        self.assert_failed(self.api.export_vector(self.out, ["TestDEM"]), "invalid_argument")  # a raster


class PrintApiTest(ApiTestCase):
    def test_plan_matches_the_pure_arithmetic(self):
        plan = self.assert_ok(self.api.plan_print_layout("A4", False, 5000, dem="TestDEM"))
        self.assertEqual((plan["rows"], plan["cols"], plan["pages"]), (1, 1, 1))  # 200 x 200 m
        self.assertEqual(plan["text"], "予定: 1 枚（縦 1 × 横 1）")
        big = self.assert_ok(self.api.plan_print_layout("B4", True, 2500, extent=[0, 0, 5000, 3000], crs="EPSG:6676"))
        self.assertEqual(big["pages"], big["rows"] * big["cols"])
        self.assertGreater(big["pages"], 1)

    def test_geographic_dem_is_planned_in_metres(self):
        path = os.path.join(self.tmp.name, "geo.tif")
        ds = gdal.GetDriverByName("GTiff").Create(path, 20, 20, 1, gdal.GDT_Float32)
        ds.SetGeoTransform([138.0, 0.0005, 0.0, 36.01, 0.0, -0.0005])
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4326)
        ds.SetProjection(srs.ExportToWkt())
        ds = None
        geo = QgsRasterLayer(path, "Geo")
        self.project.addMapLayer(geo)
        plan = self.assert_ok(self.api.plan_print_layout("A4", False, 5000, dem="Geo"))
        self.assertTrue(plan["crs"].startswith("EPSG:326"), plan["crs"])
        self.assertGreater(plan["area_m"]["width"], 700)  # about 0.01 degree = 900 m
        self.assertLess(plan["area_m"]["width"], 1100)
        self.assertGreater(plan["area_m"]["height"], 900)

    def test_large_plans_are_refused_without_a_dialog(self):
        with no_dialogs():
            refused = self.assert_failed(
                self.api.create_print_layout("A4", False, 2500, extent=[0, 0, 20000, 20000], crs="EPSG:6676"),
                "too_many_pages",
            )
        self.assertGreater(refused["planned"]["pages"], 20)
        self.assertTrue(refused["planned"]["needs_confirmation"])
        self.assertIn("allow_large", refused["next_action"])
        self.assertEqual(len(self.project.layoutManager().layouts()), 0)

    def test_create_registers_the_layout(self):
        with no_dialogs():
            made = self.assert_ok(self.api.create_print_layout("A3", True, 5000, dem="TestDEM"))
        self.assertEqual(made["pages"], 1)
        self.assertIsNotNone(self.project.layoutManager().layoutByName(made["layout_name"]))
        self.plugin.dock_widget.iface.openLayoutDesigner.assert_not_called()


class PrintOptionsApiTest(ApiTestCase):
    def test_overlap_ratio_is_planned_and_range_checked(self):
        base = self.assert_ok(self.api.plan_print_layout("A4", False, 5000, extent=[0, 0, 1600, 1000], crs="EPSG:6676"))
        self.assertEqual(base["overlap_ratio"], 0.05)
        wide = self.assert_ok(
            self.api.plan_print_layout("A4", False, 5000, extent=[0, 0, 1600, 1000], crs="EPSG:6676", overlap_ratio=0.25)
        )
        self.assertGreater(wide["pages"], base["pages"])
        for bad in (-0.1, 0.3):
            self.assert_failed(self.api.plan_print_layout("A4", False, 5000, overlap_ratio=bad), "invalid_argument")
            self.assert_failed(self.api.create_print_layout("A4", False, 5000, overlap_ratio=bad), "invalid_argument")
        json.dumps(base)

    def test_declination_defaults_to_the_panel_value(self):
        dock = self.plugin.dock_widget
        dock.st_declination.setValue(7.5)
        with no_dialogs():
            made = self.assert_ok(self.api.create_print_layout("A4", False, 5000, dem="TestDEM"))
            own = self.assert_ok(self.api.create_print_layout("A4", False, 5000, dem="TestDEM", declination_west_deg=-3.0))
            self.assert_failed(
                self.api.create_print_layout("A4", False, 5000, dem="TestDEM", declination_west_deg=120), "invalid_argument"
            )
        self.assertEqual(made["declination_west_deg"], 7.5)
        self.assertEqual(own["declination_west_deg"], -3.0)
        json.dumps(made)

    def test_layout_name_is_english_and_an_explicit_name_wins(self):
        with no_dialogs():
            first = self.assert_ok(self.api.create_print_layout("A4", False, 5000, dem="TestDEM"))
            second = self.assert_ok(self.api.create_print_layout("A4", False, 5000, dem="TestDEM"))
            named = self.assert_ok(self.api.create_print_layout("A4", True, 2500, dem="TestDEM", name="My_Map"))
        self.assertEqual(first["layout_name"], "Print_A4_P_5000")
        self.assertEqual(second["layout_name"], "Print_A4_P_5000_02")
        self.assertEqual(named["layout_name"], "My_Map")
        json.dumps(named)

    def test_describe_lists_the_new_arguments(self):
        operations = self.assert_ok(self.api.describe())["operations"]
        for name in ("plan_print_layout", "create_print_layout"):
            self.assertIn("overlap_ratio", operations[name]["args"])
        self.assertIn("declination_west_deg", operations["create_print_layout"]["args"])
        self.assertIn("name", operations["create_print_layout"]["args"])
        self.assertEqual(operations["create_print_layout"]["args"]["overlap_ratio"]["default"], 0.05)


class ModelAndTrialApiTest(ApiTestCase):
    PLANAR = dict(model_name="Api", x0=100.0, y0=100.0, z0=150.0, strike_deg=0.0, dip_deg=30.0, contour_interval=20.0)

    def test_planar_run_records_who_ran_it_and_the_misfit(self):
        with no_dialogs():
            result = self.assert_ok(self.api.run_planar_model(dem="TestDEM", **self.PLANAR))
        self.assertEqual(result["executed_by"], "api")
        self.assertIn("max_abs", result["misfit_m"])
        with open(result["json_path"], encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["executed_by"], "api")
        self.assertEqual(saved["schema_version"], 4)
        self.assertIn("created_at", saved)

    def test_old_trial_files_default_to_ui(self):
        from geol_route_mapper.core.trials import normalize_trial_data

        old = {"mode": "planar", "params": {}, "created_at": "2026-01-01T00:00:00"}
        self.assertEqual(normalize_trial_data(old)["executed_by"], "ui")
        self.assertEqual(normalize_trial_data({**old, "executed_by": "api"})["executed_by"], "api")
        self.assertEqual(normalize_trial_data(old)["created_at"], "2026-01-01T00:00:00")

    def test_the_panel_records_ui(self):
        dock = self.plugin.dock_widget
        trial = {
            "model_name": "Ui", "mode": "planar", "contour_interval": 20.0,
            "params": {"x0": 100.0, "y0": 100.0, "z0": 150.0, "strike_deg": 0.0, "dip_deg": 30.0},
            "style": {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"},
        }
        dock._add_latlon(trial)
        dock._add_azimuth_correction(trial)
        dock._execute_structure_trial(self.dem, trial, save_json=True)
        self.assertEqual(dock._last_trial["json_path"] is not None, True)
        with open(dock._last_trial["json_path"], encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["executed_by"], "ui")

    def test_curved_model_misfit_and_trial_crud(self):
        rows = [[50, 50, 120, 0, 30], [150, 50, 130, 0, 30], [100, 150, 150, 0, 30]]
        with no_dialogs():
            curved = self.assert_ok(
                self.api.run_curved_model(dem="TestDEM", model_name="C", outcrop_attitudes=rows, contour_interval=20.0)
            )
            self.assertEqual(len(curved["misfit_m"]["per_outcrop"]), 3)
            planar = self.assert_ok(self.api.run_planar_model(dem="TestDEM", save_json=False, **self.PLANAR))
            listing = self.assert_ok(self.api.list_trials())
            self.assertEqual(len(listing["details"]), 2)
            first, second = curved["group_name"], planar["group_name"]

            exclusive = self.assert_ok(self.api.select_trial(first))
            self.assertEqual(exclusive["visible_trials"], [first])
            overlaid = self.assert_ok(self.api.select_trial(second, overlay=True))
            self.assertEqual(set(overlaid["visible_trials"]), {first, second})

            reloaded = self.assert_ok(self.api.reload_trial(json_path=curved["json_path"]))
            self.assertEqual(reloaded["mode"], "curved")
            self.assert_failed(self.api.reload_trial(), "invalid_argument")
            self.assert_failed(self.api.reload_trial(json_path=os.path.join(self.out, "none.json")), "not_found")

            self.assertEqual(self.assert_ok(self.api.delete_trial(second))["deleted"], second)
            self.assertNotIn(second, self.api.list_trials()["trials"])

    def test_invalid_geology_is_a_structured_error(self):
        with no_dialogs():
            result = self.api.run_planar_model(dem="TestDEM", **{**self.PLANAR, "dip_deg": 90.0})
        self.assert_failed(result, "invalid_argument")

    def test_a_file_path_given_as_layer_points_to_path(self):
        csv = os.path.join(self.tmp.name, "pts.csv")
        with open(csv, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("x,y,strike,dip\n50,50,10,30\n")
        refused = self.assert_failed(self.api.import_outcrops(csv, dem="TestDEM"), "not_found")
        self.assertIn("path=", refused["message"])
        with no_dialogs():
            self.assert_ok(self.api.import_outcrops(path=csv, dem="TestDEM"))

    def test_a_missing_layer_name_gets_no_path_hint(self):
        refused = self.assert_failed(self.api.import_outcrops("no_such_layer"), "not_found")
        self.assertNotIn("path=", refused["message"])
        missing = os.path.join(self.tmp.name, "absent.csv")  # not a file: no hint either
        self.assertNotIn("path=", self.assert_failed(self.api.import_outcrops(missing), "not_found")["message"])

    def test_import_outcrops_reads_a_point_layer(self):
        points = QgsVectorLayer("Point?crs=EPSG:6676&field=strike:double&field=dip:double", "pts", "memory")
        feats = []
        for x, y, strike, dip in ((50, 50, 10, 30), (150, 100, 20, 40), (9000, 9000, 30, 30)):
            f = QgsFeature(points.fields())
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
            f.setAttributes([strike, dip])
            feats.append(f)
        points.dataProvider().addFeatures(feats)
        self.project.addMapLayer(points)
        with no_dialogs():
            result = self.assert_ok(self.api.import_outcrops("pts", dem="TestDEM"))
        self.assertEqual((result["imported"], result["skipped_count"]), (2, 1))
        self.assertIn("NoData", result["skipped"][0])
        self.assertEqual(len(result["outcrops"][0]), 5)
        self.assertEqual(self.plugin.dock_widget.cv_table.item(0, 3).text(), "10.0")
        self.assert_failed(self.api.import_outcrops("missing"), "not_found")
        self.assert_failed(self.api.import_outcrops("pts", convention="x"), "invalid_argument")
        self.assert_failed(self.api.import_geotrail("missing-layer"), "not_found")


if __name__ == "__main__":
    unittest.main()
