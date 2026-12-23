# -*- coding: utf-8 -*-
"""Boundary + surrounding attitudes model: maths, guards, side check, API and sample data."""

import csv
import json
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_api as base  # noqa: E402,F401  (starts QGIS)
from test_api_operations import ApiTestCase, no_dialogs  # noqa: E402

from osgeo import gdal, osr  # noqa: E402
from qgis.core import QgsExpression, QgsExpressionContext, QgsExpressionContextUtils, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsProperty, QgsSymbolLayer, QgsVectorLayer  # noqa: E402

from geol_route_mapper.core import attitude_field as af  # noqa: E402
from geol_route_mapper.core.boundary_rows import (  # noqa: E402
    default_attitude_labels,
    infer_kind,
    normalise_rows,
    parse_kind,
)
from geol_route_mapper.core.errors import ModelInputError  # noqa: E402
from geol_route_mapper.core.outcrop_points import trial_attitudes  # noqa: E402
from geol_route_mapper.core.models import get_model  # noqa: E402
from geol_route_mapper.core.outcrop_import import read_outcrops  # noqa: E402
from geol_route_mapper.core.structure_modeler import (  # noqa: E402
    create_planar_stratum_raster,
    strike_dip_to_normal,
)
from geol_route_mapper.core.trials import load_trial_json  # noqa: E402

TESTDATA = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "testdata_matsumoto")
)


def write_dem(path, size, cell, elevation, epsg=6676, x0=0.0):
    """A north-up GeoTIFF whose pixel centres get ``elevation(x, y)``."""
    ds = gdal.GetDriverByName("GTiff").Create(path, size, size, 1, gdal.GDT_Float32)
    top = size * cell
    ds.SetGeoTransform([x0, cell, 0.0, top, 0.0, -cell])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    ds.SetProjection(srs.ExportToWkt())
    cols, rows = np.meshgrid(np.arange(size) + 0.5, np.arange(size) + 0.5)
    ds.GetRasterBand(1).WriteArray(elevation(x0 + cols * cell, top - rows * cell).astype(np.float32))
    ds = None


def read_raster(path):
    ds = gdal.Open(path)
    return ds.GetRasterBand(1).ReadAsArray().astype(float)


def plane_z(strike, dip, x0, y0, z0):
    nx, ny, nz = strike_dip_to_normal(strike, dip)
    return lambda x, y: z0 - (nx * (x - x0) + ny * (y - y0)) / nz


def row(x, y, z, strike, dip, kind, label):
    return [x, y, z, strike, dip, kind, label]


class KindsTest(unittest.TestCase):
    def test_kind_is_inferred_from_the_label(self):
        self.assertEqual(infer_kind("", "A/B"), "boundary")
        self.assertEqual(infer_kind("", "A"), "attitude")
        self.assertEqual(infer_kind("", ""), "")  # left blank so that the person is asked
        self.assertEqual(infer_kind("姿勢", "A/B"), "attitude")  # what was typed wins
        self.assertEqual(parse_kind("Boundary"), "boundary")
        with self.assertRaises(ValueError):
            parse_kind("断層")

    def test_default_labels_are_the_two_neighbours(self):
        rows = normalise_rows(
            [
                row(0, 0, 0, 10, 10, "", "A"), row(1, 0, 0, 10, 10, "", "B"),
                row(2, 0, 0, 10, 10, "", "C"), row(3, 0, 0, None, None, "", "A/B"),
            ]
        )
        self.assertEqual(default_attitude_labels(rows, "A/B"), ["A", "B"])
        rows[3][3:5] = [20.0, 5.0]  # the contact has its own reading: used as well
        self.assertEqual(default_attitude_labels(rows, "A/B"), ["A", "B", "A/B"])

    def test_import_reads_kind_and_label_and_blank_boundary_attitudes(self):
        layer = QgsVectorLayer(
            "Point?crs=EPSG:6676&field=kind:string&field=label:string&field=strike:string&field=dip:string",
            "p", "memory",
        )
        features = []
        for x, values in enumerate(
            [("", "A/B", "", ""), ("", "A", "30", "20"), ("", "A", "", ""), ("", "", "10", "5"), ("boundary", "", "", "")]
        ):
            feature = QgsFeature(layer.fields())
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, 0)))
            feature.setAttributes(list(values))
            features.append(feature)
        layer.dataProvider().addFeatures(features)
        fields = {"elevation": None, "strike": "strike", "dip": "dip", "kind": "kind", "label": "label"}
        rows, skipped = read_outcrops(
            layer, layer.getFeatures(), layer.crs(), fields, "rhr", elevation_of=lambda x, y: 100.0
        )
        self.assertEqual([(r[5], r[6]) for r in rows], [("boundary", "A/B"), ("attitude", "A"), ("", ""), ("boundary", "")])
        self.assertEqual(rows[0][3:5], (None, None))
        self.assertEqual(len(skipped), 1)  # an attitude without strike and dip
        self.assertIn("走向", skipped[0])


