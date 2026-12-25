# -*- coding: utf-8 -*-
"""Unloading the plugin lets go of the project, so quitting QGIS does not call back into it.

When QGIS quits it unloads the plugin, then destroys the project. The dock is only
``deleteLater``-ed and the event loop has stopped, so it is still alive at that point:
any of its slots still connected to the project would run while the project is torn
down and crash QGIS.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_asset_features  # noqa: E402,F401  (starts QGIS, sets sys.path)

from qgis.core import QgsProject, QgsVectorLayer  # noqa: E402
from qgis.PyQt.QtWidgets import QApplication  # noqa: E402

from geol_route_mapper.plugin_main import GeolRouteMapperPlugin  # noqa: E402
from geol_route_mapper.ui.main_dock import GeolRouteMapperDockWidget  # noqa: E402

# Dock methods that listen to the project or its layer tree.
PROJECT_SLOTS = (
    "_on_layer_tree_changed",
    "_exclude_non_dems",
    "_exclude_own_points",
    "_save_inputs",
    "_on_project_read",
    "_reset_inputs",
    "_publish_correction",
    "_update_unsaved_warning",
    "_load_stratigraphy_from_project",
    "_refresh_extra_dems",
)


class TestUnloadLetsGoOfTheProject(unittest.TestCase):
    def setUp(self):
        # Docks made by earlier tests are still alive. Their own slots call the methods
        # patched below, so they are let go first (QGIS itself has only one dock).
        for widget in QApplication.allWidgets():
            if isinstance(widget, GeolRouteMapperDockWidget):
                widget.disconnect_project()
        QgsProject.instance().clear()
        self.addCleanup(QgsProject.instance().clear)

    def _loaded_plugin(self):
        iface = MagicMock()
        plugin = GeolRouteMapperPlugin(iface)
        plugin.dock_widget = GeolRouteMapperDockWidget(iface)
        return plugin

    def test_after_unload_no_project_signal_reaches_the_dock(self):
        slots = {name: MagicMock(name=name) for name in PROJECT_SLOTS}
        with patch.multiple(GeolRouteMapperDockWidget, **slots):
            plugin = self._loaded_plugin()  # connects the mocks in place of the methods
            plugin.unload()  # the dock is only deleteLater-ed, as at exit
            for slot in slots.values():
                slot.reset_mock()

            project = QgsProject.instance()
            root = project.layerTreeRoot()
            path = os.path.join(tempfile.mkdtemp(), "teardown.qgz")
            layer = QgsVectorLayer("Point?crs=EPSG:6676", "points", "memory")
            project.addMapLayer(layer)
            project.removeMapLayer(layer.id())
            root.removeChildNode(root.addGroup("group"))
            project.write(path)  # writeProject, fileNameChanged
            project.read(path)  # cleared, readProject
            project.clear()

        called = sorted(name for name, slot in slots.items() if slot.called)
        self.assertEqual(called, [])

    def test_unload_runs_to_the_end(self):
        plugin = self._loaded_plugin()
        dock = plugin.dock_widget
        plugin.unload()
        plugin.iface.removeDockWidget.assert_called_once_with(dock)
        self.assertIsNone(plugin.dock_widget)

    def test_clearing_the_project_after_unload_does_not_reach_the_dock(self):
        plugin = self._loaded_plugin()
        plugin.unload()
        with patch("geol_route_mapper.core.stratigraphy.load_from_project") as load:
            QgsProject.instance().clear()  # emits cleared, as when QGIS closes the project
        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
