# -*- coding: utf-8 -*-
"""Field-work behaviour of the dock: keeping, showing and pasting outcrop input."""

import json

from qgis.core import QgsProject, QgsRectangle
from qgis.core import QgsGeometry
from qgis.gui import QgsMapCanvas, QgsVertexMarker
from qgis.PyQt.QtCore import QEvent, Qt
from qgis.PyQt.QtGui import QColor, QKeySequence
from qgis.PyQt.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
)
from qgis.gui import QgsCollapsibleGroupBox

from ..core.attitude import (
    dip_direction_choices,
    format_japanese,
    parse_attitude,
    parse_japanese_attitude,
    parts_from_rhr,
    rhr_from_parts,
)
from ..core.coordinates import parse_latlon

SCOPE, KEY = "geol_route_mapper", "inputs"
MIN_ROWS = 3
LARGE_DEM_CELLS = 25_000_000
# Outcrops a curved method accepts: (fewest, most); others need at least one.
METHOD_POINTS = {
    "two_point_hermite": (2, 2),
    "busk_arc": (2, 2),
    "thin_plate": (3, None),
    "multiquadric": (3, None),
    "cubic": (3, None),
    "linear": (3, None),
}
# Saved with the project in addition to the outcrop input.
SAVED_WIDGETS = (
    "bm_contour_interval",
    "bm_index_interval",
    "bm_label_mode",
    "bm_contour_colour",
    "bm_output_name",
    "bm_output_dir",
    "bm_stream_threshold",
    "bm_stream_min_slope",
    "bm_add_hillshade",
    "bm_fetch_roads",
    "rg_min_check",
    "rg_min",
    "rg_max_check",
    "rg_max",
    "rg_points",
)
# Saved elsewhere in the state; listed so that a new project starts clean.
RESET_WIDGETS = (
    "st_model_name",
    "st_contour_interval",
    "st_radio_planar",
    "cv_method_combo",
    "cv_alpha",
    "cv_sigma",
    "ex_vector_format",
    "ex_z_min",
    "ex_z_max",
)
# Default model names that follow the structure mode; other names are kept.
MODE_NAMES = ("Monoclinic", "Fold")


def method_problem(method, count):
    """Why ``method`` cannot use ``count`` outcrops, or an empty string."""
    fewest, most = METHOD_POINTS.get(method, (1, None))
    if fewest <= count and (most is None or count <= most):
        return ""
    need = f"ちょうど {fewest} 点" if most == fewest else f"{fewest} 点以上"
    return f"この手法は露頭が{need}必要です（今は {count} 点）"


def parse_rows(text):
    """Cells of text pasted from a spreadsheet or CSV; header lines are skipped."""
    rows = []
    for line in text.splitlines():
        if not any(char.isdigit() for char in line):
            continue
        separator = "\t" if "\t" in line else ","
        rows.append([cell.strip() for cell in line.split(separator)])
    return rows


