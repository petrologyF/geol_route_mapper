# -*- coding: utf-8 -*-
"""「データから読込」: one folded box that reads outcrops from a point layer, a file or GeoTrail."""

import os
import shutil
import tempfile

from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsMapLayerProxyModel, QgsProject
from qgis.gui import QgsMapLayerComboBox, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QWidget,
)

from ..core.attitude import CONVENTION_JAPANESE, CONVENTION_RHR, CONVENTION_SIGNED
from ..core.boundary_rows import KIND_TEXT
from .outcrop_table import COL_DIP, COL_KIND, COL_LABEL, COL_STRIKE, COL_X, COL_Y, COL_Z
from ..core.geotrail_import import (
    check_schema,
    import_geotrail_package,
    read_geotrail_outcrops,
)
from ..core.outcrop_import import PointFile, guess_fields, read_outcrops, sample_dem, shift_to_table_basis, sniff_point_file
from ..core.persistence import outputs_dir
from ..core.utils import ensure_projected_dem, log_error, log_info, notify_user
from .theme import icon_button
from .common import _CurrentPageStack, _shrinkable
from .import_dialog import ImportDialog

TITLE = "GeolRouteMapper"
SOURCE_LAYER, SOURCE_FILE, SOURCE_GEOTRAIL = "layer", "file", "geotrail"
FILE_FILTER = "点データ (*.csv *.txt *.tsv *.gpkg *.geojson *.json *.shp);;All Files (*)"


