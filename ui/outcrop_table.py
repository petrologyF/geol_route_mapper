# -*- coding: utf-8 -*-
"""The outcrop table of Tab 2: reading rows, filling them, and the boundary choices."""

import math
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ..core.attitude import (
    parse_attitude,
)
from ..core.attitude_field import DEFAULT_INTEGRATION, DEFAULT_SMOOTHNESS, INTEGRATIONS, SMOOTHNESS
from ..core.boundary_rows import (
    KIND_ATTITUDE,
    KIND_BOUNDARY,
    KIND_TEXT,
    default_attitude_labels,
    infer_kind,
)
from ..core.boundary_rows import KIND as ROW_KIND, LABEL as ROW_LABEL
from ..core.coordinates import (
    parse_latlon,
)
from .common import (
    COORD_LATLON,
    _is_float,
)

# Columns of the outcrop table, left to right. X and Y are latitude and longitude when the
# table is shown in latitude/longitude.
COL_X, COL_Y, COL_Z, COL_STRIKE, COL_DIP, COL_ENABLED, COL_KIND, COL_LABEL = range(8)
VALUE_COLUMNS = (COL_X, COL_Y, COL_Z, COL_STRIKE, COL_DIP)  # the cells that hold typed numbers
# Table columns a pasted block fills, left to right (the check box is skipped).
PASTE_COLUMNS = (*VALUE_COLUMNS, COL_KIND, COL_LABEL)


