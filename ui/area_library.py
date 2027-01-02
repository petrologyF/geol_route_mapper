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
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QMessageBox,
    QPushButton,
)

from ..core import map_layers
from ..core.areas import (
    MAX_NAME_LENGTH,
    SHARED_SUFFIX,
    area_layer,
    areas_from_layer,
    list_areas,
    name_error,
    remove_area,
    save_area,
    take_notices,
)
from ..core.persistence import layer_names_in, outputs_dir, safe_stem, write_layers
from ..core.trials import default_trials_dir
from ..core.utils import LOG_TAG, notify_user

NO_AREA = "指定なし"
SHAPES = ("矩形", "多角形")
SCOPES = ("このプロジェクト", "すべてのプロジェクトで共有")
# The chosen area's outline in the "Target range" guide layer (never printed or exported).
AREA_FRAME_KEY = "survey_area"
AREA_CHOICE = "調査範囲"  # the range list item that takes the chosen area
AREA_KEY = "area"  # its fixed key, saved with the project
IMPORT_SOURCES = ("ファイル", "地図のレイヤ")
CONFLICT_CHOICES = ("名前を変えて取り込む", "上書きする", "取り込まない")


def area_label(name, shared):
    return f"{name}{SHARED_SUFFIX}" if shared else name


def _shortened(name):
    """``name`` cut for a message, so that a very long one does not fill the panel."""
    return name if len(name) <= 20 else f"{name[:20]}…"


