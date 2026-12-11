# -*- coding: utf-8 -*-
"""One survey area selector above the tabs, applied to every range."""

from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsRectangle
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QMessageBox,
    QPushButton,
)

from ..core.areas import list_areas, remove_area, save_area
from ..core.utils import crs_text, notify_user

WHOLE = "全域（DEM 全体）"
SCOPES = ("このプロジェクト", "すべてのプロジェクトで共有")


class AreaLibraryMixin:
    """Methods mixed into the dock widget."""

    def _build_area_row(self, parent):
        self._applying_area = False
        row = QHBoxLayout()
        self.area_combo = QComboBox(parent)
        self.area_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.area_combo.setMinimumContentsLength(12)
        self.area_combo.setToolTip("選んだ範囲を、ベースマップ・地層モデル・出力のすべてに使います。")
        self.area_combo.activated.connect(self._apply_area)
        add = QPushButton("登録", parent)
        add.setToolTip("開いているタブで指定した範囲（なければ地図の表示範囲）に名前を付けます。")
        add.clicked.connect(self._on_add_area)
        remove = QPushButton("削除", parent)
        remove.clicked.connect(self._on_remove_area)
        row.addWidget(self.area_combo, 1)
        row.addWidget(add)
        row.addWidget(remove)
        return row

    def _selectors(self):
        return self.bm_range, self.rg_range, self.ex_range

    def _connect_areas(self):
        for selector in self._selectors():
            selector.changed.connect(self._on_range_edited)
        self._reload_areas()

    def _reload_areas(self, select=None):
        combo = self.area_combo
        combo.clear()
        combo.addItem(WHOLE, None)
        for name, shared, extent, authid, polygon_wkt in list_areas():
            combo.addItem(
                f"{name}（共有）" if shared else name,
                (name, shared, extent, authid, polygon_wkt),
            )
        if select is not None:
            combo.setCurrentIndex(combo.findText(select))

    def _on_range_edited(self):
        # A range changed by hand no longer matches the named area.
        if not self._applying_area:
            self.area_combo.setCurrentIndex(-1)

    def _apply_area(self, index):
        data = self.area_combo.itemData(index)
        self._applying_area = True
        try:
            for selector in self._selectors():
                selector.set_extent(None if data is None else (QgsRectangle(*data[2]), data[3]))
                if data is not None and data[4]:
                    from qgis.core import QgsGeometry

                    geometry = QgsGeometry.fromWkt(data[4])
                    if not geometry.isNull() and not geometry.isEmpty():
                        selector.set_polygon(geometry, data[3])
        finally:
            self._applying_area = False

    def _select_area(self, text):
        """Select and apply the area shown as ``text``; ignore unknown names."""
        index = self.area_combo.findText(text)
        if index >= 0:
            self.area_combo.setCurrentIndex(index)
            self._apply_area(index)

    def add_area(self, name, extent, shared, polygon=None):
        rect, authid = extent
        corners = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
        save_area(name, corners, authid, shared, polygon.asWkt() if polygon else None)
        label = f"{name}（共有）" if shared else name
        self._reload_areas()
        self._select_area(label)

    def _on_add_area(self):
        selector = self._selectors()[max(0, self.tabs.currentIndex())]
        shape, accepted = QInputDialog.getItem(
            self, "調査範囲の登録", "地図上で描く形状:", ("矩形", "自由ポリゴン"), 0, False
        )
        if not accepted:
            return
        selector.shape_combo.setCurrentIndex(selector.shape_combo.findData(
            "polygon" if shape == "自由ポリゴン" else "rectangle"
        ))
        self._area_register_selector = selector
        self._start_rect_pick(selector)

    def _complete_area_registration(self, selector):
        self._area_register_selector = None
        if selector.extent is None:
            return
        rect, authid = selector.extent
        polygon = selector.polygon.clone() if selector.polygon is not None else None
        name, accepted = QInputDialog.getText(self, "調査範囲の登録", "名前:")
        name = name.strip()
        if not (accepted and name):
            return
        scope, accepted = QInputDialog.getItem(
            self, "調査範囲の登録", "保存先:", SCOPES, 0, False
        )
        if accepted:
            self.add_area(name, (rect, authid), scope == SCOPES[1], polygon=polygon)

    def _on_remove_area(self):
        data = self.area_combo.currentData()
        if data is None:
            return
        name, shared = data[0], data[1]
        answer = QMessageBox.question(
            self,
            "調査範囲の削除",
            f"「{self.area_combo.currentText()}」を一覧から削除します。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            remove_area(name, shared)
            self._reload_areas(select=WHOLE)
            self._apply_area(0)