class FieldMathTest(unittest.TestCase):
    def test_normals_are_averaged_not_angles(self):
        field = af.AttitudeField([(0, 0, 350, 30), (100, 0, 10, 30)])
        strike, dip = af.normal_to_strike_dip(field.mean_normal)
        self.assertLess(min(strike, 360 - strike), 0.5)  # 0 degrees, not 180
        self.assertAlmostEqual(dip, 30.0, delta=0.6)

    def test_radius_rules(self):
        self.assertEqual(af.nn_distance(np.array([[0.0, 0.0]])), 0.0)
        self.assertEqual(af.AttitudeField([(0, 0, 10, 10)]).radius, 1.0)  # one reading: the floor
        self.assertEqual(af.AttitudeField([(5, 5, 10, 10), (5, 5, 10, 10)]).radius, 1.0)  # dNN = 0
        field = af.AttitudeField([(0, 0, 10, 10), (400, 0, 10, 10)], "local")
        self.assertAlmostEqual(field.nn_distance, 400.0)
        self.assertAlmostEqual(field.radius, 240.0)  # 0.6 * dNN
        self.assertIsNone(af.AttitudeField([(0, 0, 10, 10)], "almost_planar").radius)
        with self.assertRaises(ValueError):
            af.check_smoothness("rough")

    def test_uniform_readings_give_the_same_plane_for_every_preset(self):
        for preset in af.SMOOTHNESS:
            field = af.AttitudeField([(0, 0, 40, 25), (500, 300, 40, 25), (-200, 100, 40, 25)], preset)
            xs, ys = np.array([300.0, -100.0, 5000.0]), np.array([50.0, 400.0, -3000.0])
            got = af.stratum_elevation([(10, 20, 800.0)], field, xs, ys)
            np.testing.assert_allclose(got, plane_z(40, 25, 10, 20, 800.0)(xs, ys), atol=1e-6, err_msg=preset)

    def test_presets_order_the_response_to_a_single_odd_reading(self):
        readings = [(0, 0, 20, 20), (300, 0, 20, 20), (600, 0, 20, 20), (900, 0, 80, 20)]
        strikes = {}
        for preset in ("local", "standard", "smooth", "almost_planar"):
            field = af.AttitudeField(readings, preset)
            strikes[preset] = af.normal_to_strike_dip(field.unit_normal([900], [0])[0])[0]
        self.assertGreater(strikes["local"], strikes["standard"])
        self.assertGreater(strikes["standard"], strikes["smooth"])
        self.assertGreater(strikes["smooth"], strikes["almost_planar"])

    def test_far_from_every_reading_the_regional_mean_wins(self):
        field = af.AttitudeField([(0, 0, 20, 20), (10, 0, 20, 20), (20, 0, 60, 20)], "local")
        far = af.normal_to_strike_dip(field.unit_normal([50000], [0])[0])
        mean = af.normal_to_strike_dip(field.mean_normal)
        self.assertAlmostEqual(far[0], mean[0], places=3)

    def test_uniform_readings_give_the_exact_plane(self):
        field = af.AttitudeField([(0, 0, 40, 25), (500, 300, 40, 25), (-200, 100, 40, 25)])
        xs, ys = np.array([300.0, -100.0, 700.0]), np.array([50.0, 400.0, -300.0])
        got = af.stratum_elevation([(10, 20, 800.0)], field, xs, ys)
        np.testing.assert_allclose(got, plane_z(40, 25, 10, 20, 800.0)(xs, ys), atol=1e-6)

    def test_poisson_integration_gives_the_exact_plane_for_uniform_readings(self):
        field = af.AttitudeField([(0, 0, 40, 25), (500, 300, 40, 25), (-200, 100, 40, 25)])
        xs, ys = np.array([300.0, -100.0, 700.0]), np.array([50.0, 400.0, -300.0])
        got = af.poisson_elevation([(10, 20, 800.0)], field, xs, ys)
        np.testing.assert_allclose(got, plane_z(40, 25, 10, 20, 800.0)(xs, ys), atol=1e-6)

    def test_poisson_integration_holds_a_single_boundary_point_and_stays_near_the_line_integral(self):
        readings = [(0, 0, 30, 20), (400, 0, 40, 25), (0, 400, 35, 22), (400, 400, 38, 24)]
        field = af.AttitudeField(readings, "smooth")
        xs, ys = np.array([100.0, 250.0, 300.0]), np.array([100.0, 300.0, 50.0])
        at_anchor = af.poisson_elevation([(200, 200, 500.0)], field, [200.0], [200.0])
        self.assertAlmostEqual(float(at_anchor[0]), 500.0, delta=1e-3)
        line = af.stratum_elevation([(200, 200, 500.0)], field, xs, ys)
        poisson = af.poisson_elevation([(200, 200, 500.0)], field, xs, ys)
        self.assertLess(float(np.abs(line - poisson).max()), 5.0)

    def test_poisson_domain_depends_on_the_model_only(self):
        field = af.AttitudeField([(0, 0, 30, 20), (400, 0, 40, 25), (0, 400, 35, 22)], "smooth")
        anchors = [(200, 200, 500.0)]
        first, second = af.PoissonSurface(anchors, field), af.PoissonSurface(anchors, field)
        self.assertEqual(first.bounds(), second.bounds())
        np.testing.assert_array_equal(first.values, second.values)
        xs, ys = np.array([10.0, 250.0, 380.0, 900.0]), np.array([30.0, 100.0, 390.0, -700.0])
        together = first(xs, ys)
        alone = np.array([first([x], [y])[0] for x, y in zip(xs, ys)])  # the query set changes nothing
        np.testing.assert_array_equal(together, alone)

    def test_poisson_domain_does_not_collapse_for_one_reading_or_collinear_readings(self):
        cases = {
            "one reading": ([(50, 50, 30, 20)], [(50, 50, 100.0)]),
            "collinear": ([(0, 0, 30, 20), (100, 0, 30, 20), (300, 0, 30, 20)], [(150, 0, 100.0)]),
            "same y and a lone anchor": ([(0, 5, 30, 20), (10, 5, 30, 20)], [(5, 5, 100.0)]),
        }
        for name, (readings, anchors) in cases.items():
            surface = af.PoissonSurface(anchors, af.AttitudeField(readings))
            x_min, x_max, y_min, y_max = surface.bounds()
            self.assertGreater(x_max - x_min, 0.0, name)
            self.assertGreater(y_max - y_min, 0.0, name)
            self.assertGreaterEqual(min(surface.nx, surface.ny), 3, name)
            self.assertTrue(np.isfinite(surface.values).all(), name)
            self.assertAlmostEqual(float(surface([anchors[0][0]], [anchors[0][1]])[0]), 100.0, delta=1e-3, msg=name)

    def test_poisson_surface_has_no_step_across_the_domain_edge(self):
        readings = [(0, 0, 30, 20), (400, 0, 40, 25), (0, 400, 35, 22), (400, 400, 38, 24)]
        surface = af.PoissonSurface([(200, 200, 500.0)], af.AttitudeField(readings, "smooth"))
        x_min, x_max, y_min, y_max = surface.bounds()
        along = np.linspace(y_min, y_max, 50)
        eps = 1.0e-6
        for edge in (x_min, x_max):
            inside = surface(np.full(50, edge + (eps if edge == x_min else -eps)), along)
            outside = surface(np.full(50, edge + (-eps if edge == x_min else eps)), along)
            np.testing.assert_allclose(inside, outside, atol=1e-3)
        # beyond the edge the surface continues at the field's slope, with no jump or fold
        line_x = np.linspace(x_max - 20.0, x_max + 20.0, 41)
        values = surface(line_x, np.full(41, 200.0))
        steps = np.diff(values)
        self.assertLess(float(np.abs(np.diff(steps)).max()), 0.5 * float(np.abs(steps).max()) + 1.0)

    def test_integration_names(self):
        self.assertEqual(af.DEFAULT_INTEGRATION, "line")
        with self.assertRaises(ValueError):
            af.check_integration("spline")

    def test_every_boundary_point_is_passed_exactly(self):
        field = af.AttitudeField([(0, 0, 30, 20), (400, 0, 40, 25)])
        anchors = [(100, 100, 500.0), (300, 200, 520.0), (200, -100, 470.0)]
        got = af.stratum_elevation(anchors, field, [a[0] for a in anchors], [a[1] for a in anchors])
        np.testing.assert_array_equal(got, [500.0, 520.0, 470.0])

    def test_surface_follows_the_surrounding_readings(self):
        # Strike turns from 20 (west) to 60 (east); the surface bends with it.
        field = af.AttitudeField([(0, 0, 20, 20), (200, 0, 20, 20), (1800, 0, 60, 20), (2000, 0, 60, 20)])
        west = af.normal_to_strike_dip(field.unit_normal([100], [0])[0])[0]
        east = af.normal_to_strike_dip(field.unit_normal([1900], [0])[0])[0]
        self.assertAlmostEqual(west, 20.0, delta=3.0)
        self.assertAlmostEqual(east, 60.0, delta=3.0)
        bent = af.stratum_elevation([(100, 0, 100.0)], field, [1900], [800])[0]
        flat = plane_z(20, 20, 100, 0, 100.0)(1900, 800)
        self.assertGreater(abs(bent - flat), 5.0)

    def test_opposing_steep_dips_are_refused(self):
        with self.assertRaises(ModelInputError) as caught:
            af.AttitudeField([(0, 0, 0, 80), (1, 0, 180, 80)])
        self.assertIn("打ち消し合い", caught.exception.message)
        self.assertTrue(caught.exception.next_action)

    def test_local_cancelling_is_an_error_but_not_far_away(self):
        # Opposing steep dips close together cancel there; far away only the pull acts.
        readings = [(0, 0, 0, 80), (1, 0, 180, 80), (2000, 0, 0, 20), (2001, 0, 0, 20), (2002, 0, 0, 20),
                    (2003, 0, 0, 20), (2004, 0, 0, 20), (2005, 0, 0, 20), (2006, 0, 0, 20), (2007, 0, 0, 20)]
        field = af.AttitudeField(readings, "local")
        with self.assertRaises(ModelInputError):
            field.gradient(np.array([0.5]), np.array([0.0]))
        field = af.AttitudeField(readings, "local")
        field.gradient(np.array([1000.0]), np.array([0.0]))  # no reading carries weight here

    def test_very_steep_slopes_are_cut_back_and_reported(self):
        field = af.AttitudeField([(0, 0, 0, 89.5)], "almost_planar")
        gx, gy = field.gradient(np.array([10.0]), np.array([10.0]))
        self.assertAlmostEqual(float(np.hypot(gx, gy)[0]), np.tan(np.radians(85.0)), places=6)
        self.assertIn("85°", field.warnings()[0])

    def test_coarse_grid_covers_the_pixel_centres_and_upsamples_exactly(self):
        for count in (7, 300, 1000):
            axis = af.coarse_axes(count, 256)
            self.assertEqual((axis[0], axis[-1]), (0.5, count - 0.5))
        u = np.linspace(0.5, 299.5, 256)
        coarse = 3.0 * u[None, :] + 2.0 * u[:, None]
        full = af.upsample(coarse, 300, 300)
        centres = np.arange(300) + 0.5
        np.testing.assert_allclose(full, 3.0 * centres[None, :] + 2.0 * centres[:, None], atol=1e-9)


