# -*- coding: utf-8 -*-
"""The plugin does not mark a project as modified unless the person changed something.

QGIS asks "save the current project?" whenever the project is marked modified. The
azimuth correction is worked out from the Tab 2 inputs (and again whenever a project is
read), so storing it is not a change of the project: starting QGIS with the plugin made
the new empty project "modified" and QGIS asked to save it.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_asset_features  # noqa: E402,F401  (starts QGIS, sets sys.path)

from qgis.core import QgsProject  # noqa: E402

from geol_route_mapper.core.outcrop_points import (  # noqa: E402
    CORRECTION_VARIABLE,
    publish_azimuth_correction,
)
from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget  # noqa: E402


class TestProjectStaysClean(unittest.TestCase):
    def setUp(self):
        self.project = QgsProject.instance()
        self.project.clear()
        self.project.setDirty(False)
        self.addCleanup(self.project.clear)

    def test_publishing_the_correction_does_not_mark_the_project_modified(self):
        publish_azimuth_correction(7.5)
        self.assertEqual(float(self.project.customVariables()[CORRECTION_VARIABLE]), 7.5)
        self.assertFalse(self.project.isDirty())

    def test_a_project_already_modified_stays_modified(self):
        self.project.setDirty(True)
        publish_azimuth_correction(-3.0)
        self.assertTrue(self.project.isDirty())

    def test_opening_the_panel_leaves_a_new_project_unmodified(self):
        GeolRouteMapperDockWidget(MagicMock())  # what starting QGIS with the plugin does
        self.assertFalse(self.project.isDirty())

    def test_changing_the_declination_still_marks_the_project_modified(self):
        dock = GeolRouteMapperDockWidget(MagicMock())
        self.project.setDirty(False)
        dock.st_declination.setValue(7.5)
        self.assertTrue(self.project.isDirty())


if __name__ == "__main__":
    unittest.main()
