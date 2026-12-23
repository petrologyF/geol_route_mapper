# -*- coding: utf-8 -*-
"""Tab 3: pick layers, pick a format, run (vector, MBTiles or print layout)."""

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QMessageBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsProject,
)
from ..core import map_layers
from ..core import layer_select, map_legend, north_mark, print_layout, trial_groups
from ..core.exporter import (
    export_layers_to_vector,
    export_to_mbtiles,
)
from ..core.roads import (
    credits_of,
    is_road_layer,
    write_mbtiles_attribution,
)
from ..core.utils import (
    log_error,
    notify_user,
)
from ..core import basemap_generator, outcrop_points, stratigraphy
from .common import _style_primary
from .theme import mark_hint, icon_button

# Shown only when the core underneath has the feature.
FINE_CONTOURS = hasattr(basemap_generator, "print_contour_layers")
SYMBOL_MODES = getattr(outcrop_points, "SYMBOL_COLOUR_MODES", ())
SYMBOL_MODE_LABELS = {"black_dot": "黒＋地層色の点", "unit": "地層色", "black": "黒"}

KIND_TAG = {"vector": "[ベクタ]", "raster": "[ラスタ]"}
FORMATS = (
    ("vector", "ベクタ（GeoJSON / FlatGeobuf）", "選んだレイヤを出力"),
    ("mbtiles", "MBTiles（オフライン地図）", "MBTiles を出力"),
    ("print", "印刷レイアウト", "印刷図を作成"),
)
TRIAL_PREFIXES = ("Trial_", "試行_", "Model_", "Composite_")
ROLE_ID, ROLE_GROUP, ROLE_KIND = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2


