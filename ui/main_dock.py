# -*- coding: utf-8 -*-
"""DockWidget UI for GeolRouteMapper with 3 tabs, trial JSON persistence, and exclusive toggle."""

import json
import math
import os
import shutil
import tempfile

import processing
from qgis.PyQt.QtCore import QSettings, Qt
from qgis.PyQt.QtGui import QColor, QIcon, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QColorDialog,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from osgeo import gdal
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsGeometry,
    QgsMapLayerProxyModel,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsCollapsibleGroupBox, QgsMapLayerComboBox, QgsMapToolEmitPoint

from ..core.basemap_generator import (
    LABEL_ALL,
    LABEL_INDEX,
    LABEL_NONE,
    LOCAL_ROAD_FILE_FILTER,
    DEFAULT_LINE_OPACITY,
    CONTOUR_COLOURS,
    LINE_PRESETS,
    apply_contour_colours,
    apply_line_style,
    create_basemap_groups,
    area_ha_to_cells,
    extract_streams,
    fetch_osm_roads,
    generate_contours,
    generate_hillshade,
)
from ..core import trial_groups
from ..core.attitude import (
    dip_direction_choices,
    parts_from_rhr,
    rhr_from_parts,
    CONVENTION_JAPANESE,
    CONVENTION_RHR,
    CONVENTION_SIGNED,
    parse_attitude,
    parse_japanese_attitude,
)
from ..core.azimuth import azimuth_correction, corrected_params
from ..core.coordinates import parse_latlon, split_pair
from ..core.exporter import export_layers_to_vector, export_to_mbtiles
from ..core.interpolation import ALPHA_DEFAULT, SIGMA_DEFAULT
from ..core.lithology_draft import (
    SIDE_ABOVE,
    SIDE_BELOW,
    generate_lithology_draft,
    lithology_stack_path,
    load_lithology_stack,
    save_lithology_stack,
)
from ..core.geotrail_import import (
    check_schema,
    import_geotrail_package,
    is_geotrail,
    read_geotrail_outcrops,
)
from ..core.outcrop_import import (
    guess_fields,
    normalize_role,
    read_outcrops,
    sample_dem,
)
from ..core.review import build_label, dem_info, save_review
from ..core.alpha_overlay import OVERLAY_ALPHAS, alpha_boundaries
from ..core.cleanup import find_unused, set_aside
from ..core.extrapolation import mark_extrapolation
from ..core.timing import StepClock
from .area_library import AreaLibraryMixin
from ..core.road_credit import credits_of, write_mbtiles_attribution
from ..core.outcrop_points import create_outcrop_layer, trial_outcrops
from ..core.persistence import (
    is_temporary,
    outputs_dir,
    persist_layers,
    persist_raster,
    resolve_path,
    trials_dir,
    unused_path,
)
from ..core.trial_crs import reproject_trial
from ..core.structure_modeler import (
    create_busk_stratum_raster,
    create_curved_stratum_raster,
    clip_dem_to_extent,
    create_dip_constrained_stratum_raster,
    create_hermite_rbf_stratum_raster,
    create_intersection_points,
    create_line_stratum_raster,
    create_planar_stratum_raster,
    create_two_point_stratum_raster,
    default_trials_dir,
    extract_path_profile,
    extract_stratum_contours_and_boundary,
    load_stratum_contour_layers,
    load_trial_json,
    next_trial_index,
    register_hypothesis_group,
    save_trial_json,
)
from ..core.utils import (
    crs_text,
    ensure_projected_dem,
    working_crs,
    log_error,
    log_info,
    notify_user,
)
from .guide import DemGuideDialog
from .map_tools import PolygonTool, RectangleTool
from .profile_dialog import ProfileDialog
from .extra_tools import (
    LABEL_KEY,
    TRIAL_KEY,
    CancelledError,
    ExtraToolsMixin,
    run_with_progress,
)
from .field_inputs import FieldInputMixin
from .range_selector import RangeSelector

# Ink on paper from the active palette, so light and dark themes both work.
PRIMARY_BUTTON_STYLE = (
    "QPushButton { background-color: palette(window-text); color: palette(window);"
    " border: 1px solid palette(window-text); border-radius: 4px;"
    " padding: 8px 16px; font-weight: 600; }"
    "QPushButton:hover, QPushButton:focus { border: 1px solid palette(highlight); }"
    "QPushButton:pressed { background-color: palette(shadow); }"
    "QPushButton:disabled { background-color: palette(mid); color: palette(window); }"
)


def _style_primary(button):
    """Give a main-action button the accent style."""
    button.setStyleSheet(PRIMARY_BUTTON_STYLE)
    button.setCursor(Qt.PointingHandCursor)


COORD_LATLON = "latlon"
COORD_PROJECTED = "projected"
WGS84 = "EPSG:4326"
FROM_DEM = "（DEM から取得）"
OUTCROPS_KEY = "geol_route_mapper/profile_outcrops"


# (key stored in trial JSON, label, one-line guidance)
CURVED_METHODS = (
    (
        "dip_constrained",
        "走向・傾斜を使う（複数露頭）",
        "各露頭の走向・傾斜の平面を、近い露頭ほど重くして混ぜます。露頭を通ります。"
        "走向・傾斜があるなら、まずこれを使います。1 点以上。",
    ),
    (
        "thin_plate",
        "位置と標高だけ: 薄板スプライン",
        "走向・傾斜は使いません。露頭を通る、曲がりの小さい面です。位置と標高だけなら、まずこれ。3 点以上。",
    ),
    (
        "multiquadric",
        "位置と標高だけ: マルチクアドリック",
        "走向・傾斜は使いません。薄板スプラインに近い、なめらかな面です。比較用。3 点以上。",
    ),
    (
        "cubic",
        "位置と標高だけ: 3 次 RBF",
        "走向・傾斜は使いません。露頭の間や外側で、ほかより大きく行き過ぎることがあります。比較用。3 点以上。",
    ),
    (
        "linear",
        "位置と標高だけ: 線形 RBF",
        "走向・傾斜は使いません。露頭の所で折れた、角のある形になります。比較用。3 点以上。",
    ),
    (
        "two_point_hermite",
        "2 露頭の間をなめらかにつなぐ",
        "2 点の走向・傾斜の平面を、間だけ曲線でつなぎます。2 点の外側は各露頭の平面です。曲がり方は α で変えます。ちょうど 2 点。",
    ),
    (
        "busk_arc",
        "2 露頭を円弧でつなぐ（Busk 法）",
        "層厚が一定の平行褶曲を仮定し、走向に直交する断面で円弧を描きます。走向方向には形が変わりません。"
        "1 つの円弧でつなげないときは、接する 2 つの円弧にします。走向の差 15° 以内の、ちょうど 2 点。",
    ),
    (
        "hermite_rbf",
        "走向・傾斜を使うなめらかな面",
        "標高と走向・傾斜の両方に合う、なめらかな面を解きます。影響の広がりは σ で変えます。"
        "露頭が近接して食い違うと不安定になります。1 点以上。",
    ),
)


def _shrinkable(combo):
    """Let a combo box be narrower than its longest item."""
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(12)


def _value_range(path):
    """Exact minimum and maximum of a raster."""
    dataset = gdal.Open(path)
    return dataset.GetRasterBand(1).ComputeRasterMinMax(False)


def _table_rows(params):
    """Every stored outcrop; strike and dip are blank where none was entered."""
    attitudes = params.get("outcrop_attitudes") or []
    points = params.get("control_points") or []
    if not points:
        return attitudes
    known = {(a[0], a[1]): (a[3], a[4]) for a in attitudes}
    return [[x, y, z, *known.get((x, y), ("", ""))] for x, y, z in points]


def _is_float(text):
    try:
        float(text)
    except ValueError:
        return False
    return True


class _CurrentPageStack(QStackedWidget):
    """A stack that takes the size of the visible page, not of the largest one."""

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

    def hasHeightForWidth(self):
        return False


