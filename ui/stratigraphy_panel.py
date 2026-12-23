# -*- coding: utf-8 -*-
"""Tab 2: the collapsible "層・境界" panel and the filter that narrows the outcrop table.

The outcrop table stays the single list of outcrops. This panel only shows, per unit and per
contact, how many rows there are and whether a trial was run, and edits the order and the
relation of each contact (``core/stratigraphy.py``). The filter hides table rows with
``setRowHidden``; no row is added or moved, so row numbers in messages stay the same.
"""

import json

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)
from qgis.core import QgsProject
from qgis.gui import QgsCollapsibleGroupBox

from ..core import stratigraphy as strat
from ..core import trial_groups
from .extra_tools import TRIAL_KEY
from .outcrop_table import COL_LABEL
from .theme import mark_hint, mark_status, icon_button

ALL_ROWS = "すべて"
POLICY_KEEP, POLICY_REPLACE, POLICY_ASK = "keep", "replace", "ask"
RELATION_TIPS = {
    strat.CONFORMABLE: "上下の層が連続して重なる（整合）。",
    strat.UNCONFORMABLE: "間に時間の空白がある（不整合）。切断順が大きいほど後から切る。",
    strat.FAULT: "断層で切られる。切断順が大きいほど後から切る。",
    strat.NONE: "未確認、または接していない境界。線は引かない。",
}