class ExportTabMixin:
    # ------------------------------------------------------------------
    # Step 1: layer list (shared by every format)
    # ------------------------------------------------------------------
    def _export_entries(self):
        """``(label, layer, top-level group name)`` for every vector and raster layer."""
        entries = []
        root = QgsProject.instance().layerTreeRoot()
        for node in root.findLayers():
            layer = node.layer()
            if layer is None or layer_select.kind_of(layer) == "other" or map_layers.is_guide(layer):
                continue
            top = node.parent()
            while top is not None and top.parent() is not None and top.parent() is not root:
                top = top.parent()
            group = top.name() if top is not None and top is not root else ""
            entries.append((f"{KIND_TAG[layer_select.kind_of(layer)]} {layer.name()}", layer, group))
        return entries

    def _export_leaf_items(self):
        """Every layer row of the tree (group rows excluded), top to bottom."""
        tree = self.ex_layer_list
        leaves = []
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            if top.childCount() == 0 and top.data(0, ROLE_ID) is not None:
                leaves.append(top)
            leaves += [top.child(j) for j in range(top.childCount())]
        return leaves

    def _refresh_export_list(self):
        """Rebuild the tree (one checkable row per group); layers the user ticked stay ticked."""
        tree = getattr(self, "ex_layer_list", None)
        if tree is None:
            return
        ticked = self._ticked_ids()
        tree.blockSignals(True)
        tree.clear()
        parents = {}
        for label, layer, group in self._export_entries():
            if group and group not in parents:
                parent = QTreeWidgetItem(tree, [group])
                parent.setFlags(parent.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                parent.setCheckState(0, Qt.Unchecked)
                parents[group] = parent
            item = QTreeWidgetItem(parents[group] if group else tree, [label])
            item.setFlags((item.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsAutoTristate)
            item.setData(0, ROLE_ID, layer.id())
            item.setData(0, ROLE_GROUP, group)
            item.setData(0, ROLE_KIND, layer_select.kind_of(layer))
            item.setCheckState(0, Qt.Checked if layer.id() in ticked else Qt.Unchecked)
        tree.expandAll()
        tree.blockSignals(False)
        self._update_export_state()

    def _ticked_ids(self):
        return {
            item.data(0, ROLE_ID)
            for item in self._export_leaf_items()
            if item.checkState(0) == Qt.Checked
        }

    def _tick_export_layers(self, wanted):
        """Tick the layers for which ``wanted(item)`` is true; untick the rest."""
        tree = self.ex_layer_list
        tree.blockSignals(True)
        for item in self._export_leaf_items():
            item.setCheckState(0, Qt.Checked if wanted(item) else Qt.Unchecked)
        tree.blockSignals(False)
        self._update_export_state()

    def _check_export_groups(self, prefixes):
        """Tick the layers of groups whose name starts with a prefix; untick the rest."""
        self._tick_export_layers(
            lambda item: bool(prefixes)
            and (item.data(0, ROLE_GROUP) or "").startswith(tuple(prefixes))
        )

    def _shown_ids(self):
        return {l.id() for l in layer_select.visible_layers(QgsProject.instance())}

    def _check_visible_trials(self):
        shown = self._shown_ids()
        self._tick_export_layers(
            lambda item: (item.data(0, ROLE_GROUP) or "").startswith(TRIAL_PREFIXES)
            and item.data(0, ROLE_ID) in shown
        )

    def _check_visible_layers(self):
        shown = self._shown_ids()
        self._tick_export_layers(lambda item: item.data(0, ROLE_ID) in shown)

    def _export_layers(self, kind=None):
        """Layers the user ticked, top to bottom (never implied by visibility)."""
        project = QgsProject.instance()
        ticked = self._ticked_ids()
        layers = [l for l in layer_select.tree_layers(project) if l.id() in ticked]
        if kind is not None:
            layers = [l for l in layers if layer_select.kind_of(l) == kind]
        return layers

    def _update_export_state(self, *_):
        """Summary line, road credit note, vector note and the run button."""
        if not hasattr(self, "ex_run_btn"):
            return
        if hasattr(self, "pr_count_label"):
            self._refresh_page_label()
        layers = self._export_layers()
        vectors = sum(1 for l in layers if layer_select.kind_of(l) == "vector")
        other = len(layers) - vectors
        self.ex_summary.setText(f"選択中: {len(layers)} 件（ベクタ {vectors} / ラスタ {other}）")
        self.ex_road_note.setVisible(any(is_road_layer(l) for l in layers))
        self.ex_vector_note.setText(
            "全地物を出力します（範囲では絞りません）。"
            + (f" ラスタ {other} 件は対象外です。" if other else "")
        )
        self._update_print_count()

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------
    def _build_export_tab(self):
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setSpacing(8)
        vbox.addWidget(self._build_layer_box(tab))
        vbox.addWidget(self._build_format_box(tab))
        self.ex_credit_reminder = QLabel(
            "出典と偏角を明記", tab
        )
        self.ex_credit_reminder.setToolTip("共有・印刷するときは、出典（OSM・国土地理院・DEM）と磁気偏角を明記してください。")
        mark_hint(self.ex_credit_reminder)
        vbox.addWidget(self.ex_credit_reminder)
        vbox.addStretch(1)
        # The main action sits under the scroll area, like on the other tabs (main_dock places it).
        self.ex_run_btn = QPushButton()
        _style_primary(self.ex_run_btn)
        self._connect_export_signals()
        self._on_format_changed()
        QTimer.singleShot(0, self._on_format_changed)  # again once the theme has set the fonts
        return tab

    def _build_layer_box(self, tab):
        box = QGroupBox("1. レイヤ", tab)
        layout = QVBoxLayout(box)
        self.ex_layer_list = QTreeWidget(box)
        self.ex_layer_list.setHeaderHidden(True)
        self.ex_layer_list.setMinimumHeight(140)
        self.ex_layer_list.setMaximumHeight(220)
        layout.addWidget(self.ex_layer_list)
        grid = QGridLayout()  # two by two, so that the dock can stay narrow
        for index, (text, action) in enumerate((
            ("ベースマップ", lambda: self._check_export_groups(("Basemap",))),
            ("試行", self._check_visible_trials),
            ("表示中", self._check_visible_layers),
            ("解除", lambda: self._check_export_groups(())),
        )):
            button = QPushButton(text, box)
            button.clicked.connect(lambda _=False, a=action: a())
            grid.addWidget(button, index // 2, index % 2)
        layout.addLayout(grid)
        self.ex_summary = QLabel(box)
        layout.addWidget(self.ex_summary)
        self.ex_road_note = QLabel(
            "道路データを含む", box
        )
        self.ex_road_note.setToolTip("共有するときは、道路データの出典を明記してください。")
        mark_hint(self.ex_road_note)
        layout.addWidget(self.ex_road_note)
        return box

    def _build_format_box(self, tab):
        box = QGroupBox("2. 形式", tab)
        layout = QVBoxLayout(box)
        self.ex_format = QComboBox(box)
        for key, label, _ in FORMATS:
            self.ex_format.addItem(label, key)
        layout.addWidget(self.ex_format)
        # One range selector for MBTiles and print; it lives outside the stack.
        self.ex_range = self._make_range("範囲", self.ex_mb_dem_combo, box)
        self.ex_range.add_action(
            "ベースマップと同じ", lambda: self._use_basemap_extent(self.ex_range)
        )
        layout.addWidget(self.ex_range)
        self.ex_pages = QStackedWidget(box)
        self.ex_pages.addWidget(self._build_vector_page())
        self.ex_pages.addWidget(self._build_mbtiles_page())
        self.ex_pages.addWidget(self._build_print_page())
        layout.addWidget(self.ex_pages)
        return box

    def _build_vector_page(self):
        page = QWidget()
        form = QFormLayout(page)
        self.ex_vector_format = QComboBox(page)
        self.ex_vector_format.addItems(["GeoJSON", "FlatGeobuf"])
        form.addRow("形式:", self.ex_vector_format)
        dir_row = QHBoxLayout()
        self.ex_geojson_dir = QLineEdit(page)
        self.ex_geojson_dir.setPlaceholderText("出力先フォルダを選択...")
        dir_btn = icon_button(QPushButton(page), "folder", "参照...")
        dir_btn.clicked.connect(self._browse_geojson_dir)
        dir_row.addWidget(self.ex_geojson_dir)
        dir_row.addWidget(dir_btn)
        form.addRow("出力先:", dir_row)
        self.ex_vector_note = QLabel(page)
        mark_hint(self.ex_vector_note)
        form.addRow(self.ex_vector_note)
        page.setToolTip("EPSG:4326、UTF-8、スタイル属性付きで出力します。")
        return page

    def _build_mbtiles_page(self):
        page = QWidget()
        form = QFormLayout(page)
        self.ex_z_min = QSpinBox(page)
        self.ex_z_min.setRange(0, 22)
        self.ex_z_min.setValue(12)
        form.addRow("最小ズーム:", self.ex_z_min)
        self.ex_z_max = QSpinBox(page)
        self.ex_z_max.setRange(0, 22)
        self.ex_z_max.setValue(20)
        form.addRow("最大ズーム:", self.ex_z_max)
        row = QHBoxLayout()
        self.ex_mbtiles_path = QLineEdit(page)
        self.ex_mbtiles_path.setPlaceholderText("出力 .mbtiles ファイルパス...")
        button = icon_button(QPushButton(page), "folder", "参照...")
        button.clicked.connect(self._browse_mbtiles_path)
        row.addWidget(self.ex_mbtiles_path)
        row.addWidget(button)
        form.addRow("出力先:", row)
        return page

    def _build_print_page(self):
        page = QWidget()
        page.setToolTip("白黒で印刷して現地で書き込むための、QGIS の印刷レイアウトを作ります。")
        form = QFormLayout(page)
        self.pr_paper = QComboBox(page)
        self.pr_paper.addItems(list(print_layout.PAPERS))
        form.addRow("用紙:", self.pr_paper)
        self.pr_orientation = QComboBox(page)
        self.pr_orientation.addItem("縦", False)
        self.pr_orientation.addItem("横", True)
        form.addRow("向き:", self.pr_orientation)
        self.pr_scale = QComboBox(page)
        self.pr_scale.setEditable(True)
        for value in print_layout.SCALES:
            self.pr_scale.addItem(f"1:{value:,}", value)
        self.pr_scale.setCurrentIndex(1)  # 1:5,000
        form.addRow("縮尺:", self.pr_scale)
        self.pr_title = QLineEdit(page)
        self.pr_title.setPlaceholderText("空欄なら「地質図」（地層がないときは欄なし）")
        self.pr_title.setToolTip("地図の右の欄に書くタイトル。地層ポリゴンを含むときは凡例も同じ欄に出ます。")
        form.addRow("タイトル:", self.pr_title)
        self.pr_count_label = QLabel(page)
        form.addRow(self.pr_count_label)
        self.pr_decl_label = QLabel(page)
        self.pr_decl_label.setToolTip("北マークの磁北は、Tab 2 の「磁気偏角」から取ります。")
        form.addRow(self.pr_decl_label)
        self._add_print_options(page, form)
        return page

    def _add_print_options(self, page, form):
        if FINE_CONTOURS:
            self.pr_fine_contours = QCheckBox("1 m 等高線", page)
            self.pr_fine_contours.setChecked(True)
            self.pr_fine_contours.setToolTip("調査用。ベースマップの補助曲線を印刷図にだけ入れます。画面の表示は変わりません。")
            form.addRow(self.pr_fine_contours)

    def _add_symbol_mode_row(self, column, parent):
        """The mark colour choice under the outcrop table (only when the core has modes)."""
        if not SYMBOL_MODES:
            return
        self.st_symbol_mode = QComboBox(parent)
        for mode in SYMBOL_MODES:
            self.st_symbol_mode.addItem(SYMBOL_MODE_LABELS.get(mode, mode), mode)
        self.st_symbol_mode.setToolTip("走向傾斜の記号の色です。地図の画面と印刷の両方に効きます。")
        self.st_symbol_mode.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.st_symbol_mode.setMinimumContentsLength(6)
        self.st_symbol_mode.activated.connect(self._on_symbol_mode)
        row = QHBoxLayout()
        row.addWidget(QLabel("記号色:", parent))
        row.addWidget(self.st_symbol_mode, 1)
        column.addLayout(row)

    def _on_symbol_mode(self, *_):
        colours = stratigraphy.unit_colour_map(self.stratigraphy())
        outcrop_points.restyle_marks(self.st_symbol_mode.currentData(), colours)
        self._refresh_markers()

    def _sync_symbol_mode(self):
        """Show the project's mode, which a script or another project may have set."""
        combo = getattr(self, "st_symbol_mode", None)
        if combo is not None:
            combo.setCurrentIndex(combo.findData(outcrop_points.symbol_mode()))

    def _print_extras(self):
        """Print options that only some versions of the core accept."""
        return {"fine_contours": self.pr_fine_contours.isChecked()} if FINE_CONTOURS else {}

    def _connect_export_signals(self):
        self.ex_layer_list.itemChanged.connect(self._update_export_state)
        self.ex_format.currentIndexChanged.connect(self._on_format_changed)
        self.ex_run_btn.clicked.connect(self._on_run_export)
        for combo in (self.pr_paper, self.pr_orientation):
            combo.currentIndexChanged.connect(self._update_print_count)
        self.pr_scale.currentTextChanged.connect(self._update_print_count)
        self.pr_title.textChanged.connect(self._update_print_count)
        self.ex_range.changed.connect(self._update_print_count)
        self.st_declination.valueChanged.connect(self._update_decl_label)
        self.dem_combo.layerChanged.connect(self._update_print_count)
        self.iface.mapCanvas().extentsChanged.connect(self._update_print_count)

    def _current_format(self):
        return self.ex_format.currentData()

    def _on_format_changed(self, *_):
        key = self._current_format()
        index = [f[0] for f in FORMATS].index(key)
        self.ex_pages.setCurrentIndex(index)
        page = self.ex_pages.widget(index)
        for i in range(self.ex_pages.count()):  # the stack is only as tall as its page
            policy = QSizePolicy.Preferred if i == index else QSizePolicy.Ignored
            self.ex_pages.widget(i).setSizePolicy(policy, policy)
        layout = page.layout()
        wide = layout.totalHeightForWidth(max(self.ex_pages.width(), 240)) if layout.hasHeightForWidth() else 0
        self.ex_pages.setFixedHeight(max(page.sizeHint().height(), layout.totalSizeHint().height(), wide))
        self.ex_range.setVisible(key != "vector")
        self.ex_run_btn.setText(FORMATS[index][2])
        self._sync_symbol_mode()
        self._update_print_count()

    def _on_run_export(self):
        {
            "vector": self._on_export_vector,
            "mbtiles": self._on_export_mbtiles,
            "print": self._on_create_print_layout,
        }[self._current_format()]()

    # ------------------------------------------------------------------
    # Print layout
    # ------------------------------------------------------------------
    def _print_scale(self):
        """Scale denominator typed or chosen, or None if it is not a number."""
        text = self.pr_scale.currentText().replace(",", "").replace("，", "")
        text = text.split(":")[-1].strip()
        try:
            value = int(float(text))
        except ValueError:
            return None
        return value if value > 0 else None

    def _print_area(self):
        """``((xmin, ymin, xmax, ymax), crs)`` in metres to cover, or None.

        The shared range if set, else the whole DEM, else the map view.
        """
        canvas = self.iface.mapCanvas()
        return print_layout.resolve_print_area(
            self.dem_combo.currentLayer(),
            self.ex_range.extent,
            (canvas.extent(), canvas.mapSettings().destinationCrs()),
        )

    def _print_plan(self):
        """``(rows, cols)`` for the current choices, or None."""
        area, scale = self._print_area(), self._print_scale()
        if area is None or scale is None:
            return None
        (x0, y0, x1, y1), _ = area
        panel = map_legend.panel_width(QgsProject.instance(), self._export_layers(), self._print_title())
        return print_layout.plan_pages(
            x1 - x0, y1 - y0, scale, self.pr_paper.currentText(), self.pr_orientation.currentData(), panel=panel
        )

    def _print_title(self):
        return self.pr_title.text().strip() or None

    def _update_decl_label(self, *_):
        self.pr_decl_label.setText(f"偏角: {north_mark.declination_phrase(self.st_declination.value())}")

    def _update_print_count(self, *_):
        if not hasattr(self, "ex_run_btn"):
            return
        plan = self._refresh_page_label()
        self._update_decl_label()
        self.ex_run_btn.setEnabled(self._current_format() != "print" or plan is not None)

    def _refresh_page_label(self):
        """Show the planned page count (ticked polygons narrow the map); returns the plan or None."""
        try:
            plan = self._print_plan()
        except Exception:  # no usable range yet (no DEM, odd CRS): only the label is affected
            plan = None
        self.pr_count_label.setText(
            "予定: 範囲または縮尺を確認してください" if plan is None else print_layout.plan_text(*plan)
        )
        return plan

    def _confirm_many_pages(self, plan):
        QApplication.restoreOverrideCursor()
        try:
            answer = QMessageBox.question(
                self,
                "印刷レイアウト",
                f"{plan[0] * plan[1]} 枚になります。作成しますか？\n"
                "縮尺を小さくするか、範囲を絞ると枚数が減ります。",
            )
        finally:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        return answer == QMessageBox.Yes

    def _need_layers(self, layers, what):
        if layers:
            return True
        notify_user(
            self.iface,
            "GeolRouteMapper",
            f"{what}レイヤが選ばれていません。「1. 出力するレイヤ」でチェックを入れてください。",
            level=Qgis.Warning,
        )
        return False

    def _on_create_print_layout(self):
        layers = self._export_layers()
        if not self._need_layers(layers, "印刷する"):
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            area, scale = self._print_area(), self._print_scale()
            plan = self._print_plan()
            if plan is None:
                raise ValueError("対象範囲と縮尺を確認してください。")
            if print_layout.needs_confirmation(*plan) and not self._confirm_many_pages(plan):
                return
            layout = print_layout.create_print_layout(
                QgsProject.instance(),
                area[0],
                area[1],
                self.pr_paper.currentText(),
                self.pr_orientation.currentData(),
                scale,
                **self._print_extras(),
                layers=layers,
                declination_west_deg=self.st_declination.value(),
                title=self._print_title(),
            )
            self.iface.openLayoutDesigner(layout)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"印刷レイアウト「{layout.name()}」を作成しました（{print_layout.plan_text(*plan)[4:]}）。",
                level=Qgis.Success,
            )
        except Exception as exc:
            log_error("Print layout failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"印刷レイアウトの作成エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    # ------------------------------------------------------------------
    # Vector and MBTiles
    # ------------------------------------------------------------------
    def _browse_geojson_dir(self):
        d = QFileDialog.getExistingDirectory(
            self, "ベクタ出力先フォルダを選択", self._project_dir()
        )
        if d:
            self.ex_geojson_dir.setText(d)

    def _browse_mbtiles_path(self):
        p, _ = QFileDialog.getSaveFileName(
            self, "MBTiles保存先を指定", self._project_dir(), "MBTiles (*.mbtiles)"
        )
        if p:
            self.ex_mbtiles_path.setText(p)

    def _stratum_names(self, layers):
        """Model name for each layer that belongs to a trial group."""
        wanted = {layer.id() for layer in layers}
        names = {}
        for group in trial_groups.list_trials(QgsProject.instance().layerTreeRoot()):
            model = trial_groups.model_name_of(group)
            for node in group.findLayers():
                if node.layerId() in wanted:
                    names[node.layerId()] = model or group.name()
        return names

    def _on_export_vector(self):
        out_dir = self.ex_geojson_dir.text().strip()
        if not out_dir:
            notify_user(self.iface, "GeolRouteMapper", "出力先フォルダを指定してください。", level=Qgis.Warning)
            return
        vectors, skipped = layer_select.split_by_kind(self._export_layers(), "vector")
        if not vectors:
            reason = "ラスタはベクタ出力の対象外です。" if skipped else "一覧でチェックを入れてください。"
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"出力できるベクタレイヤが選ばれていません。{reason}",
                level=Qgis.Warning,
            )
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            driver = self.ex_vector_format.currentText()
            paths = export_layers_to_vector(
                vectors,
                out_dir,
                driver_name=driver,
                stratum_names=self._stratum_names(vectors),
            )
            extra = f"（ラスタ {skipped} 件は対象外）" if skipped else ""
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"{len(paths)} 件の {driver} を出力しました。{extra}",
                level=Qgis.Success,
                duration=5,
            )
        except Exception as exc:
            log_error("Vector export failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"ベクタ出力エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _mbtiles_area(self):
        """``(extent, crs)`` of the shared range, else the DEM, else the map view."""
        dem = self.ex_mb_dem_combo.currentLayer()
        if self.ex_range.extent is not None:
            extent, authid = self.ex_range.extent
            return extent, QgsCoordinateReferenceSystem(authid)
        if dem is not None:
            return dem.extent(), dem.crs()
        canvas = self.iface.mapCanvas()
        return canvas.extent(), canvas.mapSettings().destinationCrs()

    def _on_export_mbtiles(self):
        out_path = self.ex_mbtiles_path.text().strip()
        if not out_path:
            notify_user(self.iface, "GeolRouteMapper", "MBTiles出力先を指定してください。", level=Qgis.Warning)
            return
        layers = self._export_layers()
        if not self._need_layers(layers, "MBTiles に描く"):
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            extent, crs = self._mbtiles_area()
            export_to_mbtiles(
                out_path,
                extent=extent,
                crs=crs,
                min_zoom=self.ex_z_min.value(),
                max_zoom=self.ex_z_max.value(),
                layers=layers,
            )
            write_mbtiles_attribution(out_path, credits_of(layers))
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"MBTilesを出力しました: {out_path}",
                level=Qgis.Success,
                duration=5,
            )
        except Exception as exc:
            log_error("MBTiles export failed", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"MBTiles出力エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()
