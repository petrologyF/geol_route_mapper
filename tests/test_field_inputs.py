# -*- coding: utf-8 -*-
"""Azimuth correction, pasting, and keeping input with the project."""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock

from qgis.core import QgsCoordinateReferenceSystem, QgsProject
from qgis.PyQt import sip

try:
    from test_structure_modeler import _create_v_valley_dem  # noqa: F401  (starts QGIS)
except ImportError:
    from tests.test_structure_modeler import _create_v_valley_dem  # noqa: F401

from geol_route_mapper.core.azimuth import (
    azimuth_correction,
    corrected_params,
    grid_convergence,
)
from geol_route_mapper.ui.field_inputs import parse_rows
from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget


class TestAzimuth(unittest.TestCase):
    def test_convergence_has_the_expected_sign_and_size(self):
        crs = QgsCoordinateReferenceSystem("EPSG:32654")  # central meridian 141 E
        from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget as Dock

        east_x, east_y = Dock._latlon_to_xy(None, 36.0, 143.0, crs)
        west_x, west_y = Dock._latlon_to_xy(None, 36.0, 139.0, crs)
        # about (longitude difference) * sin(latitude) = 1.18 degrees
        self.assertAlmostEqual(grid_convergence(east_x, east_y, crs), -1.18, delta=0.05)
        self.assertAlmostEqual(grid_convergence(west_x, west_y, crs), 1.18, delta=0.05)
        self.assertAlmostEqual(
            azimuth_correction(8.0, 500000.0, 4000000.0, crs), -8.0, delta=0.01
        )

    def test_correction_adds_declination_and_convergence_off_the_meridian(self):
        crs = QgsCoordinateReferenceSystem("EPSG:32654")  # central meridian 141 E
        from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget as Dock

        east_x, east_y = Dock._latlon_to_xy(None, 36.0, 143.0, crs)
        west_x, west_y = Dock._latlon_to_xy(None, 36.0, 139.0, crs)
        # magnetic -> true: subtract the west declination; true -> grid: add convergence
        self.assertAlmostEqual(
            azimuth_correction(8.0, east_x, east_y, crs), -8.0 - 1.18, delta=0.05
        )
        self.assertAlmostEqual(
            azimuth_correction(8.0, west_x, west_y, crs), -8.0 + 1.18, delta=0.05
        )

    def test_correction_rotates_strikes_and_keeps_the_original(self):
        params = {"outcrop_attitudes": [[0, 0, 0, 5.0, 30.0]]}
        result = corrected_params("curved", params, -8.0)
        self.assertEqual(result["outcrop_attitudes"][0][3], 357.0)
        self.assertEqual(params["outcrop_attitudes"][0][3], 5.0)


class TestFieldInputs(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def test_parse_rows_skips_headers(self):
        text = "lat\tlon\tz\n36.25\t138.01\t924\n36.26,138.02,930"
        self.assertEqual(
            parse_rows(text),
            [["36.25", "138.01", "924"], ["36.26", "138.02", "930"]],
        )

    def test_input_survives_saving_and_reopening_the_project(self):
        project = QgsProject.instance()
        dock = GeolRouteMapperDockWidget(MagicMock())
        # A leftover dock would write its input into later tests' projects.
        self.addCleanup(sip.delete, dock)
        dock._paste_rows("36.25\t138.01\t924\t210\t50\n" * 4)
        dock.st_declination.setValue(7.5)
        dock.st_radio_curved.setChecked(True)
        path = os.path.join(self.folder, "p.qgz")
        self.assertTrue(project.write(path))

        project.clear()
        self.assertEqual(dock._cell(0, 0), "")
        self.assertEqual(dock.st_declination.value(), 0.0)

        self.assertTrue(project.read(path))
        self.assertEqual(dock._cell(3, 4), "50")
        self.assertEqual(dock.st_declination.value(), 7.5)
        self.assertTrue(dock.st_radio_curved.isChecked())
        self.assertIn("偏角: 西 7.5", dock.st_status.text())


    def test_a_project_from_another_version_still_opens(self):
        """Widget names this version does not know are skipped, not fatal."""
        import json

        from geol_route_mapper.ui.field_inputs import KEY, SCOPE

        project = QgsProject.instance()
        dock = GeolRouteMapperDockWidget(MagicMock())
        self.addCleanup(sip.delete, dock)
        dock.st_declination.setValue(7.5)
        state = dock._input_state()
        state["widgets"]["widget_of_another_version"] = True
        state["widgets"]["another_unknown_widget"] = "#ff0000"
        project.writeEntry(SCOPE, KEY, json.dumps(state))
        dock.st_declination.setValue(0.0)

        dock._restore_inputs()

        self.assertEqual(dock.st_declination.value(), 7.5)
        self.assertFalse(hasattr(dock, "widget_of_another_version"))

if __name__ == "__main__":
    unittest.main()