class GeolRouteMapperDockWidget(
    AreaLibraryMixin, ExtraToolsMixin, FieldInputMixin, QDockWidget
):
    """Main DockWidget providing Basemap, Structure Modeling, and Export tabs."""

    TRIAL_GROUP_PREFIX = "Trial_"
    KEEP_SETTING = "GeolRouteMapper/keep_trials"
    KEEP_DEFAULT = 5

    def __init__(self, iface, parent=None):
        super().__init__("GeolRouteMapper", parent)
        self.iface = iface
        self.setObjectName("GeolRouteMapperDockWidget")
        self._trial_rasters = {}  # group name -> {dem, stratum, crs}
        self._active_trial = None
        self._point_tool = None
        self._point_prev_tool = None
        self._point_target = None  # "planar" or "table"
        self._section_tool = None
        self._section_points = []
        self._prev_map_tool = None
        self._rect_tool = None
        self._rect_prev_tool = None
        self._rect_target = None  # RangeSelector receiving the dragged rectangle
        self._polygon_tool = None
        self._polygon_prev_tool = None
        self._polygon_target = None
        self._syncing_strike = False
        self._line_xy = None  # drawn structure contour for the planar mode
        self._line_crs = None
        self._section_path = None  # polyline clicked on the map, in the DEM CRS
        self._section_band = None
        self._range_band = None
        self._painted = set()  # trials recoloured for comparison
        self._export_skip = set()
        self._import_fields = {}  # field names used by the last point import

        self._build_ui()
        self._setup_field_inputs()
        self.rg_range.changed.connect(self._show_range_band)
        self.visibilityChanged.connect(self._show_range_band)
        for spin in (self.pf_x1, self.pf_y1, self.pf_x2, self.pf_y2):
            spin.valueChanged.connect(self._drop_section_path)
        self._connect_layer_tree_sync()
        self.sync_hypothesis_groups()

    def _connect_layer_tree_sync(self):
        root = QgsProject.instance().layerTreeRoot()
        root.removedChildren.connect(self._on_layer_tree_changed)
        root.addedChildren.connect(self._on_layer_tree_changed)

    def _on_layer_tree_changed(self, *args):
        self.sync_hypothesis_groups()

    def _build_ui(self):
        container = QWidget(self)
        layout = QVBoxLayout(container)
        # One DEM for every tab; hillshades and images are not offered.
        self.dem_combo = QgsMapLayerComboBox(container)
        self.dem_combo.setFilters(QgsMapLayerProxyModel.RasterLayer)
        self.dem_combo.setToolTip("標高の DEM を選びます。陰影起伏や画像は候補に出ません。")
        self._exclude_non_dems()
        QgsProject.instance().layersAdded.connect(self._exclude_non_dems)
        QgsProject.instance().layersAdded.connect(self._exclude_own_points)
        dem_form = QFormLayout()
        dem_form.addRow("入力DEM:", self.dem_combo)
        dem_form.addRow("調査範囲:", self._build_area_row(container))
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

        layout.addWidget(self.tabs)
        self.unsaved_warning_bar = QLabel(
            "プロジェクト未保存（一時フォルダに出力）",
            container,
        )
        self.unsaved_warning_bar.setWordWrap(True)
        self.unsaved_warning_bar.setStyleSheet(
            "background-color: palette(base); color: palette(window-text); padding: 4px 8px; "
            "border: 1px solid palette(mid); border-radius: 4px;"
        )
        layout.addWidget(self.unsaved_warning_bar)
        layout.addLayout(self._build_review_row(container))
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        for form in container.findChildren(QFormLayout):
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.setWidget(container)
        self._exclude_own_points()
        self._connect_areas()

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
        for combo in (self.pl_import_layer, self.cv_import_layer):
            combo.setExceptedLayerList(own)

    # ------------------------------------------------------------------
    # Review record for on-device testing
    # ------------------------------------------------------------------
    def _build_review_row(self, parent):
        box = self._collapsible("レビュー記録・版", parent)
        column = QVBoxLayout(box)
        column.setSpacing(4)
        row = QHBoxLayout()
        self.review_comment = QLineEdit(box)
        self.review_comment.setPlaceholderText("気づいたことを一言（空欄でも可）")
        button = QPushButton("レビュー記録", box)
        button.setToolTip(
            "画面の画像、入力値、レイヤ一覧、直近のメッセージを手元のフォルダに保存します。"
            "画像には地図やファイル名も写ります。"
        )
        button.clicked.connect(self._on_save_review)
        row.addWidget(self.review_comment)
        row.addWidget(button)
        column.addLayout(row)
        self.build_text = build_label(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        version = QLabel(f"版: {self.build_text}", box)
        version.setWordWrap(True)
        column.addWidget(version)
        box.setCollapsed(True)
        outer = QVBoxLayout()
        outer.addWidget(box)
        return outer

    def _review_state(self):
        """Every named input widget of the panel, plus the table and the DEM."""
        inputs = {}
        for name, widget in vars(self).items():
            if isinstance(widget, (QDoubleSpinBox, QSpinBox)):
                inputs[name] = widget.value()
            elif isinstance(widget, QComboBox):
                inputs[name] = widget.currentText()
            elif isinstance(widget, QLineEdit):
                inputs[name] = widget.text()
            elif isinstance(widget, (QCheckBox, QRadioButton)):
                inputs[name] = widget.isChecked()
        ranges = {
            name: None
            if selector.extent is None
            else {
                "extent": [selector.extent[0].toString(), selector.extent[1]],
                "polygon_wkt": selector.polygon.asWkt() if selector.polygon else None,
                "polygon_crs": selector.polygon_crs,
            }
            for name, selector in (
                ("basemap", self.bm_range),
                ("model", self.rg_range),
                ("export", self.ex_range),
            )
        }
        table = [
            [self._cell(r, c) for c in range(5)] for r in range(self.cv_table.rowCount())
        ]
        return {
            "build": self.build_text,
            "tab": self.tabs.tabText(self.tabs.currentIndex()),
            "dem": dem_info(self.dem_combo.currentLayer()),
            "inputs": inputs,
            "ranges": ranges,
            "outcrop_table": table,
            "line_xy": self._line_xy,
            "active_trial": self._active_trial,
        }

    def _review_images(self):
        page = self.tabs.currentWidget()
        scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
        panel = scroll.widget() if scroll is not None else page
        window = self.iface.mainWindow() if self.iface is not None else None
        return {
            "window": window.grab() if isinstance(window, QWidget) else None,
            "panel": panel.grab(),  # the whole tab, including scrolled parts
        }

    def _on_save_review(self):
        try:
            folder = save_review(
                os.path.join(outputs_dir(default_trials_dir()), "review"),
                self.review_comment.text(),
                self._review_state(),
                self._review_images(),
            )
        except Exception as exc:
            log_error("Saving the review record failed", exc)
            notify_user(
                self.iface, "GeolRouteMapper", f"レビュー記録の保存に失敗: {exc}",
                level=Qgis.Critical,
            )
            return
        self.review_comment.clear()
        notify_user(
            self.iface,
            "GeolRouteMapper",
            f"レビューを記録しました: {folder}",
            level=Qgis.Success,
            duration=6,
        )

    # ------------------------------------------------------------------
    # Tab 1: Basemap Generation
    # ------------------------------------------------------------------
    def _build_basemap_tab(self):
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setSpacing(8)

        # Step 1: Primary data & extent
        src_box = QGroupBox("1. 対象範囲・データ取得", tab)
        src_form = QFormLayout(src_box)
        self.bm_range = self._make_range(
            "生成する範囲", self.bm_dem_combo, src_box, allow_polygon=True
        )
        src_form.addRow(self.bm_range)

        self.bm_extract_streams = QCheckBox("沢を抽出する", src_box)
        self.bm_extract_streams.setChecked(True)
        self.bm_extract_streams.setToolTip("時間のかかる工程です。不要なときは外すと速くなります。")
        src_form.addRow(self.bm_extract_streams)

        self.bm_fetch_roads = QCheckBox("道路を取得する", src_box)
        self.bm_fetch_roads.setChecked(True)
        src_form.addRow(self.bm_fetch_roads)

        self.bm_road_source = QComboBox(src_box)
        self.bm_road_source.addItem("地理院（失敗時と国外は OSM）", "gsi")
        self.bm_road_source.addItem("OSM（失敗時は地理院）", "osm")
        _shrinkable(self.bm_road_source)
        self.bm_fetch_roads.toggled.connect(self.bm_road_source.setEnabled)
        src_form.addRow("道路の取得元:", self.bm_road_source)
        vbox.addWidget(src_box)

        # Step 2: Analysis & rendering parameters
        param_box = QGroupBox("2. 抽出・描画設定", tab)
        param_form = QFormLayout(param_box)

        self.bm_contour_interval = QDoubleSpinBox(param_box)
        self.bm_contour_interval.setRange(1.0, 500.0)
        self.bm_contour_interval.setValue(10.0)
        self.bm_contour_interval.setSuffix(" m")
        param_form.addRow("主曲線間隔:", self.bm_contour_interval)

        self.bm_index_interval = QDoubleSpinBox(param_box)
        self.bm_index_interval.setRange(5.0, 1000.0)
        self.bm_index_interval.setValue(50.0)
        self.bm_index_interval.setSuffix(" m")
        param_form.addRow("計曲線間隔:", self.bm_index_interval)

        self.bm_label_mode = QComboBox(param_box)
        self.bm_label_mode.addItem("計曲線のみ", LABEL_INDEX)
        self.bm_label_mode.addItem("全等高線", LABEL_ALL)
        self.bm_label_mode.addItem("表示しない", LABEL_NONE)
        self.bm_label_mode.setToolTip("等高線に標高の数字を一定間隔で表示します。")
        param_form.addRow("標高ラベル:", self.bm_label_mode)

        self.bm_contour_colour = QComboBox(param_box)
        for name, colour in CONTOUR_COLOURS.items():
            swatch = QPixmap(14, 14)
            swatch.fill(QColor(colour))
            self.bm_contour_colour.addItem(QIcon(swatch), name, name)
        self.bm_contour_colour.addItem("自由設定", "custom")
        self.bm_contour_colour.currentIndexChanged.connect(self._apply_contour_colour)
        param_form.addRow("色プリセット:", self.bm_contour_colour)
        self._bm_index_colour = QColor(next(iter(CONTOUR_COLOURS.values())))
        self._bm_intermediate_colour = QColor(next(iter(CONTOUR_COLOURS.values())))
        self.bm_index_colour_btn = QPushButton("色を選択", param_box)
        self.bm_index_colour_btn.clicked.connect(
            lambda: self._choose_contour_colour("index")
        )
        param_form.addRow("計曲線の色:", self.bm_index_colour_btn)
        self.bm_intermediate_colour_btn = QPushButton("色を選択", param_box)
        self.bm_intermediate_colour_btn.clicked.connect(
            lambda: self._choose_contour_colour("intermediate")
        )
        param_form.addRow("主曲線の色:", self.bm_intermediate_colour_btn)
        self._update_contour_colour_buttons()

        self.bm_stream_threshold = QDoubleSpinBox(param_box)
        self.bm_stream_threshold.setRange(0.1, 10000.0)
        self.bm_stream_threshold.setDecimals(1)
        self.bm_stream_threshold.setSingleStep(5.0)
        self.bm_stream_threshold.setValue(25.0)
        self.bm_stream_threshold.setSuffix(" ha")
        self.bm_stream_threshold.setToolTip(
            "この集水面積（1 ha = 10,000 m²）以上の谷を沢として抽出します。DEM の解像度からセル数へ自動換算します。"
        )
        param_form.addRow("集水面積閾値 (沢):", self.bm_stream_threshold)

        self.bm_stream_min_slope = QDoubleSpinBox(param_box)
        self.bm_stream_min_slope.setRange(0.0, 30.0)
        self.bm_stream_min_slope.setDecimals(1)
        self.bm_stream_min_slope.setSingleStep(0.5)
        self.bm_stream_min_slope.setValue(2.0)
        self.bm_stream_min_slope.setSuffix(" °")
        self.bm_stream_min_slope.setToolTip(
            "この傾斜より緩い場所（平野部）の沢筋を除外します。0 で無効。"
        )
        param_form.addRow("平地除外の傾斜閾値 (沢):", self.bm_stream_min_slope)
        for widget in (self.bm_stream_threshold, self.bm_stream_min_slope):
            self.bm_extract_streams.toggled.connect(widget.setEnabled)

        self.bm_add_hillshade = QCheckBox(
            "陰影起伏ラスタを追加（不透明度40%）", param_box
        )
        self.bm_add_hillshade.setChecked(False)
        param_form.addRow(self.bm_add_hillshade)

        self.bm_line_preset = QComboBox(param_box)
        self.bm_line_preset.addItems(list(LINE_PRESETS))
        param_form.addRow("沢・道路の配色:", self.bm_line_preset)

        self.bm_line_opacity = QSpinBox(param_box)
        self.bm_line_opacity.setRange(0, 90)
        self.bm_line_opacity.setSingleStep(10)
        self.bm_line_opacity.setSuffix(" %")
        self.bm_line_opacity.setValue(round((1.0 - DEFAULT_LINE_OPACITY) * 100))
        self.bm_line_opacity.setToolTip("大きいほど薄く（下の地図が透けて）表示します。")
        param_form.addRow("沢・道路の透明度:", self.bm_line_opacity)
        self.bm_line_preset.currentIndexChanged.connect(self._apply_line_style)
        self.bm_line_opacity.valueChanged.connect(self._apply_line_style)
        vbox.addWidget(param_box)

        output_box = QGroupBox("3. 出力設定", tab)
        output_form = QFormLayout(output_box)
        self.bm_output_name = QLineEdit(output_box)
        self.bm_output_name.setPlaceholderText("空欄：既定のレイヤ名とファイル名")
        self.bm_output_name.setToolTip(
            "入力した名前を各レイヤ名とGeoPackage/陰影起伏ファイル名の先頭に付けます。"
        )
        output_form.addRow("出力名（任意）:", self.bm_output_name)
        output_dir_row = QHBoxLayout()
        self.bm_output_dir = QLineEdit(outputs_dir(default_trials_dir()), output_box)
        self.bm_output_dir.setToolTip("生成レイヤとファイルを保存するフォルダです。")
        output_dir_row.addWidget(self.bm_output_dir, 1)
        self.bm_output_dir_btn = QPushButton("参照…", output_box)
        self.bm_output_dir_btn.clicked.connect(self._choose_basemap_output_dir)
        output_dir_row.addWidget(self.bm_output_dir_btn)
        output_form.addRow("保存先:", output_dir_row)
        vbox.addWidget(output_box)

        # Step 4: Next step shortcut
        next_box = QGroupBox("4. エクスポート", tab)
        next_layout = QVBoxLayout(next_box)
        self.bm_to_export_btn = QPushButton("出力タブへ移動", next_box)
        self.bm_to_export_btn.setToolTip("調査前の最短出力として、タブ 3 の出力セクションへ移動します。")
        self.bm_to_export_btn.clicked.connect(self._go_to_export_tab)
        next_layout.addWidget(self.bm_to_export_btn)
        self.bm_guide_btn = QPushButton("DEM の追加手順", tab)
        self.bm_guide_btn.setToolTip("DEM の入手から、QGIS への追加、生成までの手順を表示します。")
        self.bm_guide_btn.clicked.connect(self._show_dem_guide)
        next_layout.addWidget(self.bm_guide_btn)
        vbox.addWidget(next_box)
        vbox.addStretch(1)

        return tab

    def _go_to_export_tab(self):
        """Switch to Tab 3 and focus the export section."""
        self.tabs.setCurrentIndex(2)
        self.ex_geojson_btn.setFocus()

    def _apply_line_style(self, *_):
        apply_line_style(
            self.bm_line_preset.currentText(), 1.0 - self.bm_line_opacity.value() / 100.0
        )

    def _apply_contour_colour(self, *_):
        # Loading a project must not repaint its layers: they keep their own style.
        if getattr(self, "_restoring", False):
            return
        preset = self.bm_contour_colour.currentData()
        if preset in CONTOUR_COLOURS:
            self._bm_index_colour = QColor(CONTOUR_COLOURS[preset])
            self._bm_intermediate_colour = QColor(CONTOUR_COLOURS[preset])
            self._update_contour_colour_buttons()
        apply_contour_colours(
            self._bm_index_colour, self._bm_intermediate_colour
        )

    def _update_contour_colour_buttons(self):
        for button, colour in (
            (self.bm_index_colour_btn, self._bm_index_colour),
            (self.bm_intermediate_colour_btn, self._bm_intermediate_colour),
        ):
            foreground = "#000000" if colour.lightness() > 140 else "#FFFFFF"
            button.setText(colour.name().upper())
            button.setStyleSheet(
                f"QPushButton {{ background-color: {colour.name()}; color: {foreground}; }}"
            )

    def _choose_contour_colour(self, contour_type):
        attribute = (
            "_bm_index_colour" if contour_type == "index" else "_bm_intermediate_colour"
        )
        current = getattr(self, attribute)
        colour = QColorDialog.getColor(current, self, "等高線の色を選択")
        if not colour.isValid():
            return
        setattr(self, attribute, colour)
        custom_index = self.bm_contour_colour.findData("custom")
        if custom_index >= 0:
            self.bm_contour_colour.setCurrentIndex(custom_index)
        self._update_contour_colour_buttons()
        if not getattr(self, "_restoring", False):
            apply_contour_colours(self._bm_index_colour, self._bm_intermediate_colour)

    def _choose_basemap_output_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "ベースマップの保存先を選択",
            self.bm_output_dir.text().strip() or outputs_dir(default_trials_dir()),
        )
        if folder:
            self.bm_output_dir.setText(folder)

    def _remember_basemap_extent(self, proj_dem):
        rect = proj_dem.extent()
        QgsProject.instance().writeEntry(
            "geol_route_mapper",
            "basemap_extent",
            f"{rect.xMinimum()},{rect.yMinimum()},{rect.xMaximum()},{rect.yMaximum()},"
            f"{crs_text(proj_dem.crs())}",
        )

    def _use_basemap_extent(self, selector):
        stored, found = QgsProject.instance().readEntry(
            "geol_route_mapper", "basemap_extent", ""
        )
        if not (found and stored):
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "このプロジェクトでは、まだベースマップを生成していません。",
                level=Qgis.Warning,
            )
            return
        *corners, authid = stored.split(",", 4)  # a WKT has commas
        selector.set_extent((QgsRectangle(*map(float, corners)), authid))

    def _show_dem_guide(self):
        DemGuideDialog(self).exec_()

    def _notify_missing_dem(self):
        """Tell the user to pick a DEM, with a button that opens the guide."""
        bar = self.iface.messageBar() if self.iface is not None else None
        if bar is None:
            return
        item = bar.createMessage("GeolRouteMapper", "DEMレイヤを選択してください。")
        button = QPushButton("DEM の追加方法を見る")
        button.clicked.connect(self._show_dem_guide)
        item.layout().addWidget(button)
        bar.pushWidget(item, Qgis.Warning, 10)

    def _pick_local_road_file(self):
        settings = QSettings()
        last_dir = settings.value("GeolRouteMapper/last_road_dir", "")
        path, _ = QFileDialog.getOpenFileName(
            self,
            "ローカル道路ベクタファイルを選択",
            last_dir or "",
            LOCAL_ROAD_FILE_FILTER,
        )
        if path:
            settings.setValue("GeolRouteMapper/last_road_dir", os.path.dirname(path))
        return path

    def _trials_dir(self):
        return trials_dir(default_trials_dir())

    def _unsaved_note(self, folder=None):
        if QgsProject.instance().fileName():
            return ""
        if folder:
            return f"（プロジェクト未保存。保存先: {folder}）"
        return "（プロジェクト未保存のため、結果はプラグインの保存フォルダに置きました）"

    def _project_dir(self):
        """Start folder for export dialogs."""
        return os.path.dirname(QgsProject.instance().fileName())

    def _on_generate_basemap(self):
        dem = self.bm_dem_combo.currentLayer()
        if dem is None:
            self._notify_missing_dem()
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        clock = StepClock()
        try:
            proj_dem = ensure_projected_dem(dem, iface=self.iface)
            if self.bm_range.extent is not None:
                proj_dem = self._clip_layer(proj_dem, self.bm_range)
            c_interval = self.bm_contour_interval.value()
            i_interval = self.bm_index_interval.value()
            label_mode = self.bm_label_mode.currentData()
            folder = self.bm_output_dir.text().strip() or outputs_dir(default_trials_dir())
            os.makedirs(folder, exist_ok=True)
            prefix = "".join(
                "_" if char in '\\/:*?"<>|' else char
                for char in self.bm_output_name.text().strip()
            ).strip()
            file_stem = prefix or "basemap"

            def named_layer(layer):
                if layer is not None and prefix:
                    layer.setName(f"{prefix} — {layer.name()}")
                return layer

            contours = generate_contours(
                proj_dem,
                interval=c_interval,
                index_interval=i_interval,
                label_mode=label_mode,
                index_colour=self._bm_index_colour.name(),
                intermediate_colour=self._bm_intermediate_colour.name(),
            )
            named_layer(contours)
            clock.lap("等高線")
            streams = None
            stream_error = ""
            if self.bm_extract_streams.isChecked():
                try:
                    streams = extract_streams(
                        proj_dem,
                        threshold=area_ha_to_cells(
                            proj_dem, self.bm_stream_threshold.value()
                        ),
                        min_slope=self.bm_stream_min_slope.value(),
                    )
                except Exception as exc:  # the rest of the basemap is still useful
                    log_error("Stream extraction failed", exc)
                    stream_error = f"沢は抽出できませんでした: {exc} "
                named_layer(streams)
            clock.lap("沢")
            hillshade = (
                generate_hillshade(
                    proj_dem,
                    opacity=0.40,
                    output_path=unused_path(
                        folder,
                        f"{prefix}_hillshade" if prefix else "hillshade",
                        ".tif",
                    ),
                )
                if self.bm_add_hillshade.isChecked()
                else None
            )
            named_layer(hillshade)
            clock.lap("陰影起伏")
            roads = None
            if self.bm_fetch_roads.isChecked():
                roads = fetch_osm_roads(
                    proj_dem,
                    timeout=15,
                    iface=self.iface,
                    fallback_file_picker=self._pick_local_road_file,
                    gsi_fallback=True,
                    prefer_gsi=self.bm_road_source.currentData() == "gsi",
                )
                if roads is not None and self.bm_range.extent is not None:
                    try:
                        roads = self._clip_vector_to_range(
                            roads,
                            self.bm_range,
                            proj_dem.crs(),
                        )
                    except Exception as exc:
                        log_error("Road clipping to survey range failed", exc)
                        roads = None
                        stream_error += "道路を指定範囲で切り抜けませんでした。"
                named_layer(roads)
            clock.lap("道路")
            saved = {
                layer.name(): layer
                for layer in persist_layers(
                    [contours, streams, roads], folder, file_stem
                )
            }
            contours, streams, roads = (
                None if layer is None else saved.get(layer.name())
                for layer in (contours, streams, roads)
            )
            create_basemap_groups(
                contours,
                stream_layer=streams,
                road_layer=roads,
                hillshade_layer=hillshade,
            )
            self._apply_line_style()
            self._apply_contour_colour()
            self._remember_basemap_extent(proj_dem)
            clock.lap("保存と表示")
            log_info(f"Basemap timing: {clock.text()}")
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "ベースマップを生成しました。"
                + stream_error
                + ("" if roads is not None or not self.bm_fetch_roads.isChecked() else "（道路なし）")
                + f"（{clock.text()}）"
                + self._unsaved_note(folder),
                level=Qgis.Warning if stream_error else Qgis.Success,
                duration=10,
            )
        except Exception as exc:
            log_error("Basemap generation failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"ベースマップ生成エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    # ------------------------------------------------------------------
    # Tab 2: Structure Modeling & Exclusive Hypothesis Comparison
    # ------------------------------------------------------------------
    def _build_structure_tab(self):
        self.st_subtabs = QTabWidget()

        # Sub-tab 1: Input -> Method -> Output settings
        create_scroll = QScrollArea(self.st_subtabs)
        create_scroll.setWidgetResizable(True)
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setSpacing(8)

        # Step 1: Primary data input (coordinates, declination, outcrop data)
        data_box = QGroupBox("1. 露頭データ", tab)
        data_layout = QVBoxLayout(data_box)
        data_form = QFormLayout()

        self.st_coord_mode = QComboBox(data_box)
        self.st_coord_mode.addItem("緯度経度 (WGS84 / JGD2011)", COORD_LATLON)
        self.st_coord_mode.addItem("DEM の座標系 (X, Y: m)", COORD_PROJECTED)
        _shrinkable(self.st_coord_mode)
        data_form.addRow("座標の入力:", self.st_coord_mode)

        self.st_declination = QDoubleSpinBox(data_box)
        self.st_declination.setRange(-30.0, 30.0)
        self.st_declination.setDecimals(1)
        self.st_declination.setSingleStep(0.5)
        self.st_declination.setSuffix(" °")
        self.st_declination.setToolTip(
            "走向が磁北基準のとき、偏角を西偏を正で入力します（国土地理院の値）。\n"
            "クリノメーターで補正済みなら 0 にします。投影座標の真北とのずれは自動で補正します。"
        )
        data_form.addRow("磁気偏角 (西偏):", self.st_declination)
        self.st_coord_label = QLabel(data_box)
        self.st_coord_label.setWordWrap(True)
        data_form.addRow(self.st_coord_label)

        mode_row = QVBoxLayout()
        mode_row.setSpacing(4)
        self.st_radio_planar = QRadioButton("単一露頭・走向線（平面）", data_box)
        self.st_radio_curved = QRadioButton("複数露頭テーブル（曲面）", data_box)
        self.st_radio_planar.setChecked(True)
        mode_row.addWidget(self.st_radio_planar)
        mode_row.addWidget(self.st_radio_curved)
        data_form.addRow("入力形式:", mode_row)
        data_layout.addLayout(data_form)

        # Stacked primary data inputs for Planar vs Curved
        self.st_stack = _CurrentPageStack(data_box)
        # Never taller than the visible page; spare space goes below the tab.
        self.st_stack.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.st_stack.addWidget(self._build_planar_page())
        self.st_stack.addWidget(self._build_curved_page())
        data_layout.addWidget(self.st_stack)
        vbox.addWidget(data_box)

        # Step 2: Analysis method settings
        method_box = QGroupBox("2. 解析手法", tab)
        method_layout = QVBoxLayout(method_box)
        self.pl_method_note = QLabel(
            "単斜平面（または選択走向線）で解析", method_box
        )
        self.pl_method_note.setWordWrap(True)
        method_layout.addWidget(self.pl_method_note)
        self.cv_method_panel = self._build_curved_method_panel(method_box)
        method_layout.addWidget(self.cv_method_panel)
        vbox.addWidget(method_box)

        self.st_radio_planar.toggled.connect(
            lambda checked: self._show_model_page(0 if checked else 1)
        )
        self._show_model_page(0)

        # Step 3: Output settings
        vbox.addWidget(self._build_range_box(tab))
        vbox.addStretch(1)
        create_scroll.setWidget(tab)
        self.st_subtabs.addTab(create_scroll, "入力・作図")

        self._coord_mode = COORD_LATLON
        self.st_coord_mode.currentIndexChanged.connect(self._on_coord_mode_changed)
        self.st_dem_combo.layerChanged.connect(lambda *_: self._update_coord_widgets())
        self._update_coord_widgets()

        # Sub-tab 2: Post-run hypothesis comparison & cross-section
        review_scroll = QScrollArea(self.st_subtabs)
        review_scroll.setWidgetResizable(True)
        review_tab = QWidget()
        review_vbox = QVBoxLayout(review_tab)
        review_vbox.setSpacing(8)
        review_vbox.addWidget(self._build_hypothesis_box(review_tab))
        review_vbox.addWidget(self._build_profile_box(review_tab))
        review_vbox.addStretch(1)
        review_scroll.setWidget(review_tab)
        self.st_subtabs.addTab(review_scroll, "仮説比較・断面")

        return self.st_subtabs

    @staticmethod
    def _collapsible(title, parent):
        box = QgsCollapsibleGroupBox(title, parent)
        box.setSaveCollapsedState(False)
        return box

    def _build_hypothesis_box(self, parent):
        box = QGroupBox("仮説管理・比較", parent)
        layout = QVBoxLayout(box)
        self.st_hyp_tree = QTreeWidget(box)
        self.st_hyp_tree.setHeaderLabels(["モデル / 試行", "内容", "残す"])
        self.st_hyp_tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.st_hyp_tree.setMinimumHeight(160)
        self.st_hyp_tree.setToolTip(
            "選んだ試行だけを地図に表示します。重ねて比べるには、Ctrl で複数選んで「重ねて表示」。"
        )
        self.st_hyp_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.st_hyp_tree.currentItemChanged.connect(self._on_hypothesis_selected)
        self.st_hyp_tree.itemChanged.connect(self._on_hypothesis_pinned)
        layout.addWidget(self.st_hyp_tree)

        actions = QHBoxLayout()
        for text, callback in (
            ("重ねて表示", self._on_compare_hypotheses),
            ("名前を付ける", self._on_label_hypothesis),
            ("入力欄に呼び出す", self._on_recall_hypothesis),
        ):
            button = QPushButton(text, box)
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.st_compare_legend = QLabel(box)
        self.st_compare_legend.setWordWrap(True)
        layout.addWidget(self.st_compare_legend)

        form = QFormLayout()
        self.st_keep = QSpinBox(box)
        self.st_keep.setRange(0, 99)
        self.st_keep.setSpecialValueText("無制限")
        self.st_keep.setValue(int(QSettings().value(self.KEEP_SETTING, self.KEEP_DEFAULT)))
        self.st_keep.setToolTip(
            "超えた分は古い順に地図から外します。「残す」を付けた試行は数えず、外しません。"
            "JSON は消さないので、再読込で描き直せます。"
        )
        self.st_keep.valueChanged.connect(
            lambda value: QSettings().setValue(self.KEEP_SETTING, value)
        )
        form.addRow("モデルごとの保持数:", self.st_keep)
        layout.addLayout(form)

        row = QHBoxLayout()
        delete = QPushButton("選択を削除", box)
        delete.clicked.connect(self._on_delete_hypothesis)
        tidy = QPushButton("保持数まで整理", box)
        tidy.clicked.connect(self._on_prune_hypotheses)
        row.addWidget(delete)
        row.addWidget(tidy)
        layout.addLayout(row)
        files = QPushButton("使っていない出力ファイルを退避", box)
        files.setToolTip("どのレイヤからも使われていないファイルを _unused フォルダへ移します。削除はしません。")
        files.clicked.connect(self._on_set_aside_files)
        layout.addWidget(files)
        return box

    def _show_model_page(self, index):
        self.st_stack.setCurrentIndex(index)
        self.st_stack.updateGeometry()
        if hasattr(self, "pl_method_note"):
            self.pl_method_note.setVisible(index == 0)
        if hasattr(self, "cv_method_panel"):
            self.cv_method_panel.setVisible(index == 1)

    def _build_run_row(self, parent):
        row = QHBoxLayout()
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(8)
        self.st_run_btn = QPushButton("地層等高線・境界線を作図", parent)
        _style_primary(self.st_run_btn)
        self.st_run_btn.clicked.connect(self._on_run_structure_model)
        self.st_load_json_btn = QPushButton("JSON から再描画", parent)
        self.st_load_json_btn.clicked.connect(self._on_load_trial_json)
        row.addWidget(self.st_run_btn, 1)
        row.addWidget(self.st_load_json_btn)
        return row

    def _build_range_box(self, parent):
        outer = QGroupBox("3. 出力設定・範囲", parent)
        column = QVBoxLayout(outer)
        column.setContentsMargins(6, 6, 6, 6)

        out_form = QFormLayout()
        self.st_model_name = QComboBox(outer)
        self.st_model_name.setEditable(True)
        self.st_model_name.setInsertPolicy(QComboBox.NoInsert)
        self.st_model_name.addItems(trial_groups.MODEL_PRESETS)
        self.st_model_name.setToolTip(
            "仮説をまとめるグループ名（例: Monoclinic, Fold, FmA_Base）です。\n"
            "レイヤパネルの Model_<名前> フォルダ分けや仮説の整理に使います。"
        )
        out_form.addRow("モデル名 (グループ):", self.st_model_name)

        interval_row = QHBoxLayout()
        self.st_contour_interval = QDoubleSpinBox(outer)
        self.st_contour_interval.setRange(1.0, 500.0)
        self.st_contour_interval.setValue(10.0)
        self.st_contour_interval.setSuffix(" m")
        self.st_sync_interval_btn = QPushButton("ベースマップと同じ", outer)
        self.st_sync_interval_btn.setToolTip(
            "Tab 1 の主曲線間隔と同じ値に揃えます（地形等高線と地層境界の交点で一致します）。"
        )
        self.st_sync_interval_btn.clicked.connect(
            lambda: self.st_contour_interval.setValue(self.bm_contour_interval.value())
        )
        interval_row.addWidget(self.st_contour_interval, 1)
        interval_row.addWidget(self.st_sync_interval_btn)
        out_form.addRow("地層等高線間隔:", interval_row)
        column.addLayout(out_form)
        self.rg_range = self._make_range("計算する範囲", self.st_dem_combo, outer)
        self.rg_range.add_action(
            "ベースマップと同じ", lambda: self._use_basemap_extent(self.rg_range)
        )
        column.addWidget(self.rg_range)
        box = self._collapsible("出力の指定", outer)
        column.addWidget(box)
        form = QFormLayout(box)

        def elevation_row(label):
            check = QCheckBox(label, box)
            spin = QDoubleSpinBox(box)
            spin.setRange(-12000.0, 9000.0)
            spin.setSuffix(" m")
            spin.setEnabled(False)
            check.toggled.connect(spin.setEnabled)
            form.addRow(check, spin)
            return check, spin

        self.rg_min_check, self.rg_min = elevation_row("地層等高線の下限")
        self.rg_max_check, self.rg_max = elevation_row("地層等高線の上限")
        self.rg_points = QCheckBox("地形等高線との交点も出力", box)
        form.addRow(self.rg_points)
        self.rg_trust = QDoubleSpinBox(box)
        self.rg_trust.setRange(0.0, 100000.0)
        self.rg_trust.setDecimals(0)
        self.rg_trust.setSingleStep(100.0)
        self.rg_trust.setSuffix(" m")
        self.rg_trust.setSpecialValueText("区別しない")
        self.rg_trust.setToolTip(
            "どの露頭からもこの距離より遠い境界線を破線にします。距離は調査の状況から判断してください。"
        )
        form.addRow("外挿とみなす距離:", self.rg_trust)
        box.setCollapsed(True)
        return outer

    def _make_range(self, title, dem_combo, parent, allow_polygon=False):
        selector = RangeSelector(
            title,
            self.iface,
            lambda: self._projected_crs(dem_combo.currentLayer()),
            parent,
        )
        selector.set_polygon_enabled(allow_polygon)
        selector.pickRequested.connect(self._start_rect_pick)
        dem_combo.layerChanged.connect(lambda *_: selector.set_extent(selector.extent))
        return selector

    @property
    def _extent(self):
        """Modeling range: (QgsRectangle, crs authid) or None."""
        return self.rg_range.extent

    def _set_extent(self, extent):
        self.rg_range.set_extent(extent)

    def _polygon_mask_layer(self, geometry, crs):
        """Create a temporary QGIS polygon layer for raster/vector clipping."""
        layer_type = "MultiPolygon" if geometry.isMultipart() else "Polygon"
        mask = QgsVectorLayer(
            f"{layer_type}?crs={crs.authid()}", "Basemap clip area", "memory"
        )
        if not mask.isValid():
            raise RuntimeError("調査範囲ポリゴンを作成できません。")
        feature = QgsFeature(mask.fields())
        feature.setGeometry(geometry)
        added, _ = mask.dataProvider().addFeatures([feature])
        if not added:
            raise RuntimeError("調査範囲ポリゴンを読み込めません。")
        mask.updateExtents()
        return mask

    def _clip_layer(self, proj_dem, selector):
        """Cut a projected DEM to the selected rectangle or exact polygon."""
        if selector.polygon is not None:
            geometry = selector.polygon.clone()
            geometry.transform(
                QgsCoordinateTransform(
                    QgsCoordinateReferenceSystem(selector.polygon_crs),
                    proj_dem.crs(),
                    QgsProject.instance(),
                )
            )
            mask = self._polygon_mask_layer(geometry, proj_dem.crs())
            path = os.path.join(tempfile.mkdtemp(prefix="geol_clip_"), "dem_clip.tif")
            result = processing.run(
                "gdal:cliprasterbymasklayer",
                {
                    "INPUT": proj_dem.source(),
                    "MASK": mask,
                    "SOURCE_CRS": None,
                    "TARGET_CRS": None,
                    "NODATA": None,
                    "ALPHA_BAND": False,
                    "CROP_TO_CUTLINE": True,
                    "KEEP_RESOLUTION": True,
                    "SET_RESOLUTION": False,
                    "X_RESOLUTION": None,
                    "Y_RESOLUTION": None,
                    "MULTITHREADING": False,
                    "OPTIONS": "",
                    "DATA_TYPE": 0,
                    "EXTRA": "",
                    "OUTPUT": path,
                },
            )
            output_path = result["OUTPUT"]
        else:
            rect, authid = selector.extent
            rect = QgsCoordinateTransform(
                QgsCoordinateReferenceSystem(authid),
                proj_dem.crs(),
                QgsProject.instance(),
            ).transformBoundingBox(rect)
            output_path = os.path.join(
                tempfile.mkdtemp(prefix="geol_clip_"), "dem_clip.tif"
            )
            clip_dem_to_extent(
                proj_dem.source(),
                [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()],
                output_path,
            )
        layer = QgsRasterLayer(output_path, f"{proj_dem.name()}_clip")
        if not layer.isValid():
            raise RuntimeError("切り抜いた DEM を読み込めません。")
        return layer

    def _clip_vector_to_range(self, vector_layer, selector, target_crs):
        """Clip a vector layer to the selected rectangle or polygon."""
        geometry, source_authid = selector.processing_geometry()
        if geometry is None:
            return vector_layer
        geometry.transform(
            QgsCoordinateTransform(
                QgsCoordinateReferenceSystem(source_authid),
                target_crs,
                QgsProject.instance(),
            )
        )
        mask = self._polygon_mask_layer(geometry, target_crs)
        path = os.path.join(
            tempfile.mkdtemp(prefix="geol_basemap_clip_"), "layer_clip.gpkg"
        )
        result = processing.run(
            "native:clip",
            {"INPUT": vector_layer, "OVERLAY": mask, "OUTPUT": path},
        )
        clipped = QgsVectorLayer(result["OUTPUT"], vector_layer.name(), "ogr")
        if not clipped.isValid():
            raise RuntimeError("指定範囲でベクタを切り抜けません。")
        return clipped

    def _start_rect_pick(self, selector=None):
        if selector is not None and selector.draw_mode == "polygon":
            self._start_polygon_pick(selector)
            return
        self._finish_point_pick()
        self._finish_section_pick()
        self._finish_rect_pick()
        self._finish_polygon_pick()
        self._rect_target = selector or self.rg_range
        canvas = self.iface.mapCanvas()
        self._rect_prev_tool = canvas.mapTool()
        self._rect_tool = RectangleTool(canvas)
        self._rect_tool.selected.connect(self._on_rect_selected)
        self._rect_tool.cancelled.connect(self._cancel_area_registration)
        canvas.setMapTool(self._rect_tool)

    def _on_rect_selected(self, rect):
        crs = self.iface.mapCanvas().mapSettings().destinationCrs()
        self._rect_target.set_extent((QgsRectangle(rect), crs_text(crs)))
        area_selector = getattr(self, "_area_register_selector", None)
        self._finish_rect_pick()
        if area_selector is not None:
            self._complete_area_registration(area_selector)

    def _start_polygon_pick(self, selector):
        self._finish_point_pick()
        self._finish_section_pick()
        self._finish_rect_pick()
        self._finish_polygon_pick()
        self._polygon_target = selector
        canvas = self.iface.mapCanvas()
        self._polygon_prev_tool = canvas.mapTool()
        self._polygon_tool = PolygonTool(canvas)
        self._polygon_tool.selected.connect(self._on_polygon_selected)
        self._polygon_tool.cancelled.connect(self._cancel_area_registration)
        canvas.setMapTool(self._polygon_tool)

    def _on_polygon_selected(self, geometry):
        crs = self.iface.mapCanvas().mapSettings().destinationCrs()
        self._polygon_target.set_polygon(geometry, crs_text(crs))
        area_selector = getattr(self, "_area_register_selector", None)
        self._finish_polygon_pick()
        if area_selector is not None:
            self._complete_area_registration(area_selector)

    def _finish_rect_pick(self):
        tool, self._rect_tool = self._rect_tool, None
        if tool is None:
            return
        canvas = self.iface.mapCanvas()
        tool.clear()
        if canvas.mapTool() == tool:
            if self._rect_prev_tool is not None:
                canvas.setMapTool(self._rect_prev_tool)
            else:
                canvas.unsetMapTool(tool)

    def _finish_polygon_pick(self):
        tool, self._polygon_tool = self._polygon_tool, None
        self._polygon_target = None
        if tool is None:
            return
        canvas = self.iface.mapCanvas()
        tool.clear()
        if canvas.mapTool() == tool:
            if self._polygon_prev_tool is not None:
                canvas.setMapTool(self._polygon_prev_tool)
            else:
                canvas.unsetMapTool(tool)

    def _cancel_area_registration(self):
        self._area_register_selector = None
        self._finish_rect_pick()
        self._finish_polygon_pick()

    def _build_profile_box(self, parent):
        box = self._collapsible("断面プロファイル", parent)
        form = QFormLayout(box)

        def coord_spin():
            spin = QDoubleSpinBox(box)
            spin.setRange(-1.0e9, 1.0e9)
            spin.setDecimals(1)
            spin.setMinimumWidth(80)
            return spin

        self.pf_x1, self.pf_y1 = coord_spin(), coord_spin()
        self.pf_x2, self.pf_y2 = coord_spin(), coord_spin()
        start_row, end_row = QHBoxLayout(), QHBoxLayout()
        for label, spin in (("X", self.pf_x1), ("Y", self.pf_y1)):
            start_row.addWidget(QLabel(label, box))
            start_row.addWidget(spin)
        for label, spin in (("X", self.pf_x2), ("Y", self.pf_y2)):
            end_row.addWidget(QLabel(label, box))
            end_row.addWidget(spin)
        numbers = self._collapsible("数値で指定（2 点）", box)
        numbers_form = QFormLayout(numbers)
        numbers_form.addRow("始点 (m):", start_row)
        numbers_form.addRow("終点 (m):", end_row)
        numbers.setCollapsed(True)

        self.pf_samples = QSpinBox(box)
        self.pf_samples.setRange(10, 5000)
        self.pf_samples.setValue(200)
        self.pf_samples.setSuffix(" 点")
        form.addRow("サンプル数:", self.pf_samples)

        row = QHBoxLayout()
        self.pf_pick_btn = QPushButton("地図で測線を指定", box)
        self.pf_pick_btn.setToolTip("左クリックで点を追加し、右クリックで確定します。折れ線にできます。")
        self.pf_pick_btn.clicked.connect(self._start_section_pick)
        self.pf_show_btn = QPushButton("断面を表示", box)
        _style_primary(self.pf_show_btn)
        self.pf_show_btn.clicked.connect(self._on_show_profile)
        row.addWidget(self.pf_pick_btn)
        row.addWidget(self.pf_show_btn)
        form.addRow(row)
        form.addRow(numbers)
        box.setCollapsed(True)
        return box

    def _drop_section_path(self, *_):
        self._section_path = None

    def _active_trial_group(self):
        """Name of the hypothesis group currently shown."""
        return self._active_trial

    PROFILE_KEYS = {
        "dem": "geol_route_mapper/profile_dem",
        "stratum": "geol_route_mapper/profile_stratum",
        "crs": "geol_route_mapper/profile_crs",
    }

    def _keep_profile_source(self, group, group_name):
        """Save the rasters a section needs and record them on the layer group."""
        record = self._trial_rasters[group_name]
        folder = outputs_dir(default_trials_dir())
        record["stratum"] = persist_raster(
            record["stratum"], folder, f"{group_name}_stratum"
        )
        if is_temporary(record["dem"]):
            record["dem"] = persist_raster(record["dem"], folder, f"{group_name}_dem")
        for key, name in self.PROFILE_KEYS.items():
            group.setCustomProperty(name, record[key])

    def _profile_source(self, group_name):
        """Rasters for a section: this session's, else those saved with the group."""
        if not group_name:
            return None
        record = self._trial_rasters.get(group_name)
        if record is not None:
            return record
        group = self._trial_group(group_name)
        if group is None:
            return None
        folder = outputs_dir(default_trials_dir())
        record = {
            key: str(group.customProperty(name, ""))
            for key, name in self.PROFILE_KEYS.items()
        }
        record["dem"] = resolve_path(record["dem"], folder)
        record["stratum"] = resolve_path(record["stratum"], folder)
        return record if all(record.values()) else None

    def _start_section_pick(self):
        self._finish_point_pick()
        self._finish_rect_pick()
        group = self._active_trial_group()
        record = self._profile_source(group)
        if record is None:
            self._notify_no_profile_source(group)
            return
        canvas = self.iface.mapCanvas()
        self._section_points = []
        self._prev_map_tool = canvas.mapTool()
        self._section_tool = QgsMapToolEmitPoint(canvas)
        self._section_tool.canvasClicked.connect(self._on_section_click)
        canvas.setMapTool(self._section_tool)
        notify_user(
            self.iface,
            "GeolRouteMapper",
            "左クリックで測線の点を順に追加し、右クリックで確定してください。",
            level=Qgis.Info,
            duration=6,
        )

    def _on_section_click(self, point, button=Qt.LeftButton):
        record = self._profile_source(self._active_trial_group())
        if record is None:
            self._finish_section_pick()
            return
        if button == Qt.RightButton:
            if len(self._section_points) >= 2:
                self._finish_section()
            return
        canvas = self.iface.mapCanvas()
        xform = QgsCoordinateTransform(
            canvas.mapSettings().destinationCrs(),
            QgsCoordinateReferenceSystem(record["crs"]),
            QgsProject.instance(),
        )
        mapped = xform.transform(point)
        self._section_points.append(mapped)
        self._show_section_line(
            [(p.x(), p.y()) for p in self._section_points], record["crs"]
        )

    def _finish_section(self):
        path = [(p.x(), p.y()) for p in self._section_points]
        self.pf_x1.setValue(path[0][0])
        self.pf_y1.setValue(path[0][1])
        self.pf_x2.setValue(path[-1][0])
        self.pf_y2.setValue(path[-1][1])
        self._section_path = path
        self._finish_section_pick()

    def _finish_section_pick(self):
        canvas = self.iface.mapCanvas()
        if self._section_tool is not None:
            try:
                self._section_tool.canvasClicked.disconnect(self._on_section_click)
            except TypeError:
                pass
            if self._prev_map_tool is not None:
                canvas.setMapTool(self._prev_map_tool)
            else:
                canvas.unsetMapTool(self._section_tool)
        self._section_tool = None
        self._section_points = []

    def _notify_no_profile_source(self, group):
        if group is None:
            message = "断面を作るには、先に「地層等高線・境界線」を作図してください。"
        else:
            message = (
                f"「{group}」はこのセッションで作図した仮説ではないため断面を作れません。"
                "試行JSONから再読込・再描画してください。"
            )
        notify_user(self.iface, "GeolRouteMapper", message, level=Qgis.Warning)

    def _on_show_profile(self):
        group = self._active_trial_group()
        record = self._profile_source(group)
        if record is None:
            self._notify_no_profile_source(group)
            return
        start = (self.pf_x1.value(), self.pf_y1.value())
        end = (self.pf_x2.value(), self.pf_y2.value())
        vertices = self._section_path or [start, end]
        if self._section_path is None and start == end:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "始点と終点が同じ位置です。測線を指定してください。",
                level=Qgis.Warning,
            )
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            profile = extract_path_profile(
                record["dem"], record["stratum"], vertices, self.pf_samples.value()
            )
        except Exception as exc:
            log_error("Cross-section profile failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"断面プロファイルの作成に失敗しました: {exc}",
                level=Qgis.Critical,
            )
            return
        finally:
            QApplication.restoreOverrideCursor()
        node = self._trial_group(group)
        stored = "" if node is None else str(node.customProperty(OUTCROPS_KEY, ""))
        self._show_section_line(vertices, record["crs"])
        # Not modal: the map stays usable while the section is open.
        self._profile_dialog = ProfileDialog(
            profile,
            title=f"断面プロファイル: {group}",
            iface=self.iface,
            parent=self,
            outcrops=json.loads(stored) if stored else [],
        )
        self._profile_dialog.show()

    def _build_planar_page(self):
        page = QWidget()
        form = QFormLayout(page)
        form.addRow(self._build_planar_import(page))

        self.pl_strike_angle = QDoubleSpinBox(page)
        self.pl_strike_angle.setRange(0.0, 90.0)
        self.pl_strike_angle.setDecimals(1)
        self.pl_strike_angle.setPrefix("N ")
        self.pl_strike_angle.setSuffix(" °")
        self.pl_strike_side = QComboBox(page)
        self.pl_strike_side.addItems(["E", "W"])
        strike_row = QHBoxLayout()
        strike_row.addWidget(self.pl_strike_angle, 1)
        strike_row.addWidget(self.pl_strike_side)
        form.addRow("走向:", strike_row)
        self.pl_dip_dir = QComboBox(page)
        self.pl_dip_row = QHBoxLayout()
        form.addRow("傾斜:", self.pl_dip_row)

        self.pl_attitude = QLineEdit(page)
        self.pl_attitude.setPlaceholderText("例: N30E 50W（入力すると走向・傾斜に反映）")
        self.pl_attitude.editingFinished.connect(self._apply_planar_notation)
        form.addRow("まとめ入力:", self.pl_attitude)

        self.pl_lat = QLineEdit(page)
        self.pl_lat.setPlaceholderText("36.2381 / 36°14′17″（「緯度, 経度」の貼付可）")
        self.pl_lat.editingFinished.connect(self._split_planar_pair)
        self.pl_lat_label = QLabel("基準露頭 緯度:", page)
        form.addRow(self.pl_lat_label, self.pl_lat)
        self.pl_lon = QLineEdit(page)
        self.pl_lon.setPlaceholderText("137.9720 / 137°58′19″")
        self.pl_lon_label = QLabel("基準露頭 経度:", page)
        form.addRow(self.pl_lon_label, self.pl_lon)

        self.pl_x0 = QDoubleSpinBox(page)
        self.pl_x0.setRange(-1e8, 1e8)
        self.pl_x0.setDecimals(2)
        self.pl_x0_label = QLabel("基準露頭 X0 (m):", page)
        form.addRow(self.pl_x0_label, self.pl_x0)

        self.pl_y0 = QDoubleSpinBox(page)
        self.pl_y0.setRange(-1e8, 1e8)
        self.pl_y0.setDecimals(2)
        self.pl_y0_label = QLabel("基準露頭 Y0 (m):", page)
        form.addRow(self.pl_y0_label, self.pl_y0)

        self.pl_z0 = QDoubleSpinBox(page)
        self.pl_z0.setRange(-1000.0, 9000.0)
        self.pl_z0.setDecimals(2)
        self.pl_z0.setSuffix(" m")
        form.addRow("基準露頭標高 Z0:", self.pl_z0)

        pick = QPushButton("地図で指定", page)
        pick.setToolTip("クリックした位置と、DEM の標高を入力します。")
        pick.setProperty("kind", "pick")
        pick.clicked.connect(lambda: self._start_point_pick("planar"))
        form.addRow(pick)

        self.pl_strike = QDoubleSpinBox(page)
        self.pl_strike.setRange(0.0, 360.0)
        self.pl_strike.setDecimals(1)
        self.pl_strike.setSuffix(" °")
        self.pl_strike.setToolTip(
            "右手の法則 (RHR): 傾斜方向を右手に見て、北から時計回りに 0–360°。"
        )
        form.addRow("走向 (RHR):", self.pl_strike)

        self.pl_dip = QDoubleSpinBox(page)
        self.pl_dip.setRange(0.0, 89.9)
        self.pl_dip.setDecimals(1)
        self.pl_dip.setValue(30.0)
        self.pl_dip.setSuffix(" °")
        self.pl_dip_row.addWidget(self.pl_dip, 1)
        self.pl_dip_row.addWidget(self.pl_dip_dir)
        self.pl_strike.valueChanged.connect(self._show_japanese_strike)
        self.pl_strike_angle.valueChanged.connect(self._apply_japanese_parts)
        self.pl_strike_side.currentIndexChanged.connect(self._apply_japanese_parts)
        self.pl_dip_dir.currentIndexChanged.connect(self._apply_japanese_parts)
        self._show_japanese_strike()

        line_row = QHBoxLayout()
        use_line = QPushButton("選択中の線を使う", page)
        use_line.setToolTip(
            "アクティブレイヤで選択した 1 本の線を、標高 Z0 の地層等高線として使います。"
        )
        use_line.clicked.connect(self._use_selected_line)
        drop_line = QPushButton("線を解除", page)
        drop_line.clicked.connect(lambda: self._set_line(None, None))
        line_row.addWidget(use_line)
        line_row.addWidget(drop_line)
        form.addRow(line_row)
        self.pl_line_label = QLabel("未使用（基準露頭を通る平面）", page)
        form.addRow("曲がった走向線:", self.pl_line_label)

        return page

    def _build_curved_method_panel(self, parent):
        panel = QWidget(parent)
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(0, 0, 0, 0)

        method_row = QHBoxLayout()
        method_row.addWidget(QLabel("補間手法:", panel))
        self.cv_method_combo = QComboBox(panel)
        self._method_base_labels = {}
        self._method_hints = {}
        for key, label, hint in CURVED_METHODS:
            self._method_base_labels[key] = label
            self._method_hints[key] = hint
            self.cv_method_combo.addItem(label, key)
            self.cv_method_combo.setItemData(
                self.cv_method_combo.count() - 1, f"{hint}（{key}）", Qt.ToolTipRole
            )
        self.cv_method_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.cv_method_combo.setMinimumContentsLength(16)
        method_row.addWidget(self.cv_method_combo, 1)
        vbox.addLayout(method_row)
        self.cv_method_hint = QLabel(panel)
        self.cv_method_hint.setWordWrap(True)
        vbox.addWidget(self.cv_method_hint)

        smooth_form = QFormLayout()
        alpha_row = QHBoxLayout()
        self.cv_alpha_slider = QSlider(Qt.Horizontal, panel)
        self.cv_alpha_slider.setRange(100, 600)
        self.cv_alpha = QDoubleSpinBox(panel)
        self.cv_alpha.setRange(0.1, 0.6)
        self.cv_alpha.setDecimals(3)
        self.cv_alpha.setSingleStep(0.05)
        self.cv_alpha_slider.valueChanged.connect(
            lambda v: self.cv_alpha.setValue(v / 1000.0)
            if abs(self.cv_alpha.value() - v / 1000.0) > 0.0006
            else None
        )
        self.cv_alpha.valueChanged.connect(
            lambda v: self.cv_alpha_slider.setValue(int(round(v * 1000)))
        )
        self.cv_alpha.setValue(ALPHA_DEFAULT)
        alpha_row.addWidget(self.cv_alpha_slider)
        alpha_row.addWidget(self.cv_alpha)
        tip = (
            "小: 露頭の近くで曲がり、中間は直線的。大: 中間で曲がり、角ばった形。"
            "0.333 は 3 次 Hermite。露頭の標高と傾きは変わりません。"
        )
        self.cv_alpha_slider.setToolTip(tip)
        self.cv_alpha.setToolTip(tip)
        alpha_label = QLabel("曲がり方 α:", panel)
        smooth_form.addRow(alpha_label, alpha_row)
        self.cv_sigma = QDoubleSpinBox(panel)
        self.cv_sigma.setRange(0.3, 1.5)
        self.cv_sigma.setSingleStep(0.1)
        self.cv_sigma.setValue(SIGMA_DEFAULT)
        self.cv_sigma.setToolTip("大きいほど各露頭の影響が広がります（点間距離の中央値が基準）。")
        sigma_label = QLabel("影響範囲 σ:", panel)
        smooth_form.addRow(sigma_label, self.cv_sigma)
        self.cv_overlay = QCheckBox("α 違いの境界線も重ねる", panel)
        self.cv_overlay.setToolTip(
            "α = 0.10（青）、0.33（緑）、0.60（橙）の地層境界線を同じ試行に追加します。\n"
            "線が離れる場所ほど形がデータで決まらないので、次の調査の候補になります。"
        )
        smooth_form.addRow(self.cv_overlay)
        vbox.addLayout(smooth_form)

        def update_smooth_enabled(*_):
            method = self.cv_method_combo.currentData()
            for widget in (alpha_label, self.cv_alpha_slider, self.cv_alpha):
                widget.setVisible(method == "two_point_hermite")
            self.cv_overlay.setVisible(method == "two_point_hermite")
            self.cv_method_hint.setText(
                next(hint for key, _, hint in CURVED_METHODS if key == method)
            )
            for widget in (sigma_label, self.cv_sigma):
                widget.setVisible(method == "hermite_rbf")
            if hasattr(self, "cv_preview_btn"):
                self.cv_preview_btn.setVisible(
                    method in ("two_point_hermite", "busk_arc", "hermite_rbf")
                )
            if hasattr(self, "st_stack"):
                self.st_stack.updateGeometry()

        tools = QHBoxLayout()
        fit = QPushButton("点から面を求める", panel)
        fit.setToolTip("表の 3 点以上に合う平面の走向・傾斜と、ステレオネットを表示します。")
        fit.clicked.connect(self._on_fit_plane)
        self.cv_preview_btn = QPushButton("曲線の形を確認", panel)
        self.cv_preview_btn.setToolTip("2 露頭を結ぶ断面で、現在の α や σ の形を表示します。")
        self.cv_preview_btn.clicked.connect(self._on_preview_curve)
        tools.addWidget(fit)
        tools.addWidget(self.cv_preview_btn)
        vbox.addLayout(tools)

        self.cv_method_combo.currentIndexChanged.connect(update_smooth_enabled)
        update_smooth_enabled()
        return panel

    def _build_curved_page(self):
        page = QWidget()
        vbox = QVBoxLayout(page)

        import_box = self._collapsible("点レイヤから読込", page)
        import_form = QFormLayout(import_box)
        self.cv_import_layer = QgsMapLayerComboBox(page)
        self.cv_import_layer.setFilters(QgsMapLayerProxyModel.PointLayer)
        import_form.addRow("点レイヤ:", self.cv_import_layer)
        self.cv_convention = QComboBox(page)
        self.cv_convention.addItem("RHR (走向 0–360, 傾斜 0–90)", CONVENTION_RHR)
        self.cv_convention.addItem("傾斜が符号付き (右側が正)", CONVENTION_SIGNED)
        self.cv_convention.addItem("日本式 (N30E / 50W)", CONVENTION_JAPANESE)
        _shrinkable(self.cv_convention)
        import_form.addRow("属性の表記:", self.cv_convention)
        import_btn = QPushButton("読み込む（選択がなければ全点）", page)
        import_btn.clicked.connect(self._on_import_outcrops)
        import_form.addRow(import_btn)
        self.cv_geotrail_zip_btn = QPushButton("GeoTrail (ZIP) をグループで読込", page)
        self.cv_geotrail_zip_btn.clicked.connect(self._on_import_geotrail_package)
        import_form.addRow(self.cv_geotrail_zip_btn)
        vbox.addWidget(import_box)

        self.cv_table = QTableWidget(3, 9, page)
        self.cv_table.setMinimumHeight(224)  # header and about six rows
        header = self.cv_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        for col in (5, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        for r in range(self.cv_table.rowCount()):
            self._set_row_enabled(r, True)
        self.cv_table.itemChanged.connect(self._split_table_pair)
        vbox.addWidget(self.cv_table)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("露頭点追加", page)
        add_btn.clicked.connect(self._add_table_row)
        del_btn = QPushButton("選択行削除", page)
        del_btn.clicked.connect(self._remove_selected_table_row)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(del_btn)
        clear_btn = QPushButton("全消去", page)
        clear_btn.clicked.connect(self._clear_table)
        btn_row.addWidget(clear_btn)
        vbox.addLayout(btn_row)

        pick_row = QHBoxLayout()
        self.cv_pick_btn = QPushButton("地図クリックで追加", page)
        self.cv_pick_btn.setCheckable(True)
        self.cv_pick_btn.setToolTip("クリックするたびに行を追加します。右クリックで終了します。")
        self.cv_pick_btn.clicked.connect(
            lambda checked: self._start_point_pick("table")
            if checked
            else self._finish_point_pick()
        )
        fill_z = QPushButton("空の標高を DEM から補完", page)
        fill_z.clicked.connect(self._fill_elevations)
        pick_row.addWidget(self.cv_pick_btn)
        pick_row.addWidget(fill_z)
        vbox.addLayout(pick_row)
        vbox.addWidget(self._build_row_attitude(page))

        hint = QLabel("走向は RHR の数値か N30E 50W で入力します。表計算ソフトから貼り付けできます。", page)
        hint.setWordWrap(True)
        vbox.addWidget(hint)


        return page

    # ------------------------------------------------------------------
    # Coordinate input (latitude/longitude or DEM CRS)
    # ------------------------------------------------------------------
    def _model_crs(self):
        """CRS the model is computed in."""
        return self._projected_crs(self.st_dem_combo.currentLayer())

    def _projected_crs(self, dem):
        """Projected CRS used for ``dem``, without reprojecting it."""
        if dem is None:
            return None
        return working_crs(dem)

    def _require_model_crs(self):
        crs = self._model_crs()
        if crs is None:
            raise ValueError("緯度経度を変換するため、入力DEMを選択してください。")
        return crs

    def _latlon_to_xy(self, lat, lon, crs):
        point = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem(WGS84), crs, QgsProject.instance()
        ).transform(QgsPointXY(lon, lat))
        return point.x(), point.y()

    def _xy_to_latlon(self, x, y, crs):
        point = QgsCoordinateTransform(
            crs, QgsCoordinateReferenceSystem(WGS84), QgsProject.instance()
        ).transform(QgsPointXY(x, y))
        return point.y(), point.x()

    def _coord_texts(self, x, y, crs):
        """The two coordinate cells for a point given in ``crs``."""
        if self._coord_mode == COORD_LATLON:
            lat, lon = self._xy_to_latlon(x, y, crs)
            return f"{lat:.7f}", f"{lon:.7f}"
        target = self._model_crs()
        if target is not None and target != crs:
            point = QgsCoordinateTransform(crs, target, QgsProject.instance()).transform(
                QgsPointXY(x, y)
            )
            x, y = point.x(), point.y()
        return str(round(x, 3)), str(round(y, 3))

    def _update_coord_widgets(self):
        latlon = self._coord_mode == COORD_LATLON
        for widget in (self.pl_lat, self.pl_lat_label, self.pl_lon, self.pl_lon_label):
            widget.setVisible(latlon)
        for widget in (self.pl_x0, self.pl_x0_label, self.pl_y0, self.pl_y0_label):
            widget.setVisible(not latlon)
        names = ["緯度", "経度"] if latlon else ["X (m)", "Y (m)"]
        self.cv_table.setHorizontalHeaderLabels(
            names + ["Z (m)", "走向", "傾斜 (°)", "使用", "役割", "観察岩相", "地層名"]
        )
        crs = self._model_crs()
        if crs is None:
            text = "入力DEMを選ぶと、計算に使う座標系を表示します。"
        elif latlon:
            text = f"緯度経度は {crs.authid()} に変換して計算します。"
        else:
            text = f"X は東向き、Y は北向き（{crs.authid()}）。"
        self.st_coord_label.setText(text)

    def _cell(self, row, column):
        item = self.cv_table.item(row, column)
        return item.text().strip() if item is not None else ""

    def _on_coord_mode_changed(self, *_):
        """Convert the values already typed; refuse the switch if that fails."""
        new_mode = self.st_coord_mode.currentData()
        old_mode = self._coord_mode
        if new_mode == old_mode:
            return
        rows = [
            (r, self._cell(r, 0), self._cell(r, 1))
            for r in range(self.cv_table.rowCount())
            if self._cell(r, 0) or self._cell(r, 1)
        ]
        planar = (
            (self.pl_lat.text().strip(), self.pl_lon.text().strip())
            if old_mode == COORD_LATLON
            else (self.pl_x0.value(), self.pl_y0.value())
        )
        has_planar = any(planar)
        try:
            converted, origin = [], None
            if rows or has_planar:
                crs = self._require_model_crs()

                def convert(a, b):
                    if old_mode == COORD_LATLON:
                        return self._latlon_to_xy(*parse_latlon(a, b), crs)
                    return self._xy_to_latlon(float(a), float(b), crs)

                converted = [(r, convert(a, b)) for r, a, b in rows]
                origin = convert(*planar) if has_planar else None
        except ValueError as exc:
            self.st_coord_mode.blockSignals(True)
            self.st_coord_mode.setCurrentIndex(self.st_coord_mode.findData(old_mode))
            self.st_coord_mode.blockSignals(False)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"入力済みの座標を変換できないため、切り替えを中止しました: {exc}",
                level=Qgis.Warning,
            )
            return

        self._coord_mode = new_mode
        digits = 7 if new_mode == COORD_LATLON else 3
        for row, values in converted:
            for column, value in enumerate(values):
                self.cv_table.setItem(row, column, QTableWidgetItem(f"{value:.{digits}f}"))
        if new_mode == COORD_LATLON:
            self.pl_lat.setText(f"{origin[0]:.7f}" if origin else "")
            self.pl_lon.setText(f"{origin[1]:.7f}" if origin else "")
        else:
            self.pl_x0.setValue(origin[0] if origin else 0.0)
            self.pl_y0.setValue(origin[1] if origin else 0.0)
        self._update_coord_widgets()

    def _split_planar_pair(self):
        pair = split_pair(self.pl_lat.text())
        if pair:
            self.pl_lat.setText(pair[0])
            self.pl_lon.setText(pair[1])

    def _split_table_pair(self, item):
        """Spread a pasted "lat, lon" over the two coordinate cells."""
        if self._coord_mode != COORD_LATLON or item.column() > 1:
            return
        pair = split_pair(item.text())
        if pair:
            row = item.row()
            self.cv_table.setItem(row, 0, QTableWidgetItem(pair[0]))
            self.cv_table.setItem(row, 1, QTableWidgetItem(pair[1]))

    def _planar_origin(self):
        """Reference outcrop (x0, y0) in the model CRS."""
        if self._coord_mode == COORD_PROJECTED:
            return self.pl_x0.value(), self.pl_y0.value()
        lat, lon = self.pl_lat.text().strip(), self.pl_lon.text().strip()
        if not (lat and lon):
            if self._line_xy is not None:  # the drawn line replaces the origin
                return 0.0, 0.0
            raise ValueError("基準露頭の緯度・経度を入力してください。")
        return self._latlon_to_xy(*parse_latlon(lat, lon), self._require_model_crs())

    # ------------------------------------------------------------------
    # Picking outcrops on the map
    # ------------------------------------------------------------------
    def _start_point_pick(self, target):
        self._finish_point_pick()
        self._finish_rect_pick()
        self._finish_section_pick()
        if self.st_dem_combo.currentLayer() is None:
            self.cv_pick_btn.setChecked(False)
            self._notify_missing_dem()
            return
        canvas = self.iface.mapCanvas()
        self._point_target = target
        self._point_prev_tool = canvas.mapTool()
        self._point_tool = QgsMapToolEmitPoint(canvas)
        self._point_tool.canvasClicked.connect(self._on_point_clicked)
        self._point_tool.deactivated.connect(self._finish_point_pick)
        canvas.setMapTool(self._point_tool)
        self.cv_pick_btn.setChecked(target == "table")
        notify_user(
            self.iface,
            "GeolRouteMapper",
            "地図上で露頭の位置をクリックしてください。右クリックで終了します。",
            level=Qgis.Info,
            duration=5,
        )

    def _on_point_clicked(self, point, button=Qt.LeftButton):
        if button == Qt.RightButton:
            self._finish_point_pick()
            return
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._finish_point_pick()
            return
        try:
            crs = self.iface.mapCanvas().mapSettings().destinationCrs()
            first, second = self._coord_texts(point.x(), point.y(), crs)
            z = sample_dem(dem, point.x(), point.y(), crs)
        except Exception as exc:
            log_error("Picking an outcrop failed", exc)
            notify_user(self.iface, "GeolRouteMapper", f"地点の取得に失敗: {exc}", level=Qgis.Warning)
            return

        if self._point_target == "planar":
            if self._coord_mode == COORD_LATLON:
                self.pl_lat.setText(first)
                self.pl_lon.setText(second)
            else:
                self.pl_x0.setValue(float(first))
                self.pl_y0.setValue(float(second))
            if z is not None:
                self.pl_z0.setValue(z)
            self._finish_point_pick()
        else:
            row = next(
                (
                    r
                    for r in range(self.cv_table.rowCount())
                    if not any(self._cell(r, c) for c in range(5))
                ),
                self.cv_table.rowCount(),
            )
            if row == self.cv_table.rowCount():
                self.cv_table.insertRow(row)
            values = (first, second, "" if z is None else f"{z:.2f}")
            for column, value in enumerate(values):
                self.cv_table.setItem(row, column, QTableWidgetItem(value))

        if z is None:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "DEM の範囲外か NoData のため、標高は入力していません。",
                level=Qgis.Warning,
            )

    def _finish_point_pick(self):
        tool, self._point_tool = self._point_tool, None
        self.cv_pick_btn.setChecked(False)
        if tool is None:
            return
        canvas = self.iface.mapCanvas()
        if canvas.mapTool() == tool:
            if self._point_prev_tool is not None:
                canvas.setMapTool(self._point_prev_tool)
            else:
                canvas.unsetMapTool(tool)

    def _fill_elevations(self):
        """Sample the DEM for rows that have a position but no elevation."""
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._notify_missing_dem()
            return
        filled, failed = 0, []
        for row in range(self.cv_table.rowCount()):
            first, second = self._cell(row, 0), self._cell(row, 1)
            if not (first and second) or self._cell(row, 2):
                continue
            try:
                crs = self._require_model_crs()
                if self._coord_mode == COORD_LATLON:
                    x, y = self._latlon_to_xy(*parse_latlon(first, second), crs)
                else:
                    x, y = float(first), float(second)
                z = sample_dem(dem, x, y, crs)
            except ValueError:
                z = None
            if z is None:
                failed.append(str(row + 1))
                continue
            self.cv_table.setItem(row, 2, QTableWidgetItem(f"{z:.2f}"))
            filled += 1
        message = f"{filled} 点の標高を DEM から入力しました。"
        if failed:
            message += f" {', '.join(failed)} 行目は取得できません。"
        notify_user(
            self.iface,
            "GeolRouteMapper",
            message,
            level=Qgis.Warning if failed else Qgis.Success,
        )

    def _set_dip_choices(self, current):
        choices = dip_direction_choices(
            self.pl_strike_angle.value(), self.pl_strike_side.currentText()
        )
        self.pl_dip_dir.blockSignals(True)
        self.pl_dip_dir.clear()
        self.pl_dip_dir.addItems(choices)
        self.pl_dip_dir.setCurrentIndex(max(0, self.pl_dip_dir.findText(current)))
        self.pl_dip_dir.blockSignals(False)

    def _show_japanese_strike(self, *_):
        """Reflect the RHR value in the pull-downs."""
        if self._syncing_strike:
            return
        angle, side, direction = parts_from_rhr(self.pl_strike.value())
        for widget in (self.pl_strike_angle, self.pl_strike_side):
            widget.blockSignals(True)
        self.pl_strike_angle.setValue(angle)
        self.pl_strike_side.setCurrentText(side)
        for widget in (self.pl_strike_angle, self.pl_strike_side):
            widget.blockSignals(False)
        self._set_dip_choices(direction)

    def _apply_japanese_parts(self, *_):
        """Set the RHR value from the pull-downs."""
        previous = self.pl_dip_dir.currentText()
        if self.sender() is not self.pl_dip_dir:
            self._set_dip_choices(previous)
        self._syncing_strike = True
        try:
            self.pl_strike.setValue(
                rhr_from_parts(
                    self.pl_strike_angle.value(),
                    self.pl_strike_side.currentText(),
                    self.pl_dip_dir.currentText(),
                )
            )
        finally:
            self._syncing_strike = False

    # -- planar outcrop from a point layer -------------------------------
    def _build_planar_import(self, page):
        box = QgsCollapsibleGroupBox("点レイヤから読込", page)
        box.setSaveCollapsedState(False)
        form = QFormLayout(box)
        self.pl_import_layer = QgsMapLayerComboBox(box)
        self.pl_import_layer.setFilters(QgsMapLayerProxyModel.PointLayer)
        form.addRow("点レイヤ:", self.pl_import_layer)
        self.pl_convention = QComboBox(box)
        for text, key in (
            ("右手則の方位角（度）", CONVENTION_RHR),
            ("日本式（N30E 50W）", CONVENTION_JAPANESE),
            ("正負の傾斜（asset 式）", CONVENTION_SIGNED),
        ):
            self.pl_convention.addItem(text, key)
        _shrinkable(self.pl_convention)
        form.addRow("属性の表記:", self.pl_convention)
        button = QPushButton("この点の走向・傾斜を読み込む", box)
        button.setToolTip("点が複数あるときは、一覧から 1 点を選びます。")
        button.clicked.connect(self._on_import_planar)
        form.addRow(button)
        return box

    def _choose_feature(self, layer, features):
        """Ask which of several points is the reference outcrop."""
        field = next(
            (f.name() for f in layer.fields() if f.name().lower() in ("name", "名前")), None
        )
        labels = [
            f"{feature.id()}: {feature[field]}" if field else f"地物 {feature.id()}"
            for feature in features
        ]
        label, accepted = QInputDialog.getItem(
            self, "露頭の選択", "基準にする露頭:", labels, 0, False
        )
        return [features[labels.index(label)]] if accepted else []

    def _on_import_planar(self):
        layer = self.pl_import_layer.currentLayer()
        features = [] if layer is None else list(layer.selectedFeatures())
        if layer is not None and not features:
            features = list(layer.getFeatures())
        if len(features) > 1:
            features = self._choose_feature(layer, features)
            if not features:
                return
        if not features:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "点のある点レイヤを選んでください。",
                level=Qgis.Warning,
            )
            return
        result = self._read_point_features(layer, features, self.pl_convention.currentData())
        if result is None:
            return
        outcrops, skipped, crs = result
        if not outcrops:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"読み込めません: {skipped[0]}",
                level=Qgis.Warning,
            )
            return
        x, y, z, strike, dip = outcrops[0][:5]
        first, second = self._coord_texts(x, y, crs)
        if self._coord_mode == COORD_LATLON:
            self.pl_lat.setText(first)
            self.pl_lon.setText(second)
        else:
            self.pl_x0.setValue(float(first))
            self.pl_y0.setValue(float(second))
        self.pl_z0.setValue(z)
        self.pl_strike.setValue(strike)
        self.pl_dip.setValue(dip)
        self.pl_attitude.clear()
        angle, side, direction = parts_from_rhr(strike)
        notify_user(
            self.iface,
            "GeolRouteMapper",
            f"{layer.name()} の点を読み込みました: N{angle:.0f}{side} {dip:.0f}{direction}、"
            f"標高 {z:.1f} m",
            level=Qgis.Success,
        )

    def _apply_planar_notation(self):
        text = self.pl_attitude.text().strip()
        if not text:
            return
        try:
            strike, dip = parse_japanese_attitude(text)
        except ValueError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
            return
        # Keep the typed text while the two values are applied one by one.
        self._applying_notation = True
        try:
            self.pl_strike.setValue(strike)
            self.pl_dip.setValue(dip)
        finally:
            self._applying_notation = False

    def _set_line(self, line_xy, crs_authid):
        self._line_xy = line_xy
        self._line_crs = crs_authid
        if hasattr(self, "st_status"):
            self._update_run_status()
        self.pl_line_label.setText(
            "未使用（基準露頭を通る平面）"
            if line_xy is None
            else f"使用中（{len(line_xy)} 頂点、基準露頭の位置は無視）"
        )

    def _use_selected_line(self):
        layer = self.iface.activeLayer()
        features = (
            layer.selectedFeatures()
            if isinstance(layer, QgsVectorLayer)
            and layer.geometryType() == QgsWkbTypes.LineGeometry
            else []
        )
        parts = []
        if len(features) == 1:
            geom = features[0].geometry()
            parts = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
        if len(parts) != 1 or len(parts[0]) < 2:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "ラインレイヤをアクティブにして、単一の線を 1 本選択してください。",
                level=Qgis.Warning,
            )
            return
        self._set_line([[p.x(), p.y()] for p in parts[0]], crs_text(layer.crs()))

    def _on_import_outcrops(self):
        layer = self.cv_import_layer.currentLayer()
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._notify_missing_dem()
            return
        features = [] if layer is None else list(layer.selectedFeatures())
        if layer is not None and not features:
            features = list(layer.getFeatures())
        if not features:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "点のある点レイヤを選んでください。",
                level=Qgis.Warning,
            )
            return

        result = self._read_point_features(
            layer, features, self.cv_convention.currentData()
        )
        if result is None:
            return
        outcrops, skipped, source_crs = result
        if outcrops and not self._confirm_import(outcrops, skipped, source_crs, self._import_fields):
            return

        for message in skipped:
            log_error("Skipped outcrop", message)
        if outcrops:
            self._fill_table(outcrops, source_crs)
        summary = f"{len(outcrops)} 点を読み込みました。"
        if skipped:
            summary += f" {len(skipped)} 点を除外（{skipped[0]}。詳細はログ）。"
        notify_user(
            self.iface,
            "GeolRouteMapper",
            summary,
            level=Qgis.Warning if skipped else Qgis.Success,
        )

    def _read_point_features(self, layer, features, convention):
        """``(outcrops, skipped, crs)`` from point features, or None if cancelled."""
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._notify_missing_dem()
            return None
        names = [f.name() for f in layer.fields()]
        if is_geotrail(names):
            return self._read_geotrail_features(layer, features, dem, names)
        fields = guess_fields(names)

        def ask(role, label):
            value, ok = QInputDialog.getItem(
                self, "フィールドの指定", f"{label}のフィールド:", names, 0, False
            )
            if ok:
                fields[role] = value
            return ok

        if not fields["elevation"]:
            value, ok = QInputDialog.getItem(
                self, "フィールドの指定", "標高のフィールド:", [FROM_DEM, *names], 0, False
            )
            if not ok:
                return None
            fields["elevation"] = None if value == FROM_DEM else value
        single = convention == CONVENTION_JAPANESE and fields["attitude"] and not fields["strike"]
        if not single:
            if not fields["strike"] and not ask("strike", "走向（日本式 1 列ならその列）"):
                return None
            if convention != CONVENTION_JAPANESE and not fields["dip"] and not ask("dip", "傾斜"):
                return None

        self._import_fields = fields
        try:
            target = ensure_projected_dem(dem, iface=self.iface).crs()
            outcrops, skipped = read_outcrops(
                layer,
                features,
                target,
                fields,
                convention,
                elevation_of=lambda x, y: sample_dem(dem, x, y, target),
                include_metadata=True,
            )
        except Exception as exc:
            log_error("Outcrop import failed", exc)
            notify_user(self.iface, "GeolRouteMapper", f"読込エラー: {exc}", level=Qgis.Critical)
            return None
        return outcrops, skipped, target

    def _on_import_geotrail_package(self):
        zip_path, _ = QFileDialog.getOpenFileName(
            self,
            "GeoTrail エクスポート ZIP を選択",
            self._trials_dir(),
            "GeoTrail ZIP (*.zip);;All Files (*)",
        )
        if not zip_path:
            return
        try:
            proj_dir = os.path.dirname(QgsProject.instance().fileName()) if QgsProject.instance().fileName() else ""
            extract_dir = None
            if proj_dir:
                stem = os.path.splitext(os.path.basename(zip_path))[0] or "geotrail"
                extract_dir = os.path.join(proj_dir, "geotrail_imports", stem)
            result = import_geotrail_package(zip_path, extract_dir=extract_dir)
            if result["structures_layer"] is not None:
                self.cv_import_layer.setLayer(result["structures_layer"])
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"グループ「{result['group_name']}」に {len(result['layers'])} レイヤを読み込みました。",
                level=Qgis.Success,
            )
        except Exception as exc:
            log_error("GeoTrail package import failed", exc)
            notify_user(self.iface, "GeolRouteMapper", f"GeoTrail ZIP 読込エラー: {exc}", level=Qgis.Critical)

    def _read_geotrail_features(self, layer, features, dem, names):
        """GeoTrail layers are read by the exchange rules, ignoring the notation choice."""
        self._import_fields = {"strike": "rhr_strike", "dip": "dip"}
        versions = (
            [f["schema_version"] for f in features] if "schema_version" in names else []
        )
        error, warnings = check_schema(names, versions)
        if error:
            notify_user(self.iface, "GeolRouteMapper", error, level=Qgis.Critical)
            return None
        if warnings:
            answer = QMessageBox.question(
                self, "GeoTrail の取り込み", "\n".join(warnings) + "\n\n続けて読み込みますか？"
            )
            if answer != QMessageBox.Yes:
                return None
        try:
            target = ensure_projected_dem(dem, iface=self.iface).crs()
            outcrops, skipped, overturned = read_geotrail_outcrops(
                layer,
                features,
                target,
                lambda x, y: sample_dem(dem, x, y, target),
                include_metadata=True,
            )
        except Exception as exc:
            log_error("GeoTrail import failed", exc)
            notify_user(self.iface, "GeolRouteMapper", f"読込エラー: {exc}", level=Qgis.Critical)
            return None
        if outcrops:
            # rhr_strike is already referred to true north.
            self.st_declination.setValue(0.0)
            message = "GeoTrail の真北基準の走向を使うため、磁気偏角を 0 にしました。"
            if overturned:
                message += f" 逆転層を {overturned} 点含みます。"
            notify_user(
                self.iface,
                "GeolRouteMapper",
                message,
                level=Qgis.Warning if overturned else Qgis.Info,
            )
        return outcrops, skipped, target

    def _on_import_geotrail_package(self):
        zip_path, _ = QFileDialog.getOpenFileName(
            self,
            "GeoTrail エクスポート ZIP を選択",
            self._trials_dir(),
            "GeoTrail ZIP (*.zip);;All Files (*)",
        )
        if not zip_path:
            return
        try:
            proj_dir = os.path.dirname(QgsProject.instance().fileName()) if QgsProject.instance().fileName() else ""
            extract_dir = None
            if proj_dir:
                stem = os.path.splitext(os.path.basename(zip_path))[0] or "geotrail"
                extract_dir = os.path.join(proj_dir, "geotrail_imports", stem)
            result = import_geotrail_package(zip_path, extract_dir=extract_dir)
            if result["structures_layer"] is not None:
                self.cv_import_layer.setLayer(result["structures_layer"])
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"グループ「{result['group_name']}」に {len(result['layers'])} レイヤを読み込みました。",
                level=Qgis.Success,
            )
        except Exception as exc:
            log_error("GeoTrail package import failed", exc)
            notify_user(self.iface, "GeolRouteMapper", f"GeoTrail ZIP 読込エラー: {exc}", level=Qgis.Critical)

    def _add_table_row(self):
        row = self.cv_table.rowCount()
        self.cv_table.insertRow(row)
        self._set_row_enabled(row, True)

    def _row_enabled(self, row):
        item = self.cv_table.item(row, 5)
        if item is None:
            return True
        return item.checkState() != Qt.Unchecked

    def _set_row_enabled(self, row, enabled=True):
        item = self.cv_table.item(row, 5)
        if item is None:
            item = QTableWidgetItem("")
            item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.cv_table.setItem(row, 5, item)
        item.setCheckState(Qt.Checked if enabled else Qt.Unchecked)

    def _row_role(self, row):
        return normalize_role(self._cell(row, 6))

    def _set_row_role(self, row, role):
        label = "層内" if normalize_role(role) == "dip_only" else "境界点"
        self.cv_table.setItem(row, 6, QTableWidgetItem(label))

    def _fill_table(self, rows, source_crs=None):
        """Fill the table from (x, y, z, strike, dip[, meta]) rows given in ``source_crs``."""
        if rows:
            if source_crs is None or not source_crs.isValid():
                source_crs = self._require_model_crs()
            converted = []
            for row in rows:
                meta = row[5] if len(row) > 5 and isinstance(row[5], dict) else {}
                converted.append(([*self._coord_texts(row[0], row[1], source_crs), *row[2:5]], meta))
        else:
            converted = []
        self.cv_table.setRowCount(max(3, len(converted)))
        self.cv_table.clearContents()
        for r_idx in range(self.cv_table.rowCount()):
            self._set_row_enabled(r_idx, True)
        for r_idx, (row_vals, meta) in enumerate(converted):
            for c_idx, val in enumerate(row_vals[:5]):
                self.cv_table.setItem(r_idx, c_idx, QTableWidgetItem(str(val)))
            if meta:
                self._set_row_role(r_idx, meta.get("role", "boundary"))
                if meta.get("raw_lithology"):
                    self.cv_table.setItem(r_idx, 7, QTableWidgetItem(meta["raw_lithology"]))
                if meta.get("unit_label"):
                    self.cv_table.setItem(r_idx, 8, QTableWidgetItem(meta["unit_label"]))

    def _remove_selected_table_row(self):
        row = self.cv_table.currentRow()
        if row >= 0 and self.cv_table.rowCount() > 1:
            self.cv_table.removeRow(row)
            self._on_input_edited()

    def _read_curved_rows(self, require_attitudes=False):
        """Read enabled outcrop rows from cv_table, skipping blank/unchecked rows."""
        pts, attitudes, _ = self._read_table_records(require_attitudes=require_attitudes)
        return pts, attitudes

    def _read_table_records(self, require_attitudes=False):
        """Read enabled outcrop rows with role and lithology metadata."""
        pts = []
        attitudes = []
        records = []
        for r in range(self.cv_table.rowCount()):
            if not self._row_enabled(r):
                continue
            texts = []
            for c in range(5):
                item = self.cv_table.item(r, c)
                texts.append(item.text().strip() if item is not None else "")

            if all(t == "" for t in texts):
                continue

            if any(t == "" for t in texts[:3]):
                raise ValueError(
                    f"露頭テーブル {r + 1} 行目に未入力の座標 (X, Y, Z) があります。"
                )
            try:
                z = float(texts[2])
                if self._coord_mode == COORD_LATLON:
                    x, y = self._latlon_to_xy(
                        *parse_latlon(texts[0], texts[1]), self._require_model_crs()
                    )
                else:
                    x, y = float(texts[0]), float(texts[1])
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    raise ValueError("有限の数値を入力してください。")
            except ValueError as exc:
                raise ValueError(f"露頭テーブル {r + 1} 行目の座標: {exc}") from exc
            pts.append((x, y, z))

            has_strike = texts[3] != ""
            has_dip = texts[4] != ""
            strike = dip = None
            if require_attitudes or has_strike or has_dip:
                combined = has_strike and not has_dip and not _is_float(texts[3])
                if not (combined or (has_strike and has_dip)):
                    raise ValueError(
                        f"露頭テーブル {r + 1} 行目の走向または傾斜が片方のみ未入力です。"
                    )
                try:
                    strike, dip = parse_attitude(texts[3], texts[4])
                except ValueError as exc:
                    raise ValueError(f"露頭テーブル {r + 1} 行目: {exc}") from exc
                attitudes.append((x, y, z, strike, dip))

            records.append(
                {
                    "x": x,
                    "y": y,
                    "z": z,
                    "strike": strike,
                    "dip": dip,
                    "role": self._row_role(r),
                    "raw_lithology": self._cell(r, 7),
                    "unit_label": self._cell(r, 8),
                }
            )

        return pts, attitudes, records

    def _planar_fields_unset(self):
        if self._line_xy is not None:
            return False
        if self._coord_mode == COORD_LATLON:
            return not (self.pl_lat.text().strip() or self.pl_lon.text().strip())
        return (
            self.pl_x0.value() == 0.0
            and self.pl_y0.value() == 0.0
            and self.pl_z0.value() == 0.0
        )

    def _planar_from_table(self):
        """Return (x0, y0, z0, strike, dip) from the first enabled boundary row, or None."""
        _, _, records = self._read_table_records(require_attitudes=False)
        for rec in records:
            if rec["role"] == "boundary" and rec["strike"] is not None and rec["dip"] is not None:
                return rec["x"], rec["y"], rec["z"], rec["strike"], rec["dip"]
        return None

    def _execute_structure_trial(self, dem, trial_data, save_json=True):
        """Execute planar/curved modeling, register group, and optionally save JSON."""
        proj_dem = ensure_projected_dem(dem, iface=self.iface)
        model_name = (trial_data.get("model_name") or "hypothesis").strip()
        trial_index = next_trial_index(
            self._trials_dir(),
            trial_groups.all_group_names(QgsProject.instance().layerTreeRoot()),
        )
        group_name = f"{self.TRIAL_GROUP_PREFIX}{trial_index:02d}_{model_name}"

        work_dir = tempfile.mkdtemp(prefix="geol_hyp_")
        stratum_path = os.path.join(work_dir, f"{group_name}_stratum.tif")
        trial_data = reproject_trial(trial_data, proj_dem.crs())
        mode = trial_data["mode"]
        # Trials saved before this correction existed are redrawn unchanged.
        p = corrected_params(
            mode, trial_data["params"], trial_data.get("azimuth_correction_deg", 0.0)
        )

        dem_path = proj_dem.source()
        extent = trial_data.get("extent")
        if extent:
            rect = QgsRectangle(*extent)
            source_crs = QgsCoordinateReferenceSystem(trial_data.get("crs", ""))
            if source_crs.isValid() and source_crs != proj_dem.crs():
                rect = QgsCoordinateTransform(
                    source_crs, proj_dem.crs(), QgsProject.instance()
                ).transformBoundingBox(rect)
            extent = [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()]
            dem_path = clip_dem_to_extent(
                dem_path, extent, os.path.join(work_dir, "dem_clip.tif")
            )

        def compute():
            if mode == "planar" and p.get("line_xy"):
                create_line_stratum_raster(
                    dem_path,
                    stratum_path,
                    p["line_xy"],
                    p["z0"],
                    p["strike_deg"],
                    p["dip_deg"],
                )
            elif mode == "planar":
                create_planar_stratum_raster(
                    dem_path,
                    stratum_path,
                    x0=p["x0"],
                    y0=p["y0"],
                    z0=p["z0"],
                    strike_deg=p["strike_deg"],
                    dip_deg=p["dip_deg"],
                )
            else:
                method = p.get("interpolation", "thin_plate")
                if method == "dip_constrained":
                    create_dip_constrained_stratum_raster(
                        dem_path,
                        stratum_path,
                        outcrop_attitudes=p["outcrop_attitudes"],
                    )
                elif method == "two_point_hermite":
                    create_two_point_stratum_raster(
                        dem_path,
                        stratum_path,
                        p["outcrop_attitudes"],
                        alpha=p.get("alpha", ALPHA_DEFAULT),
                    )
                elif method == "busk_arc":
                    create_busk_stratum_raster(dem_path, stratum_path, p["outcrop_attitudes"])
                elif method == "hermite_rbf":
                    create_hermite_rbf_stratum_raster(
                        dem_path,
                        stratum_path,
                        p["outcrop_attitudes"],
                        rbf_sigma=p.get("rbf_sigma", SIGMA_DEFAULT),
                        regularization=p.get("regularization", 1.0e-8),
                    )
                else:
                    create_curved_stratum_raster(
                        dem_path,
                        stratum_path,
                        control_points=p["control_points"],
                        rbf_function=method,
                    )

        interval = trial_data.get("contour_interval", 10.0)

        def compute_and_extract(report):
            report(5, "地層面を計算しています…")
            compute()
            report(55, "地層等高線・境界線を抽出しています…")
            raw = extract_stratum_contours_and_boundary(
                dem_path,
                stratum_path,
                output_dir=work_dir,
                contour_interval=interval,
                model_name=group_name,
                extent=extent,
                elev_min=trial_data.get("elev_min"),
                elev_max=trial_data.get("elev_max"),
                load_layers=False,
            )
            report(95, "レイヤを読み込んでいます…")
            return raw

        try:
            raw_res = run_with_progress(compute_and_extract, "地層面を計算しています…", self)
        except CancelledError:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

        self._trial_rasters[group_name] = {
            "dem": dem_path,
            "stratum": stratum_path,
            "crs": crs_text(proj_dem.crs()),
        }
        res = load_stratum_contour_layers(raw_res, group_name)
        self._no_boundary_note = ""
        if not res["boundary_layer"].featureCount():
            low, high = _value_range(stratum_path)
            ground_low, ground_high = _value_range(dem_path)
            self._no_boundary_note = (
                f"地層面が地形と交わらないため、境界線はありません（地層面 {low:.0f}〜{high:.0f} m、"
                f"地形 {ground_low:.0f}〜{ground_high:.0f} m）。標高と傾斜の向きを確認してください。"
            )
        extra_layers = []
        if mode != "planar" and p.get("interpolation") == "two_point_hermite":
            extra_layers += alpha_boundaries(
                dem_path,
                p["outcrop_attitudes"],
                trial_data.get("alpha_overlay") or [],
                work_dir,
                group_name,
                extent,
            )
        if trial_data.get("intersections"):
            extra_layers.append(
                create_intersection_points(
                    dem_path,
                    res["stratum_contours_path"],
                    work_dir,
                    interval,
                    group_name,
                )
            )
        worst_misfit = None
        outcrops = trial_outcrops(trial_data)
        boundary = res["boundary_layer"]
        if outcrops and trial_data.get("trust_distance"):
            boundary = mark_extrapolation(
                boundary, [o[:2] for o in outcrops], trial_data["trust_distance"]
            )
        if outcrops:
            outcrop_layer, worst_misfit = create_outcrop_layer(
                outcrops,
                stratum_path,
                proj_dem.crs(),
                f"Outcrops_{group_name}",
                grid_strikes=[o[3] for o in trial_outcrops({**trial_data, "params": p})],
            )
            extra_layers.insert(0, outcrop_layer)
        saved = {
            layer.name(): layer
            for layer in persist_layers(
                [res["stratum_contours_layer"], boundary, *extra_layers],
                outputs_dir(default_trials_dir()),
                group_name,
            )
        }
        group = register_hypothesis_group(
            group_name,
            saved.pop(f"Stratum_Contours_{group_name}", None),
            saved.pop(f"Geologic_Boundary_{group_name}", None),
            extra_layers=list(saved.values()),
            model_name=model_name,
        )
        summary = self._summarise(trial_data)
        if worst_misfit is not None and worst_misfit >= 0.5:
            summary += f" 最大差 {worst_misfit:.1f} m"
        if trial_data.get("declination_west_deg"):
            summary += f" 偏角W{trial_data['declination_west_deg']:.1f}"
        group.setCustomProperty(trial_groups.SUMMARY_KEY, summary)
        group.setCustomProperty(
            TRIAL_KEY,
            json.dumps({**trial_data, "crs": crs_text(proj_dem.crs()), "extent": extent}),
        )
        self._keep_profile_source(group, group_name)
        # Grid strikes, so that sections can project them.
        group.setCustomProperty(
            OUTCROPS_KEY, json.dumps(trial_outcrops({**trial_data, "params": p}))
        )
        self.sync_hypothesis_groups(active_group_name=group_name)

        if save_json:
            payload = dict(trial_data)
            payload["group_name"] = group_name
            payload["dem_source"] = dem.source()
            payload["crs"] = crs_text(proj_dem.crs())
            if extent:
                payload["extent"] = extent
            save_trial_json(
                payload,
                trials_dir=self._trials_dir(),
                trial_index=trial_index,
            )

        self._prune_model(model_name)
        return group_name

    def _on_run_structure_model(self):
        self._clear_error_highlight()
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._highlight_error("入力DEMを選択してください。")
            self._notify_missing_dem()
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            model_name = self.st_model_name.currentText().strip() or "hypothesis"
            c_interval = self.st_contour_interval.value()
            if self.st_radio_planar.isChecked():
                from_table = self._planar_from_table() if self._planar_fields_unset() else None
                if from_table is not None:
                    x0, y0, z0, strike_deg, dip_deg = from_table
                else:
                    x0, y0 = self._planar_origin()
                    z0 = self.pl_z0.value()
                    strike_deg = self.pl_strike.value()
                    dip_deg = self.pl_dip.value()
                trial_data = {
                    "model_name": model_name,
                    "mode": "planar",
                    "contour_interval": c_interval,
                    "params": {
                        "x0": x0,
                        "y0": y0,
                        "z0": z0,
                        "strike_deg": strike_deg,
                        "dip_deg": dip_deg,
                    },
                    "style": {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"},
                }
            else:
                method_key = self.cv_method_combo.currentData()
                pts, attitudes = self._read_curved_rows(
                    require_attitudes=method_key
                    in ("dip_constrained", "two_point_hermite", "hermite_rbf", "busk_arc")
                )
                trial_data = {
                    "model_name": model_name,
                    "mode": "curved",
                    "contour_interval": c_interval,
                    "params": {
                        "interpolation": method_key,
                        "control_points": [list(pt) for pt in pts],
                        "outcrop_attitudes": [list(att) for att in attitudes],
                        "alpha": self.cv_alpha.value(),
                        "rbf_sigma": self.cv_sigma.value(),
                        "regularization": 1.0e-8,
                    },
                    "alpha_overlay": list(OVERLAY_ALPHAS)
                    if method_key == "two_point_hermite" and self.cv_overlay.isChecked()
                    else [],
                    "style": {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"},
                }

            self._add_range_settings(trial_data, dem)
            self._add_latlon(trial_data)
            self._add_azimuth_correction(trial_data)
            group_name = self._execute_structure_trial(dem, trial_data, save_json=True)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"仮説グループ「{group_name}」を作成・保存しました。"
                + self._unsaved_note()
                + self._no_boundary_note,
                level=Qgis.Warning if self._no_boundary_note else Qgis.Success,
                duration=10 if self._no_boundary_note else 5,
            )
        except CancelledError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
        except CancelledError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
        except Exception as exc:
            log_error("Structure modeling failed", exc)
            self._highlight_error(exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"地層モデル作図エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _add_latlon(self, trial_data):
        """Record latitude/longitude next to the model coordinates in the JSON."""
        crs = self._require_model_crs()
        params = trial_data["params"]
        if trial_data["mode"] == "planar":
            if not params.get("line_xy"):
                params["origin_latlon"] = list(
                    self._xy_to_latlon(params["x0"], params["y0"], crs)
                )
        else:
            params["control_points_latlon"] = [
                list(self._xy_to_latlon(point[0], point[1], crs))
                for point in params["control_points"]
            ]

    def _add_azimuth_correction(self, trial_data):
        """Record how entered strikes map to grid north (reused on reload)."""
        params = trial_data["params"]
        if trial_data["mode"] == "planar":
            line = params.get("line_xy")
            x, y = line[0] if line else (params["x0"], params["y0"])
        elif params["control_points"]:
            x, y = params["control_points"][0][:2]
        else:
            return
        west = self.st_declination.value()
        trial_data["declination_west_deg"] = west
        trial_data["azimuth_correction_deg"] = azimuth_correction(
            west, x, y, self._require_model_crs()
        )

    def _add_range_settings(self, trial_data, dem):
        """Add extent, elevation limits, intersections and the drawn line."""
        elev_min = self.rg_min.value() if self.rg_min_check.isChecked() else None
        elev_max = self.rg_max.value() if self.rg_max_check.isChecked() else None
        if elev_min is not None and elev_max is not None and elev_min > elev_max:
            raise ValueError("地層等高線の下限が上限を超えています。")
        trial_data["elev_min"] = elev_min
        trial_data["elev_max"] = elev_max
        trial_data["intersections"] = self.rg_points.isChecked()
        trial_data["trust_distance"] = self.rg_trust.value()

        use_line = trial_data["mode"] == "planar" and self._line_xy is not None
        if self._extent is None and not use_line:
            return
        target = ensure_projected_dem(dem, iface=self.iface).crs()

        def transform(authid):
            return QgsCoordinateTransform(
                QgsCoordinateReferenceSystem(authid), target, QgsProject.instance()
            )

        if self._extent is not None:
            rect = transform(self._extent[1]).transformBoundingBox(self._extent[0])
            trial_data["extent"] = [
                rect.xMinimum(),
                rect.yMinimum(),
                rect.xMaximum(),
                rect.yMaximum(),
            ]
            trial_data["crs"] = crs_text(target)
        if use_line:
            xform = transform(self._line_crs)
            points = [xform.transform(QgsPointXY(x, y)) for x, y in self._line_xy]
            trial_data["params"]["line_xy"] = [[pt.x(), pt.y()] for pt in points]

    def _on_load_trial_json(self):
        json_path, _ = QFileDialog.getOpenFileName(
            self,
            "試行パラメータJSONを選択",
            self._trials_dir(),
            "JSON Files (*.json);;All Files (*)",
        )
        if not json_path:
            return
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            notify_user(self.iface, "GeolRouteMapper", "再描画先のDEMレイヤを選択してください。")
            return

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            trial_data = load_trial_json(json_path)
            self._apply_trial_data_to_ui(trial_data)
            group_name = self._execute_structure_trial(dem, trial_data, save_json=False)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"試行JSONから「{group_name}」を再描画しました。" + self._no_boundary_note,
                level=Qgis.Warning if self._no_boundary_note else Qgis.Success,
                duration=5,
            )
        except CancelledError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
        except CancelledError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
        except Exception as exc:
            log_error("Failed to reload trial JSON", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"試行JSON読込エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _apply_trial_data_to_ui(self, trial_data):
        self.st_model_name.setCurrentText(str(trial_data.get("model_name", "hypothesis")))
        self.st_contour_interval.setValue(float(trial_data.get("contour_interval", 10.0)))
        p = trial_data.get("params", {})

        self.st_declination.setValue(float(trial_data.get("declination_west_deg", 0.0)))
        crs = trial_data.get("crs", "")
        extent = trial_data.get("extent")
        self._set_extent((QgsRectangle(*extent), crs) if extent else None)
        for check, spin, key in (
            (self.rg_min_check, self.rg_min, "elev_min"),
            (self.rg_max_check, self.rg_max, "elev_max"),
        ):
            value = trial_data.get(key)
            check.setChecked(value is not None)
            if value is not None:
                spin.setValue(float(value))
        self.rg_points.setChecked(bool(trial_data.get("intersections")))
        self.rg_trust.setValue(float(trial_data.get("trust_distance") or 0.0))
        line_xy = p.get("line_xy")
        self._set_line(line_xy, crs if line_xy else None)

        if trial_data.get("mode") == "planar":
            self.st_radio_planar.setChecked(True)
            x0, y0 = float(p.get("x0", 0.0)), float(p.get("y0", 0.0))
            source = QgsCoordinateReferenceSystem(crs)
            if not source.isValid():
                source = self._require_model_crs()
            if self._coord_mode == COORD_LATLON:
                lat, lon = ("", "") if line_xy else self._coord_texts(x0, y0, source)
                self.pl_lat.setText(lat)
                self.pl_lon.setText(lon)
            else:
                x_text, y_text = self._coord_texts(x0, y0, source)
                self.pl_x0.setValue(float(x_text))
                self.pl_y0.setValue(float(y_text))
            self.pl_z0.setValue(float(p.get("z0", 0.0)))
            self.pl_strike.setValue(float(p.get("strike_deg", 0.0)))
            self.pl_dip.setValue(float(p.get("dip_deg", 30.0)))
        else:
            self.st_radio_curved.setChecked(True)
            interp = p.get("interpolation", "thin_plate")
            index = self.cv_method_combo.findData(interp)
            if index >= 0:
                self.cv_method_combo.setCurrentIndex(index)
            self.cv_alpha.setValue(float(p.get("alpha", ALPHA_DEFAULT)))
            self.cv_overlay.setChecked(bool(trial_data.get("alpha_overlay")))
            self.cv_sigma.setValue(float(p.get("rbf_sigma", SIGMA_DEFAULT)))
            self._fill_table(_table_rows(p), QgsCoordinateReferenceSystem(crs))

    def _summarise(self, trial_data):
        """One line describing a trial in the list."""
        p = trial_data["params"]
        if trial_data["mode"] == "planar":
            kind = "走向線" if p.get("line_xy") else "平面"
            text = f"{kind} {p['strike_deg']:.0f}/{p['dip_deg']:.0f}"
            if not p.get("line_xy"):
                text += " 1点"
        else:
            method = p.get("interpolation", "thin_plate")
            text = f"{method} {len(p.get('control_points') or [])}点"
            if method == "two_point_hermite":
                text += f" α={p.get('alpha', ALPHA_DEFAULT):.2f}"
            elif method == "hermite_rbf":
                text += f" σ={p.get('rbf_sigma', SIGMA_DEFAULT):.2f}"
        return text

    def _trial_group(self, name):
        for trials in trial_groups.list_trials(QgsProject.instance().layerTreeRoot()).values():
            for group in trials:
                if group.name() == name:
                    return group
        return None

    def sync_hypothesis_groups(self, active_group_name=None):
        """Rebuild the model/trial tree from the layer tree."""
        models = trial_groups.list_trials(QgsProject.instance().layerTreeRoot())
        groups = [group for trials in models.values() for group in trials]
        names = [group.name() for group in groups]

        active = active_group_name or self._active_trial
        if active not in names:
            visible = [group.name() for group in groups if group.isVisible()]
            active = visible[0] if visible else (names[-1] if names else None)

        tree = self.st_hyp_tree
        tree.blockSignals(True)
        tree.clear()
        for model, trials in models.items():
            parent = QTreeWidgetItem(tree, [f"{model} ({len(trials)})"])
            parent.setData(0, Qt.UserRole, ("model", model))
            parent.setExpanded(True)
            for group in trials:
                name = group.name()
                label = str(group.customProperty(LABEL_KEY, ""))
                summary = str(group.customProperty(trial_groups.SUMMARY_KEY, ""))
                item = QTreeWidgetItem(
                    parent, [name, f"{label}: {summary}" if label else summary]
                )
                item.setData(0, Qt.UserRole, ("trial", name))
                item.setCheckState(
                    2, Qt.Checked if trial_groups.is_pinned(group) else Qt.Unchecked
                )
                if name == active:
                    tree.setCurrentItem(item)
        tree.blockSignals(False)

        combo = self.st_model_name
        current = combo.currentText()
        for model in models:
            if combo.findText(model) < 0:
                combo.addItem(model)
        combo.setCurrentText(current)

        self._active_trial = active
        if active is not None:
            self.set_exclusive_hypothesis_visibility(active)

    def set_exclusive_hypothesis_visibility(self, active_group_name):
        """Show only the selected trial and hide all other trials."""
        root = QgsProject.instance().layerTreeRoot()
        for trials in trial_groups.list_trials(root).values():
            for group in trials:
                shown = group.name() == active_group_name
                group.setItemVisibilityChecked(shown)
                if shown and group.parent() is not None:
                    group.parent().setItemVisibilityChecked(True)

    def _on_hypothesis_selected(self, item, _previous=None):
        if item is None:
            return
        kind, name = item.data(0, Qt.UserRole)
        if kind == "trial":
            # Ctrl-clicking more trials only selects them for comparison.
            if QApplication.keyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
                return
            self._end_comparison()
            self._active_trial = name
            self.set_exclusive_hypothesis_visibility(name)

    def _on_hypothesis_pinned(self, item, column):
        kind, name = item.data(0, Qt.UserRole)
        group = self._trial_group(name) if kind == "trial" and column == 2 else None
        if group is not None:
            group.setCustomProperty(trial_groups.PINNED_KEY, item.checkState(2) == Qt.Checked)

    def _forget_trials(self, names):
        for name in names:
            self._trial_rasters.pop(name, None)

    def _prune_model(self, model_name):
        removed = trial_groups.prune(model_name, self.st_keep.value())
        if removed:
            self._forget_trials(removed)
            self.sync_hypothesis_groups()
            log_info(f"Removed old trials from the map: {', '.join(removed)}")
        return removed

    def _on_prune_hypotheses(self):
        removed = []
        for model in list(trial_groups.list_trials(QgsProject.instance().layerTreeRoot())):
            removed += self._prune_model(model)
        notify_user(
            self.iface,
            "GeolRouteMapper",
            f"古い試行を {len(removed)} 件外しました（JSON は残ります）。",
            level=Qgis.Info,
            duration=5,
        )

    def _on_delete_hypothesis(self):
        item = self.st_hyp_tree.currentItem()
        if item is None:
            return
        kind, name = item.data(0, Qt.UserRole)
        models = trial_groups.list_trials(QgsProject.instance().layerTreeRoot())
        if kind == "model":
            names = [group.name() for group in models.get(name, [])]
        else:
            names = [name]
        if not names:
            return
        answer = QMessageBox.question(
            self,
            "仮説の削除",
            f"{len(names)} 件の試行を地図から削除します（{names[0]} ほか）。JSON は残ります。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        for trial_name in names:
            group = self._trial_group(trial_name)
            if group is not None:
                trial_groups.remove_trial(group)
        self._forget_trials(names)
        self.sync_hypothesis_groups()

    def _on_set_aside_files(self):
        project = QgsProject.instance()

        def tell(message, level=Qgis.Info):
            notify_user(self.iface, "GeolRouteMapper", message, level=level)

        # The saved project must match what is on screen, or it could lose files.
        if not project.fileName() or project.isDirty():
            tell("先に QGIS プロジェクトを保存してください。", Qgis.Warning)
            return
        folder = outputs_dir(default_trials_dir())
        unused, total, freed = find_unused(folder)
        size = f"出力ファイルは合計 {total / 1e6:.1f} MB です。"
        if not unused:
            tell(size + "使っていないファイルはありません。")
            return
        names = "\n".join(os.path.basename(path) for path in unused[:10])
        answer = QMessageBox.question(
            self,
            "出力ファイルの退避",
            f"{size}\n使っていない {len(unused)} 件（{freed / 1e6:.1f} MB）を "
            f"_unused フォルダへ移します。削除はしません。\n\n{names}"
            + ("\nほか" if len(unused) > 10 else ""),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        target, failed = set_aside(unused, folder)
        tell(
            f"移動先: {target}" + (f"（{len(failed)} 件は使用中で移せません）" if failed else ""),
            Qgis.Warning if failed else Qgis.Success,
        )

    # ------------------------------------------------------------------
    # Tab 3: Mobile App Export (GeoJSON / FlatGeobuf & MBTiles)
    # ------------------------------------------------------------------
    def _build_export_tab(self):
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setSpacing(8)

        # Step 1 (Tab 3-A): Lithology draft (cut-and-cross-cut)
        lith_box = self._collapsible("1. 岩相図下書き（切断関係）", tab)
        lith_layout = QVBoxLayout(lith_box)

        self.lt_stack_table = QTableWidget(0, 4, lith_box)
        self.lt_stack_table.setMinimumHeight(120)
        self.lt_stack_table.setHorizontalHeaderLabels(["試行", "適用領域", "地層名", "塗色"])
        self.lt_stack_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lith_layout.addWidget(self.lt_stack_table)

        stack_btns = QHBoxLayout()
        add_trial_btn = QPushButton("試行を追加", lith_box)
        add_trial_btn.clicked.connect(self._on_add_trial_to_stack)
        up_btn = QPushButton("上へ", lith_box)
        up_btn.clicked.connect(lambda: self._move_stack_row(-1))
        down_btn = QPushButton("下へ", lith_box)
        down_btn.clicked.connect(lambda: self._move_stack_row(1))
        del_stack_btn = QPushButton("削除", lith_box)
        del_stack_btn.clicked.connect(self._remove_stack_row)
        for btn in (add_trial_btn, up_btn, down_btn, del_stack_btn):
            stack_btns.addWidget(btn)
        lith_layout.addLayout(stack_btns)

        base_row = QHBoxLayout()
        base_row.addWidget(QLabel("ベース地層:", lith_box))
        self.lt_base_unit = QLineEdit("Basement", lith_box)
        self.lt_base_color = QLineEdit("#D3D3D3", lith_box)
        self.lt_base_color.setMaximumWidth(90)
        base_row.addWidget(self.lt_base_unit, 1)
        base_row.addWidget(self.lt_base_color)
        lith_layout.addLayout(base_row)

        opt_row = QHBoxLayout()
        opt_row.addWidget(QLabel("最小面積 (m²):", lith_box))
        self.lt_min_area = QDoubleSpinBox(lith_box)
        self.lt_min_area.setRange(0.0, 1e6)
        self.lt_min_area.setValue(100.0)
        self.lt_min_area.setDecimals(1)
        opt_row.addWidget(self.lt_min_area)
        self.lt_smooth = QCheckBox("境界平滑化", lith_box)
        opt_row.addWidget(self.lt_smooth)
        lith_layout.addLayout(opt_row)

        out_chk_row = QHBoxLayout()
        self.lt_gen_lines = QCheckBox("切断済み境界線", lith_box)
        self.lt_gen_lines.setChecked(True)
        self.lt_gen_polys = QCheckBox("仮岩相ポリゴン", lith_box)
        self.lt_gen_polys.setChecked(True)
        out_chk_row.addWidget(self.lt_gen_lines)
        out_chk_row.addWidget(self.lt_gen_polys)
        lith_layout.addLayout(out_chk_row)

        self.lt_generate_btn = QPushButton("岩相分布図の下書きを生成", lith_box)
        _style_primary(self.lt_generate_btn)
        self.lt_generate_btn.clicked.connect(self._on_generate_lithology_draft)
        lith_layout.addWidget(self.lt_generate_btn)
        vbox.addWidget(lith_box)

        # Step 2: Vector batch export
        gj_box = QGroupBox("2. ベクタ出力", tab)
        gj_box.setToolTip("EPSG:4326、UTF-8、スタイル属性付きで出力します。")
        gj_layout = QVBoxLayout(gj_box)

        choose = QPushButton("出力するレイヤを選ぶ…", gj_box)
        choose.clicked.connect(self._choose_export_layers)
        gj_layout.addWidget(choose)

        fmt_row = QHBoxLayout()
        fmt_row.addWidget(QLabel("出力形式:", gj_box))
        self.ex_vector_format = QComboBox(gj_box)
        self.ex_vector_format.addItems(["GeoJSON", "FlatGeobuf"])
        fmt_row.addWidget(self.ex_vector_format)
        gj_layout.addLayout(fmt_row)

        dir_row = QHBoxLayout()
        self.ex_geojson_dir = QLineEdit(gj_box)
        self.ex_geojson_dir.setPlaceholderText("出力先フォルダを選択...")
        dir_btn = QPushButton("参照...", gj_box)
        dir_btn.clicked.connect(self._browse_geojson_dir)
        dir_row.addWidget(self.ex_geojson_dir)
        dir_row.addWidget(dir_btn)
        gj_layout.addLayout(dir_row)

        self.ex_geojson_btn = QPushButton("表示中のベクタレイヤを出力", gj_box)
        _style_primary(self.ex_geojson_btn)
        self.ex_geojson_btn.clicked.connect(self._on_export_vector)
        gj_layout.addWidget(self.ex_geojson_btn)
        gempy = QPushButton("入力中の露頭を GemPy 用 CSV に出力", gj_box)
        gempy.setToolTip("上の出力先フォルダに、位置と姿勢の 2 つの CSV を書き出します。")
        gempy.clicked.connect(self._on_export_gempy)
        gj_layout.addWidget(gempy)
        vbox.addWidget(gj_box)

        # Step 3: MBTiles offline package export
        mb_box = QGroupBox("3. MBTiles 出力", tab)
        mb_form = QFormLayout(mb_box)

        self.ex_range = self._make_range("出力する範囲", self.ex_mb_dem_combo, mb_box)
        self.ex_range.add_action(
            "ベースマップと同じ", lambda: self._use_basemap_extent(self.ex_range)
        )
        mb_form.addRow(self.ex_range)

        self.ex_z_min = QSpinBox(mb_box)
        self.ex_z_min.setRange(0, 22)
        self.ex_z_min.setValue(12)
        mb_form.addRow("最小ズーム (Z min):", self.ex_z_min)

        self.ex_z_max = QSpinBox(mb_box)
        self.ex_z_max.setRange(0, 22)
        self.ex_z_max.setValue(17)
        mb_form.addRow("最大ズーム (Z max):", self.ex_z_max)

        mb_file_row = QHBoxLayout()
        self.ex_mbtiles_path = QLineEdit(mb_box)
        self.ex_mbtiles_path.setPlaceholderText("出力 .mbtiles ファイルパス...")
        mb_btn = QPushButton("参照...", mb_box)
        mb_btn.clicked.connect(self._browse_mbtiles_path)
        mb_file_row.addWidget(self.ex_mbtiles_path)
        mb_file_row.addWidget(mb_btn)
        mb_form.addRow("出力先:", mb_file_row)

        self.ex_mbtiles_btn = QPushButton("表示中レイヤをMBTiles出力", mb_box)
        _style_primary(self.ex_mbtiles_btn)
        self.ex_mbtiles_btn.clicked.connect(self._on_export_mbtiles)
        mb_form.addRow(self.ex_mbtiles_btn)

        vbox.addWidget(mb_box)
        self.ex_credit_reminder = QLabel(
            "出典（OSM・国土地理院・DEM）と磁気偏角を明記してください。",
            tab,
        )
        self.ex_credit_reminder.setWordWrap(True)
        vbox.addWidget(self.ex_credit_reminder)
        vbox.addStretch(1)
        return tab

    def _browse_geojson_dir(self):
        d = QFileDialog.getExistingDirectory(
            self, "ベクタ出力先フォルダを選択", self._project_dir()
        )
        if d:
            self.ex_geojson_dir.setText(d)

    def _browse_mbtiles_path(self):
        p, _ = QFileDialog.getSaveFileName(
            self, "MBTiles保存先を指定", self._project_dir(), "MBTiles (*.mbtiles)"
        )
        if p:
            self.ex_mbtiles_path.setText(p)

    def _stratum_names(self, layers):
        """Model name for each layer that belongs to a trial group."""
        wanted = {layer.id() for layer in layers}
        names = {}
        models = trial_groups.list_trials(QgsProject.instance().layerTreeRoot())
        for model, groups in models.items():
            for group in groups:
                for node in group.findLayers():
                    if node.layerId() in wanted:
                        names[node.layerId()] = model or group.name()
        return names

    def _on_export_vector(self):
        out_dir = self.ex_geojson_dir.text().strip()
        if not out_dir:
            notify_user(self.iface, "GeolRouteMapper", "出力先フォルダを指定してください。")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            visible_vectors = self._export_layers()
            if not visible_vectors:
                notify_user(
                    self.iface, "GeolRouteMapper", "表示中のベクタレイヤがありません。"
                )
                return
            driver = self.ex_vector_format.currentText()
            paths = export_layers_to_vector(
                visible_vectors,
                out_dir,
                driver_name=driver,
                stratum_names=self._stratum_names(visible_vectors),
            )
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"{len(paths)} 件の {driver} を出力しました。",
                level=Qgis.Success,
                duration=5,
            )
        except Exception as exc:
            log_error("Vector export failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"ベクタ出力エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _on_export_mbtiles(self):
        out_path = self.ex_mbtiles_path.text().strip()
        if not out_path:
            notify_user(self.iface, "GeolRouteMapper", "MBTiles出力先を指定してください。")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            dem = self.ex_mb_dem_combo.currentLayer()
            if self.ex_range.extent is not None:
                extent, authid = self.ex_range.extent
                crs = QgsCoordinateReferenceSystem(authid)
            elif dem is not None:
                extent = dem.extent()
                crs = dem.crs()
            else:
                canvas = self.iface.mapCanvas()
                extent = canvas.extent()
                crs = canvas.mapSettings().destinationCrs()

            export_to_mbtiles(
                out_path,
                extent=extent,
                crs=crs,
                min_zoom=self.ex_z_min.value(),
                max_zoom=self.ex_z_max.value(),
            )
            root = QgsProject.instance().layerTreeRoot()
            write_mbtiles_attribution(
                out_path,
                credits_of([n.layer() for n in root.findLayers() if n.isVisible() and n.layer()]),
            )
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"MBTilesを出力しました: {out_path}",
                level=Qgis.Success,
                duration=5,
            )
        except Exception as exc:
            log_error("MBTiles export failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"MBTiles出力エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    # ------------------------------------------------------------------
    # Tab 3-A: Priority stack and lithology draft generation
    # ------------------------------------------------------------------
    def _append_stack_row(self, trial_name, side=SIDE_ABOVE, unit_name="", fill_color="#AECBFA"):
        row = self.lt_stack_table.rowCount()
        self.lt_stack_table.insertRow(row)
        self.lt_stack_table.setItem(row, 0, QTableWidgetItem(trial_name))
        side_combo = QComboBox(self.lt_stack_table)
        side_combo.addItem("面より上位 (ΔZ ≥ 0)", SIDE_ABOVE)
        side_combo.addItem("面より下位 (ΔZ < 0)", SIDE_BELOW)
        side_combo.setCurrentIndex(1 if side == SIDE_BELOW else 0)
        self.lt_stack_table.setCellWidget(row, 1, side_combo)
        self.lt_stack_table.setItem(row, 2, QTableWidgetItem(unit_name or trial_name))
        self.lt_stack_table.setItem(row, 3, QTableWidgetItem(fill_color))

    def _on_add_trial_to_stack(self):
        candidates = self._selected_trials() or list(self._trial_rasters.keys())
        if not candidates:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "追加できる試行がありません。先にタブ 2 で仮説を作図してください。",
                level=Qgis.Warning,
            )
            return
        palette = ("#AECBFA", "#FDD663", "#F28B82", "#81C995", "#D7AEFB")
        for trial_name in candidates:
            color = palette[self.lt_stack_table.rowCount() % len(palette)]
            self._append_stack_row(trial_name, SIDE_ABOVE, trial_name, color)
        self._save_lithology_stack()

    def _move_stack_row(self, delta):
        row = self.lt_stack_table.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < self.lt_stack_table.rowCount()):
            return
        data = self._lithology_stack_data()
        stack = data["stack"]
        stack[row], stack[target] = stack[target], stack[row]
        self._apply_lithology_stack({**data, "stack": stack})
        self.lt_stack_table.selectRow(target)
        self._save_lithology_stack()

    def _remove_stack_row(self):
        row = self.lt_stack_table.currentRow()
        if row >= 0:
            self.lt_stack_table.removeRow(row)
            self._save_lithology_stack()

    def _lithology_stack_data(self):
        stack = []
        for r in range(self.lt_stack_table.rowCount()):
            trial_item = self.lt_stack_table.item(r, 0)
            side_widget = self.lt_stack_table.cellWidget(r, 1)
            unit_item = self.lt_stack_table.item(r, 2)
            color_item = self.lt_stack_table.item(r, 3)
            trial_name = trial_item.text().strip() if trial_item else ""
            if not trial_name:
                continue
            stack.append(
                {
                    "priority": len(stack) + 1,
                    "trial_name": trial_name,
                    "side": side_widget.currentData() if side_widget else SIDE_ABOVE,
                    "unit_name": unit_item.text().strip() if unit_item else trial_name,
                    "fill_color": color_item.text().strip() if color_item else "#AECBFA",
                }
            )
        return {
            "schema_version": 1,
            "base_unit": {
                "unit_name": self.lt_base_unit.text().strip() or "Basement",
                "fill_color": self.lt_base_color.text().strip() or "#D3D3D3",
            },
            "stack": stack,
            "min_polygon_area_m2": self.lt_min_area.value(),
            "smooth": self.lt_smooth.isChecked(),
        }

    def _apply_lithology_stack(self, data):
        self.lt_stack_table.setRowCount(0)
        for entry in data.get("stack") or ():
            self._append_stack_row(
                entry.get("trial_name", ""),
                entry.get("side", SIDE_ABOVE),
                entry.get("unit_name", ""),
                entry.get("fill_color", "#AECBFA"),
            )
        base = data.get("base_unit") or {}
        self.lt_base_unit.setText(base.get("unit_name", "Basement"))
        self.lt_base_color.setText(base.get("fill_color", "#D3D3D3"))
        self.lt_min_area.setValue(float(data.get("min_polygon_area_m2", 100.0)))
        self.lt_smooth.setChecked(bool(data.get("smooth", False)))

    def _save_lithology_stack(self):
        path = lithology_stack_path(default_trials_dir())
        save_lithology_stack(path, self._lithology_stack_data())

    def _load_lithology_stack(self):
        path = lithology_stack_path(default_trials_dir())
        if os.path.exists(path):
            self._apply_lithology_stack(load_lithology_stack(path))

    def _on_generate_lithology_draft(self):
        data = self._lithology_stack_data()
        if not data["stack"]:
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "優先度スタックに 1 つ以上の試行を追加してください。",
                level=Qgis.Warning,
            )
            return
        self._save_lithology_stack()
        entries = []
        for item in data["stack"]:
            rec = self._trial_rasters.get(item["trial_name"])
            if rec is None:
                notify_user(
                    self.iface,
                    "GeolRouteMapper",
                    f"試行「{item['trial_name']}」のラスタが見つかりません。",
                    level=Qgis.Warning,
                )
                return
            entries.append({**item, "dem_path": rec["dem"], "stratum_path": rec["stratum"]})

        out_dir = os.path.join(outputs_dir(default_trials_dir()), "lithology")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            res = generate_lithology_draft(
                entries,
                base_unit=data["base_unit"],
                output_dir=out_dir,
                min_polygon_area_m2=data["min_polygon_area_m2"],
                smooth=data["smooth"],
                generate_polygons=self.lt_gen_polys.isChecked(),
                generate_boundaries=self.lt_gen_lines.isChecked(),
            )
            project = QgsProject.instance()
            root = project.layerTreeRoot()
            import time as _time

            grp = root.insertGroup(0, f"Lithology_Draft_{_time.strftime('%H%M%S')}")
            for key in ("boundaries_layer", "polygons_layer"):
                lyr = res.get(key)
                if lyr is not None and lyr.isValid():
                    project.addMapLayer(lyr, False)
                    grp.addLayer(lyr)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"岩相分布図の下書きを生成しました: {res.get('gpkg_path')}",
                level=Qgis.Success,
                duration=5,
            )
        except Exception as exc:
            log_error("Lithology draft generation failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"岩相分布図の下書き生成エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()