def _numbered_name(name, taken):
    """The first ``name_2``, ``name_3``... not in ``taken``, within the length limit."""
    number = 2
    while True:
        suffix = f"_{number}"
        candidate = name[: MAX_NAME_LENGTH - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
        number += 1


def _same_crs(authid, other):
    if authid == other:
        return True
    crs = QgsCoordinateReferenceSystem(authid)
    return crs.isValid() and crs == QgsCoordinateReferenceSystem(other)


def _close(values, others, tolerance):
    return len(values) == len(others) and all(abs(a - b) <= tolerance for a, b in zip(values, others))


def _corners(rect):
    return rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()


def _vertices(wkt):
    return [value for point in QgsGeometry.fromWkt(wkt).vertices() for value in (point.x(), point.y())]


def range_is_area(extent, polygon, area):
    """Whether a range (``RangeSelector.extent`` and ``.polygon``) is the survey ``area``.

    ``area`` is ``(extent, polygon)`` as ``_survey_area()`` gives it, or None. The
    rectangles and their CRS must agree; a polygon area also needs the same polygon,
    and a rectangle area no polygon. Coordinates agree within a millionth of the
    area's size, so a range saved and restored with the project is still the area.
    """
    if extent is None or area is None:
        return False
    (rect, authid), area_polygon = area
    tolerance = max(rect.width(), rect.height()) * 1e-6
    if not (_same_crs(authid, extent[1]) and _close(_corners(rect), _corners(extent[0]), tolerance)):
        return False
    if area_polygon is None or polygon is None:
        return area_polygon is None and polygon is None
    return _same_crs(area_polygon[1], polygon[1]) and _close(
        _vertices(area_polygon[0]), _vertices(polygon[0]), tolerance
    )


class _NewAreaTarget:
    """Takes the place of a range selector while a new area is drawn on the map."""

    def __init__(self, dock):
        self.dock = dock

    def set_extent(self, extent, polygon=None, choice=None):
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
        load = QPushButton("取込", parent)
        load.setToolTip(
            "ファイルか地図のレイヤのポリゴンを、調査範囲として登録します（1つのポリゴンが1つの範囲）。"
        )
        load.clicked.connect(self._on_import_area)
        export = QPushButton("出力", parent)
        export.setToolTip(
            "選んでいる調査範囲をポリゴンとして GeoPackage に保存し、地図に非表示で追加します。"
        )
        export.clicked.connect(self._on_export_area)
        # Two rows next to the list, so that the dock stays narrow.
        buttons = QGridLayout()
        buttons.addWidget(add, 0, 0)
        buttons.addWidget(remove, 0, 1)
        buttons.addWidget(load, 1, 0)
        buttons.addWidget(export, 1, 1)
        row.addWidget(self.area_combo, 1)
        row.addLayout(buttons)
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
        self._tell_area_notices()
        self._show_area_outline()

    def _tell_area_notices(self):
        """Tell once about stored values the store had to move aside."""
        for message in take_notices():
            notify_user(self.iface, LOG_TAG, message, level=Qgis.Warning, duration=10)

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
        self._shown_area = self.area_combo.currentText()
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
        """The chosen area's label for its own basemap group, or "" (one ``Basemap``).

        The label is the one the list shows, so a shared area ("name（共有）") and a
        project area of the same name keep two basemaps. It is used only while the
        basemap range is that area: a range drawn elsewhere (or the whole DEM) must
        not replace the area's basemap.
        """
        data = self.area_combo.currentData()
        if data is None or not range_is_area(self.bm_range.extent, self.bm_range.polygon, self._survey_area()):
            return ""
        return area_label(data[0], data[1])

    def _apply_area(self, *_):
        area = self._survey_area()
        # The chosen area is saved with the project: ask to save it when it changes.
        if self.area_combo.currentText() != self._shown_area and not self._restoring:
            QgsProject.instance().setDirty(True)
        if area is None:  # 「指定なし」: the ranges stay as they are
            self._show_area_outline()
            return
        self._finish_rect_pick()
        for selector in self._selectors():
            selector.set_extent(*area, choice=AREA_CHOICE)
        self._show_area_outline(zoom=True)

    def _add_area_choices(self):
        """「調査範囲」 at the top of every range list: it takes the area chosen above the tabs.

        It is also the item shown at the start; the range stays the whole DEM until an
        area is chosen.
        """
        for selector in self._selectors():
            selector.add_choice(
                AREA_CHOICE, lambda s=selector: self._use_area_in(s), key=AREA_KEY, first=True
            )
            selector.set_default_choice(AREA_CHOICE)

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
        error = name_error(name)
        if error:
            notify_user(self.iface, LOG_TAG, error, level=Qgis.Warning, duration=10)
            return
        scope, accepted = QInputDialog.getItem(
            self, "調査範囲の登録", "保存先:", SCOPES, 0, False
        )
        if not accepted:
            return
        shared = scope == SCOPES[1]
        # A project area and a shared one may share a name: the list tells them apart.
        taken = any(n == name and s == shared for n, s, *_ in list_areas())
        self._tell_area_notices()
        if taken and not self._confirm_overwrite(area_label(name, shared)):
            return
        self.add_area(name, extent, shared, polygon=polygon)

    def _confirm_overwrite(self, label):
        """True when the person chooses to replace the area already called ``label``."""
        return self._ask_overwrite("調査範囲の登録", f"「{label}」は登録済みです。上書きしますか。")

    def _ask_overwrite(self, title, text):
        """True when the person presses 「上書きする」; 「やめる」 is the default."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        box.setText(text)
        overwrite = box.addButton("上書きする", QMessageBox.AcceptRole)
        cancel = box.addButton("やめる", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec_()
        return box.clickedButton() is overwrite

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
            QgsProject.instance().setDirty(True)  # the project keeps the chosen area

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
            # the file dialog asked about the name without the extension, not this one
            if os.path.exists(path) and not self._ask_overwrite(
                "調査範囲の出力",
                f"「{os.path.basename(path)}」はもうあります。上書きしますか。"
                "同じ名前のレイヤだけを置き換え、ほかのレイヤは残します。",
            ):
                return
        try:
            saved = write_layers([area_layer(name, extent, authid, polygon_wkt)], path)
        except RuntimeError as exc:
            notify_user(self.iface, LOG_TAG, str(exc), level=Qgis.Critical)
            return
        root = QgsProject.instance().layerTreeRoot()
        for layer in saved:
            QgsProject.instance().addMapLayer(layer)
            # unticked: a copy to share, kept out of the print and the export unless ticked
            node = root.findLayer(layer.id())
            if node is not None:
                node.setItemVisibilityChecked(False)
        notify_user(
            self.iface,
            LOG_TAG,
            f"調査範囲「{name}」を保存し、地図に非表示で追加しました: {path}",
            level=Qgis.Success,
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
        A polygon whose name cannot be used (``name_error``) is skipped, with the reason.
        """
        try:
            found = areas_from_layer(layer)
        except RuntimeError as exc:
            notify_user(self.iface, LOG_TAG, str(exc))
            return []
        self._tell_area_notices()  # outlines repaired or left out
        scope, accepted = QInputDialog.getItem(
            self, "調査範囲の取り込み", f"{len(found)} 件の保存先:", SCOPES, 0, False
        )
        if not accepted:
            return []
        shared = scope == SCOPES[1]
        taken = {entry[0] for entry in list_areas() if entry[1] == shared}
        added, refused = [], []
        for name, extent, authid, wkt in found:
            error = name_error(name)
            if error:
                refused.append(f"「{_shortened(name)}」: {error}")
                continue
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
                    name = _numbered_name(name, taken)
            save_area(name, extent, authid, shared, wkt)
            taken.add(name)
            added.append(area_label(name, shared))
        self._reload_areas()
        if refused:
            notify_user(
                self.iface,
                LOG_TAG,
                f"{len(refused)} 件は取り込みませんでした。" + " / ".join(refused),
                level=Qgis.Warning,
                duration=15,
            )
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
