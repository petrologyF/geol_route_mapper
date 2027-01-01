# -*- coding: utf-8 -*-
"""Field-work behaviour of the dock: keeping, showing and pasting outcrop input."""

import json

from qgis.core import QgsCoordinateTransform, QgsPointXY, QgsProject, QgsRectangle
from qgis.PyQt.QtCore import QEvent
from qgis.PyQt.QtGui import QColor, QKeySequence
from qgis.PyQt.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
)
from qgis.gui import QgsCollapsibleGroupBox, QgsColorButton

from ..core import map_layers
from ..core.attitude import (
    dip_direction_choices,
    format_japanese,
    parse_attitude,
    parts_from_rhr,
    rhr_from_parts,
)
from ..core.coordinates import parse_latlon
from .area_library import NO_AREA

SCOPE, KEY = "geol_route_mapper", "inputs"
from .outcrop_table import COL_DIP, COL_ENABLED, COL_KIND, COL_LABEL, COL_STRIKE, COL_X, COL_Y, COL_Z, PASTE_COLUMNS
from ..core.azimuth import azimuth_correction
from ..core.outcrop_points import publish_azimuth_correction, refresh_input_symbols
from ..core.boundary_rows import KIND_ATTITUDE, KIND_TEXT, infer_kind
from ..core.stratigraphy import unit_colour_map

