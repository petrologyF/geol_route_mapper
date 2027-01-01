# -*- coding: utf-8 -*-
"""Tab 2, sub-tab 1: the three steps (data in, layers and table, model) and their order.

The steps never disable each other: every one stays usable, and a missing condition is told by
a one-line hint and by the checks when the model runs.
"""

from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)
from qgis.gui import QgsCollapsibleGroupBox

from ..core.trial_style import BOUNDARY_COLOUR, CONTOUR_COLOUR
from .common import COORD_LATLON, COORD_PROJECTED, _shrinkable, colour_button
from .outcrop_table import COL_ENABLED, COL_LABEL
from .theme import mark_hint

IMPORT_CLOSED, IMPORT_OPEN = "データから読込 ▸", "データから読込 ▾"


class ModelLayoutMixin:
    """Builders of the input sub-tab, one per step."""

    def _build_input_scroll(self):
        """Sub-tab 1: outcrop data, layers and table, then the model with its detail settings."""
        scroll = QScrollArea(self.st_subtabs)
        scroll.setWidgetResizable(True)
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setSpacing(8)
        # The detail settings are built first: the table and the pickers read the coordinate
        # mode and the declination while they are built.
        self._build_detail_box(tab)
        vbox.addWidget(self._build_data_step(tab))
        vbox.addWidget(self._build_table_step(tab))
        vbox.addWidget(self._build_model_step(tab))
        vbox.addStretch(1)
        scroll.setWidget(tab)
        return scroll

    @staticmethod
    def _collapsible(title, parent, collapsed=True):
        box = QgsCollapsibleGroupBox(title, parent)
        box.setSaveCollapsedState(False)
        box.setCollapsed(collapsed)
        return box

    # ------------------------------------------------------------------
    # 1. Data in
    # ------------------------------------------------------------------
    def _build_data_step(self, parent):
        """Two entrances side by side: click on the map, or read from data (opens a panel)."""
        box = QGroupBox("1. 露頭データ", parent)
        column = QVBoxLayout(box)
        row = QHBoxLayout()
        row.addWidget(self._build_pick_button(box), 1)
        self.im_toggle_btn = QPushButton(IMPORT_CLOSED, box)
        self.im_toggle_btn.setCheckable(True)
        self.im_toggle_btn.setToolTip("QGIS の点レイヤ・ファイル・GeoTrail から、露頭を表に読み込みます。")
        self.im_toggle_btn.toggled.connect(self._toggle_import_panel)
        row.addWidget(self.im_toggle_btn, 1)
        column.addLayout(row)
        column.addWidget(self._build_import_box(box))
        return box

    def _toggle_import_panel(self, opened):
        self.im_panel.setVisible(opened)
        self.im_toggle_btn.setText(IMPORT_OPEN if opened else IMPORT_CLOSED)

    # ------------------------------------------------------------------
    # 2. Layers, boundaries and the outcrop table
    # ------------------------------------------------------------------
    def _build_table_step(self, parent):
        box = QGroupBox("2. 層・境界と露頭表", parent)
        column = QVBoxLayout(box)
        column.addLayout(self._build_row_filter(box))
        column.addWidget(self._build_table(box))
        column.addLayout(self._build_table_buttons(box))
        hint = QLabel("表は直接編集できます。境界の走向・傾斜は空でかまいません。", box)
        mark_hint(hint)
        column.addWidget(hint)
        column.addWidget(self._build_row_attitude(box))
        column.addWidget(self._build_stratigraphy_panel(box))
        return box

    def _build_table(self, parent):
        table = self.cv_table = QTableWidget(3, 8, parent)
        table.setMinimumHeight(224)  # header and about six rows
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(COL_ENABLED, QHeaderView.ResizeToContents)
        header.moveSection(COL_ENABLED, COL_LABEL)  # the "use" check box is shown last
        for r in range(table.rowCount()):
            self._set_row_enabled(r, True)
        table.itemChanged.connect(self._split_table_pair)
        return table

    def _build_table_buttons(self, parent):
        row = QHBoxLayout()
        buttons = (
            ("行を追加", None, self._add_table_row),
            ("選択行削除", None, self._remove_selected_table_row),
            ("全消去", None, self._clear_table),
            ("標高を補完", "空の標高を DEM から補完します。", self._fill_elevations),
        )
        for text, tip, callback in buttons:
            button = QPushButton(text, parent)
            if tip:
                button.setToolTip(tip)
            button.clicked.connect(callback)
            row.addWidget(button)
        return row

    # ------------------------------------------------------------------
    # 3. Model
    # ------------------------------------------------------------------
    def _build_model_step(self, parent):
        """The model (boundary + surrounding attitudes, or one plane), then the detail settings."""
        box = QGroupBox("3. モデル", parent)
        column = QVBoxLayout(box)
        self.st_radio_planar = QRadioButton("平面（基準にする 1 露頭）", box)
        self.st_radio_planar.setToolTip("基準の露頭の走向・傾斜から、1 枚の平面で解析します。")
        self.st_radio_curved = QRadioButton("境界＋周囲姿勢", box)
        self.st_radio_curved.setToolTip(
            "対象境界の露頭（位置）を通り、周囲の姿勢の平均に沿って境界面を引きます。角度ではなく法線を平均します。"
        )
        self.st_radio_curved.setChecked(True)
        column.addWidget(self.st_radio_planar)
        column.addWidget(self.st_radio_curved)
        self.pl_method_panel = self._build_planar_method_panel(box)
        self.cv_method_panel = self._build_curved_method_panel(box)
        column.addWidget(self.pl_method_panel)
        column.addWidget(self.cv_method_panel)
        column.addWidget(self._build_model_range(box))
        column.addWidget(self._detail_box)
        self.st_radio_planar.toggled.connect(lambda checked: self._show_model_page(0 if checked else 1))
        self._show_model_page(1)
        return box

    def _build_model_range(self, parent):
        """Where the contours and boundaries are drawn; empty is the whole DEM."""
        selector = self.st_range = self._make_range("モデル範囲", self.st_dem_combo, parent)
        selector.setToolTip("地層等高線・境界線を作図する範囲です。絞ると速くなります。")
        selector.add_choice("ベースマップと同じ", lambda: self._use_basemap_extent(selector), key="basemap")
        return selector

    def _build_curved_method_panel(self, parent):
        panel = QWidget(parent)
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.addWidget(self._build_boundary_choices(panel))
        return panel

    def _build_planar_method_panel(self, parent):
        panel = QWidget(parent)
        form = QFormLayout(panel)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("基準露頭:", self._build_reference_combo(panel))
        self.cv_table.itemChanged.connect(self._refresh_reference)
        return panel

    # ------------------------------------------------------------------
    # Detail settings (closed; the title shows the values)
    # ------------------------------------------------------------------
    def _build_detail_box(self, parent):
        box = self._detail_box = self._collapsible("詳細設定", parent)
        form = QFormLayout(box)
        self.st_coord_mode = QComboBox(box)
        self.st_coord_mode.addItem("緯度経度 (WGS84 / JGD2011)", COORD_LATLON)
        self.st_coord_mode.addItem("DEM の座標系 (X, Y: m)", COORD_PROJECTED)
        _shrinkable(self.st_coord_mode)
        form.addRow("座標の表示:", self.st_coord_mode)
        form.addRow("磁気偏角 (西偏):", self._build_declination(box))
        self.st_coord_label = QLabel(box)
        self.st_coord_label.setWordWrap(True)
        form.addRow(self.st_coord_label)
        form.addRow("地層等高線間隔:", self._build_interval_row(box))
        tip = "次に作る試行の色です。試行の JSON に保存し、再描画でも使います。"
        self.st_contour_colour = colour_button(box, CONTOUR_COLOUR, "地層等高線の色", tip)
        form.addRow("地層等高線の色:", self.st_contour_colour)
        self.st_boundary_colour = colour_button(box, BOUNDARY_COLOUR, "地質境界線の色", tip)
        form.addRow("地質境界線の色:", self.st_boundary_colour)
        self.st_declination.valueChanged.connect(self._update_detail_title)
        self.st_contour_interval.valueChanged.connect(self._update_detail_title)
        self._update_detail_title()
        return box

    def _build_declination(self, parent):
        spin = self.st_declination = QDoubleSpinBox(parent)
        spin.setRange(-30.0, 30.0)
        spin.setDecimals(1)
        spin.setSingleStep(0.5)
        spin.setSuffix(" °")
        spin.setToolTip(
            "走向が磁北基準のとき、偏角を西偏を正で入力します（国土地理院の値）。\n"
            "クリノメーターで補正済みなら 0 にします。投影座標の真北とのずれは自動で補正します。"
        )
        return spin

    def _build_interval_row(self, parent):
        row = QHBoxLayout()
        spin = self.st_contour_interval = QDoubleSpinBox(parent)
        spin.setRange(1.0, 500.0)
        spin.setValue(10.0)
        spin.setSuffix(" m")
        button = self.st_sync_interval_btn = QPushButton("ベースマップと同じ", parent)
        button.setToolTip("Tab 1 の主曲線間隔と同じ値に揃えます（地形等高線と地層境界の交点で一致します）。")
        button.clicked.connect(lambda: spin.setValue(self.bm_contour_interval.value()))
        row.addWidget(spin, 1)
        row.addWidget(button)
        return row

    def _update_detail_title(self, *_):
        """Show the declination and the interval in the title, so a closed box still tells them."""
        value = self.st_declination.value()
        side = "W" if value > 0 else "E" if value < 0 else ""
        declination = f"{side}{abs(value):g}°" if side else "0°"
        interval = self.st_contour_interval.value()
        self._detail_box.setTitle(f"詳細設定（偏角 {declination}・間隔 {interval:g} m）")
