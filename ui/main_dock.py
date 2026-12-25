# -*- coding: utf-8 -*-
"""DockWidget UI for GeolRouteMapper with 3 tabs, trial JSON persistence, and exclusive toggle."""

import os
from qgis.PyQt.QtWidgets import (
    QDockWidget,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    Qgis,
    QgsMapLayerProxyModel,
    QgsProject,
    QgsRasterLayer,
)
from qgis.gui import QgsMapLayerComboBox
from .extra_tools import ExtraToolsMixin
from .field_inputs import FieldInputMixin
from .tab_basemap import BasemapTabMixin
from .tab_export import ExportTabMixin
from .data_import_box import DataImportMixin
from .outcrop_picker import OutcropPickerMixin
from .outcrop_table import OutcropTableMixin
from .planar_reference import PlanarReferenceMixin
from .range_selector import RectanglePickMixin
from .stratigraphy_panel import StratigraphyPanelMixin
from .tab_model import ModelTabMixin
from .tab_model_layout import ModelLayoutMixin
from .common import _style_primary
from .composition_panel import CompositionMixin
from .theme import apply_theme, mark_status







# (key stored in trial JSON, label, one-line guidance)












class GeolRouteMapperDockWidget(
    BasemapTabMixin,
    CompositionMixin,
    DataImportMixin,
    ExportTabMixin,
    ExtraToolsMixin,
    FieldInputMixin,
    ModelLayoutMixin,
    ModelTabMixin,
    OutcropPickerMixin,
    OutcropTableMixin,
    PlanarReferenceMixin,
    RectanglePickMixin,
    StratigraphyPanelMixin,
    QDockWidget,
):
    """Main DockWidget providing Basemap, Structure Modeling, and Export tabs."""

    TRIAL_GROUP_PREFIX = "Trial_"

    def __init__(self, iface, parent=None):
        super().__init__("GeolRouteMapper", parent)
        self.iface = iface
        self.setObjectName("GeolRouteMapperDockWidget")
        self._last_composition = None  # result of the last 層序モデルを一括作図
        self._trial_rasters = {}  # group name -> {dem, stratum, crs}
        self._active_trial = None
        self._prev_map_tool = None
        self._rect_tool = None
        self._rect_prev_tool = None
        self._rect_target = None  # RangeSelector receiving the dragged rectangle
        self._syncing_strike = False
        self._painted = set()  # trials recoloured for comparison
        self._import_fields = {}  # field names used by the last point import
        self._project_connections = []  # (signal, slot) pairs undone by disconnect_project

        self._build_ui()
        self._setup_field_inputs()
        self._connect_layer_tree_sync()
        self.sync_hypothesis_groups()
        self._refresh_export_list()

    def _listen_to_project(self, signal, slot):
        """Connect ``slot`` to a signal of the project or its layer tree; undone by ``disconnect_project``."""
        signal.connect(slot)
        self._project_connections.append((signal, slot))

    def disconnect_project(self):
        """Stop listening to the project (called by the plugin's ``unload``).

        When QGIS quits it unloads the plugin and only then destroys the project. The dock
        is still alive at that point (``deleteLater`` needs the event loop, which has
        stopped), so a slot left connected would run on the project being destroyed and
        crash QGIS.
        """
        connections, self._project_connections = self._project_connections, []
        for signal, slot in connections:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):  # already gone
                pass

    def _connect_layer_tree_sync(self):
        root = QgsProject.instance().layerTreeRoot()
        self._listen_to_project(root.removedChildren, self._on_layer_tree_changed)
        self._listen_to_project(root.addedChildren, self._on_layer_tree_changed)
        # Layers of an opened project are not resolved while the tree is read, so the
        # output list is also rebuilt once the project (or any layer) is really there.
        project = QgsProject.instance()
        self._listen_to_project(project.readProject, self._on_layer_tree_changed)
        self._listen_to_project(project.layersAdded, self._on_layer_tree_changed)
        self._listen_to_project(project.layersRemoved, self._on_layer_tree_changed)
        self._listen_to_project(project.cleared, self._on_layer_tree_changed)

    def hideEvent(self, event):
        """Stop drawing a range when the panel is closed (not when QGIS is minimised)."""
        if not event.spontaneous():
            self._finish_rect_pick()
        super().hideEvent(event)

    def _on_tab_changed(self, index):
        self._finish_rect_pick()
        if index == 2:  # always show the project's current layers on the output tab
            self._refresh_export_list()

    def _on_layer_tree_changed(self, *args):
        self.sync_hypothesis_groups()
        self._refresh_export_list()

    def _build_ui(self):
        container = QWidget(self)
        layout = QVBoxLayout(container)
        # One DEM for every tab; hillshades and images are not offered.
        self.dem_combo = QgsMapLayerComboBox(container)
        self.dem_combo.setFilters(QgsMapLayerProxyModel.RasterLayer)
        self.dem_combo.setToolTip("標高の DEM を選びます。陰影起伏や画像は候補に出ません。")
        self._exclude_non_dems()
        self._listen_to_project(QgsProject.instance().layersAdded, self._exclude_non_dems)
        self._listen_to_project(QgsProject.instance().layersAdded, self._exclude_own_points)
        dem_form = QFormLayout()
        dem_form.addRow("入力DEM:", self.dem_combo)
        layout.addLayout(dem_form)
        self.bm_dem_combo = self.st_dem_combo = self.ex_mb_dem_combo = self.dem_combo
        self.tabs = QTabWidget(container)

        basemap_scroll = QScrollArea()
        basemap_scroll.setWidgetResizable(True)
        basemap_scroll.setWidget(self._build_basemap_tab())
        self.bm_run_btn = QPushButton("ベースマップを生成")
        _style_primary(self.bm_run_btn)
        self.bm_run_btn.clicked.connect(self._on_generate_basemap)
        basemap_page = QWidget()
        basemap_column = QVBoxLayout(basemap_page)
        basemap_column.setContentsMargins(0, 0, 0, 8)
        basemap_column.setSpacing(8)
        basemap_column.addWidget(basemap_scroll)
        run_row = QHBoxLayout()
        run_row.setContentsMargins(8, 0, 8, 0)
        run_row.addWidget(self.bm_run_btn)
        basemap_column.addLayout(run_row)
        self.tabs.addTab(basemap_page, "1. ベースマップ")
        structure_page = QWidget()
        structure_column = QVBoxLayout(structure_page)
        structure_column.setContentsMargins(0, 0, 0, 8)
        structure_column.setSpacing(8)
        structure_column.addWidget(self._build_structure_tab())
        self.st_status = QLabel(structure_page)
        self.st_status.setWordWrap(True)
        self.st_status.setContentsMargins(8, 0, 8, 0)
        structure_column.addWidget(self.st_status)
        structure_column.addLayout(self._build_run_row(structure_page))
        self.tabs.addTab(structure_page, "2. 地層モデル")
        export_scroll = QScrollArea()
        export_scroll.setWidgetResizable(True)
        export_scroll.setWidget(self._build_export_tab())
        self.tabs.addTab(export_scroll, "3. 出力")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        layout.addWidget(self.tabs)
        self.unsaved_warning_bar = QLabel(
            "プロジェクト未保存（一時フォルダに出力）",
            container,
        )
        self.unsaved_warning_bar.setWordWrap(True)
        mark_status(self.unsaved_warning_bar)
        layout.addWidget(self.unsaved_warning_bar)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        for form in container.findChildren(QFormLayout):
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        apply_theme(container)
        self.setWidget(container)
        self._exclude_own_points()

    @staticmethod
    def _is_dem(layer):
        if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            return False
        provider = layer.dataProvider()
        names = f"{layer.name()} {os.path.basename(layer.source())}".lower()
        return (
            layer.providerType() == "gdal"
            and layer.bandCount() == 1
            and provider.dataType(1) != Qgis.Byte
            and "hillshade" not in names
            and "陰影" not in names
        )

    def _exclude_non_dems(self, *_):
        self.dem_combo.setExceptedLayerList(
            [
                layer
                for layer in QgsProject.instance().mapLayers().values()
                if isinstance(layer, QgsRasterLayer) and not self._is_dem(layer)
            ]
        )

    def _exclude_own_points(self, *_):
        """Do not offer the plugin's own result points as input."""
        own = [
            layer
            for layer in QgsProject.instance().mapLayers().values()
            if layer.name().startswith(("Outcrops_Trial_", "Contour_Intersections_"))
        ]
        self.im_layer.setExceptedLayerList(own)


    # ------------------------------------------------------------------
    # Tab 3-A: Priority stack and lithology draft generation
    # ------------------------------------------------------------------