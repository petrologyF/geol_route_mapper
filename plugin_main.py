# -*- coding: utf-8 -*-
"""Main plugin controller for GeolRouteMapper."""

import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction
from qgis.core import Qgis, QgsMessageLog

from .core.api import GeolRouteMapperAPI
from .core.utils import LOG_TAG
from .ui.main_dock import GeolRouteMapperDockWidget


class GeolRouteMapperPlugin:
    """QGIS Plugin implementation for GeolRouteMapper."""

    PLUGIN_NAME = "GeolRouteMapper"
    ICON_PATH = os.path.join(os.path.dirname(__file__), "icons", "icon.svg")

    def __init__(self, iface):
        """Initialize plugin with QGIS interface.

        Args:
            iface: QgisInterface instance.
        """
        self.iface = iface
        self.action = None
        self.dock_widget = None
        self._map_tips_action = None
        self.api = GeolRouteMapperAPI(self)

    def initGui(self):
        """Create menu entries, toolbar icons, and dock widget."""
        try:
            icon = QIcon(self.ICON_PATH)
            self.action = QAction(icon, self.PLUGIN_NAME, self.iface.mainWindow())
            self.action.setToolTip(
                "GeolRouteMapper: ベースマップ生成・地質構造モデリング・アプリ出力"
            )
            self.action.setCheckable(True)
            self.action.triggered.connect(self.toggle_dock)

            self.iface.addToolBarIcon(self.action)
            self.iface.addPluginToMenu(f"&{self.PLUGIN_NAME}", self.action)

            self.dock_widget = GeolRouteMapperDockWidget(
                self.iface, parent=self.iface.mainWindow()
            )
            self.dock_widget.visibilityChanged.connect(self._on_dock_visibility_changed)
            self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dock_widget)
            self.dock_widget.hide()
            self._turn_on_map_tips()
        except Exception as exc:
            QgsMessageLog.logMessage(
                f"Failed to initialize GeolRouteMapper GUI: {exc}",
                tag=LOG_TAG,
                level=Qgis.Critical,
            )
            raise

    def _turn_on_map_tips(self):
        """Readings show their numbers on hover only with "Show Map Tips" on; undone in ``unload``."""
        map_tips = getattr(self.iface, "actionMapTips", None)
        action = map_tips() if callable(map_tips) else None
        if action is not None and not action.isChecked():
            action.setChecked(True)
            self._map_tips_action = action

    def _restore_map_tips(self):
        """Switch "Show Map Tips" off again, but only if this plugin switched it on."""
        action, self._map_tips_action = self._map_tips_action, None
        if action is not None:
            action.setChecked(False)

    def unload(self):
        """Remove plugin menu items, toolbar icons, and dock widget."""
        try:
            self._restore_map_tips()
            if self.dock_widget is not None:
                # First, so that nothing of the dock runs when QGIS destroys the project.
                self.dock_widget.disconnect_project()
                self.dock_widget._end_pick()
                self.dock_widget._finish_rect_pick()
                self.dock_widget._remove_range_frames()
                self.iface.removeDockWidget(self.dock_widget)
                self.dock_widget.deleteLater()
                self.dock_widget = None
            if self.action is not None:
                self.iface.removePluginMenu(f"&{self.PLUGIN_NAME}", self.action)
                self.iface.removeToolBarIcon(self.action)
                self.action = None
        except Exception as exc:
            QgsMessageLog.logMessage(
                f"Failed to unload GeolRouteMapper: {exc}",
                tag=LOG_TAG,
                level=Qgis.Critical,
            )

    def toggle_dock(self, checked):
        """Show or hide the GeolRouteMapper dock widget."""
        if self.dock_widget is None:
            return
        if checked:
            self.dock_widget.show()
            self.dock_widget.raise_()
        else:
            self.dock_widget.hide()

    def _on_dock_visibility_changed(self, visible):
        """Sync toolbar action state with dock visibility."""
        if self.action is not None:
            self.action.blockSignals(True)
            self.action.setChecked(visible)
            self.action.blockSignals(False)
