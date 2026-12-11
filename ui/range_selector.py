# -*- coding: utf-8 -*-
"""Choose a processing range by drawing, typing corners, or the map view."""

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsCollapsibleGroupBox
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from .extra_tools import ERROR_FIELD_STYLE
from ..core.coordinates import parse_latlon, split_pair
from ..core.utils import crs_text, notify_user

LATLON = "latlon"
METRES = "metres"
WGS84 = "EPSG:4326"


class RangeSelector(QgsCollapsibleGroupBox):
    """``extent`` is ``(QgsRectangle, crs authid)``, or None for the whole DEM."""

    pickRequested = pyqtSignal(object)
    changed = pyqtSignal()

    def __init__(self, title, iface, crs_provider, parent=None):
        """``crs_provider()`` returns the projected CRS of the DEM, or None."""
        super().__init__(title, parent)
        self.base_title = title
        self.setSaveCollapsedState(False)
        self.iface = iface
        self.crs_provider = crs_provider
        self.extent = None
        self.polygon = None
        self.polygon_crs = None
        self.allow_polygon = False

        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.shape_label = QLabel("描画形状:", self)
        self.shape_combo = QComboBox(self)
        self.shape_combo.addItem("矩形", "rectangle")
        self.shape_combo.addItem("自由ポリゴン", "polygon")
        self.shape_combo.setVisible(False)
        self.shape_label.setVisible(False)
        self.draw_button = QPushButton("地図上で範囲を指定", self)
        self.draw_button.setToolTip(
            "矩形: 地図上で左ボタンを押し、対角までドラッグして離します。"
            "自由ポリゴン: 頂点をクリックして追加し、右クリックで確定します。"
        )
        self.draw_button.clicked.connect(lambda: self.pickRequested.emit(self))
        row.addWidget(self.shape_label)
        row.addWidget(self.shape_combo)
        row.addWidget(self.draw_button)
        for text, slot in (
            ("表示範囲", self.use_canvas_extent),
            ("全域", lambda: self.set_extent(None)),
        ):
            button = QPushButton(text, self)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self.extra_row = QHBoxLayout()
        layout.addLayout(self.extra_row)
        self.label = QLabel("DEM 全域", self)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)

        grid = QGridLayout()
        self.unit = QComboBox(self)
        self.unit.addItem("緯度, 経度", LATLON)
        self.unit.addItem("X, Y (m)", METRES)
        self.unit.currentIndexChanged.connect(lambda *_: self._fill_fields())
        grid.addWidget(QLabel("数値の単位:", self), 0, 0)
        grid.addWidget(self.unit, 0, 1, 1, 2)
        self.fields = []
        for line, name in enumerate(("南西の角:", "北東の角:"), start=1):
            grid.addWidget(QLabel(name, self), line, 0)
            for column in (1, 2):
                edit = QLineEdit(self)
                grid.addWidget(edit, line, column)
                self.fields.append(edit)
        for first, second in ((0, 1), (2, 3)):
            self.fields[first].editingFinished.connect(
                lambda a=first, b=second: self._split(a, b)
            )
            self.fields[first].editingFinished.connect(self._clear_polygon_for_manual_edit)
            self.fields[second].editingFinished.connect(self._clear_polygon_for_manual_edit)
        layout.addLayout(grid)
        apply = QPushButton("数値の範囲を適用", self)
        apply.clicked.connect(self.apply_numbers)
        layout.addWidget(apply)
        self._show_title()
        self.setCollapsed(True)

    def set_polygon_enabled(self, enabled=True):
        """Allow choosing a free polygon as the map-drawn range."""
        self.allow_polygon = bool(enabled)
        self.shape_combo.setVisible(self.allow_polygon)
        self.shape_label.setVisible(self.allow_polygon)
        if self.allow_polygon:
            try:
                self.shape_combo.currentIndexChanged.disconnect(self._on_draw_mode_changed)
            except TypeError:
                pass
            self.shape_combo.currentIndexChanged.connect(self._on_draw_mode_changed)

    def _on_draw_mode_changed(self, *_):
        if self.polygon is not None and self.draw_mode != "polygon":
            self.set_extent(self.extent)

    def _clear_polygon_for_manual_edit(self):
        if self.polygon is not None:
            self.set_extent(self.extent)

    @property
    def draw_mode(self):
        if self.allow_polygon:
            return self.shape_combo.currentData()
        return "rectangle"

    def _split(self, first, second):
        pair = split_pair(self.fields[first].text())
        if pair:
            self.fields[first].setText(pair[0])
            self.fields[second].setText(pair[1])

    def use_canvas_extent(self):
        canvas = self.iface.mapCanvas()
        self.set_extent(
            (QgsRectangle(canvas.extent()), crs_text(canvas.mapSettings().destinationCrs()))
        )

    def add_action(self, text, callback):
        """Add a caller-defined button below the standard ones."""
        button = QPushButton(text, self)
        button.clicked.connect(callback)
        self.extra_row.addWidget(button)
        return button

    def apply_numbers(self):
        """Set the extent from the typed corners. Returns True on success."""
        for field in self.fields:
            field.setStyleSheet("")
        try:
            for first, second in ((0, 1), (2, 3)):
                self._split(first, second)
            texts = [edit.text().strip() for edit in self.fields]
            if not all(texts):
                raise ValueError("南西と北東の 4 つの値を入力してください。")
            if self.unit.currentData() == LATLON:
                south, west = parse_latlon(texts[0], texts[1])
                north, east = parse_latlon(texts[2], texts[3])
                authid = WGS84
            else:
                west, south, east, north = (float(t) for t in texts)
                crs = self.crs_provider()
                if crs is None:
                    raise ValueError("入力DEMを選択してください。")
                authid = crs_text(crs)
            if not (west < east and south < north):
                raise ValueError("南西の角は北東の角より小さい値にしてください。")
        except ValueError as exc:
            bad = [f for f in self.fields if not f.text().strip()] or list(self.fields)
            for field in bad:
                field.setStyleSheet(ERROR_FIELD_STYLE)
            bad[0].setFocus()
            notify_user(self.iface, "GeolRouteMapper", f"範囲の指定: {exc}", level=Qgis.Warning)
            return False
        self.set_extent((QgsRectangle(west, south, east, north), authid))
        return True

    def _converted(self, target):
        rect, authid = self.extent
        source = QgsCoordinateReferenceSystem(authid)
        if source == target:
            return rect
        return QgsCoordinateTransform(
            source, target, QgsProject.instance()
        ).transformBoundingBox(rect)

    def _fill_fields(self):
        latlon = self.unit.currentData() == LATLON
        target = QgsCoordinateReferenceSystem(WGS84) if latlon else self.crs_provider()
        if self.extent is None or target is None or not QgsCoordinateReferenceSystem(
            self.extent[1]
        ).isValid():
            for edit in self.fields:
                edit.clear()
            return
        r = self._converted(target)
        if latlon:
            values = (r.yMinimum(), r.xMinimum(), r.yMaximum(), r.xMaximum())
            texts = [f"{v:.6f}" for v in values]
        else:
            values = (r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum())
            texts = [f"{v:.1f}" for v in values]
        for edit, text in zip(self.fields, texts):
            edit.blockSignals(True)
            edit.setText(text)
            edit.blockSignals(False)

    def _show_title(self):
        state = "全域" if self.extent is None else "指定あり"
        self.setTitle(f"{self.base_title}: {state}")

    def set_extent(self, extent):
        self.polygon = None
        self.polygon_crs = None
        self.extent = extent
        self._update_extent_display()

    def set_polygon(self, geometry, authid):
        """Set a drawn polygon and retain its bounding extent for shared range UI."""
        self.polygon = geometry.clone()
        self.polygon_crs = authid
        self.extent = (geometry.boundingBox(), authid)
        self._update_extent_display()

    def processing_geometry(self):
        """Return the actual polygon or a polygon made from the selected extent."""
        if self.polygon is not None:
            return self.polygon.clone(), self.polygon_crs
        if self.extent is None:
            return None, None
        rect, authid = self.extent
        return QgsGeometry.fromRect(rect), authid

    def _update_extent_display(self):
        self._show_title()
        self.changed.emit()
        self._fill_fields()
        extent = self.extent
        if extent is None:
            self.label.setText("DEM 全域")
            return
        crs = self.crs_provider()
        if crs is not None and QgsCoordinateReferenceSystem(extent[1]).isValid():
            r = self._converted(crs)
            shape = "（自由ポリゴン）" if self.polygon is not None else ""
            self.label.setText(f"指定範囲: 約 {r.width():.0f} × {r.height():.0f} m{shape}")
        else:
            self.label.setText(
                f"指定範囲: {extent[0].width():.6g} × {extent[0].height():.6g} ({extent[1]})"
            )