class DataImportMixin:
    """Methods of the dock that read outcrops into the Tab 2 table."""

    # -- the box ------------------------------------------------------------
    def _build_import_box(self, parent):
        box = self.im_panel = QWidget(parent)  # opened by the "データから読込" button
        box.setVisible(False)
        form = QFormLayout(box)
        form.setContentsMargins(0, 0, 0, 0)
        self.im_source = QComboBox(box)
        self.im_source.addItem("点レイヤ", SOURCE_LAYER)
        self.im_source.addItem("ファイル", SOURCE_FILE)
        self.im_source.addItem("GeoTrail ZIP", SOURCE_GEOTRAIL)
        _shrinkable(self.im_source)
        form.addRow("読込元:", self.im_source)
        self.im_pages = _CurrentPageStack(box)
        self.im_pages.addWidget(self._layer_page(box))
        self.im_pages.addWidget(self._file_page(box))
        self.im_pages.addWidget(self._geotrail_page(box))
        form.addRow(self.im_pages)
        self.im_convention = QComboBox(box)
        self.im_convention.addItem("RHR (走向 0–360, 傾斜 0–90)", CONVENTION_RHR)
        self.im_convention.addItem("傾斜が符号付き (右側が正)", CONVENTION_SIGNED)
        self.im_convention.addItem("日本式 (N30E / 50W)", CONVENTION_JAPANESE)
        _shrinkable(self.im_convention)
        self.im_convention_label = form.labelForField(self.im_convention)
        form.addRow("表記:", self.im_convention)
        button = QPushButton("読み込む", box)
        button.clicked.connect(self._on_import_data)
        form.addRow(button)
        self.im_source.currentIndexChanged.connect(self._on_import_source_changed)
        self._on_import_source_changed()
        return box

    def _layer_page(self, parent):
        page = QWidget(parent)
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        self.im_layer = QgsMapLayerComboBox(page)
        self.im_layer.setFilters(QgsMapLayerProxyModel.PointLayer)
        self.im_layer.setToolTip("選択した地物があれば、それだけを読みます。なければ全点です。")
        form.addRow("点レイヤ:", self.im_layer)
        return page

    def _file_page(self, parent):
        page = QWidget(parent)
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        self.im_path = QLineEdit(page)
        self.im_path.setPlaceholderText("CSV / GPKG / GeoJSON / SHP")
        browse = icon_button(QPushButton(page), "folder", "選択…")
        browse.clicked.connect(self._browse_point_file)
        row = QHBoxLayout()
        row.addWidget(self.im_path, 1)
        row.addWidget(browse)
        form.addRow("ファイル:", row)
        self.im_crs = QgsProjectionSelectionWidget(page)
        self.im_crs.setToolTip("CSV の X・Y の座標系。既定は DEM の座標系です（GPKG などは自身の座標系を使います）。")
        form.addRow("座標系:", self.im_crs)
        return page

    def _geotrail_page(self, parent):
        page = QWidget(parent)
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        self.im_zip = QLineEdit(page)
        self.im_zip.setPlaceholderText("GeoTrail のエクスポート ZIP")
        browse = icon_button(QPushButton(page), "folder", "選択…")
        browse.clicked.connect(self._browse_geotrail)
        row = QHBoxLayout()
        row.addWidget(self.im_zip, 1)
        row.addWidget(browse)
        form.addRow("ZIP:", row)
        self.im_add_group = QCheckBox("レイヤも追加", page)
        form.addRow(self.im_add_group)
        return page

    def _on_import_source_changed(self, *_):
        source = self.im_source.currentData()
        self.im_pages.setCurrentIndex(self.im_source.currentIndex())
        for widget in (self.im_convention, self.im_convention_label):
            if widget is not None:
                widget.setVisible(source != SOURCE_GEOTRAIL)
        if source == SOURCE_FILE and not self.im_crs.crs().isValid():
            self._default_file_crs()
        self.im_pages.updateGeometry()

    def _default_file_crs(self):
        crs = self._model_crs()
        if crs is not None:
            self.im_crs.setCrs(crs)

    def _browse_point_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "点ファイルを選択", self._trials_dir(), FILE_FILTER)
        if not path:
            return
        self.im_path.setText(path)
        if not self.im_crs.crs().isValid():  # keep a CRS the person already chose
            self._default_file_crs()
        self._check_file_crs(path)

    def _check_file_crs(self, path):
        """lat/lon columns with a projected CRS would read degrees as metres: switch or warn."""
        try:
            guessed = sniff_point_file(path)
        except (OSError, ValueError):
            return  # the real read reports it
        if not (guessed and guessed[2]):
            return
        current = self.im_crs.crs()
        if current.isGeographic():
            return
        if current == self._model_crs():  # still the default: the person has not chosen it
            self.im_crs.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
            notify_user(self.iface, TITLE, "緯度・経度の列なので、点ファイルの座標系を EPSG:4326 にしました。違うときは変えてください。")
        else:
            notify_user(
                self.iface, TITLE,
                f"緯度・経度の列ですが、座標系は {current.authid()}（投影）です。度がメートルとして読まれます。",
                level=Qgis.Warning,
            )

    def _browse_geotrail(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "GeoTrail エクスポート ZIP を選択", self._trials_dir(), "GeoTrail ZIP (*.zip);;All Files (*)"
        )
        if path:
            self.im_zip.setText(path)

    # -- reading ------------------------------------------------------------
    def _on_import_data(self):
        if self.st_dem_combo.currentLayer() is None:
            self._notify_missing_dem()
            return
        source = self.im_source.currentData()
        try:
            if source == SOURCE_LAYER:
                self._import_layer_source()
            elif source == SOURCE_FILE:
                self._import_file_source()
            else:
                self._import_geotrail_source()
        except Exception as exc:
            log_error("Outcrop import failed", exc)
            notify_user(self.iface, TITLE, f"読込エラー: {exc}", level=Qgis.Critical)

    def _import_layer_source(self):
        layer = self.im_layer.currentLayer()
        features = [] if layer is None else list(layer.selectedFeatures()) or list(layer.getFeatures())
        if not features:
            notify_user(self.iface, TITLE, "点のある点レイヤを選んでください。", level=Qgis.Warning)
            return
        self._read_and_fill(layer, features)

    def _import_file_source(self):
        path = self.im_path.text().strip()
        if not path:
            notify_user(self.iface, TITLE, "点ファイルを選んでください。", level=Qgis.Warning)
            return
        with PointFile(path, self.im_crs.crs().authid()) as source:
            layer = source.layer
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                features = list(layer.getFeatures())
            finally:
                QApplication.restoreOverrideCursor()  # the dialogs below need the normal cursor
            if not features:
                notify_user(self.iface, TITLE, "ファイルに点がありません。", level=Qgis.Warning)
                return
            self._read_and_fill(layer, features)

    def _read_and_fill(self, layer, features):
        """Confirm the columns, then put the outcrops into the table."""
        dem = self.st_dem_combo.currentLayer()
        target = ensure_projected_dem(dem, iface=self.iface).crs()
        names = [f.name() for f in layer.fields()]
        convention = self.im_convention.currentData()

        def evaluate(fields):
            return read_outcrops(
                layer, features, target, fields, convention,
                elevation_of=lambda x, y: sample_dem(dem, x, y, target),
            )

        dialog = ImportDialog(self, names, guess_fields(names), evaluate)
        if dialog.exec_() != dialog.Accepted:
            return
        self._import_fields = dialog.fields
        self._put_outcrops(dialog.outcrops, target, dialog.skipped)

    def _import_geotrail_source(self):
        path = self.im_zip.text().strip()
        if not path:
            notify_user(self.iface, TITLE, "GeoTrail の ZIP を選んでください。", level=Qgis.Warning)
            return
        add_group = self.im_add_group.isChecked()
        scratch = None if add_group else QgsProject()  # layers read here stay out of the project
        folder = None if add_group else tempfile.mkdtemp(prefix="geol_gt_")
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                result = import_geotrail_package(
                    path, project=scratch, extract_dir=self._geotrail_dir(path) if add_group else folder
                )
            finally:
                QApplication.restoreOverrideCursor()
            layer = result["structures_layer"]
            if layer is None:
                raise ValueError("GeoTrail のパッケージに structures レイヤがありません。")
            self._read_geotrail(layer)
        finally:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)

    def _geotrail_dir(self, zip_path):
        """Where an added package is unpacked: in ``<project>_geol/`` when the project is saved."""
        stem = os.path.splitext(os.path.basename(zip_path))[0] or "geotrail"
        if QgsProject.instance().fileName():
            return os.path.join(outputs_dir(""), "geotrail_imports", stem)  # <project>_geol/
        return tempfile.mkdtemp(prefix=f"{stem}_")

    def _read_geotrail(self, layer):
        """Read a GeoTrail structures layer by the exchange rules (true north strikes)."""
        features = list(layer.getFeatures())
        names = [f.name() for f in layer.fields()]
        versions = [f["schema_version"] for f in features] if "schema_version" in names else []
        error, warnings = check_schema(names, versions)
        if error:
            notify_user(self.iface, TITLE, error, level=Qgis.Critical)
            return
        if warnings and QMessageBox.question(self, "GeoTrail の取り込み", "\n".join(warnings) + "\n\n続けて読み込みますか？") != QMessageBox.Yes:
            return
        dem = self.st_dem_combo.currentLayer()
        target = ensure_projected_dem(dem, iface=self.iface).crs()
        outcrops, skipped, overturned = read_geotrail_outcrops(
            layer, features, target, lambda x, y: sample_dem(dem, x, y, target)
        )
        if not outcrops:
            notify_user(self.iface, TITLE, f"読み込める露頭がありません: {skipped[0] if skipped else ''}", level=Qgis.Warning)
            return
        self._import_fields = {"strike": "rhr_strike", "dip": "dip"}
        if not self._confirm_declination_shift():
            return
        note = self._geotrail_declination_note()
        outcrops = shift_to_table_basis(outcrops, self.st_declination.value())
        if overturned:
            note += f" 逆転層を {overturned} 点含みます。"
        self._put_outcrops(outcrops, target, skipped, note)

    def _confirm_declination_shift(self):
        """GeoTrail is true north; with a declination set the strikes are shifted, so say so first."""
        west = self.st_declination.value()
        if not west:
            return True
        answer = QMessageBox.question(
            self, "GeoTrail の走向（真北）",
            f"GeoTrail の走向は真北基準です。いま磁気偏角（西 {west:g}°）が入っているため、"
            f"走向に +{west:g}° を足して表に入れます（計算時に補正され、真北に戻ります）。\n"
            "取り込んだあとに磁気偏角を変えると、この行だけ向きがずれます。続けますか？",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Yes,
        )
        return answer == QMessageBox.Yes

    def _geotrail_declination_note(self):
        west = self.st_declination.value()
        if not west:
            return "GeoTrail の走向は真北基準です（磁気偏角 0°）。"
        return (
            f"GeoTrail は真北基準です。磁気偏角（西 {west:g}°）が設定されているため、"
            f"走向に +{west:g}° を足し、測定値の基準で入れました（計算時に補正され真北に戻ります）。"
        )

    # -- into the table ---------------------------------------------------
    def _put_outcrops(self, outcrops, crs, skipped, note=""):
        """Replace or extend the table (asked when it has rows) and report the result."""
        replace = True
        if self._data_row_count() > 0:
            replace = self._ask_replace("露頭テーブルに入力済みの行があります。読み込む露頭を、どうしますか？")
            if replace is None:
                return
        if replace:
            self._fill_table(outcrops, crs)
        else:
            for row in outcrops:
                first, second = self._coord_texts(row[0], row[1], crs)
                strike, dip = row[3], row[4]
                self._append_row({
                    COL_X: first, COL_Y: second, COL_Z: f"{row[2]:.2f}",
                    COL_STRIKE: "" if strike is None else f"{strike:g}",
                    COL_DIP: "" if dip is None else f"{dip:g}",
                    COL_KIND: KIND_TEXT.get(row[5], "") if len(row) > 5 else "",
                    COL_LABEL: str(row[6]) if len(row) > 6 else "",
                })
        self._refresh_reference()
        message = f"{len(outcrops)} 点を読み込みました。" + (f" {len(skipped)} 点を除外（{skipped[0]}）。" if skipped else "")
        for reason in skipped:
            log_info(f"Skipped outcrop: {reason}")
        notify_user(self.iface, TITLE, f"{message} {note}".strip(), level=Qgis.Warning if skipped or note else Qgis.Success, duration=10 if note else 5)