class FieldInputMixin:
    """Methods mixed into the dock widget."""

    def _setup_field_inputs(self):
        self._restoring = False
        self._applying_notation = False
        self._markers = []
        self.pl_strike.valueChanged.connect(self._sync_attitude_text)
        self.pl_dip.valueChanged.connect(self._sync_attitude_text)
        project = QgsProject.instance()
        project.writeProject.connect(self._save_inputs)
        project.readProject.connect(self._on_project_read)
        project.cleared.connect(self._reset_inputs)
        self._defaults = self._widget_values(SAVED_WIDGETS + RESET_WIDGETS)
        for name in SAVED_WIDGETS:
            widget = getattr(self, name)
            signal = None
            for signal_name in (
                "toggled",
                "valueChanged",
                "currentIndexChanged",
                "textChanged",
            ):
                signal = getattr(widget, signal_name, None)
                if signal is not None:
                    break
            if signal is None:
                continue
            signal.connect(self._on_input_edited)
        for selector in self._selectors():
            selector.changed.connect(self._on_input_edited)
        self.st_radio_planar.toggled.connect(self._follow_mode_name)
        self.cv_method_combo.currentIndexChanged.connect(self._on_input_edited)
        self.area_combo.activated.connect(self._on_input_edited)
        self.cv_table.currentCellChanged.connect(self._show_row_attitude)
        self.cv_table.itemChanged.connect(self._show_row_attitude)
        self.cv_table.installEventFilter(self)
        for signal in (
            self.cv_table.itemChanged,
            self.pl_lat.textChanged,
            self.pl_lon.textChanged,
            self.pl_x0.valueChanged,
            self.pl_y0.valueChanged,
            self.pl_z0.valueChanged,
            self.pl_strike.valueChanged,
            self.pl_dip.valueChanged,
            self.st_radio_planar.toggled,
            self.st_coord_mode.currentIndexChanged,
            self.st_declination.valueChanged,
            self.st_model_name.currentTextChanged,
        ):
            signal.connect(self._on_input_edited)
        self.dem_combo.layerChanged.connect(self._update_run_status)
        self.rg_range.changed.connect(self._update_run_status)
        self.visibilityChanged.connect(self._refresh_markers)
        QgsProject.instance().fileNameChanged.connect(self._update_unsaved_warning)
        self._restore_inputs()
        self._load_lithology_stack()
        self._update_unsaved_warning()
        self._update_run_status()

    def _on_input_edited(self, *_):
        if self._restoring:
            return
        QgsProject.instance().setDirty(True)
        self._refresh_markers()
        self._update_run_status()

    # -- keep the input with the project --------------------------------
    def _widget_values(self, names):
        values = {}
        for name in names:
            widget = getattr(self, name)
            if isinstance(widget, QComboBox):
                values[name] = widget.currentText() if widget.isEditable() else widget.currentIndex()
            elif isinstance(widget, QLineEdit):
                values[name] = widget.text()
            elif hasattr(widget, "isChecked"):
                values[name] = widget.isChecked()
            else:
                values[name] = widget.value()
        return values

    def _set_widget_values(self, values):
        for name, value in values.items():
            widget = getattr(self, name)
            if isinstance(widget, QComboBox):
                if widget.isEditable():
                    widget.setCurrentText(value)
                else:
                    widget.setCurrentIndex(value)
            elif isinstance(widget, QLineEdit):
                widget.setText(value)
            elif name == "st_radio_planar":
                (self.st_radio_planar if value else self.st_radio_curved).setChecked(True)
            elif hasattr(widget, "isChecked"):
                widget.setChecked(value)
            else:
                widget.setValue(value)

    def _range_state(self):
        return [
            None
            if s.extent is None
            else {
                "extent": [
                    s.extent[0].xMinimum(),
                    s.extent[0].yMinimum(),
                    s.extent[0].xMaximum(),
                    s.extent[0].yMaximum(),
                    s.extent[1],
                ],
                "polygon_wkt": s.polygon.asWkt() if s.polygon is not None else None,
                "polygon_crs": s.polygon_crs,
                "draw_mode": s.draw_mode,
            }
            for s in self._selectors()
        ]

    def _restore_ranges(self, ranges):
        self._applying_area = True  # keep the selected area name
        try:
            for selector, item in zip(self._selectors(), ranges):
                if item is None:
                    selector.set_extent(None)
                    continue
                # Older project state stored the extent as a flat list.
                if isinstance(item, list):
                    selector.set_extent((QgsRectangle(*item[:4]), item[4]))
                    continue
                extent = item.get("extent")
                selector.set_extent(
                    None if extent is None else (QgsRectangle(*extent[:4]), extent[4])
                )
                if item.get("polygon_wkt") and item.get("polygon_crs"):
                    geometry = QgsGeometry.fromWkt(item["polygon_wkt"])
                    if not geometry.isNull() and not geometry.isEmpty():
                        selector.set_polygon(geometry, item["polygon_crs"])
                mode_index = selector.shape_combo.findData(item.get("draw_mode"))
                if mode_index >= 0:
                    selector.shape_combo.setCurrentIndex(mode_index)
        finally:
            self._applying_area = False

    def _input_state(self):
        return {
            "dem": self.dem_combo.currentLayer().id() if self.dem_combo.currentLayer() else "",
            "model": self.st_model_name.currentText(),
            "interval": self.st_contour_interval.value(),
            "coord_mode": self._coord_mode,
            "planar": self.st_radio_planar.isChecked(),
            "texts": [self.pl_attitude.text(), self.pl_lat.text(), self.pl_lon.text()],
            "numbers": [
                spin.value()
                for spin in (self.pl_x0, self.pl_y0, self.pl_z0, self.pl_strike, self.pl_dip)
            ],
            "method": self.cv_method_combo.currentData(),
            "alpha": self.cv_alpha.value(),
            "overlay": self.cv_overlay.isChecked(),
            "sigma": self.cv_sigma.value(),
            "declination_west": self.st_declination.value(),
            "line_preset": self.bm_line_preset.currentText(),
            "line_transparency": self.bm_line_opacity.value(),
            "area": self.area_combo.currentText(),
            "road_source": self.bm_road_source.currentData(),
            "streams": self.bm_extract_streams.isChecked(),
            "widgets": self._widget_values(SAVED_WIDGETS),
            "ranges": self._range_state(),
            "line": None if self._line_xy is None else [self._line_xy, self._line_crs],
            "trust_distance": self.rg_trust.value(),
            "export": [
                self.ex_geojson_dir.text(),
                self.ex_mbtiles_path.text(),
                self.ex_vector_format.currentText(),
                self.ex_z_min.value(),
                self.ex_z_max.value(),
            ],
            "table": [
                [self._cell(r, c) for c in range(self.cv_table.columnCount())]
                for r in range(self.cv_table.rowCount())
            ],
            "table_checked": [
                self._row_enabled(r) for r in range(self.cv_table.rowCount())
            ],
        }

    def _save_inputs(self, *_):
        QgsProject.instance().writeEntry(
            SCOPE, KEY, json.dumps(self._input_state(), ensure_ascii=False)
        )

    def _on_project_read(self, *_):
        # Never carry one project's outcrops into another.
        self._reset_inputs()
        self._restore_inputs()
        self._load_lithology_stack()
        self._update_unsaved_warning()
        self.sync_hypothesis_groups()

    def _update_unsaved_warning(self, *_):
        bar = getattr(self, "unsaved_warning_bar", None)
        if bar is not None:
            bar.setVisible(not bool(QgsProject.instance().fileName()))

    def _reset_inputs(self, *_):
        self._section_path = None
        self._export_skip = set()
        self._painted = set()
        self.st_compare_legend.setText("")
        self._clear_bands()
        self._restoring = True
        try:
            for edit in (self.pl_attitude, self.pl_lat, self.pl_lon):
                edit.clear()
            for spin in (self.pl_x0, self.pl_y0, self.pl_z0, self.pl_strike):
                spin.setValue(0.0)
            self.pl_dip.setValue(30.0)
            # Areas belong to the project being opened.
            self._reload_areas()
            self._apply_area(0)
            self._set_widget_values(self._defaults)
            self._set_line(None, None)
            self._trial_rasters.clear()
            self._active_trial = None
            self.cv_overlay.setChecked(False)
            self.bm_extract_streams.setChecked(True)
            self.rg_trust.setValue(0.0)
            self.ex_geojson_dir.clear()
            self.ex_mbtiles_path.clear()
            self.st_declination.setValue(0.0)
            self.cv_table.clearContents()
            self.cv_table.setRowCount(MIN_ROWS)
        finally:
            self._restoring = False
        self._refresh_markers()
        self._update_run_status()

    def _restore_inputs(self):
        stored, found = QgsProject.instance().readEntry(SCOPE, KEY, "")
        if not (found and stored):
            return
        state = json.loads(stored)
        self._restoring = True
        try:
            layer = QgsProject.instance().mapLayer(state.get("dem", ""))
            if layer is not None:
                self.dem_combo.setLayer(layer)
            self.st_model_name.setCurrentText(state["model"])
            self.st_contour_interval.setValue(state["interval"])
            # The stored values are already in the stored mode: do not convert.
            self.st_coord_mode.blockSignals(True)
            self.st_coord_mode.setCurrentIndex(
                self.st_coord_mode.findData(state["coord_mode"])
            )
            self.st_coord_mode.blockSignals(False)
            self._coord_mode = state["coord_mode"]
            self._update_coord_widgets()
            (self.st_radio_planar if state["planar"] else self.st_radio_curved).setChecked(True)
            for edit, text in zip((self.pl_attitude, self.pl_lat, self.pl_lon), state["texts"]):
                edit.setText(text)
            spins = (self.pl_x0, self.pl_y0, self.pl_z0, self.pl_strike, self.pl_dip)
            for spin, value in zip(spins, state["numbers"]):
                spin.setValue(value)
            self.cv_method_combo.setCurrentIndex(
                max(0, self.cv_method_combo.findData(state["method"]))
            )
            self.cv_alpha.setValue(state["alpha"])
            self.cv_overlay.setChecked(state.get("overlay", False))
            self.cv_sigma.setValue(state["sigma"])
            self.st_declination.setValue(state["declination_west"])
            self._select_area(state.get("area", ""))
            self._set_widget_values(state.get("widgets", {}))
            if "ranges" in state:
                self._restore_ranges(state["ranges"])
            if state.get("line"):
                self._set_line(*state["line"])
            self.bm_extract_streams.setChecked(state.get("streams", True))
            self.rg_trust.setValue(state.get("trust_distance", 0.0))
            if "export" in state:
                folder, mbtiles, driver, z_min, z_max = state["export"]
                self.ex_geojson_dir.setText(folder)
                self.ex_mbtiles_path.setText(mbtiles)
                self.ex_vector_format.setCurrentText(driver)
                self.ex_z_min.setValue(z_min)
                self.ex_z_max.setValue(z_max)
            self.bm_road_source.setCurrentIndex(
                max(0, self.bm_road_source.findData(state.get("road_source")))
            )
            if "line_transparency" in state:
                self.bm_line_preset.setCurrentText(state["line_preset"])
                self.bm_line_opacity.setValue(state["line_transparency"])
            self.cv_table.clearContents()
            self.cv_table.setRowCount(max(MIN_ROWS, len(state["table"])))
            checked_list = state.get("table_checked") or []
            for r, row in enumerate(state["table"]):
                for c, text in enumerate(row):
                    if c == 5:
                        continue
                    if text and c < self.cv_table.columnCount():
                        self.cv_table.setItem(r, c, QTableWidgetItem(text))
                enabled = checked_list[r] if r < len(checked_list) else True
                self._set_row_enabled(r, enabled)
        finally:
            self._restoring = False
        self._refresh_markers()
        self._update_run_status()

    # -- strike and dip of one table row ----------------------------------
    def _build_row_attitude(self, page):
        box = QgsCollapsibleGroupBox("選択行の走向・傾斜を選んで入力", page)
        box.setSaveCollapsedState(False)
        layout = QVBoxLayout(box)
        strike_row, dip_row = QHBoxLayout(), QHBoxLayout()
        self.tbl_angle = QDoubleSpinBox(box)
        self.tbl_angle.setRange(0.0, 90.0)
        self.tbl_angle.setDecimals(1)
        self.tbl_angle.setPrefix("N ")
        self.tbl_angle.setSuffix(" °")
        self.tbl_side = QComboBox(box)
        self.tbl_side.addItems(["E", "W"])
        self.tbl_dir = QComboBox(box)
        self.tbl_dip = QDoubleSpinBox(box)
        self.tbl_dip.setRange(0.0, 89.9)
        self.tbl_dip.setDecimals(1)
        self.tbl_dip.setValue(30.0)
        self.tbl_dip.setSuffix(" °")
        for widget in (QLabel("走向", box), self.tbl_angle, self.tbl_side):
            strike_row.addWidget(widget)
        for widget in (QLabel("傾斜", box), self.tbl_dip, self.tbl_dir):
            dip_row.addWidget(widget)
        layout.addLayout(strike_row)
        layout.addLayout(dip_row)
        apply_button = QPushButton("選択行に入れる", box)
        apply_button.clicked.connect(self._apply_row_attitude)
        layout.addWidget(apply_button)
        self.tbl_converted = QLabel(box)
        self.tbl_converted.setWordWrap(True)
        layout.addWidget(self.tbl_converted)
        self.tbl_angle.valueChanged.connect(self._set_row_dip_choices)
        self.tbl_side.currentIndexChanged.connect(self._set_row_dip_choices)
        self._set_row_dip_choices()
        box.setCollapsed(True)
        return box

    def _set_row_dip_choices(self, *_):
        current = self.tbl_dir.currentText()
        self.tbl_dir.clear()
        self.tbl_dir.addItems(
            dip_direction_choices(self.tbl_angle.value(), self.tbl_side.currentText())
        )
        self.tbl_dir.setCurrentIndex(max(0, self.tbl_dir.findText(current)))

    def _apply_row_attitude(self):
        row = self.cv_table.currentRow()
        if row < 0:
            self.tbl_converted.setText("先に表の行を選んでください。")
            return
        rhr = rhr_from_parts(
            self.tbl_angle.value(), self.tbl_side.currentText(), self.tbl_dir.currentText()
        )
        # Format before writing: each write reloads the pull-downs.
        for column, text in zip((3, 4), format_japanese(rhr, self.tbl_dip.value())):
            self.cv_table.setItem(row, column, QTableWidgetItem(text))

    def _show_row_attitude(self, *_):
        """Show how the current row is read, and load it into the pull-downs."""
        row = self.cv_table.currentRow()
        strike_text, dip_text = (self._cell(row, c) if row >= 0 else "" for c in (3, 4))
        if not strike_text:
            self.tbl_converted.setText("")
            return
        try:
            strike, dip = parse_attitude(strike_text, dip_text)
        except ValueError as exc:
            self.tbl_converted.setText(f"{row + 1} 行目: {exc}")
            return
        angle, side, direction = parts_from_rhr(strike)
        dipping = f"{direction} へ {dip:g}°" if dip else "水平"
        self.tbl_converted.setText(
            f"{row + 1} 行目の読み取り: N{angle:g}°{side}、{dipping}（RHR {strike:g}/{dip:g}）"
        )
        self.tbl_angle.setValue(angle)
        self.tbl_side.setCurrentText(side)
        self.tbl_dir.setCurrentIndex(max(0, self.tbl_dir.findText(direction)))
        self.tbl_dip.setValue(dip)

    # -- choices that depend on the input ---------------------------------
    def _sync_attitude_text(self, *_):
        """Never leave a typed attitude that differs from the values in use."""
        text = self.pl_attitude.text().strip()
        if not text or self._applying_notation or self._restoring:
            return
        current = (self.pl_strike.value(), self.pl_dip.value())
        try:
            typed = parse_japanese_attitude(text)
        except ValueError:
            typed = None
        if typed is None or any(abs(a - b) > 0.05 for a, b in zip(typed, current)):
            self.pl_attitude.setText(" ".join(format_japanese(*current)))

    def _follow_mode_name(self, planar):
        if not self._restoring and self.st_model_name.currentText() in MODE_NAMES:
            self.st_model_name.setCurrentText(MODE_NAMES[0 if planar else 1])

    def _table_stats(self):
        """Return (boundary_count, dip_only_count, attitude_count) for enabled rows."""
        boundary = dip_only = attitudes = 0
        for r in range(self.cv_table.rowCount()):
            if not self._row_enabled(r):
                continue
            if not (self._cell(r, 0).strip() and self._cell(r, 1).strip()):
                continue
            if self._row_role(r) == "dip_only":
                dip_only += 1
            else:
                boundary += 1
            if self._cell(r, 3).strip():
                attitudes += 1
        return boundary, dip_only, attitudes

    def _table_count(self):
        boundary, dip_only, _ = self._table_stats()
        return boundary + dip_only

    def _method_badge_and_tip(self, key, hint, boundary, dip_only, attitudes):
        """Return (badge, tooltip, problem) for a curved method."""
        total = boundary + dip_only
        if total == 0:
            return "", f"{hint}（{key}）", ""
        count_for_check = boundary if boundary else total
        problem = method_problem(key, count_for_check)
        if problem:
            return "[条件不足]", f"{problem}\n{hint}（{key}）", problem
        recommended = (
            (key == "two_point_hermite" and boundary == 2 and attitudes >= 2)
            or (key in ("dip_constrained", "hermite_rbf") and attitudes >= 1 and (dip_only >= 1 or boundary != 2))
            or (key == "thin_plate" and boundary >= 3 and attitudes == 0)
        )
        badge = "[推奨]" if recommended else "[利用可]"
        return badge, f"{badge} {hint}（{key}）", ""

    def _update_method_choices(self):
        """Update method badges, tooltips, and enabled state from table rows."""
        boundary, dip_only, attitudes = self._table_stats()
        total = boundary + dip_only
        model = self.cv_method_combo.model()
        current_problem = ""
        for index in range(self.cv_method_combo.count()):
            key = self.cv_method_combo.itemData(index)
            base_label = getattr(self, "_method_base_labels", {}).get(
                key, self.cv_method_combo.itemText(index).split(" [", 1)[0]
            )
            hint = getattr(self, "_method_hints", {}).get(key, "")
            badge, tip, problem = self._method_badge_and_tip(
                key, hint, boundary, dip_only, attitudes
            )
            model.item(index).setEnabled(not total or not problem)
            self.cv_method_combo.setItemText(
                index, f"{base_label} {badge}" if badge else base_label
            )
            self.cv_method_combo.setItemData(index, tip, Qt.ToolTipRole)
            if index == self.cv_method_combo.currentIndex():
                current_problem = problem
        return current_problem

    # -- paste and clear -------------------------------------------------
    def eventFilter(self, watched, event):
        if (
            watched is self.cv_table
            and event.type() == QEvent.KeyPress
            and event.matches(QKeySequence.Paste)
        ):
            self._paste_rows(QApplication.clipboard().text())
            return True
        return super().eventFilter(watched, event)

    def _paste_rows(self, text):
        top = max(0, self.cv_table.currentRow())
        left = max(0, self.cv_table.currentColumn())
        for r, cells in enumerate(parse_rows(text), start=top):
            if r >= self.cv_table.rowCount():
                self.cv_table.insertRow(r)
            for c, value in enumerate(cells[: 5 - left], start=left):
                self.cv_table.setItem(r, c, QTableWidgetItem(value))

    def _clear_table(self):
        self.cv_table.clearContents()
        self.cv_table.setRowCount(MIN_ROWS)
        self._on_input_edited()

    # -- show the outcrops being entered ----------------------------------
    def _entered_points(self):
        """``(x, y)`` in the model CRS for every outcrop that can be read."""
        return [(x, y) for x, y, _ in self._entered_point_roles()]

    def _entered_point_roles(self):
        """``(x, y, role)`` in the model CRS for every enabled outcrop."""
        crs = self._model_crs()
        if crs is None:
            return []
        if self.st_radio_planar.isChecked():
            pairs = [
                (
                    self.pl_lat.text(),
                    self.pl_lon.text(),
                    "boundary",
                )
                if self._coord_mode == "latlon"
                else (self.pl_x0.value() or "", self.pl_y0.value() or "", "boundary")
            ]
        else:
            pairs = [
                (self._cell(r, 0), self._cell(r, 1), self._row_role(r))
                for r in range(self.cv_table.rowCount())
                if self._row_enabled(r)
            ]
        points = []
        for first, second, role in pairs:
            if not (str(first).strip() and str(second).strip()):
                continue
            try:
                if self._coord_mode == "latlon":
                    x, y = self._latlon_to_xy(*parse_latlon(first, second), crs)
                    points.append((x, y, role))
                else:
                    points.append((float(first), float(second), role))
            except ValueError:
                continue  # half-typed values are not an error here
        return points

    def _clear_markers(self):
        canvas = self.iface.mapCanvas()
        for marker in self._markers:
            canvas.scene().removeItem(marker)
        self._markers = []

    def _refresh_markers(self, *_):
        canvas = self.iface.mapCanvas()
        if not isinstance(canvas, QgsMapCanvas):
            return
        self._clear_markers()
        if not self.isVisible():
            return
        from qgis.core import QgsCoordinateTransform, QgsPointXY

        crs = self._model_crs()
        points = self._entered_point_roles()
        if not points:
            return
        transform = QgsCoordinateTransform(
            crs, canvas.mapSettings().destinationCrs(), QgsProject.instance()
        )
        for x, y, role in points:
            marker = QgsVertexMarker(canvas)
            marker.setCenter(transform.transform(QgsPointXY(x, y)))
            if role == "dip_only":
                marker.setIconType(QgsVertexMarker.ICON_TRIANGLE)
                marker.setColor(QColor("#1565C0"))
            else:
                marker.setIconType(QgsVertexMarker.ICON_CIRCLE)
                marker.setColor(QColor(Qt.black))
            marker.setIconSize(10)
            marker.setPenWidth(2)
            self._markers.append(marker)

    # -- what the run button will do --------------------------------------
    def _update_run_status(self, *_):
        parts = ["範囲: " + ("全域" if self._extent is None else "指定あり")]
        if self.st_radio_planar.isChecked() and self._line_xy is not None:
            parts.append("走向線を使用")
        west = self.st_declination.value()
        parts.append(f"偏角: 西 {west:.1f}°" if west else "偏角: 補正なし")
        dem = self.dem_combo.currentLayer()
        if dem is not None and self._extent is None:
            cells = dem.width() * dem.height()
            if cells > LARGE_DEM_CELLS:
                parts.append(f"{cells / 1e6:.0f} 百万セル。範囲を指定すると速くなります")
        problem = self._update_method_choices()
        if problem and not self.st_radio_planar.isChecked():
            parts.insert(0, problem)
        points = self._entered_points() if self.st_radio_planar.isChecked() else []
        if self.st_radio_planar.isChecked() and self._line_xy is None:
            if self._coord_mode == "latlon" and points:
                parts.insert(0, f"露頭: {self.pl_lat.text()}, {self.pl_lon.text()}")
            elif not points:
                parts.insert(0, "露頭: 未入力")
        self.st_status.setText(" / ".join(parts))