class RobustTest(unittest.TestCase):
    GOOD = [(0, 0, 30, 20), (400, 100, 30, 20), (800, -100, 30, 20), (200, 500, 30, 20), (700, 600, 30, 20)]

    def report(self, readings, smoothness="standard", suppress=True):
        fit = af.robust_fit(readings, smoothness, suppress)
        refs = [(n, "A", r[0], r[1], "attitude") for n, r in enumerate(readings, start=1)]
        return fit, af.outlier_report(fit, refs)

    def test_uniform_readings_keep_weight_one_and_the_exact_plane(self):
        fit, report = self.report(self.GOOD)
        np.testing.assert_array_equal(fit.weights, np.ones(5))
        self.assertTrue(all(item["flag"] is None for item in report["items"]))
        self.assertEqual(report["flag_deg"], 25.0)  # sigma sits on its floor
        field = af.AttitudeField(self.GOOD, "standard", fit.weights)
        xs, ys = np.array([300.0, 5000.0]), np.array([50.0, -4000.0])
        got = af.stratum_elevation([(10, 20, 800.0)], field, xs, ys)
        np.testing.assert_allclose(got, plane_z(30, 20, 10, 20, 800.0)(xs, ys), atol=1e-6)

    def test_an_odd_reading_is_flagged_and_its_weight_lowered(self):
        readings = [*self.GOOD, (500, 300, 150, 50)]
        fit, report = self.report(readings)
        self.assertTrue(report["damped"])
        flagged = [item for item in report["items"] if item["flag"]]
        self.assertEqual([item["no"] for item in flagged], [6])
        self.assertEqual(flagged[0]["flag"], "outlier")
        self.assertLess(fit.weights[5], 0.6)
        self.assertGreater(fit.weights[:5].min(), 0.9)
        self.assertGreater(flagged[0]["theta_loo_deg"], 50.0)
        json.dumps(report)
        self.assertIn("6 行目", af.outlier_warnings(report)[0])

    def test_damping_pulls_the_surface_back_to_the_majority(self):
        readings = [*self.GOOD, (500, 300, 150, 50)]
        truth = plane_z(30, 20, 0, 0, 100.0)(1500.0, 900.0)

        def at_far_point(suppress):
            fit = af.robust_fit(readings, "smooth", suppress)
            field = af.AttitudeField(readings, "smooth", fit.weights)
            return af.stratum_elevation([(0, 0, 100.0)], field, [1500.0], [900.0])[0]

        self.assertLess(abs(at_far_point(True) - truth), abs(at_far_point(False) - truth))

    def test_with_three_readings_or_fewer_nothing_is_damped(self):
        fit, report = self.report([(0, 0, 30, 20), (400, 0, 30, 20), (200, 300, 150, 50)])
        self.assertFalse(report["damped"])
        np.testing.assert_array_equal(fit.weights, np.ones(3))
        self.assertTrue(any(item["flag"] for item in report["items"]))  # still reported
        self.assertIn("3 点以下", " ".join(af.outlier_warnings(report)))

    def test_switched_off_still_reports_without_damping(self):
        fit, report = self.report([*self.GOOD, (500, 300, 150, 50)], suppress=False)
        np.testing.assert_array_equal(fit.weights, np.ones(6))
        self.assertTrue(report["items"][5]["flag"])
        self.assertIn("OFF", " ".join(af.outlier_warnings(report)))

    def test_a_reversed_dip_direction_gets_its_own_message(self):
        steep = [(0, 0, 30, 80), (400, 100, 30, 80), (800, -100, 30, 80), (200, 500, 30, 80), (700, 600, 30, 80)]
        _, report = self.report([*steep, (500, 300, 210, 80)])  # strike +180: dips the other way
        item = report["items"][5]
        self.assertEqual(item["flag"], "direction")
        self.assertGreater(item["theta_loo_deg"], 120.0)
        self.assertLess(item["theta_axis_deg"], 25.0)
        self.assertIn("E/W", af.outlier_warnings(report)[0])

    def test_one_reading_has_nothing_to_compare(self):
        fit, report = self.report([(0, 0, 30, 20)])
        self.assertIsNone(report["items"][0]["theta_loo_deg"])
        self.assertFalse(report["damped"])

    def test_flat_dot_products_are_clipped(self):
        # Two identical normals can give a dot product of 1 + 1e-16.
        self.assertEqual(af._angles(np.array([0.0, 0.0, 1.0]), np.array([0.0, 0.0, 1.0 + 1e-15])), (0.0, 0.0))


