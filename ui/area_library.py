# -*- coding: utf-8 -*-
"""Named survey areas above the tabs: register on the map, choose, delete.

Choosing an area sets every range of the tabs (``_selectors()``) to it. With
「指定なし」 the ranges are left as they are.
"""

import os

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QMessageBox,
    QPushButton,
)

from ..core import map_layers
from ..core.areas import area_layer, areas_from_layer, list_areas, remove_area, save_area
from ..core.persistence import layer_names_in, outputs_dir, safe_stem, write_layers
from ..core.trials import default_trials_dir
from ..core.utils import LOG_TAG, notify_user

NO_AREA = "指定なし"
SHAPES = ("矩形", "多角形")
SCOPES = ("このプロジェクト", "すべてのプロジェクトで共有")
# The chosen area's outline in the "Target range" guide layer (never printed or exported).
AREA_FRAME_KEY = "survey_area"
IMPORT_SOURCES = ("ファイル", "地図のレイヤ")
CONFLICT_CHOICES = ("名前を変えて取り込む", "上書きする", "取り込まない")


def area_label(name, shared):
    return f"{name}（共有）" if shared else name


class _NewAreaTarget:
    """Takes the place of a range selector while a new area is drawn on the map."""

    def __init__(self, dock):
        self.dock = dock

    def set_extent(self, extent, polygon=None):
        self.dock._finish_rect_pick()
        self.dock._complete_area_registration(extent, None)

    def set_polygon(self, geometry, authid):
        self.dock._finish_rect_pick()
        rect = QgsRectangle(geometry.boundingBox())
        self.dock._complete_area_registration((rect, authid), QgsGeometry(geometry))


