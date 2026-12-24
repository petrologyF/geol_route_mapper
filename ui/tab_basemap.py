# -*- coding: utf-8 -*-
"""Tab 1: basemap generation."""

import os
from qgis.PyQt.QtCore import (
    QSettings,
    Qt,
)
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    Qgis,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsCheckableComboBox
from qgis.PyQt import sip
from ..core.basemap_generator import (
    LABEL_MAIN,
    LABEL_INDEX,
    LABEL_NONE,
    BasemapOptions,
    build_basemap,
)
from ..core.streams import STREAM_MIN_SLOPE, STREAM_THRESHOLD_HA
from ..core.roads import LOCAL_ROAD_FILE_FILTER
from ..core.dem import (
    add_below,
    FILL_DISTANCE_DEFAULT,
    FILL_DISTANCE_MAX,
    check_dem,
)
from ..core.persistence import outputs_dir, trials_dir
from ..core.trials import default_trials_dir
from ..core.utils import (
    log_error,
    notify_user,
)
from .common import _shrinkable


class BasemapTabMixin:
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
        self.bm_range = self._make_range("対象範囲", self.bm_dem_combo, src_box)
        src_form.addRow(self.bm_range)

        self.bm_extra_dems = QgsCheckableComboBox(src_box)
        self.bm_extra_dems.setDefaultText("なし（選んだ DEM だけ）")
        self.bm_extra_dems.setToolTip(
            "選んだ DEM につなげる DEM です（複数可）。1枚につなげてからベースマップを作ります。\n"
            "座標系と解像度は選んだ DEM にそろえ、重なる所は選んだ DEM を使います。"
        )
        _shrinkable(self.bm_extra_dems)
        src_form.addRow("つなげる DEM:", self.bm_extra_dems)
        self._refresh_extra_dems()
        QgsProject.instance().layersAdded.connect(self._refresh_extra_dems)
        QgsProject.instance().layersRemoved.connect(self._refresh_extra_dems)
        self.bm_dem_combo.layerChanged.connect(self._refresh_extra_dems)

        self.bm_fill_nodata = QCheckBox("DEM の空白（NoData）を補間して埋める", src_box)
        self.bm_fill_nodata.setToolTip(
            "欠損セルを周囲の標高で補間します。内陸の小さな欠損向けです。\n"
            "海岸線やデータ外縁の NoData も、最大検索距離の分だけ埋まります（海が陸の値になる）。\n"
            "再投影の前に実行します。"
        )
        src_form.addRow(self.bm_fill_nodata)
        self.bm_fill_distance = QSpinBox(src_box)
        self.bm_fill_distance.setRange(1, FILL_DISTANCE_MAX)
        self.bm_fill_distance.setValue(FILL_DISTANCE_DEFAULT)
        self.bm_fill_distance.setSuffix(" 画素")
        self.bm_fill_distance.setToolTip("欠損の縁からこの距離までを埋めます。それより広い欠損は残ります。")
        self.bm_fill_distance.setEnabled(False)
        self.bm_fill_nodata.toggled.connect(self.bm_fill_distance.setEnabled)
        src_form.addRow("最大検索距離:", self.bm_fill_distance)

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

        self.bm_index_interval = QDoubleSpinBox(param_box)
        self.bm_index_interval.setRange(5.0, 1000.0)
        self.bm_index_interval.setValue(50.0)
        self.bm_index_interval.setSuffix(" m")
        self.bm_index_interval.setToolTip("最も濃い等高線。標高ラベルも付きます。")
        param_form.addRow("計曲線間隔 (m):", self.bm_index_interval)

        self.bm_contour_interval = QDoubleSpinBox(param_box)
        self.bm_contour_interval.setRange(1.0, 500.0)
        self.bm_contour_interval.setValue(10.0)
        self.bm_contour_interval.setSuffix(" m")
        param_form.addRow("主曲線間隔 (m):", self.bm_contour_interval)

        self.bm_aux_enabled = QCheckBox("補助曲線（細曲線）を生成する", param_box)
        self.bm_aux_enabled.setChecked(True)
        self.bm_aux_enabled.setToolTip("主曲線の間に、薄く細い線を引きます。手書きの余白を残したいときは外します。")
        param_form.addRow(self.bm_aux_enabled)
        self.bm_aux_interval = QDoubleSpinBox(param_box)
        self.bm_aux_interval.setRange(0.5, 100.0)
        self.bm_aux_interval.setValue(1.0)
        self.bm_aux_interval.setSuffix(" m")
        self.bm_aux_enabled.toggled.connect(self.bm_aux_interval.setEnabled)
        param_form.addRow("補助曲線の間隔 (m):", self.bm_aux_interval)

        self.bm_label_mode = QComboBox(param_box)
        self.bm_label_mode.addItem("計曲線のみ", LABEL_INDEX)
        self.bm_label_mode.addItem("主曲線以上", LABEL_MAIN)
        self.bm_label_mode.addItem("なし", LABEL_NONE)
        self.bm_label_mode.setToolTip("等高線に標高の数字を一定間隔で表示します。")
        param_form.addRow("標高ラベル:", self.bm_label_mode)

        self.bm_extract_streams = QCheckBox("沢を抽出する", param_box)
        self.bm_extract_streams.setChecked(False)
        self.bm_extract_streams.setToolTip(
            "DEM の流れの集まり方から沢筋を引きます（GRASS は不要）。1 m DEM の広い範囲では数十秒かかることがあります。"
        )
        param_form.addRow(self.bm_extract_streams)
        self.bm_stream_threshold = QDoubleSpinBox(param_box)
        self.bm_stream_threshold.setRange(0.1, 10000.0)
        self.bm_stream_threshold.setDecimals(1)
        self.bm_stream_threshold.setSingleStep(1.0)
        self.bm_stream_threshold.setValue(STREAM_THRESHOLD_HA)
        self.bm_stream_threshold.setSuffix(" ha")
        self.bm_stream_threshold.setToolTip(
            "この集水面積（1 ha = 10,000 m²）以上の谷を沢として抽出します。小さくすると細かい沢まで出ます。"
        )
        param_form.addRow("集水面積閾値 (沢):", self.bm_stream_threshold)
        self.bm_stream_min_slope = QDoubleSpinBox(param_box)
        self.bm_stream_min_slope.setRange(0.0, 30.0)
        self.bm_stream_min_slope.setDecimals(1)
        self.bm_stream_min_slope.setSingleStep(0.5)
        self.bm_stream_min_slope.setValue(STREAM_MIN_SLOPE)
        self.bm_stream_min_slope.setSuffix(" °")
        self.bm_stream_min_slope.setToolTip(
            "この傾斜より緩い場所（平野部）の沢筋を除外します。0 で無効。\n"
            "平野に沢が出る場合は上げ、山の沢が途切れる場合は下げます。"
        )
        param_form.addRow("平地除外の傾斜閾値 (沢):", self.bm_stream_min_slope)
        for widget in (self.bm_stream_threshold, self.bm_stream_min_slope):
            widget.setEnabled(False)
            self.bm_extract_streams.toggled.connect(widget.setEnabled)

        vbox.addWidget(param_box)

        vbox.addStretch(1)

        return tab

    def _refresh_extra_dems(self, *_):
        """Offer every DEM but the chosen one; keep what was checked."""
        combo = getattr(self, "bm_extra_dems", None)
        if combo is None or sip.isdeleted(combo):
            return
        checked = set(combo.checkedItemsData())
        main = self.bm_dem_combo.currentLayer()
        combo.blockSignals(True)
        combo.clear()
        for layer in QgsProject.instance().mapLayers().values():
            if self._is_dem(layer) and (main is None or layer.id() != main.id()):
                combo.addItemWithCheckState(
                    layer.name(),
                    Qt.Checked if layer.id() in checked else Qt.Unchecked,
                    layer.id(),
                )
        combo.blockSignals(False)

    def _extra_dems(self):
        """The checked DEM layers to join (layers removed since are skipped)."""
        project = QgsProject.instance()
        layers = (project.mapLayer(i) for i in self.bm_extra_dems.checkedItemsData())
        return [layer for layer in layers if layer is not None]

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

    def _dem_usable(self, dem):
        """False (after telling the user what to do) when the DEM is broken or missing."""
        try:
            check_dem(dem)
        except ValueError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
            return False
        return True

    def _notify_missing_dem(self):
        """Tell the user to pick a DEM (how to get one is in the README)."""
        notify_user(self.iface, "GeolRouteMapper", "DEMレイヤを選択してください。", level=Qgis.Warning)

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

    def _unsaved_note(self):
        if QgsProject.instance().fileName():
            return ""
        return "（プロジェクト未保存のため、結果はプラグインの保存フォルダに置きました）"

    def _project_dir(self):
        """Start folder for export dialogs."""
        return os.path.dirname(QgsProject.instance().fileName())

    def _basemap_options(self):
        """The panel's values: the button and the API build from the same ones."""
        return BasemapOptions(
            index_interval=self.bm_index_interval.value(),
            contour_interval=self.bm_contour_interval.value(),
            aux_interval=self.bm_aux_interval.value(),
            aux_enabled=self.bm_aux_enabled.isChecked(),
            label_mode=self.bm_label_mode.currentData(),
            fetch_roads=self.bm_fetch_roads.isChecked(),
            prefer_gsi=self.bm_road_source.currentData() == "gsi",
            streams=self.bm_extract_streams.isChecked(),
            stream_threshold=self.bm_stream_threshold.value(),
            stream_min_slope=self.bm_stream_min_slope.value(),
        )

    def _add_basemap_dems(self, run):
        """Add the joined and filled DEMs of a basemap run to the project, hidden."""
        if run.mosaic_dem is not None:
            add_below(QgsProject.instance(), run.mosaic_dem, run.dem, visible=False)
        if run.filled_dem is not None:
            add_below(QgsProject.instance(), run.filled_dem, run.dem, visible=False)
            self.bm_dem_combo.setLayer(run.filled_dem)

    def _on_generate_basemap(self):
        dem = self.bm_dem_combo.currentLayer()
        if dem is None:
            self._notify_missing_dem()
            return
        if not self._dem_usable(dem):
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            options = self._basemap_options()
            run = build_basemap(
                dem,
                options,
                fill_distance=self.bm_fill_distance.value() if self.bm_fill_nodata.isChecked() else None,
                extent=self.bm_range.extent,
                road_picker=self._pick_local_road_file,
                iface=self.iface,
                folder=outputs_dir(default_trials_dir()),
                extra_dems=self._extra_dems(),
            )
            result = run.result
            self._add_basemap_dems(run)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                "ベースマップを生成しました。"
                + ("（道路なし）" if result.roads_missing else "")
                + ("（沢なし: 集水面積閾値か傾斜閾値を下げてください）" if result.streams_missing else "")
                + f"（{result.timing}）"
                + self._unsaved_note(),
                level=Qgis.Success,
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