class BoundaryWeightTest(unittest.TestCase):
    def test_the_boundary_reading_wins_at_equal_distance_and_the_plane_stays_exact(self):
        boundary = af.strike_dip_to_normal(0.0, 30.0)
        for weights, closer in (([1.0, 1.0], False), ([2.0, 1.0], True)):
            field = af.AttitudeField([(-100, 0, 0, 30), (100, 0, 60, 30)], "standard", weights)
            mid = field.unit_normal([0.0], [0.0])[0]
            angle = float(np.degrees(np.arccos(np.clip(mid @ boundary, -1, 1))))
            if closer:
                self.assertLess(angle, even)
            else:
                even = angle
        model = get_model("boundary")
        rows = [
            [100, 100, 150, 30, 20, "boundary", "A/B"], [300, 100, 160, 30, 20, "boundary", "A/B"],
            [150, 100, 175, 30, 20, "attitude", "A"], [50, 100, 130, 30, 20, "attitude", "B"],
            [200, 300, 190, 30, 20, "attitude", "A"], [80, 250, 140, 30, 20, "attitude", "B"],
        ]
        xs, ys = [250.0, 40.0, 900.0], [10.0, 400.0, -300.0]
        truth = plane_z(30, 20, 100, 100, 150.0)
        for row in rows:  # every elevation on the same plane, so the anchors agree
            row[2] = float(truth(row[0], row[1]))
        for weight in (0.5, 1.0, 2.0, 7.0):
            params = {"outcrops": rows, "target_boundary": "A/B", "boundary_weight": weight}
            np.testing.assert_allclose(
                model.surface_at(params, list(zip(xs, ys))), [truth(x, y) for x, y in zip(xs, ys)], atol=1e-6)

    def test_weight_must_be_positive_and_finite(self):
        for bad in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                get_model("boundary").validate({
                    "outcrops": [[0, 0, 1, None, None, "boundary", "A/B"], [1, 1, 1, 0, 10, "attitude", "A"]],
                    "target_boundary": "A/B", "boundary_weight": bad})


class SideCheckTest(unittest.TestCase):
    def check(self, rows, labels=("A", "B"), target="A/B"):
        flat = lambda xs, ys: np.full(len(xs), 100.0)  # noqa: E731
        return af.side_check(normalise_rows(rows), target, list(labels), flat)

    def test_units_fall_on_both_sides(self):
        result = self.check(
            [row(0, 0, 110, 10, 10, "", "A"), row(1, 0, 112, 10, 10, "", "A"),
             row(2, 0, 90, 10, 10, "", "B"), row(3, 0, 88, 10, 10, "", "B")]
        )
        self.assertTrue(result["judged"])
        self.assertEqual(result["upper"], "A")
        self.assertEqual(result["reversed"], [])
        self.assertEqual(result["units"]["A"]["above"], 2)
        json.dumps(result)

    def test_one_reversed_reading_is_named(self):
        result = self.check(
            [row(0, 0, 110, 10, 10, "", "A"), row(1, 0, 112, 10, 10, "", "A"), row(4, 0, 105, 10, 10, "", "A"),
             row(2, 0, 90, 10, 10, "", "B"), row(3, 0, 88, 10, 10, "", "B"), row(5, 0, 104, 10, 10, "", "B")]
        )
        self.assertTrue(result["judged"])
        self.assertEqual([(r["no"], r["label"]) for r in result["reversed"]], [(6, "B")])
        self.assertAlmostEqual(result["reversed"][0]["d_m"], 4.0)

    def test_undecidable_cases_say_why(self):
        one_side = self.check([row(0, 0, 110, 10, 10, "", "A"), row(1, 0, 112, 10, 10, "", "A")])
        self.assertFalse(one_side["judged"])
        self.assertIn("B", one_side["reason"])
        same = self.check([row(0, 0, 110, 10, 10, "", "A"), row(1, 0, 120, 10, 10, "", "B")])
        self.assertFalse(same["judged"])
        self.assertIn("同じ側", same["reason"])
        tie = self.check(
            [row(0, 0, 110, 10, 10, "", "A"), row(1, 0, 90, 10, 10, "", "A"), row(2, 0, 80, 10, 10, "", "B")]
        )
        self.assertFalse(tie["judged"])
        not_a_pair = self.check([row(0, 0, 110, 10, 10, "", "A")], target="A")
        self.assertFalse(not_a_pair["judged"])

    def test_tiny_differences_are_not_reversals(self):
        result = self.check(
            [row(0, 0, 110, 10, 10, "", "A"), row(1, 0, 112, 10, 10, "", "A"), row(4, 0, 99.8, 10, 10, "", "A"),
             row(2, 0, 90, 10, 10, "", "B"), row(3, 0, 88, 10, 10, "", "B")]
        )
        self.assertTrue(result["judged"])
        self.assertEqual(result["reversed"], [])
        self.assertEqual(result["units"]["A"]["near"], 1)


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.model = get_model("boundary")

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def params(self, **changes):
        rows = [
            row(100, 100, 150, None, None, "boundary", "A/B"),
            row(150, 150, 170, 0, 20, "attitude", "A"),
            row(60, 60, 120, 0, 20, "attitude", "B"),
        ]
        return {"outcrops": rows, "target_boundary": "A/B", "attitude_labels": ["A", "B"], **changes}

    def test_uniform_readings_match_the_planar_model_on_a_v_valley(self):
        v_valley = lambda x, y: 100.0 + 0.5 * np.abs(x - 100.0)  # noqa: E731
        dem = self.path("v.tif")
        write_dem(dem, 40, 5.0, v_valley)
        boundary_path, planar_path = self.path("b.tif"), self.path("p.tif")
        rows = [
            row(100, 100, 150, None, None, "boundary", "A/B"),
            row(40, 160, 120, 35, 20, "attitude", "A"),
            row(160, 40, 120, 35, 20, "attitude", "B"),
        ]
        self.model.build(dem, boundary_path, {"outcrops": rows, "target_boundary": "A/B"})
        create_planar_stratum_raster(dem, planar_path, 100, 100, 150, 35, 20)
        np.testing.assert_allclose(read_raster(boundary_path), read_raster(planar_path), atol=1e-3)

    def test_poisson_integration_builds_the_same_plane_and_is_validated(self):
        v_valley = lambda x, y: 100.0 + 0.5 * np.abs(x - 100.0)  # noqa: E731
        dem = self.path("pv.tif")
        write_dem(dem, 40, 5.0, v_valley)
        line_path, poisson_path = self.path("l.tif"), self.path("po.tif")
        rows = [
            row(100, 100, 150, None, None, "boundary", "A/B"),
            row(40, 160, 120, 35, 20, "attitude", "A"),
            row(160, 40, 120, 35, 20, "attitude", "B"),
        ]
        base = {"outcrops": rows, "target_boundary": "A/B"}
        self.model.build(dem, line_path, base)
        self.model.build(dem, poisson_path, {**base, "integration": "poisson"})
        np.testing.assert_allclose(read_raster(poisson_path), read_raster(line_path), atol=0.05)
        self.assertIn("Poisson", self.model.summary({**base, "integration": "poisson"}))
        self.assertNotIn("Poisson", self.model.summary(base))
        with self.assertRaises(ValueError):
            self.model.validate({**base, "integration": "spline"})

    def test_build_and_surface_at_agree_for_poisson_even_without_the_cache(self):
        from geol_route_mapper.core.models import boundary as boundary_module

        dem = self.path("agree.tif")
        write_dem(dem, 40, 5.0, lambda x, y: 100.0 + 0.2 * x + 0.1 * y)
        rows = [
            row(100, 100, 150, None, None, "boundary", "A/B"),
            row(40, 160, 120, 35, 20, "attitude", "A"),
            row(160, 40, 130, 50, 25, "attitude", "B"),
            row(30, 40, 140, 20, 15, "attitude", "A"),
            row(170, 150, 125, 60, 22, "attitude", "B"),
        ]
        params = {"outcrops": rows, "target_boundary": "A/B", "integration": "poisson"}
        raster = self.path("agree_out.tif")
        boundary_module.clear_cache()
        self.model.build(dem, raster, params)
        grid = read_raster(raster)
        cells = [(r, c) for r in range(0, 40, 5) for c in range(1, 40, 6)]
        points = [(5.0 * (c + 0.5), 200.0 - 5.0 * (r + 0.5)) for r, c in cells]  # pixel centres
        cached = np.array(self.model.surface_at(params, points))
        boundary_module.clear_cache()
        fresh = np.array(self.model.surface_at(params, points))
        np.testing.assert_array_equal(cached, fresh)
        pixels = np.array([grid[r, c] for r, c in cells])
        self.assertLess(float(np.abs(pixels - cached).max()), 0.1)

    def test_a_dem_larger_than_the_coarse_grid_is_still_exact_to_the_edges(self):
        dem = self.path("big.tif")
        write_dem(dem, 300, 1.0, lambda x, y: 100.0 + 0 * x)
        out, planar = self.path("big_b.tif"), self.path("big_p.tif")
        rows = [row(150, 150, 150, None, None, "boundary", "A/B"), row(10, 10, 100, 70, 15, "attitude", "A")]
        self.model.build(dem, out, {"outcrops": rows, "target_boundary": "A/B", "attitude_labels": ["A"]})
        create_planar_stratum_raster(dem, planar, 150, 150, 150, 70, 15)
        got, want = read_raster(out), read_raster(planar)
        np.testing.assert_allclose(got, want, atol=1e-3)
        self.assertAlmostEqual(got[0, 0], want[0, 0], places=3)  # corners included
        self.assertAlmostEqual(got[-1, -1], want[-1, -1], places=3)

    def test_exact_values_at_the_boundary_points(self):
        params = self.params()
        misfit = [150.0 - z for z in self.model.surface_at(params, [(100, 100)])]
        self.assertEqual(misfit, [0.0])

    def test_unchecked_labels_do_not_leak_in(self):
        rows = self.params()["outcrops"] + [row(30, 170, 130, 120, 40, "attitude", "C")]
        only_ab = self.model.surface_at(self.params(outcrops=rows), [(30, 30), (190, 20)])
        with_c = self.model.surface_at(self.params(outcrops=rows, attitude_labels=["A", "B", "C"]), [(30, 30), (190, 20)])
        without_c_rows = self.model.surface_at(self.params(), [(30, 30), (190, 20)])
        np.testing.assert_allclose(only_ab, without_c_rows)
        self.assertGreater(float(np.abs(with_c - only_ab).max()), 1.0)

    def test_inputs_are_refused_with_row_number_and_next_action(self):
        def refuse(rows, **changes):
            with self.assertRaises(ModelInputError) as caught:
                self.model.validate(self.params(outcrops=rows, **changes))
            self.assertTrue(caught.exception.next_action)
            return caught.exception.message

        good = self.params()["outcrops"]
        self.assertIn("2 行目", refuse([good[0], row(1, 1, 1, None, None, "attitude", "A")]))
        self.assertIn("片方", refuse([good[0], row(1, 1, 1, 10, None, "", "A")]))
        self.assertIn("対象境界「B/C」", refuse(good, target_boundary="B/C"))
        self.assertIn("0 件", refuse(good, attitude_labels=["C"]))
        self.assertIn("対象境界が選ばれていません", refuse(good, target_boundary=""))
        self.assertIn("種別と区分が空", refuse([good[0], row(1, 1, 1, 10, 10, "", "")]))
        self.assertIn("露頭がありません", refuse([]))
        with self.assertRaises(ValueError):
            self.model.validate(self.params(outcrops=[good[0], row(1, 1, 1, 10, 95, "attitude", "A")]))

    def test_a_boundary_point_needs_no_attitude(self):
        self.model.validate(self.params())  # the A/B row has no strike or dip

    def test_diagnose_reports_a_reversed_reading(self):
        rows = [
            row(100, 100, 150, None, None, "boundary", "A/B"),
            row(150, 100, 190, 0, 20, "attitude", "A"), row(60, 100, 200, 0, 20, "attitude", "A"),
            row(20, 100, 105, 0, 20, "attitude", "B"), row(30, 150, 100, 0, 20, "attitude", "B"),
            row(150, 150, 205, 0, 20, "attitude", "B"),  # a B reading high above the contact
        ]
        diagnosis = self.model.diagnose(self.params(outcrops=rows))
        check = diagnosis["side_check"]
        self.assertTrue(check["judged"])
        self.assertEqual([r["no"] for r in check["reversed"]], [6])
        self.assertTrue(any("反対側" in w for w in diagnosis["warnings"]))