class AreaLibraryMixin:
    """Methods mixed into the dock widget."""

    def _build_area_row(self, parent):
        row = QHBoxLayout()
        self.area_combo = QComboBox(parent)
        self.area_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.area_combo.setMinimumContentsLength(12)
        self.area_combo.setToolTip(
            "選んだ調査範囲を、ベースマップと出力の範囲に使います。\n"
            "「指定なし」では、各タブの範囲はそのままです。"
        )
        self.area_combo.activated.connect(self._apply_area)
        add = QPushButton("登録", parent)
        add.setToolTip("地図上で矩形か多角形を描き、名前を付けて調査範囲に登録します。")
        add.clicked.connect(self._on_add_area)
        remove = QPushButton("削除", parent)
        remove.setToolTip("選んでいる調査範囲を一覧から削除します。")
        remove.clicked.connect(self._on_remove_area)
        row.addWidget(self.area_combo, 1)
        row.addWidget(add)
        row.addWidget(remove)
        export = QPushButton("出力", parent)
        export.setToolTip("選んでいる調査範囲をポリゴンとして GeoPackage に保存し、地図に追加します。")
        export.clicked.connect(self._on_export_area)
        row.addWidget(export)
        load = QPushButton("取り込み", parent)
        load.setToolTip(
            "ファイルか地図のレイヤのポリゴンを、調査範囲として登録します（1つのポリゴンが1つの範囲）。"
        )
        load.clicked.connect(self._on_import_area)
        row.addWidget(load)
        self._reload_areas()
        return row

    def _reload_areas(self, select=None):
        """Fill the list again; keep ``select`` (a label) or else the current one."""
        combo = self.area_combo
        keep = combo.currentText() if select is None else select
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(NO_AREA, None)
        for name, shared, extent, authid, polygon_wkt in list_areas():
            combo.addItem(area_label(name, shared), (name, shared, extent, authid, polygon_wkt))
        combo.setCurrentIndex(max(0, combo.findText(keep)))
        combo.blockSignals(False)
        self._show_area_outline()

    def _survey_area(self):
        """The chosen area as ``(extent, polygon)`` for ``RangeSelector.set_extent``, or None."""
        data = self.area_combo.currentData()
        if data is None:
            return None
        _, _, corners, authid, polygon_wkt = data
        polygon = None
        if polygon_wkt:
            geometry = QgsGeometry.fromWkt(polygon_wkt)
            if not geometry.isNull() and not geometry.isEmpty():
                polygon = (polygon_wkt, authid)
        return (QgsRectangle(*corners), authid), polygon

    def _show_area_outline(self, zoom=False):
        """Outline the chosen area on the map (none for 「指定なし」); ``zoom`` shows all of it."""
        area = self._survey_area()
        if area is None:
            map_layers.sync_range(AREA_FRAME_KEY, "", None, None)
            return
        (rect, authid), polygon = area
        geometry = QgsGeometry.fromWkt(polygon[0]) if polygon else QgsGeometry.fromRect(rect)
        title = f"調査範囲: {self.area_combo.currentText()}"
        map_layers.sync_range(AREA_FRAME_KEY, title, geometry, authid)
        if zoom:
            self._zoom_to_area(rect, authid)

    def _zoom_to_area(self, rect, authid):
        canvas = self.iface.mapCanvas()
        target = canvas.mapSettings().destinationCrs()
        source = QgsCoordinateReferenceSystem(authid)
        if not isinstance(target, QgsCoordinateReferenceSystem) or not source.isValid():
            return
        if target.isValid() and target != source:
            rect = QgsCoordinateTransform(source, target, QgsProject.instance()).transformBoundingBox(rect)
        canvas.setExtent(rect.buffered(max(rect.width(), rect.height()) * 0.05))
        canvas.refresh()

    def _area_basemap_label(self):
        """The chosen area's name for its own basemap group, or "" (one ``Basemap``)."""
        data = self.area_combo.currentData()
        if data is None or self.bm_range.extent is None:
            return ""
        return data[0]

    def _apply_area(self, *_):
        area = self._survey_area()
        if area is None:  # 「指定なし」: the ranges stay as they are
            self._show_area_outline()
            return
        self._finish_rect_pick()
        for selector in self._selectors():
            selector.set_extent(*area)
        self._show_area_outline(zoom=True)

    def _add_area_buttons(self):
        """A 「調査範囲」 button on every range: it takes the area chosen above the tabs."""
        # The basemap is made for a survey area, so its range needs no polygon of its own.
        self.bm_range.replace_button("多角形で指定", "調査範囲", lambda: self._use_area_in(self.bm_range))
        for selector in self._selectors():
            if selector is not self.bm_range:
                selector.add_action("調査範囲", lambda s=selector: self._use_area_in(s))

    def _use_area_in(self, selector):
        """Put the chosen survey area into ``selector`` only."""
        area = self._survey_area()
        if area is None:
            notify_user(
                self.iface,
                LOG_TAG,
                "上の「調査範囲」で範囲を選んでから押してください。",
                level=Qgis.Warning,
                duration=5,
            )
            return
        selector.set_extent(*area)
        self._show_area_outline()

    def _select_area(self, label, apply=True):
        """Choose the area shown as ``label``; unknown labels are ignored."""
        index = self.area_combo.findText(label)
        if index < 0:
            return
        self.area_combo.setCurrentIndex(index)
        if apply:
            self._apply_area()
        else:
            self._show_area_outline()

    def add_area(self, name, extent, shared, polygon=None):
        """Register ``extent`` ``(QgsRectangle, authid)`` as ``name`` and choose it.

        ``polygon`` (a QgsGeometry in the same CRS) keeps a drawn outline; the
        rectangle is then its bounding box.
        """
        rect, authid = extent
        if polygon is not None:
            rect = polygon.boundingBox()
        corners = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
        save_area(name, corners, authid, shared, polygon.asWkt() if polygon else None)
        self._reload_areas()
        self._select_area(area_label(name, shared))

    def _on_add_area(self):
        shape, accepted = QInputDialog.getItem(
            self, "調査範囲の登録", "地図上で描く形:", SHAPES, 0, False
        )
        if not accepted:
            return
        target = _NewAreaTarget(self)
        if shape == SHAPES[1]:
            self._start_polygon_pick(target)
        else:
            self._start_rect_pick(target)

    def _complete_area_registration(self, extent, polygon):
        name, accepted = QInputDialog.getText(self, "調査範囲の登録", "名前:")
        name = name.strip()
        if not (accepted and name):
            return
        scope, accepted = QInputDialog.getItem(
            self, "調査範囲の登録", "保存先:", SCOPES, 0, False
        )
        if accepted:
            self.add_area(name, extent, scope == SCOPES[1], polygon=polygon)

    def _on_remove_area(self):
        data = self.area_combo.currentData()
        if data is None:
            return
        answer = QMessageBox.question(
            self,
            "調査範囲の削除",
            f"「{self.area_combo.currentText()}」を一覧から削除します。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            remove_area(data[0], data[1])
            self._reload_areas(select=NO_AREA)

    def _on_export_area(self):
        """Save the chosen area as a polygon GeoPackage and add it to the map."""
        data = self.area_combo.currentData()
        if data is None:
            notify_user(self.iface, LOG_TAG, "出力する調査範囲を一覧から選んでください。")
            return
        name, _, extent, authid, polygon_wkt = data
        stem = safe_stem(name) if name.strip(" .") else "survey_area"
        default = os.path.join(outputs_dir(default_trials_dir()), f"{stem}.gpkg")
        path, _ = QFileDialog.getSaveFileName(
            self, "調査範囲の出力", default, "GeoPackage (*.gpkg)"
        )
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"
        try:
            saved = write_layers([area_layer(name, extent, authid, polygon_wkt)], path)
        except RuntimeError as exc:
            notify_user(self.iface, LOG_TAG, str(exc), level=Qgis.Critical)
            return
        for layer in saved:
            QgsProject.instance().addMapLayer(layer)
        notify_user(
            self.iface, LOG_TAG, f"調査範囲「{name}」を保存しました: {path}", level=Qgis.Success
        )

    def _on_import_area(self):
        """Register the polygons of a file or a map layer as survey areas."""
        source, accepted = QInputDialog.getItem(
            self, "調査範囲の取り込み", "取り込み元:", IMPORT_SOURCES, 0, False
        )
        if not accepted:
            return
        if source == IMPORT_SOURCES[0]:
            layer = self._pick_import_file()
        else:
            layer = self._pick_import_layer()
        if layer is not None:
            self._import_areas(layer)

    def _pick_import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "調査範囲の取り込み",
            outputs_dir(default_trials_dir()),
            "ベクタ (*.gpkg *.shp *.geojson *.json *.kml);;すべて (*.*)",
        )
        if not path:
            return None
        stem = os.path.splitext(os.path.basename(path))[0]
        source = path
        names = layer_names_in(path) if path.lower().endswith(".gpkg") else []
        if len(names) > 1:
            name, accepted = QInputDialog.getItem(
                self, "調査範囲の取り込み", "取り込むレイヤ:", names, 0, False
            )
            if not accepted:
                return None
            source, stem = f"{path}|layername={name}", name
        elif names:
            stem = names[0]
        layer = QgsVectorLayer(source, stem, "ogr")
        if not layer.isValid():
            notify_user(self.iface, LOG_TAG, f"ファイルを読み込めません: {path}")
            return None
        return layer

    def _pick_import_layer(self):
        layers = [
            layer
            for layer in QgsProject.instance().mapLayers().values()
            if isinstance(layer, QgsVectorLayer)
            and layer.geometryType() == QgsWkbTypes.PolygonGeometry
            and not map_layers.is_guide(layer)  # the "Target range" outlines
        ]
        if not layers:
            notify_user(self.iface, LOG_TAG, "地図にポリゴンのレイヤがありません。")
            return None
        labels = []
        for layer in layers:
            label, number = layer.name(), 1
            while label in labels:
                number += 1
                label = f"{layer.name()} ({number})"
            labels.append(label)
        label, accepted = QInputDialog.getItem(
            self, "調査範囲の取り込み", "取り込むレイヤ:", labels, 0, False
        )
        return layers[labels.index(label)] if accepted else None

    def _import_areas(self, layer):
        """Save every polygon of ``layer`` as an area; returns the labels added.

        A name already used asks each time: rename (``_2``...), overwrite or skip.
        """
        try:
            found = areas_from_layer(layer)
        except RuntimeError as exc:
            notify_user(self.iface, LOG_TAG, str(exc))
            return []
        scope, accepted = QInputDialog.getItem(
            self, "調査範囲の取り込み", f"{len(found)} 件の保存先:", SCOPES, 0, False
        )
        if not accepted:
            return []
        shared = scope == SCOPES[1]
        taken = {entry[0] for entry in list_areas() if entry[1] == shared}
        added = []
        for name, extent, authid, wkt in found:
            if name in taken:
                choice, accepted = QInputDialog.getItem(
                    self,
                    "調査範囲の取り込み",
                    f"「{name}」はもう登録されています。",
                    CONFLICT_CHOICES,
                    0,
                    False,
                )
                if not accepted or choice == CONFLICT_CHOICES[2]:
                    continue
                if choice == CONFLICT_CHOICES[0]:
                    base, number = name, 2
                    while f"{base}_{number}" in taken:
                        number += 1
                    name = f"{base}_{number}"
            save_area(name, extent, authid, shared, wkt)
            taken.add(name)
            added.append(area_label(name, shared))
        self._reload_areas()
        if not added:
            notify_user(self.iface, LOG_TAG, "取り込んだ調査範囲はありません。", level=Qgis.Info)
            return added
        self._select_area(added[-1])
        notify_user(
            self.iface,
            LOG_TAG,
            f"{len(added)} 件の調査範囲を取り込みました: {'、'.join(added)}",
            level=Qgis.Success,
        )
        return added