class StratigraphyPanelMixin:
    """Methods of the dock for the stratigraphy panel, the table filter and the project copy."""

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------
    def _build_row_filter(self, parent):
        """One row above the outcrop table: show all rows, or only one unit or contact."""
        row = QHBoxLayout()
        row.addWidget(QLabel("表示:", parent))
        self.st_row_filter = QComboBox(parent)
        self.st_row_filter.setToolTip("表の行を、選んだ層・境界のものだけに絞ります（行番号は変わりません）。")
        self.st_row_filter.addItem(ALL_ROWS, None)
        self.st_row_filter.currentIndexChanged.connect(self._apply_row_filter)
        row.addWidget(self.st_row_filter, 1)
        return row

    def _build_stratigraphy_panel(self, parent):
        box = QgsCollapsibleGroupBox("層序", parent)
        box.setSaveCollapsedState(False)
        box.setCollapsed(True)
        self.st_strat_box = box
        layout = QVBoxLayout(box)
        self.st_units_table = self._small_table(["色", "層", "位置", "姿勢"], box, ["", "", "位置のみの露頭数", "姿勢ありの露頭数"])
        self.st_units_table.setToolTip("層は上が新しい順です。")
        self.st_units_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.st_units_table.setSelectionMode(QAbstractItemView.SingleSelection)
        layout.addWidget(self.st_units_table)
        move = QHBoxLayout()
        self.st_unit_up = icon_button(QPushButton(box), "up", "上へ", "選んだ層を新しい側へ動かします。")
        self.st_unit_down = icon_button(QPushButton(box), "down", "下へ", "選んだ層を古い側へ動かします。")
        self.st_unit_up.clicked.connect(lambda: self._move_selected_unit(-1))
        self.st_unit_down.clicked.connect(lambda: self._move_selected_unit(1))
        move.addWidget(self.st_unit_up)
        move.addWidget(self.st_unit_down)
        move.addStretch(1)
        layout.addLayout(move)

        self.st_contacts_table = self._small_table(
            ["境界", "関係", "切断順", "位置", "姿勢", "試行"], box,
            ["", "", "大きいほど後から切る", "位置のみの露頭数", "姿勢ありの露頭数", "この境界で試行を作ったか"],
        )
        self.st_contacts_table.setToolTip("「境界なし」は未確認または接していない境界で、線を引きません。")
        layout.addWidget(self.st_contacts_table)
        self.st_priority_warning = QLabel("", box)
        mark_status(self.st_priority_warning)
        self.st_priority_warning.setWordWrap(True)
        self.st_priority_warning.setVisible(False)
        layout.addWidget(self.st_priority_warning)
        self.st_compose_btn = QPushButton("一括作図", box)
        self.st_compose_btn.setToolTip(
            "層序の全境界を 1 回で作図し、不整合と断層で切った結果を Composite_NN グループに入れます。"
        )
        self.st_compose_btn.clicked.connect(self._on_compose_clicked)
        self.st_recompose_btn = QPushButton("再描画…", box)
        self.st_recompose_btn.setToolTip(
            "composition_NN.json を選び、その層序・露頭・設定のとおりに Composite_NN グループを描き直します。露頭表は変えません。"
        )
        self.st_recompose_btn.clicked.connect(self._on_reload_composition_clicked)
        layout.addWidget(self.st_compose_btn)  # stacked: side by side they are too wide
        layout.addWidget(self.st_recompose_btn)

        self._strat = strat.load_from_project(QgsProject.instance())
        self._strat_busy = False
        self._strat_ready = True
        project = QgsProject.instance()
        project.readProject.connect(self._load_stratigraphy_from_project)
        project.cleared.connect(self._load_stratigraphy_from_project)
        self._refresh_stratigraphy()
        return box

    @staticmethod
    def _small_table(headers, parent, tips):
        table = QTableWidget(0, len(headers), parent)
        table.setHorizontalHeaderLabels(headers)
        for column, tip in enumerate(tips):
            if tip:
                table.horizontalHeaderItem(column).setToolTip(tip)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.horizontalHeader().setMinimumSectionSize(32)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setMaximumHeight(160)
        return table

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    def stratigraphy(self):
        """A copy of the stratigraphy now in the panel."""
        return json.loads(strat.to_text(self._strat))

    def stratigraphy_for_run(self, extra_triples=()):
        """The stratigraphy to record with a trial: the panel's, plus any labels the trial adds."""
        return strat.merge_labels(self._strat, list(extra_triples))

    def set_stratigraphy(self, new):
        """Replace the stratigraphy (checked; ValueError in Japanese if it is not usable)."""
        self._strat = strat.normalise(new)
        self._save_stratigraphy()
        self._refresh_stratigraphy()

    def _save_stratigraphy(self):
        strat.save_to_project(QgsProject.instance(), self._strat)

    def _load_stratigraphy_from_project(self, *_):
        if not getattr(self, "_strat_ready", False):
            return
        self._strat = strat.load_from_project(QgsProject.instance())
        self._refresh_stratigraphy()

    def _registered_labels(self):
        return [u["label"] for u in self._strat["units"]] + [c["label"] for c in self._strat["contacts"]]

    def _trial_targets(self):
        """Labels of the boundaries that a trial in the layer tree was run for."""
        targets = set()
        for group in trial_groups.list_trials(QgsProject.instance().layerTreeRoot()):
            try:
                stored = json.loads(str(group.customProperty(TRIAL_KEY, "") or "{}"))
            except ValueError:
                continue
            target = (stored.get("params") or {}).get("target_boundary")
            if target:
                targets.add(str(target))
        return targets

    def stratigraphy_report(self):
        """Units and contacts with their outcrop counts and trial flag (JSON-ready)."""
        counts = strat.count_outcrops(self._strat, self._table_units())
        done = self._trial_targets()
        units = [
            {**u, "colour": strat.unit_colour(u), **counts["units"][u["label"]]} for u in self._strat["units"]
        ]
        contacts = [
            {
                **c,
                "relation_text": strat.RELATION_TEXT[c["relation"]],
                **counts["contacts"][c["label"]],
                "has_trial": c["label"] in done,
            }
            for c in self._strat["contacts"]
        ]
        return {"units": units, "contacts": contacts}

    # ------------------------------------------------------------------
    # Show
    # ------------------------------------------------------------------
    def _refresh_stratigraphy(self, *_):
        """Follow the table: add any new label, then redraw the lists and the filter."""
        if not getattr(self, "_strat_ready", False) or self._strat_busy:
            return
        merged = strat.merge_labels(self._strat, self._table_units())
        if merged != self._strat:
            self._strat = merged
            self._save_stratigraphy()
        self._strat_busy = True
        try:
            report = self.stratigraphy_report()
            self._fill_units_table(report["units"])
            self._fill_contacts_table(report["contacts"])
            self._show_priority_warning()
            self._fill_filter(report)
            was_closed = self.st_strat_box.isCollapsed()
            if was_closed and self._strat["units"] and not getattr(self, "_strat_opened", False):
                self._strat_opened = True
                self.st_strat_box.setCollapsed(False)
        finally:
            self._strat_busy = False

    def _fill_units_table(self, units):
        table = self.st_units_table
        selected = self._selected_unit()
        table.setRowCount(len(units))
        for row, unit in enumerate(units):
            swatch = QTableWidgetItem("")
            swatch.setBackground(QBrush(QColor(unit["colour"])))
            table.setItem(row, 0, swatch)
            table.setItem(row, 1, QTableWidgetItem(unit["label"]))
            table.setItem(row, 2, QTableWidgetItem(str(unit["positions"])))
            table.setItem(row, 3, QTableWidgetItem(str(unit["attitudes"])))
            if unit["label"] == selected:
                table.selectRow(row)

    def _fill_contacts_table(self, contacts):
        table = self.st_contacts_table
        table.setRowCount(0)  # drops the old cell widgets; none is left over at the corner
        table.setRowCount(len(contacts))
        for row, contact in enumerate(contacts):
            label = contact["label"]
            table.setItem(row, 0, QTableWidgetItem(label))
            combo = QComboBox()  # the table takes it over in setCellWidget
            for key in strat.RELATIONS:
                combo.addItem(strat.RELATION_TEXT[key], key)
                combo.setItemData(combo.count() - 1, RELATION_TIPS[key], Qt.ToolTipRole)
            combo.setCurrentIndex(strat.RELATIONS.index(contact["relation"]))
            combo.currentIndexChanged.connect(lambda _i, l=label, c=combo: self._on_relation_chosen(l, c))
            table.setCellWidget(row, 1, combo)
            spin = QSpinBox()
            spin.setRange(0, strat.MAX_PRIORITY)
            spin.setValue(contact["priority"])
            spin.setEnabled(contact["relation"] in strat.CUTTING)
            spin.setToolTip("不整合・断層で、大きいほど後から切ります。")
            spin.valueChanged.connect(lambda value, l=label: self._on_priority_chosen(l, value))
            table.setCellWidget(row, 2, spin)
            table.setItem(row, 3, QTableWidgetItem(str(contact["positions"])))
            table.setItem(row, 4, QTableWidgetItem(str(contact["attitudes"])))
            table.setItem(row, 5, QTableWidgetItem("あり" if contact["has_trial"] else "なし"))
        # the cutting order only matters once something cuts; without it the relation fits
        table.setColumnHidden(2, not any(c["relation"] in strat.CUTTING for c in contacts))
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)

    def _show_priority_warning(self):
        """Name the cutting contacts that share a cutting order; hidden once none does."""
        clashes = strat.duplicate_priorities(self._strat)
        text = "・".join(f"切断順 {value}: {'、'.join(labels)}" for value, labels in clashes)
        self.st_priority_warning.setText(
            f"切断順が重なっています（{text}）。重なったままでは一括作図できません。どちらかの数を変えてください。" if clashes else ""
        )
        self.st_priority_warning.setVisible(bool(clashes))

    def _fill_filter(self, report):
        combo = self.st_row_filter
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(ALL_ROWS, None)
        for unit in report["units"]:
            combo.addItem(f"層 {unit['label']}", unit["label"])
        for contact in report["contacts"]:
            combo.addItem(f"境界 {contact['label']}", contact["label"])
        index = combo.findData(current) if current is not None else 0
        combo.setCurrentIndex(max(index, 0))
        combo.blockSignals(False)

    # ------------------------------------------------------------------
    # Edit
    # ------------------------------------------------------------------
    def _selected_unit(self):
        rows = self.st_units_table.selectionModel().selectedRows() if self.st_units_table.rowCount() else []
        item = self.st_units_table.item(rows[0].row(), 1) if rows else None
        return item.text() if item is not None else None

    def _move_selected_unit(self, step):
        label = self._selected_unit()
        if label is None:
            return
        self._strat = strat.move_unit(self._strat, label, step)
        self._save_stratigraphy()
        self._refresh_stratigraphy()

    def _on_relation_chosen(self, label, combo):
        if self._strat_busy:
            return
        contact = next(c for c in self._strat["contacts"] if c["label"] == label)
        key = combo.currentData()
        priority = contact["priority"] or 1
        self._strat = strat.set_relation(self._strat, label, key, priority)
        self._save_stratigraphy()
        self._refresh_stratigraphy()

    def _on_priority_chosen(self, label, value):
        if self._strat_busy:
            return
        contact = next(c for c in self._strat["contacts"] if c["label"] == label)
        if contact["relation"] not in strat.CUTTING:
            return
        self._strat = strat.set_relation(self._strat, label, contact["relation"], max(1, value))
        self._save_stratigraphy()
        self._refresh_stratigraphy()

    def _apply_row_filter(self, *_):
        """Hide the table rows that are not of the chosen unit or contact; row numbers stay."""
        wanted = self.st_row_filter.currentData()
        for row in range(self.cv_table.rowCount()):
            self.cv_table.setRowHidden(row, wanted is not None and self._cell(row, COL_LABEL) != wanted)

    # ------------------------------------------------------------------
    # Reloading a trial that has another stratigraphy
    # ------------------------------------------------------------------
    def _resolve_stratigraphy_policy(self, trial_data, policy):
        """``"keep"`` or ``"replace"`` for a trial's stratigraphy; None when the person cancels.

        No question is asked when the trial has none, or the panel has none yet, or both say the
        same. ``policy`` ``"ask"`` shows the dialog; ``"keep"`` and ``"replace"`` never do.
        """
        loaded = trial_data.get("stratigraphy")
        if not loaded or not (loaded.get("units") or loaded.get("contacts")):
            return POLICY_KEEP
        if not (self._strat["units"] or self._strat["contacts"]):
            return POLICY_REPLACE
        if strat.same(loaded, self._strat):
            return POLICY_KEEP
        if policy != POLICY_ASK:
            return policy
        return self._ask_stratigraphy_policy()

    def _ask_stratigraphy_policy(self):
        box = QMessageBox(self)
        box.setWindowTitle("層序の置き換え")
        box.setText("読み込んだ試行の層序が、いまの層序と違います。どうしますか？")
        replace = box.addButton("読み込んだ層序で置き換える", QMessageBox.AcceptRole)
        keep = box.addButton("現在の層序を保つ", QMessageBox.RejectRole)
        cancel = box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(keep)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is replace:
            return POLICY_REPLACE
        if clicked is keep:
            return POLICY_KEEP
        return None if clicked is cancel or clicked is None else POLICY_KEEP