@unittest.skipUnless(os.path.isdir(TESTDATA), "testdata_matsumoto is not next to the plugin")
class SampleDataTest(unittest.TestCase):
    DEM = os.path.join(TESTDATA, "dem_detail", "dem_test_1m_6676.tif")

    def load(self, name):
        ds = gdal.Open(self.DEM)
        band, gt = ds.GetRasterBand(1), ds.GetGeoTransform()
        grid, nodata = band.ReadAsArray(), band.GetNoDataValue()
        rows = []
        with open(os.path.join(TESTDATA, "samples", name), encoding="utf-8") as handle:
            for record in csv.DictReader(handle):
                x, y = float(record["x"]), float(record["y"])
                col, line = int((x - gt[0]) / gt[1]), int((y - gt[3]) / gt[5])
                self.assertTrue(0 <= col < grid.shape[1] and 0 <= line < grid.shape[0], record)
                self.assertNotEqual(grid[line, col], nodata, record)  # a valid DEM cell
                strike = float(record["strike"]) if record["strike"] else None
                dip = float(record["dip"]) if record["dip"] else None
                rows.append([x, y, float(grid[line, col]), strike, dip, record["kind"], record["label"]])
        return rows

    def test_sample_file_is_consistent(self):
        rows = self.load("outcrops_abc_sample.csv")
        labels = sorted({r[6] for r in rows})
        self.assertEqual(labels, ["A", "A/B", "A/C", "B", "B/C", "C"])
        self.assertEqual(sum(1 for r in rows if r[5] == "boundary" and r[6] == "A/B"), 2)
        for target, expected_upper in (("A/B", "A"), ("B/C", "B")):
            params = {"outcrops": rows, "target_boundary": target}
            model = get_model("boundary")
            model.validate(params)
            check = model.diagnose(params)["side_check"]
            self.assertTrue(check["judged"], (target, check))
            self.assertEqual(check["reversed"], [], (target, check))
            self.assertEqual(check["upper"], expected_upper)

    def test_curved_file_flags_the_odd_reading_and_the_presets_differ(self):
        rows = self.load("outcrops_abc_curved_sample.csv")
        model = get_model("boundary")
        report = model.diagnose({"outcrops": rows, "target_boundary": "A/B"})["outlier_checks"]
        self.assertEqual([(i["no"], i["flag"]) for i in report["items"] if i["flag"]], [(6, "outlier")])
        points = [(r[0], r[1]) for r in rows]
        local, planar = (
            np.array(model.surface_at({"outcrops": rows, "target_boundary": "A/B", "smoothness": s}, points))
            for s in ("local", "almost_planar")
        )
        self.assertGreater(float(np.abs(local - planar).max()), 5.0)

    def test_row_numbers_follow_the_table_when_a_row_is_switched_off(self):
        # Table rows 1 and 2 are switched off; the first kept row is table row 3.
        rows = [
            [100, 100, 150, None, None, "boundary", "A/B", 3],
            [150, 100, 175, 0, 20, "attitude", "A", 4],
            [50, 100, 130, 0, 20, "attitude", "B", 5],
            [80, 40, 120, 0, 20, "attitude", "B", 6],  # below the contact: fine
            [60, 80, 50, 0, 20, "attitude", "A", 8],  # an A reading far below the contact: reversed
            [140, 60, 172, 0, 20, "attitude", "A", 9],
        ]
        model = get_model("boundary")
        check = model.diagnose({"outcrops": rows, "target_boundary": "A/B"})
        self.assertEqual([r["no"] for r in check["side_check"]["reversed"]], [8])
        self.assertEqual([i["no"] for i in check["outlier_checks"]["items"]], [4, 5, 6, 8, 9])
        rows[2][3] = 10.0  # table row 5: a strike without a dip
        rows[2][4] = None
        with self.assertRaises(ModelInputError) as caught:
            model.validate({"outcrops": rows, "target_boundary": "A/B"})
        self.assertIn("5 行目", caught.exception.message)

    def test_boundary_rows_carry_attitudes_except_in_the_blank_file(self):
        full = self.load("outcrops_abc_sample.csv")
        blank = self.load("outcrops_abc_blank_boundary_sample.csv")
        self.assertTrue(all(r[3] is not None for r in full if r[5] == "boundary"))
        self.assertTrue(all(r[3] is None for r in blank if r[5] == "boundary"))
        model = get_model("boundary")
        for rows in (full, blank):
            params = {"outcrops": rows, "target_boundary": "A/B"}
            model.validate(params)
        self.assertEqual(model.diagnose({"outcrops": full, "target_boundary": "A/B"})["outlier_checks"]["readings"], 10)
        self.assertEqual(model.diagnose({"outcrops": blank, "target_boundary": "A/B"})["outlier_checks"]["readings"], 8)

    def test_every_sample_has_its_csvt(self):
        for name in sorted(os.listdir(os.path.join(TESTDATA, "samples"))):
            if name.startswith("outcrops_abc_") and name.endswith(".csv"):
                path = os.path.join(TESTDATA, "samples", name + "t")
                self.assertTrue(os.path.exists(path), name)
                with open(path, encoding="utf-8") as handle:  # one type per column of the header
                    types = handle.read().split(",")
                with open(os.path.join(TESTDATA, "samples", name), encoding="utf-8") as handle:
                    self.assertEqual(len(types), len(handle.readline().split(",")), name)

    def test_discordant_boundary_reading_gets_the_boundary_warning(self):
        rows = self.load("outcrops_abc_discordant_boundary_sample.csv")
        model = get_model("boundary")
        on = model.diagnose({"outcrops": rows, "target_boundary": "A/B", "suppress_outliers": True})
        off = model.diagnose({"outcrops": rows, "target_boundary": "A/B", "suppress_outliers": False})
        flagged = [i for i in on["outlier_checks"]["items"] if i["flag"]]
        self.assertEqual([(i["no"], i["kind"], i["flag"]) for i in flagged], [(12, "boundary", "outlier")])
        self.assertEqual(flagged[0]["type_weight"], 2.0)
        self.assertLess(flagged[0]["weight"], 2.0)
        self.assertEqual([i["weight"] for i in off["outlier_checks"]["items"] if i["no"] == 12], [2.0])
        text = " ".join(on["warnings"])
        self.assertIn("12 行目（A/B・境界露頭）", text)
        self.assertIn("不整合", text)
        self.assertIn("OFF", text)
        # the two weights give clearly different surfaces
        pts = [(-43500.0 + 150 * i, 27300.0 + 150 * i) for i in range(8)]
        low, high = (
            np.array(model.surface_at({"outcrops": rows, "target_boundary": "A/B", "boundary_weight": w}, pts))
            for w in (1.0, 2.0))
        self.assertGreater(float(np.abs(low - high).max()), 5.0)

    def test_few_file_is_reported_but_not_damped(self):
        rows = self.load("outcrops_abc_few_sample.csv")
        diagnosis = get_model("boundary").diagnose({"outcrops": rows, "target_boundary": "A/B"})
        report = diagnosis["outlier_checks"]
        self.assertFalse(report["damped"])
        self.assertTrue(any(i["flag"] for i in report["items"]))
        self.assertIn("3 点以下", " ".join(diagnosis["warnings"]))

    def test_error_file_names_the_row(self):
        rows = self.load("outcrops_abc_error_sample.csv")
        with self.assertRaises(ModelInputError) as caught:
            get_model("boundary").validate({"outcrops": rows, "target_boundary": "A/B"})
        self.assertIn("5 行目", caught.exception.message)

    def test_reversed_file_warns(self):
        rows = self.load("outcrops_abc_reversed.csv")
        diagnosis = get_model("boundary").diagnose({"outcrops": rows, "target_boundary": "A/B"})
        self.assertEqual(len(diagnosis["side_check"]["reversed"]), 1)
        self.assertEqual(diagnosis["side_check"]["reversed"][0]["label"], "B")
        self.assertTrue(diagnosis["warnings"])