MIN_ROWS = 3
LARGE_DEM_CELLS = 25_000_000
# Saved with the project in addition to the outcrop input.
SAVED_WIDGETS = (
    "scratch_output",
    "bm_contour_interval",
    "bm_index_interval",
    "bm_aux_enabled",
    "bm_aux_interval",
    "bm_detailed_contours",
    "bm_label_mode",
    "bm_contour_colour",
    "bm_fetch_roads",
    "st_contour_colour",
    "st_boundary_colour",
    "bm_extract_streams",
    "bm_stream_threshold",
    "bm_stream_min_slope",
)
# Saved elsewhere in the state; listed so that a new project starts clean.
RESET_WIDGETS = (
    "st_contour_interval",
    "st_radio_planar",
    "ex_vector_format",
    "ex_z_min",
    "ex_z_max",
)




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
        project = QgsProject.instance()
        self._listen_to_project(project.writeProject, self._save_inputs)
        self._listen_to_project(project.readProject, self._on_project_read)
        self._listen_to_project(project.cleared, self._reset_inputs)
        self._defaults = self._widget_values(SAVED_WIDGETS + RESET_WIDGETS)
        for name in SAVED_WIDGETS:
            widget = getattr(self, name)
            signal = getattr(widget, "colorChanged", None) or getattr(widget, "toggled", None) or getattr(
                widget, "valueChanged", None
            ) or widget.currentIndexChanged
            signal.connect(self._on_input_edited)
        for selector in self._selectors():
            selector.changed.connect(self._on_input_edited)
        self.cv_table.currentCellChanged.connect(self._show_row_attitude)
        self.cv_table.itemChanged.connect(self._show_row_attitude)
        self.cv_table.installEventFilter(self)
        for signal in (
            self.cv_table.itemChanged,
            self.st_radio_planar.toggled,
            self.st_coord_mode.currentIndexChanged,
            self.st_declination.valueChanged,
        ):
            signal.connect(self._on_input_edited)
        self.dem_combo.layerChanged.connect(self._update_run_status)
        self.dem_combo.layerChanged.connect(self._publish_correction)
        self._listen_to_project(project.readProject, self._publish_correction)
        self.visibilityChanged.connect(self._refresh_markers)
        self._listen_to_project(project.fileNameChanged, self._update_unsaved_warning)
        self._restore_inputs()
        self._update_unsaved_warning()
        self._update_run_status()
        self._publish_correction()

    def _on_input_edited(self, *_):
        if self._restoring:
            return
        QgsProject.instance().setDirty(True)
        self._publish_correction()
        self._refresh_markers()
        self._update_run_status()

    def _publish_correction(self):
        """Tell readings layers how the entered strikes turn (declination + grid convergence)."""
        layer = self.dem_combo.currentLayer()
        crs = self._model_crs()
        if layer is None or crs is None:
            publish_azimuth_correction(-self.st_declination.value())
            return
        centre = layer.extent().center()
        if layer.crs() != crs:
            centre = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance()).transform(centre)
        publish_azimuth_correction(azimuth_correction(self.st_declination.value(), centre.x(), centre.y(), crs))
        for item in QgsProject.instance().mapLayers().values():
            if hasattr(item, "fields"):
                refresh_input_symbols(item)

    # -- keep the input with the project --------------------------------
    def _widget_values(self, names):
        values = {}
        for name in names:
            widget = getattr(self, name)
            if isinstance(widget, QgsColorButton):
                values[name] = widget.color().name().upper()
            elif isinstance(widget, QComboBox):
                values[name] = widget.currentText() if widget.isEditable() else widget.currentIndex()
            elif hasattr(widget, "isChecked"):
                values[name] = widget.isChecked()
            else:
                values[name] = widget.value()
        return values

    def _set_widget_values(self, values):
        for name, value in values.items():
            # A project saved by another version may name widgets this one lacks.
            widget = getattr(self, name, None)
            if widget is None:
                continue
            if isinstance(widget, QComboBox):
                if widget.isEditable():
                    widget.setCurrentText(value)
                else:
                    widget.setCurrentIndex(value)
            elif name == "st_radio_planar":
                (self.st_radio_planar if value else self.st_radio_curved).setChecked(True)
            elif isinstance(widget, QgsColorButton):
                widget.setColor(QColor(value))
            elif hasattr(widget, "isChecked"):
                widget.setChecked(value)
            else:
                widget.setValue(value)

    def _selectors(self):
        # New ranges go last: a project saved with fewer ranges leaves them empty.
        return self.bm_range, self.ex_range, self.st_range

    def _range_state(self):
        return [
            None
            if s.extent is None
            else [
                s.extent[0].xMinimum(),
                s.extent[0].yMinimum(),
                s.extent[0].xMaximum(),
                s.extent[0].yMaximum(),
                s.extent[1],
            ]
            + ([s.polygon[0]] if s.polygon is not None else [])
            for s in self._selectors()
        ]

    def _restore_ranges(self, ranges):
        for selector, item in zip(self._selectors(), ranges):
            if item is None:
                selector.set_extent(None)
                continue
            polygon = (item[5], item[4]) if len(item) > 5 else None
            selector.set_extent((QgsRectangle(*item[:4]), item[4]), polygon)

    def _input_state(self):
        return {
            "dem": self.dem_combo.currentLayer().id() if self.dem_combo.currentLayer() else "",
            "interval": self.st_contour_interval.value(),
            "coord_mode": self._coord_mode,
            "planar": self.st_radio_planar.isChecked(),
            "declination_west": self.st_declination.value(),
            "road_source": self.bm_road_source.currentData(),
            "widgets": self._widget_values(SAVED_WIDGETS),
            "ranges": self._range_state(),
            "range_choices": [s.shown_key for s in self._selectors()],
            "area": self.area_combo.currentText(),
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
        self._update_unsaved_warning()
        self.sync_hypothesis_groups()

    def _update_unsaved_warning(self, *_):
        bar = getattr(self, "unsaved_warning_bar", None)
        if bar is not None:
            bar.setVisible(not bool(QgsProject.instance().fileName()))

    def _reset_inputs(self, *_):
        self._section_path = None
        self._painted = set()
        self.st_compare_legend.setText("")
        self._restoring = True
        try:
            self._set_widget_values(self._defaults)
            for selector in self._selectors():
                selector.set_extent(None, choice=selector.default_choice)
            self._reload_areas(select=NO_AREA)  # project areas belong to their project
            self._trial_rasters.clear()
            self._active_trial = None
            self.ex_geojson_dir.clear()
            self.ex_mbtiles_path.clear()
            self.st_declination.setValue(0.0)
            self.cv_table.clearContents()
            self.cv_table.setRowCount(MIN_ROWS)
        finally:
            self._restoring = False
        self._refresh_markers()
        self._refresh_reference()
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
            self.st_declination.setValue(state["declination_west"])
            self._set_widget_values(state.get("widgets", {}))
            if "ranges" in state:
                self._restore_ranges(state["ranges"])
            self._select_area(state.get("area", ""), apply=False)
            for selector, key in zip(self._selectors(), state.get("range_choices", [])):
                if key:
                    selector.show_choice(key)  # a key, or an item text of an earlier version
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
            self.cv_table.clearContents()
            self.cv_table.setRowCount(max(MIN_ROWS, len(state["table"])))
            checked_list = state.get("table_checked") or []
            for r, row in enumerate(state["table"]):
                for c, text in enumerate(row):
                    if c == COL_ENABLED:
                        continue
                    if text and c < self.cv_table.columnCount():
                        self.cv_table.setItem(r, c, QTableWidgetItem(text))
                enabled = checked_list[r] if r < len(checked_list) else True
                self._set_row_enabled(r, enabled)
        finally:
            self._restoring = False
        self._refresh_markers()
        self._refresh_reference()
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
        for column, text in zip((COL_STRIKE, COL_DIP), format_japanese(rhr, self.tbl_dip.value())):
            self.cv_table.setItem(row, column, QTableWidgetItem(text))

    def _show_row_attitude(self, *_):
        """Show how the current row is read, and load it into the pull-downs."""
        row = self.cv_table.currentRow()
        strike_text, dip_text = (self._cell(row, c) if row >= 0 else "" for c in (COL_STRIKE, COL_DIP))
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

    def _table_count(self):
        """Enabled rows that have both coordinates."""
        return sum(
            1
            for r in range(self.cv_table.rowCount())
            if self._row_enabled(r) and self._cell(r, COL_X).strip() and self._cell(r, COL_Y).strip()
        )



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
            first = PASTE_COLUMNS.index(left) if left in PASTE_COLUMNS else 0
            for c, value in zip(PASTE_COLUMNS[first:], cells):
                self.cv_table.setItem(r, c, QTableWidgetItem(value))

    def _clear_table(self):
        self.cv_table.clearContents()
        self.cv_table.setRowCount(MIN_ROWS)
        self._on_input_edited()

    # -- show the outcrops being entered ----------------------------------
    def _entered_marks(self):
        """One dict per enabled row whose position can be read, positions in the model CRS."""
        crs = self._model_crs()
        if crs is None:
            return []
        marks = []
        for row in range(self.cv_table.rowCount()):
            first, second = self._cell(row, COL_X), self._cell(row, COL_Y)
            if not (self._row_enabled(row) and first and second):
                continue
            try:
                marks.append(self._mark_of_row(row, first, second, crs))
            except ValueError:
                continue  # half-typed values are not an error here
        return marks

    def _mark_of_row(self, row, first, second, crs):
        if self._coord_mode == "latlon":
            x, y = self._latlon_to_xy(*parse_latlon(first, second), crs)
        else:
            x, y = float(first), float(second)
        label = self._cell(row, COL_LABEL)
        kind = infer_kind(self._cell(row, COL_KIND), label) or KIND_ATTITUDE
        strike = dip = None
        if self._cell(row, COL_STRIKE) and self._cell(row, COL_DIP):
            strike, dip = parse_attitude(self._cell(row, COL_STRIKE), self._cell(row, COL_DIP))
        z = float(self._cell(row, COL_Z)) if self._cell(row, COL_Z) else 0.0
        # turned the way the model turns it, so the trial's Attitudes_ symbol lies right on top
        turn = azimuth_correction(self.st_declination.value(), x, y, crs)
        return {
            "x": x, "y": y, "kind": kind, "kind_text": KIND_TEXT[kind], "label": label, "row": row + 1,
            "dip": dip, "z": z, "measured_strike": strike,
            "strike": None if strike is None else (strike + turn) % 360.0,
        }

    def _refresh_markers(self, *_):
        """Keep the outcrop layer in step with the table."""
        marks = self._entered_marks()
        colours = unit_colour_map(self.stratigraphy()) if marks else None
        map_layers.sync_entered(marks, self._model_crs(), colours)

    # -- what the run button will do --------------------------------------
    def _update_run_status(self, *_):
        parts = []
        west = self.st_declination.value()
        parts.append(f"偏角: 西 {west:.1f}°" if west else "偏角: 補正なし")
        dem = self.dem_combo.currentLayer()
        if dem is not None:
            cells = dem.width() * dem.height()
            if cells > LARGE_DEM_CELLS:
                parts.append(f"{cells / 1e6:.0f} 百万セル。必要な範囲に切り抜いた DEM を選ぶと速くなります")
        if self.st_radio_planar.isChecked() and not self._reference_candidates():
            parts.insert(0, "基準露頭: 走向・傾斜のある行がありません")
        self.st_status.setText(" / ".join(parts))