class OutcropTableMixin:
    """Methods of the dock that read and fill the outcrop table."""

    def _cell(self, row, column):
        item = self.cv_table.item(row, column)
        return item.text().strip() if item is not None else ""

    def _add_table_row(self):
        row = self.cv_table.rowCount()
        self.cv_table.insertRow(row)
        self._set_row_enabled(row, True)

    def _write_cells(self, row, cells):
        """Put ``{column: text}`` into ``row``."""
        for column, text in cells.items():
            self.cv_table.setItem(row, column, QTableWidgetItem(text))

    def _append_row(self, cells):
        """Write ``{column: text}`` into the first empty row (or a new one); return its index."""
        table = self.cv_table
        row = next(
            (r for r in range(table.rowCount()) if not any(self._cell(r, c) for c in VALUE_COLUMNS)),
            table.rowCount(),
        )
        if row == table.rowCount():
            table.insertRow(row)
        self._set_row_enabled(row, True)
        self._write_cells(row, cells)
        return row

    def _row_enabled(self, row):
        item = self.cv_table.item(row, COL_ENABLED)
        if item is None:
            return True
        return item.checkState() != Qt.Unchecked

    def _set_row_enabled(self, row, enabled=True):
        item = self.cv_table.item(row, COL_ENABLED)
        if item is None:
            item = QTableWidgetItem("")
            item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.cv_table.setItem(row, COL_ENABLED, item)
        item.setCheckState(Qt.Checked if enabled else Qt.Unchecked)

    def _fill_table(self, rows, source_crs=None):
        """Fill the table from rows given in ``source_crs``.

        A row is ``(x, y, z, strike, dip)``, optionally followed by ``kind`` and ``label``.
        """
        converted = []
        if rows:
            if source_crs is None or not source_crs.isValid():
                source_crs = self._require_model_crs()
            for row in rows:
                coords = self._coord_texts(row[0], row[1], source_crs)
                values = ["" if v is None else str(v) for v in row[2:5]]
                kind = KIND_TEXT.get(row[ROW_KIND], row[ROW_KIND] or "") if len(row) > ROW_KIND else ""
                label = str(row[ROW_LABEL] or "") if len(row) > ROW_LABEL else ""
                converted.append({COL_X: coords[0], COL_Y: coords[1], COL_Z: values[0],
                                  COL_STRIKE: values[1], COL_DIP: values[2],
                                  COL_KIND: kind, COL_LABEL: label})
        self.cv_table.blockSignals(True)  # one refresh at the end, not one per cell
        try:
            self.cv_table.setRowCount(max(3, len(converted)))
            self.cv_table.clearContents()
            for r_idx in range(self.cv_table.rowCount()):
                self._set_row_enabled(r_idx, True)
            for r_idx, cells in enumerate(converted):
                for c_idx, text in cells.items():
                    self.cv_table.setItem(r_idx, c_idx, QTableWidgetItem(text))
        finally:
            self.cv_table.blockSignals(False)
        self._after_table_change()  # what every cell edit would have triggered, once

    def _after_table_change(self):
        """Refresh everything that follows the table, after rows changed without a cell edit."""
        self._apply_row_filter()
        self._refresh_boundary_choices()
        self._refresh_reference()
        self._show_row_attitude()
        self._on_input_edited()

    def _remove_selected_table_row(self):
        row = self.cv_table.currentRow()
        if row >= 0:
            self._remove_table_row(row)

    def _remove_table_row(self, row):
        """Take out one row; the table keeps at least one."""
        if self.cv_table.rowCount() > 1:
            self.cv_table.removeRow(row)
        else:
            self.cv_table.clearContents()
            self._set_row_enabled(0, True)
        self._after_table_change()

    def _read_curved_rows(self, require_attitudes=False):
        """Read enabled outcrop rows from cv_table, skipping blank/unchecked rows."""
        pts, attitudes, _ = self._read_table_records(require_attitudes=require_attitudes)
        return pts, attitudes

    def _read_table_records(self, require_attitudes=False):
        """Read enabled outcrop rows: points, attitudes and one record per row."""
        pts = []
        attitudes = []
        records = []
        for r in range(self.cv_table.rowCount()):
            if not self._row_enabled(r):
                continue
            texts = []
            for c in VALUE_COLUMNS:
                item = self.cv_table.item(r, c)
                texts.append(item.text().strip() if item is not None else "")

            if all(t == "" for t in texts):
                continue

            if any(t == "" for t in texts[COL_X:COL_Z + 1]):
                raise ValueError(
                    f"露頭テーブル {r + 1} 行目に未入力の座標 (X, Y, Z) があります。"
                )
            try:
                z = float(texts[COL_Z])
                if self._coord_mode == COORD_LATLON:
                    x, y = self._latlon_to_xy(
                        *parse_latlon(texts[COL_X], texts[COL_Y]), self._require_model_crs()
                    )
                else:
                    x, y = float(texts[COL_X]), float(texts[COL_Y])
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    raise ValueError("有限の数値を入力してください。")
            except ValueError as exc:
                raise ValueError(f"露頭テーブル {r + 1} 行目の座標: {exc}") from exc
            pts.append((x, y, z))

            has_strike = texts[COL_STRIKE] != ""
            has_dip = texts[COL_DIP] != ""
            strike = dip = None
            if require_attitudes or has_strike or has_dip:
                combined = has_strike and not has_dip and not _is_float(texts[COL_STRIKE])
                if not (combined or (has_strike and has_dip)):
                    raise ValueError(
                        f"露頭テーブル {r + 1} 行目の走向または傾斜が片方のみ未入力です。"
                    )
                try:
                    strike, dip = parse_attitude(texts[COL_STRIKE], texts[COL_DIP])
                except ValueError as exc:
                    raise ValueError(f"露頭テーブル {r + 1} 行目: {exc}") from exc
                attitudes.append((x, y, z, strike, dip))

            records.append(
                {
                    "row": r + 1,
                    "x": x,
                    "y": y,
                    "z": z,
                    "strike": strike,
                    "dip": dip,
                    "kind_text": self._cell(r, COL_KIND),
                    "label": self._cell(r, COL_LABEL),
                }
            )

        return pts, attitudes, records

    # ------------------------------------------------------------------
    # Boundary model: rows, target boundary and reference attitudes
    # ------------------------------------------------------------------
    def _read_boundary_outcrops(self):
        """Rows ``[x, y, z, strike|None, dip|None, kind, label]`` for the boundary model.

        Raises ValueError naming the table row when a row cannot be used.
        """
        _, _, records = self._read_table_records()
        rows = []
        for record in records:
            number = record["row"]
            try:
                kind = infer_kind(record["kind_text"], record["label"])
            except ValueError as exc:
                raise ValueError(f"露頭テーブル {number} 行目: {exc}") from exc
            if not kind:
                raise ValueError(
                    f"露頭テーブル {number} 行目の種別と区分が空です。"
                    "区分（A/B や A）か種別（境界／姿勢）を入力してください。"
                )
            if kind == KIND_ATTITUDE and record["strike"] is None:
                raise ValueError(
                    f"露頭テーブル {number} 行目（種別: 姿勢）に走向・傾斜がありません。"
                    "入力するか、この行の「使用」を外してください。"
                )
            rows.append(
                [record["x"], record["y"], record["z"], record["strike"], record["dip"], kind, record["label"], number]
            )
        return rows

    def _build_boundary_choices(self, parent):
        """Target boundary combo and the reference attitude check boxes."""
        panel = QWidget(parent)
        form = QFormLayout(panel)
        form.setContentsMargins(0, 0, 0, 0)
        self.bd_target = QComboBox(panel)
        self.bd_target.setToolTip("線を引く境界。表の種別「境界」の区分から選びます。")
        form.addRow("境界:", self.bd_target)
        self.bd_labels_box = QWidget(panel)
        QVBoxLayout(self.bd_labels_box).setContentsMargins(0, 0, 0, 0)
        form.addRow("参照姿勢:", self.bd_labels_box)
        self.bd_smoothness = QComboBox(panel)
        for key, (text, _, _) in SMOOTHNESS.items():
            self.bd_smoothness.addItem(text, key)
        self.bd_smoothness.setCurrentIndex(self.bd_smoothness.findData(DEFAULT_SMOOTHNESS))
        self.bd_smoothness.setToolTip(
            "局所: 近くの露頭の向きに敏感（ノイズも拾う）。標準: 折衷。\n"
            "平滑: 広域の緩い曲がりだけを残す。ほぼ平面: 参考姿勢の平均で 1 枚の平面。"
        )
        form.addRow("滑らかさ:", self.bd_smoothness)
        self.bd_integration = QComboBox(panel)
        for key, text in INTEGRATIONS.items():
            self.bd_integration.addItem(text, key)
        self.bd_integration.setCurrentIndex(self.bd_integration.findData(DEFAULT_INTEGRATION))
        self.bd_integration.setToolTip(
            "面の作り方。直線積分: 各境界点から直線に沿って勾配を積分する（既定）。\n"
            "Poisson 積分: 格子全体で勾配に合う面を最小二乗で解く。ほぼ平面でノイズがあるとき、滑らかな面になりやすい。\n"
            "緩い褶曲の合成テストでは、直線積分より誤差が大きかった。両方の試行を作って重ねて比べられます。"
        )
        form.addRow("補間:", self.bd_integration)
        self.bd_suppress = QCheckBox("外れ値を抑える", panel)
        self.bd_suppress.setChecked(True)
        self.bd_suppress.setToolTip(
            "周囲の姿勢から大きくずれた姿勢の重みを下げます（消しはしません）。\n"
            "ずれた姿勢は警告で行番号を示します。参考姿勢が 3 点以下のときは下げません。"
        )
        form.addRow(self.bd_suppress)
        self._bd_refreshing = False
        self.bd_target.currentIndexChanged.connect(self._on_target_chosen)
        self.cv_table.itemChanged.connect(self._refresh_boundary_choices)
        self._refresh_boundary_choices()
        return panel

    def _table_units(self):
        """``(kind, label, has_attitude)`` of each enabled row, read without validating."""
        units = []
        for r in range(self.cv_table.rowCount()):
            if not self._row_enabled(r):
                continue
            label = self._cell(r, COL_LABEL)
            try:
                kind = infer_kind(self._cell(r, COL_KIND), label)
            except ValueError:
                kind = ""
            if label:
                units.append((kind, label, self._cell(r, COL_STRIKE) != ""))
        return units

    def _refresh_boundary_choices(self, *_):
        """Follow the table: list its boundaries and attitude labels."""
        if self._bd_refreshing:
            return
        units = self._table_units()
        targets = list(dict.fromkeys(label for kind, label, _ in units if kind == KIND_BOUNDARY))
        previous = self.bd_target.currentText()
        self._bd_refreshing = True
        try:
            self.bd_target.clear()
            self.bd_target.addItems(targets)
            if previous in targets:
                self.bd_target.setCurrentText(previous)
            self._rebuild_reference_checks(units, keep_choice=previous in targets)
        finally:
            self._bd_refreshing = False
        self._refresh_stratigraphy()

    def _on_target_chosen(self, *_):
        if not self._bd_refreshing:
            self._rebuild_reference_checks(self._table_units(), keep_choice=False)

    def _rebuild_reference_checks(self, units, keep_choice):
        """One check box per label that has readings; the defaults are the units beside the target."""
        layout = self.bd_labels_box.layout()
        before = {box.text(): box.isChecked() for box in self.bd_labels_box.findChildren(QCheckBox)}
        while layout.count():
            old = layout.takeAt(0).widget()
            old.hide()
            old.setParent(None)  # gone from findChildren at once, not when the event loop returns
            old.deleteLater()
        pseudo = [
            [0.0, 0.0, 0.0, 0.0 if has else None, 0.0 if has else None, kind, label]
            for kind, label, has in units
        ]
        defaults = default_attitude_labels(pseudo, self.bd_target.currentText())
        for label in dict.fromkeys(label for _, label, has in units if has):
            box = QCheckBox(label, self.bd_labels_box)
            box.setChecked(before[label] if keep_choice and label in before else label in defaults)
            layout.addWidget(box)

    def _selected_reference_labels(self):
        return [box.text() for box in self.bd_labels_box.findChildren(QCheckBox) if box.isChecked()]

    def _restore_boundary_choice(self, target, labels, smoothness=None, suppress=True, integration=None):
        """Select ``target``, ``labels`` and smoothness again (used when a trial is reloaded)."""
        self.bd_target.setCurrentText(target or "")
        index = self.bd_smoothness.findData(smoothness or DEFAULT_SMOOTHNESS)
        self.bd_smoothness.setCurrentIndex(max(index, 0))
        self.bd_suppress.setChecked(bool(suppress))
        self.bd_integration.setCurrentIndex(max(self.bd_integration.findData(integration or DEFAULT_INTEGRATION), 0))
        if labels is not None:
            for box in self.bd_labels_box.findChildren(QCheckBox):
                box.setChecked(box.text() in labels)