class BoundaryApiTest(ApiTestCase):
    ROWS = [
        [100, 100, 150, None, None, "boundary", "A/B"],
        [150, 100, 175, 0, 20, "attitude", "A"],
        [50, 100, 130, 0, 20, "attitude", "B"],
    ]

    def run_model(self, **kwargs):
        return self.api.run_boundary_model(dem="TestDEM", outcrops=self.ROWS, contour_interval=20.0, **kwargs)

    def test_run_is_json_safe_non_blocking_and_reports_the_checks(self):
        with no_dialogs():
            result = self.assert_ok(self.run_model(model_name="Bnd"))
        self.assertEqual(result["mode"], "boundary")
        self.assertEqual(result["target_boundary"], "A/B")
        self.assertEqual(result["attitude_labels"], ["A", "B"])
        self.assertEqual(result["executed_by"], "api")
        self.assertEqual(result["misfit_m"]["max_abs"], 0.0)
        self.assertEqual(len(result["misfit_m"]["per_outcrop"]), 1)  # the boundary point
        self.assertTrue(result["side_check"]["judged"])
        self.assertEqual(result["side_check"]["reversed"], [])
        self.assertEqual(result["warnings"], [])

    def test_misfit_entries_say_which_row_and_unit_each_point_was(self):
        rows = [[0, 0, 100, None, None, "boundary", "B/C"], *self.ROWS]
        result = self.assert_ok(self.api.run_boundary_model(
            dem="TestDEM", outcrops=rows, target_boundary="A/B", contour_interval=20.0, model_name="Row"))
        entry = result["misfit_m"]["per_outcrop"][0]
        self.assertEqual((entry["label"], entry["no"], entry["row"], entry["unit_label"]), ("1", 1, 2, "A/B"))
        self.assertEqual(entry["misfit_m"], 0.0)

    def boundary_colours(self, *groups):
        colours = []
        for name in groups:
            layer = QgsProject.instance().mapLayersByName(f"Geologic_Boundary_{name}")[0]
            symbol = layer.renderer().symbol()
            colours.append(symbol.symbolLayer(symbol.symbolLayerCount() - 1).color().name())
        return colours

    def test_overlay_gives_each_shown_trial_its_own_colour_and_single_view_restores_it(self):
        first = self.assert_ok(self.run_model(model_name="One"))["group_name"]
        second = self.assert_ok(self.run_model(model_name="Two", integration="poisson"))["group_name"]
        self.assert_ok(self.api.select_trial(first))
        self.assertEqual(self.boundary_colours(first, second), ["#d32f2f", "#d32f2f"])
        self.assert_ok(self.api.select_trial(second, overlay=True))
        one, two = self.boundary_colours(first, second)
        self.assertNotEqual(one, two)
        self.assertIn(first, self.plugin.dock_widget.st_compare_legend.text())
        self.assert_ok(self.api.select_trial(first))
        self.assertEqual(self.boundary_colours(first, second), ["#d32f2f", "#d32f2f"])
        self.assertEqual(self.plugin.dock_widget.st_compare_legend.text(), "")

    def test_poisson_integration_runs_through_the_api_and_is_saved(self):
        with no_dialogs():
            result = self.assert_ok(self.run_model(model_name="Poi", integration="poisson"))
        self.assertEqual(result["integration"], "poisson")
        self.assertLess(result["misfit_m"]["max_abs"], 0.05)
        self.assertEqual(load_trial_json(result["json_path"])["params"]["integration"], "poisson")
        default = self.assert_ok(self.run_model(model_name="Lin"))
        self.assertEqual(default["integration"], "line")
        dock = self.plugin.dock_widget
        self.assertEqual(dock.bd_integration.currentData(), "line")
        self.assert_ok(self.api.reload_trial(json_path=result["json_path"]))
        self.assertEqual(dock.bd_integration.currentData(), "poisson")  # the panel follows the reloaded trial
        self.assertEqual(self.api.get_state()["boundary_choice"]["integration"], "poisson")
        self.assert_failed(self.run_model(model_name="Bad", integration="spline"), "invalid_argument")

    def test_trial_json_round_trip_and_reload_keep_one_array(self):
        result = self.assert_ok(self.run_model(model_name="Rt"))
        data = load_trial_json(result["json_path"])
        self.assertEqual(data["mode"], "boundary")
        self.assertEqual(data["executed_by"], "api")
        self.assertEqual(len(data["params"]["outcrops"]), 3)
        self.assertEqual(data["params"]["target_boundary"], "A/B")
        self.assertEqual(data["params"]["attitude_labels"], ["A", "B"])
        self.assertIn("declination_west_deg", data)
        self.assertNotIn("boundary_points", data["params"])
        reloaded = self.assert_ok(self.api.reload_trial(json_path=result["json_path"]))
        self.assertEqual(reloaded["mode"], "boundary")
        dock = self.plugin.dock_widget
        self.assertEqual(dock._table_count(), 3)  # rows are not doubled
        self.assertEqual(dock.bd_target.currentText(), "A/B")

    def test_outlier_checks_come_back_through_the_api_and_the_switch_is_stored(self):
        rows = [
            [100, 100, 150, None, None, "boundary", "A/B"],
            [150, 100, 175, 0, 20, "attitude", "A"], [150, 140, 178, 0, 20, "attitude", "A"],
            [150, 60, 172, 0, 20, "attitude", "A"], [50, 100, 130, 0, 20, "attitude", "B"],
            [50, 140, 133, 0, 20, "attitude", "B"], [30, 60, 128, 120, 55, "attitude", "B"],
        ]
        result = self.assert_ok(self.api.run_boundary_model(
            dem="TestDEM", outcrops=rows, contour_interval=20.0, model_name="Out", suppress_outliers=True))
        checks = result["outlier_checks"]
        self.assertTrue(checks["damped"])
        self.assertEqual([i["no"] for i in checks["items"] if i["flag"]], [7])
        self.assertTrue(any("7 行目" in w for w in result["warnings"]))
        self.assertEqual(load_trial_json(result["json_path"])["params"]["suppress_outliers"], True)
        off = self.assert_ok(self.api.run_boundary_model(
            dem="TestDEM", outcrops=rows, contour_interval=20.0, model_name="Off", suppress_outliers=False))
        self.assertFalse(off["outlier_checks"]["damped"])
        self.assertEqual(self.api.reload_trial(json_path=off["json_path"])["ok"], True)
        self.assertFalse(self.plugin.dock_widget.bd_suppress.isChecked())

    def test_attitude_layer_has_attributes_three_styles_and_labels(self):
        rows = [
            [100, 100, 150, 0, 20, "boundary", "A/B"], [100, 140, 152, None, None, "boundary", "A/B"],
            [150, 100, 175, 0, 20, "attitude", "A"], [150, 140, 178, 0, 20, "attitude", "A"],
            [150, 60, 172, 0, 20, "attitude", "A"], [50, 100, 130, 0, 20, "attitude", "B"],
            [50, 140, 133, 0, 20, "attitude", "B"], [30, 60, 128, 120, 55, "attitude", "B"],
        ]
        result = self.assert_ok(self.api.run_boundary_model(
            dem="TestDEM", outcrops=rows, contour_interval=20.0, model_name="Look", boundary_weight=3.0))
        self.assertEqual(result["boundary_weight"], 3.0)
        layer = [l for l in QgsProject.instance().mapLayers().values() if l.name().startswith("Attitudes_")][0]
        names = layer.fields().names()
        for field in ("kind", "weight", "type_weight", "theta_loo_deg", "flag"):
            self.assertIn(field, names)
        by_no = {f["no"]: f for f in layer.getFeatures()}
        self.assertEqual(by_no[1]["kind"], "境界")
        self.assertEqual(by_no[1]["type_weight"], 3.0)
        self.assertEqual(by_no[8]["flag"], "outlier")
        self.assertEqual(by_no[3]["flag"], "正常")
        self.assertEqual(by_no[1]["label"], "A/B 20°")
        rules = layer.renderer().rootRule().children()
        self.assertEqual([r.label() for r in rules], ["Flagged (outlier / direction)", "Boundary outcrop", "Attitude A", "Attitude B", "Other attitudes"])
        # the unit is told by colour: A blue, B green, a boundary black, a flagged reading orange
        self.assertEqual(
            [r.symbol().color().name().upper() for r in rules],
            ["#D95F02", "#111111", "#0072B2", "#009E73", "#4D4D4D"],
        )
        # exactly one rule draws each point: a flagged boundary reading is orange only
        context = QgsExpressionContext()
        context.appendScope(QgsExpressionContextUtils.layerScope(layer))
        for feature in layer.getFeatures():
            context.setFeature(feature)
            drawn = [r.label() for r in rules if r.filterExpression() != "ELSE" and QgsExpression(r.filterExpression()).evaluate(context)]
            if feature["flag"] != "正常":
                expected = "Flagged (outlier / direction)"
            else:
                expected = "Boundary outcrop" if feature["kind"] == "境界" else f"Attitude {feature['unit']}"
            self.assertEqual(drawn, [expected], feature["no"])
        # the dip in degrees is written beside each mark
        self.assertTrue(layer.labelsEnabled())
        self.assertIn("走向", layer.mapTipTemplate())
        self.assertEqual(load_trial_json(result["json_path"])["params"]["boundary_weight"], 3.0)
        self.assert_failed(self.api.run_boundary_model(
            dem="TestDEM", outcrops=rows, contour_interval=20.0, boundary_weight=0), "invalid_argument")

    @staticmethod
    def _turn_gap(a, b):
        """Smallest angle (deg) between two directions."""
        return abs((a - b + 180.0) % 360.0 - 180.0)

    def _mark_angle(self, layer, feature):
        """Angle (deg) of the first symbol layer of the first rule that draws ``feature``."""
        context = QgsExpressionContext(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
        context.setFeature(feature)
        symbol = layer.renderer().rootRule().children()[-1].symbol()
        prop = symbol.symbolLayer(1).dataDefinedProperties().property(QgsSymbolLayer.PropertyAngle)
        fresh = QgsProperty.fromExpression(prop.expressionString())  # a property caches its prepared expression
        return float(fresh.value(context, 0.0)[0]) % 360.0

    def test_a_trial_draws_the_followed_attitudes_as_strike_dip_marks(self):
        result = self.assert_ok(self.run_model(model_name="Marks"))
        layers = [l for l in QgsProject.instance().mapLayers().values() if l.name().startswith("Attitudes_")]
        self.assertEqual(len(layers), 1)
        layer = layers[0]
        feature = next(layer.getFeatures())
        self.assertIn("°", feature["label"])
        self.assertIsNotNone(feature["strike"])  # the symbol turns by it plus the published correction
        self.assertIn("grm_azimuth_correction", layer.renderer().rootRule().children()[-1].symbol().symbolLayer(1).dataDefinedProperties().property(
            QgsSymbolLayer.PropertyAngle).expressionString())
        self.assertGreaterEqual(layer.featureCount(), 1)
        self.assertEqual(result["ok"], True)
        self.assertLess(self._turn_gap(self._mark_angle(layer, feature), feature["strike"]), 1.0)
        self.api._dock().st_declination.setValue(8.0)  # the marks follow Tab 2 at once
        self.assertLess(self._turn_gap(self._mark_angle(layer, feature), feature["strike"] - 8.0), 1.0)
        data = {"mode": "boundary", "params": {"outcrops": self.ROWS, "target_boundary": "A/B", "attitude_labels": ["A"]}}
        marks = trial_attitudes(data)
        self.assertTrue(marks and all(m["unit"] == "A" for m in marks))
        self.assertEqual(trial_attitudes({"mode": "planar", "params": {}}), [])

    def test_smoothness_is_stored_validated_and_restored(self):
        result = self.assert_ok(self.run_model(model_name="Sm", smoothness="smooth"))
        self.assertEqual(result["smoothness"], "smooth")
        data = load_trial_json(result["json_path"])
        self.assertEqual(data["params"]["smoothness"], "smooth")
        self.assert_ok(self.api.reload_trial(json_path=result["json_path"]))
        self.assertEqual(self.plugin.dock_widget.bd_smoothness.currentData(), "smooth")
        refused = self.assert_failed(self.run_model(smoothness="rough"), "invalid_argument")
        self.assertIn("almost_planar", refused["message"])
        self.assertEqual(self.assert_ok(self.run_model(model_name="Dflt"))["smoothness"], "standard")
        for preset in ("local", "almost_planar"):
            self.assert_ok(self.run_model(model_name=preset, smoothness=preset, save_json=False))

    def test_a_trial_saved_without_smoothness_reloads_as_standard(self):
        params = {"outcrops": self.ROWS, "target_boundary": "A/B", "attitude_labels": ["A", "B"]}
        self.assertEqual(
            get_model("boundary").summary(params).split("・")[-1], "標準"
        )

    def test_the_declination_is_applied_once(self):
        plain = self.assert_ok(self.run_model(model_name="D0", declination_west_deg=0.0, save_json=True))
        turned = self.assert_ok(self.run_model(model_name="D8", declination_west_deg=8.0, save_json=True))
        stored = load_trial_json(turned["json_path"])
        self.assertEqual(stored["declination_west_deg"], 8.0)
        self.assertEqual(stored["params"]["outcrops"][1][3], 0.0)  # entered strike, not corrected
        self.assertNotEqual(stored["azimuth_correction_deg"], load_trial_json(plain["json_path"])["azimuth_correction_deg"])

    def test_errors_are_structured(self):
        with no_dialogs():
            no_target = self.api.run_boundary_model(
                dem="TestDEM", outcrops=[*self.ROWS, [20, 20, 120, None, None, "boundary", "B/C"]]
            )
            self.assert_failed(no_target, "invalid_argument")
            self.assertIn("B/C", no_target["next_action"])
            bare = self.api.run_boundary_model(
                dem="TestDEM", outcrops=[self.ROWS[0], [150, 100, 175, None, None, "attitude", "A"]]
            )
            self.assert_failed(bare, "invalid_argument")
            self.assertIn("2 行目", bare["message"])
            self.assertTrue(bare["next_action"])
            none_left = self.api.run_boundary_model(dem="TestDEM", outcrops=self.ROWS, attitude_labels=["C"])
            self.assertIn("0 件", self.assert_failed(none_left, "invalid_argument")["message"])
            steep = self.api.run_boundary_model(
                dem="TestDEM",
                outcrops=[self.ROWS[0], [100, 100.5, 150, 0, 80, "attitude", "A"], [100, 99.5, 150, 180, 80, "attitude", "B"]],
            )
            self.assertIn("打ち消し合い", self.assert_failed(steep, "invalid_argument")["message"])

    def test_describe_and_state_know_the_new_model(self):
        operations = self.api.describe()["operations"]
        self.assertIn("run_boundary_model", operations)
        self.assertIn("target_boundary", operations["run_boundary_model"]["args"])
        state = self.assert_ok(self.api.get_state())
        self.assertEqual(state["boundary_choice"]["targets"], [])
        self.run_model(model_name="S")
        self.assertEqual(self.api.get_state()["boundary_choice"]["target"], "")  # the API leaves the table alone

    def test_import_outcrops_carries_kind_and_label(self):
        layer = QgsVectorLayer(
            "Point?crs=EPSG:6676&field=label:string&field=strike:double&field=dip:double", "units", "memory"
        )
        feats = []
        for x, vals in enumerate([("A/B", None, None), ("A", 10.0, 20.0)], start=1):
            feature = QgsFeature(layer.fields())
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(50 + 40 * x, 100)))
            feature.setAttributes(list(vals))
            feats.append(feature)
        layer.dataProvider().addFeatures(feats)
        self.project.addMapLayer(layer)
        result = self.assert_ok(self.api.import_outcrops("units", dem="TestDEM"))
        self.assertEqual(result["imported"], 2)
        self.assertEqual([r[5:] for r in result["outcrops"]], [["boundary", "A/B"], ["attitude", "A"]])
        self.assertIsNone(result["outcrops"][0][3])
        dock = self.plugin.dock_widget
        self.assertEqual(dock._cell(0, 7), "A/B")
        self.assertEqual(dock._cell(0, 6), "境界")
        self.assertEqual(dock.bd_target.currentText(), "A/B")
        self.assertEqual(dock._selected_reference_labels(), ["A"])


if __name__ == "__main__":
    unittest.main()
