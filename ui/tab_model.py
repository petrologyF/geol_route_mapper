# -*- coding: utf-8 -*-
"""Tab 2: structure modeling and trial comparison."""

import json
import os
import shutil
import tempfile
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from ..core import trial_groups
from ..core.basemap_generator import release_temp_folder
from ..core.azimuth import (
    azimuth_correction,
    corrected_params,
)
from ..core.coordinates import (
    parse_latlon,
    split_pair,
)
from ..core.outcrop_import import (
    sample_dem,
)
from ..core.outcrop_points import (
    create_attitude_layer,
    create_outcrop_layer,
    trial_attitudes,
    trial_outcrops,
)
from ..core.persistence import (
    outputs_dir,
    persist_layers,
    safe_stem,
    scratch_copies,
)
from ..core.models import get_model
from ..core.stratigraphy import unit_colour_map
from ..core.trial_crs import reproject_trial
from ..core.trial_style import trial_colours
from ..core.trials import (
    default_trials_dir,
    load_trial_json,
    next_trial_index,
    save_trial_json,
)
from ..core.structure_modeler import (
    clip_dem_to_extent,
    extract_stratum_contours_and_boundary,
    load_stratum_contour_layers,
    register_hypothesis_group,
)
from ..core.utils import (
    crs_text,
    ensure_projected_dem,
    working_crs,
    log_error,
    notify_user,
)
from .extra_tools import (
    LABEL_KEY,
    TRIAL_KEY,
    CancelledError,
    run_with_progress,
)
from .outcrop_table import COL_X, COL_Y, COL_Z
from .common import (
    _style_primary,
    COORD_LATLON,
    COORD_PROJECTED,
    WGS84,
    OUTCROPS_KEY,
    SCRATCH_NOTE,
    _value_range,
    _table_rows,
)


class ModelTabMixin:
    # ------------------------------------------------------------------
    # Tab 2: Structure Modeling & Exclusive Hypothesis Comparison
    # ------------------------------------------------------------------
    def _build_structure_tab(self):
        self.st_subtabs = QTabWidget()
        self.st_subtabs.addTab(self._build_input_scroll(), "入力・作図")
        self._coord_mode = COORD_LATLON
        self.st_coord_mode.currentIndexChanged.connect(self._on_coord_mode_changed)
        self._table_crs = self._model_crs()  # the system the table's X/Y are written in
        self.st_dem_combo.layerChanged.connect(self._on_dem_changed)
        self._update_coord_widgets()
        self.st_subtabs.addTab(self._build_review_scroll(), "仮説比較")
        return self.st_subtabs

    def _build_review_scroll(self):
        """Sub-tab 2: the trials made so far, to show, compare, rename and delete."""
        scroll = QScrollArea(self.st_subtabs)
        scroll.setWidgetResizable(True)
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setSpacing(8)
        vbox.addWidget(self._build_hypothesis_box(tab))
        vbox.addStretch(1)
        scroll.setWidget(tab)
        return scroll

    def _collapsible(title, parent):
        box = QgsCollapsibleGroupBox(title, parent)
        box.setSaveCollapsedState(False)
        return box

    def _build_hypothesis_box(self, parent):
        box = QGroupBox("仮説管理・比較", parent)
        layout = QVBoxLayout(box)
        self.st_hyp_tree = QTreeWidget(box)
        self.st_hyp_tree.setHeaderLabels(["試行", "内容"])
        self.st_hyp_tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.st_hyp_tree.setMinimumHeight(160)
        self.st_hyp_tree.setToolTip(
            "選んだ試行だけを地図に表示します。重ねて比べるには、Ctrl で複数選んで「重ねて表示」。"
        )
        self.st_hyp_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.st_hyp_tree.currentItemChanged.connect(self._on_hypothesis_selected)
        layout.addWidget(self.st_hyp_tree)

        actions = QHBoxLayout()
        for text, callback in (
            ("重ねて表示", self._on_compare_hypotheses),
            ("名前を付ける", self._on_label_hypothesis),
            ("入力欄に呼び出す", self._on_recall_hypothesis),
        ):
            button = QPushButton(text, box)
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.st_compare_legend = QLabel(box)
        self.st_compare_legend.setWordWrap(True)
        layout.addWidget(self.st_compare_legend)

        row = QHBoxLayout()
        delete = QPushButton("選択を削除", box)
        delete.clicked.connect(self._on_delete_hypothesis)
        row.addWidget(delete)
        layout.addLayout(row)
        return box

    def _show_model_page(self, index):
        self.pl_method_panel.setVisible(index == 0)
        self.cv_method_panel.setVisible(index == 1)

    def _build_run_row(self, parent):
        row = QHBoxLayout()
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(8)
        self.st_run_btn = QPushButton("地層等高線・境界線を作図", parent)
        _style_primary(self.st_run_btn)
        self.st_run_btn.clicked.connect(self._on_run_structure_model)
        self.st_load_json_btn = QPushButton("JSON から再描画", parent)
        self.st_load_json_btn.clicked.connect(self._on_load_trial_json)
        row.addWidget(self.st_run_btn, 1)
        row.addWidget(self.st_load_json_btn)
        return row

    def _active_trial_group(self):
        """Name of the hypothesis group currently shown."""
        return self._active_trial

    # ------------------------------------------------------------------
    # Coordinate input (latitude/longitude or DEM CRS)
    # ------------------------------------------------------------------
    def _model_crs(self):
        """CRS the model is computed in."""
        return self._projected_crs(self.st_dem_combo.currentLayer())

    def _projected_crs(self, dem):
        """Projected CRS used for ``dem``, without reprojecting it."""
        if dem is None:
            return None
        return working_crs(dem)

    def _require_model_crs(self):
        crs = self._model_crs()
        if crs is None:
            raise ValueError("緯度経度を変換するため、入力DEMを選択してください。")
        return crs

    def _latlon_to_xy(self, lat, lon, crs):
        point = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem(WGS84), crs, QgsProject.instance()
        ).transform(QgsPointXY(lon, lat))
        return point.x(), point.y()

    def _xy_to_latlon(self, x, y, crs):
        point = QgsCoordinateTransform(
            crs, QgsCoordinateReferenceSystem(WGS84), QgsProject.instance()
        ).transform(QgsPointXY(x, y))
        return point.y(), point.x()

    def _coord_texts(self, x, y, crs):
        """The two coordinate cells for a point given in ``crs``."""
        if self._coord_mode == COORD_LATLON:
            lat, lon = self._xy_to_latlon(x, y, crs)
            return f"{lat:.7f}", f"{lon:.7f}"
        target = self._model_crs()
        if target is not None and target != crs:
            point = QgsCoordinateTransform(crs, target, QgsProject.instance()).transform(
                QgsPointXY(x, y)
            )
            x, y = point.x(), point.y()
        return str(round(x, 3)), str(round(y, 3))

    def _update_coord_widgets(self):
        latlon = self._coord_mode == COORD_LATLON
        names = ["緯度", "経度"] if latlon else ["X (m)", "Y (m)"]
        self.cv_table.setHorizontalHeaderLabels(
            names + ["Z (m)", "走向", "傾斜 (°)", "使用", "種別", "区分"]
        )
        crs = self._model_crs()
        if crs is None:
            text = "入力DEMを選ぶと、計算に使う座標系を表示します。"
        elif latlon:
            text = f"緯度経度は {crs.authid()} に変換して計算します。"
        else:
            text = f"X は東向き、Y は北向き（{crs.authid()}）。"
        self.st_coord_label.setText(text)

    def _on_dem_changed(self, *_):
        """A DEM in another system: offer to convert the X/Y already in the table (UI only)."""
        old, new = self._table_crs, self._model_crs()
        self._update_coord_widgets()
        self._table_crs = new
        if self._coord_mode != COORD_PROJECTED or old is None or new is None or old == new:
            return
        rows = [r for r in range(self.cv_table.rowCount()) if self._cell(r, COL_X) and self._cell(r, COL_Y)]
        if not rows:
            return
        answer = QMessageBox.question(
            self, "座標系の変更",
            f"入力 DEM の座標系が {old.authid()} から {new.authid()} に変わりました。\n"
            "表の X・Y を新しい座標系へ変換しますか？（「いいえ」は数値をそのまま残します）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return
        transform = QgsCoordinateTransform(old, new, QgsProject.instance())
        try:
            points = [(r, transform.transform(QgsPointXY(float(self._cell(r, COL_X)), float(self._cell(r, COL_Y))))) for r in rows]
        except Exception as exc:  # a half-typed cell or a failed transform
            notify_user(self.iface, "GeolRouteMapper", f"座標を変換できませんでした: {exc}", level=Qgis.Warning)
            return
        self.cv_table.blockSignals(True)
        try:
            for r, point in points:
                self.cv_table.setItem(r, COL_X, QTableWidgetItem(f"{point.x():.2f}"))
                self.cv_table.setItem(r, COL_Y, QTableWidgetItem(f"{point.y():.2f}"))
        finally:
            self.cv_table.blockSignals(False)
        self._on_input_edited()

    def _on_coord_mode_changed(self, *_):
        """Convert the values already typed; refuse the switch if that fails."""
        new_mode = self.st_coord_mode.currentData()
        old_mode = self._coord_mode
        if new_mode == old_mode:
            return
        rows = [
            (r, self._cell(r, COL_X), self._cell(r, COL_Y))
            for r in range(self.cv_table.rowCount())
            if self._cell(r, COL_X) or self._cell(r, COL_Y)
        ]
        try:
            converted = []
            if rows:
                crs = self._require_model_crs()

                def convert(a, b):
                    if old_mode == COORD_LATLON:
                        return self._latlon_to_xy(*parse_latlon(a, b), crs)
                    return self._xy_to_latlon(float(a), float(b), crs)

                converted = [(r, convert(a, b)) for r, a, b in rows]
        except ValueError as exc:
            self.st_coord_mode.blockSignals(True)
            self.st_coord_mode.setCurrentIndex(self.st_coord_mode.findData(old_mode))
            self.st_coord_mode.blockSignals(False)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"入力済みの座標を変換できないため、切り替えを中止しました: {exc}",
                level=Qgis.Warning,
            )
            return

        self._coord_mode = new_mode
        digits = 7 if new_mode == COORD_LATLON else 3
        for row, values in converted:
            for column, value in enumerate(values):
                self.cv_table.setItem(row, column, QTableWidgetItem(f"{value:.{digits}f}"))
        self._update_coord_widgets()

    def _split_table_pair(self, item):
        """Spread a pasted "lat, lon" over the two coordinate cells."""
        if self._coord_mode != COORD_LATLON or item.column() > COL_Y:
            return
        pair = split_pair(item.text())
        if pair:
            row = item.row()
            self.cv_table.setItem(row, COL_X, QTableWidgetItem(pair[0]))
            self.cv_table.setItem(row, COL_Y, QTableWidgetItem(pair[1]))

    def _fill_elevations(self):
        """Sample the DEM for rows that have a position but no elevation."""
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._notify_missing_dem()
            return
        filled, failed = 0, []
        for row in range(self.cv_table.rowCount()):
            first, second = self._cell(row, COL_X), self._cell(row, COL_Y)
            if not (first and second) or self._cell(row, COL_Z):
                continue
            try:
                crs = self._require_model_crs()
                if self._coord_mode == COORD_LATLON:
                    x, y = self._latlon_to_xy(*parse_latlon(first, second), crs)
                else:
                    x, y = float(first), float(second)
                z = sample_dem(dem, x, y, crs)
            except ValueError:
                z = None
            if z is None:
                failed.append(str(row + 1))
                continue
            self.cv_table.setItem(row, COL_Z, QTableWidgetItem(f"{z:.2f}"))
            filled += 1
        message = f"{filled} 点の標高を DEM から入力しました。"
        if failed:
            message += f" {', '.join(failed)} 行目は DEM が範囲外か空白（NoData）のため取得できません。空白埋めを実行するか、標高を手入力してください。"
        notify_user(
            self.iface,
            "GeolRouteMapper",
            message,
            level=Qgis.Warning if failed else Qgis.Success,
        )

    def _compute_stratum(
        self, mode, params, dem_path, stratum_path, work_dir, group_name, interval, extent=None
    ):
        """Build the stratum surface and its contours in a worker thread, with a progress bar.

        ``extent`` (``[xmin, ymin, xmax, ymax]`` in the DEM CRS) clips the lines; None keeps all.
        """
        model = get_model(mode)
        model.validate(params)
        notes = {}

        def compute_and_extract(report):
            report(5, "地層面を計算しています…")
            model.build(dem_path, stratum_path, params, notes)
            report(55, "地層等高線・境界線を抽出しています…")
            raw = extract_stratum_contours_and_boundary(
                dem_path,
                stratum_path,
                output_dir=work_dir,
                contour_interval=interval,
                model_name=group_name,
                extent=extent,
                load_layers=False,
            )
            report(95, "レイヤを読み込んでいます…")
            return raw

        try:
            return run_with_progress(compute_and_extract, "地層面を計算しています…", self), notes
        except CancelledError:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

    @staticmethod
    def _no_boundary_message(stratum_path, dem_path):
        """Why a trial has no boundary line, with the elevation ranges of both surfaces."""
        low, high = _value_range(stratum_path)
        ground_low, ground_high = _value_range(dem_path)
        return (
            f"地層面が地形と交わらないため、境界線はありません（地層面 {low:.0f}〜{high:.0f} m、"
            f"地形 {ground_low:.0f}〜{ground_high:.0f} m）。標高と傾斜の向きを確認してください。"
        )

    def _trial_summary(self, trial_data, worst_misfit):
        """The one-line text shown for a trial in the list."""
        summary = self._summarise(trial_data)
        if worst_misfit is not None and worst_misfit >= 0.5:
            summary += f" 最大差 {worst_misfit:.1f} m"
        if trial_data.get("declination_west_deg"):
            summary += f" 偏角W{trial_data['declination_west_deg']:.1f}"
        return summary

    def _execute_structure_trial(self, dem, trial_data, save_json=True, executed_by="ui"):
        """Execute planar/curved modeling, register group, and optionally save JSON.

        ``executed_by`` (``"ui"`` or ``"api"``) is kept in the trial JSON. After the run,
        ``self._last_trial`` holds ``worst_misfit_m`` and ``json_path`` for the caller.
        With the scratch box on (panel runs only), the layers stay in memory and no JSON is written.
        """
        scratch = self._use_scratch(executed_by)
        proj_dem = ensure_projected_dem(dem, iface=self.iface)
        model_name = (trial_data.get("model_name") or "hypothesis").strip()
        trial_index, group_name = self._next_trial_name(model_name)
        trial_data = {**reproject_trial(trial_data, proj_dem.crs()), "executed_by": executed_by}
        # Trials saved before this correction existed are redrawn unchanged.
        params = corrected_params(
            trial_data["mode"], trial_data["params"], trial_data.get("azimuth_correction_deg", 0.0)
        )
        notes, worst_misfit, checks = self._add_trial_layers(
            proj_dem, trial_data, params, group_name, model_name, scratch
        )
        self.sync_hypothesis_groups(active_group_name=group_name)
        json_path = (
            self._save_trial_record(dem, proj_dem, trial_data, group_name, trial_index)
            if save_json and not scratch
            else None
        )
        self._last_trial = {
            "worst_misfit_m": worst_misfit,
            "json_path": json_path,
            "warnings": [*notes.get("warnings", []), *checks.get("warnings", [])],
            "side_check": checks.get("side_check"),
            "outlier_checks": checks.get("outlier_checks"),
        }
        return group_name

    def _next_trial_name(self, model_name):
        """``(number, group name)`` of the next trial, after the saved files and the groups."""
        index = next_trial_index(
            self._trials_dir(),
            trial_groups.all_group_names(QgsProject.instance().layerTreeRoot()),
        )
        return index, f"{self.TRIAL_GROUP_PREFIX}{index:02d}_{model_name}"

    def _add_trial_layers(self, proj_dem, trial_data, params, group_name, model_name, scratch):
        """Compute the trial and add its group; returns ``(notes, worst misfit, checks)``.

        The work folder goes afterwards: the group's layers are copies that do not read it.
        """
        work_dir = tempfile.mkdtemp(prefix="geol_hyp_")
        surface = None
        try:
            surface = self._build_trial_surface(proj_dem, trial_data, params, group_name, work_dir)
            point_layers, worst_misfit, checks = self._build_point_layers(
                proj_dem, trial_data, params, group_name, surface["stratum_path"]
            )
            self._register_trial_group(
                group_name, model_name, trial_data, params, proj_dem, surface["contours"], point_layers,
                worst_misfit, scratch=scratch,
            )
            return surface["notes"], worst_misfit, checks
        finally:
            surface = None  # its layers hold files of the folder open
            release_temp_folder(work_dir)

    def _build_trial_surface(self, proj_dem, trial_data, params, group_name, work_dir):
        """Compute the stratum surface; load its contour and boundary layers (not yet in the tree)."""
        stratum_path = os.path.join(work_dir, f"{safe_stem(group_name)}_stratum.tif")
        dem_path = proj_dem.source()
        extent = trial_data.get("extent")  # the model range, already in the DEM CRS
        if extent:
            dem_path = clip_dem_to_extent(dem_path, extent, os.path.join(work_dir, "dem_clip.tif"))
        raw_res, notes = self._compute_stratum(
            trial_data["mode"], params, dem_path, stratum_path, work_dir, group_name,
            trial_data.get("contour_interval", 10.0), extent or None,
        )
        self._trial_rasters[group_name] = {
            "dem": dem_path,
            "stratum": stratum_path,
            "crs": crs_text(proj_dem.crs()),
        }
        contours = load_stratum_contour_layers(raw_res, group_name, trial_data.get("style"))
        self._no_boundary_note = (
            "" if contours["boundary_layer"].featureCount()
            else self._no_boundary_message(stratum_path, dem_path)
        )
        return {"contours": contours, "notes": notes, "stratum_path": stratum_path}

    def _build_point_layers(self, proj_dem, trial_data, params, group_name, stratum_path):
        """The ``Attitudes_`` and ``Outcrops_`` layers; returns ``(layers, worst misfit, checks)``."""
        mode = trial_data["mode"]
        model = get_model(mode)
        layers = []
        worst_misfit = None
        outcrops = trial_outcrops(trial_data)
        if outcrops:
            # A boundary trial draws its attitudes on the Attitudes_ layer; points only here.
            bare = mode == "boundary"
            outcrop_layer, worst_misfit = create_outcrop_layer(
                [(*o[:3], None, None) for o in outcrops] if bare else outcrops,
                stratum_path,
                proj_dem.crs(),
                f"Outcrops_{group_name}",
                modeled=model.surface_at(params, outcrops),
            )
            layers.insert(0, outcrop_layer)
        checks = model.diagnose(params)
        attitudes = trial_attitudes(trial_data, params)
        if attitudes:
            layers.insert(
                0,
                create_attitude_layer(
                    attitudes, proj_dem.crs(), f"Attitudes_{group_name}", checks.get("outlier_checks"),
                    colours=unit_colour_map(self.stratigraphy()),
                ),
            )
        return layers, worst_misfit, checks

    def _register_trial_group(
        self, group_name, model_name, trial_data, params, proj_dem, contours, point_layers, worst_misfit,
        scratch=False,
    ):
        """Save the layers (``scratch``: memory copies), add the ``Trial_NN_`` group and keep the trial in it."""
        made = [contours["stratum_contours_layer"], contours["boundary_layer"], *point_layers]
        kept = (
            scratch_copies(made)
            if scratch
            else persist_layers(made, outputs_dir(default_trials_dir()), group_name)
        )
        saved = {layer.name(): layer for layer in kept}
        group = register_hypothesis_group(
            group_name,
            saved.pop(f"Stratum_Contours_{group_name}", None),
            saved.pop(f"Geologic_Boundary_{group_name}", None),
            extra_layers=list(saved.values()),
            model_name=model_name,
        )
        group.setCustomProperty(
            trial_groups.SUMMARY_KEY, self._trial_summary(trial_data, worst_misfit)
        )
        group.setCustomProperty(
            TRIAL_KEY,
            json.dumps({**trial_data, "crs": crs_text(proj_dem.crs())}),
        )
        # Grid strikes, so that sections can project them.
        group.setCustomProperty(
            OUTCROPS_KEY, json.dumps(trial_outcrops({**trial_data, "params": params}))
        )
        return group

    def _save_trial_record(self, dem, proj_dem, trial_data, group_name, trial_index):
        """Write ``trial_NN.json`` and return its path."""
        return save_trial_json(
            {
                **trial_data,
                "group_name": group_name,
                "dem_source": dem.source(),
                "crs": crs_text(proj_dem.crs()),
            },
            trials_dir=self._trials_dir(),
            trial_index=trial_index,
        )

    def _auto_model_name(self):
        """Trial group name made from the chosen model (no input field)."""
        if self.st_radio_planar.isChecked():
            return trial_groups.auto_model_name("planar")
        return trial_groups.auto_model_name("boundary", self.bd_target.currentText())

    def _planar_trial_data(self, model_name, interval):
        reference = self._planar_reference()
        if reference is None:
            raise ValueError(
                "平面の基準にする露頭がありません。表に走向・傾斜のある行を入れてください。"
            )
        x0, y0, z0, strike_deg, dip_deg = reference
        return {
            "model_name": model_name,
            "mode": "planar",
            "contour_interval": interval,
            "params": {"x0": x0, "y0": y0, "z0": z0, "strike_deg": strike_deg, "dip_deg": dip_deg},
            "style": self._trial_style(),
        }

    def _boundary_trial_data(self, model_name, interval):
        return {
            "model_name": model_name,
            "mode": "boundary",
            "contour_interval": interval,
            "params": {
                "outcrops": self._read_boundary_outcrops(),
                "target_boundary": self.bd_target.currentText(),
                "attitude_labels": self._selected_reference_labels(),
                "smoothness": self.bd_smoothness.currentData(),
                "suppress_outliers": self.bd_suppress.isChecked(),
                "integration": self.bd_integration.currentData(),
            },
            "style": self._trial_style(),
        }

    def _trial_style(self):
        """The ``"style"`` of the next trial: the line colours of the detail settings."""
        return {
            "boundary_color": self.st_boundary_colour.color().name().upper(),
            "contour_color": self.st_contour_colour.color().name().upper(),
        }

    def _trial_data_from_panel(self):
        """The trial the panel describes (model, rows, choices, declination), ready to run."""
        model_name = self._auto_model_name()
        interval = self.st_contour_interval.value()
        if self.st_radio_planar.isChecked():
            trial_data = self._planar_trial_data(model_name, interval)
        else:
            trial_data = self._boundary_trial_data(model_name, interval)
        self._add_latlon(trial_data)
        self._add_azimuth_correction(trial_data)
        self._add_model_range(trial_data)
        trial_data["stratigraphy"] = self.stratigraphy_for_run()
        return trial_data

    def _add_model_range(self, trial_data):
        """Record the model range as ``[xmin, ymin, xmax, ymax]`` in the model CRS (none: whole DEM)."""
        if self.st_range.extent is None:
            return
        rect, authid = self.st_range.extent
        rect = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem(authid), self._require_model_crs(), QgsProject.instance()
        ).transformBoundingBox(rect)
        trial_data["extent"] = [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()]

    def _notify_trial_created(self, group_name):
        caution = self._no_boundary_note + self._show_run_warnings()
        if self._use_scratch():  # only the panel's run announces a trial
            done = f"仮説グループ「{group_name}」を作成しました。" + SCRATCH_NOTE
        else:
            done = f"仮説グループ「{group_name}」を作成・保存しました。" + self._unsaved_note()
        notify_user(
            self.iface,
            "GeolRouteMapper",
            done + caution,
            level=Qgis.Warning if caution else Qgis.Success,
            duration=10 if caution else 5,
        )

    def _on_run_structure_model(self):
        self._clear_error_highlight()
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._highlight_error("入力DEMを選択してください。")
            self._notify_missing_dem()
            return
        if not self._dem_usable(dem):
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            trial_data = self._trial_data_from_panel()
            group_name = self._execute_structure_trial(dem, trial_data, save_json=True)
            self._notify_trial_created(group_name)
        except CancelledError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
        except Exception as exc:
            log_error("Structure modeling failed", exc)
            self._highlight_error(exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"地層モデル作図エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _show_run_warnings(self):
        """Put the warnings of the last run in the status line; return them as one text."""
        text = " ".join(self._last_trial.get("warnings") or [])
        self.st_status.setText(text)
        return text

    def _add_latlon(self, trial_data):
        """Record latitude/longitude next to the model coordinates in the JSON."""
        crs = self._require_model_crs()
        params = trial_data["params"]
        if trial_data["mode"] == "planar":
            params["origin_latlon"] = list(
                self._xy_to_latlon(params["x0"], params["y0"], crs)
            )
        else:
            points = params.get("outcrops") or params["control_points"]
            params["control_points_latlon"] = [
                list(self._xy_to_latlon(point[0], point[1], crs)) for point in points
            ]

    def _add_azimuth_correction(self, trial_data):
        """Record how entered strikes map to grid north (reused on reload)."""
        params = trial_data["params"]
        x, y = get_model(trial_data["mode"]).anchor_xy(params)
        west = self.st_declination.value()
        trial_data["declination_west_deg"] = west
        trial_data["azimuth_correction_deg"] = azimuth_correction(
            west, x, y, self._require_model_crs()
        )

    def _on_load_trial_json(self):
        json_path, _ = QFileDialog.getOpenFileName(
            self,
            "試行パラメータJSONを選択",
            self._trials_dir(),
            "JSON Files (*.json);;All Files (*)",
        )
        if not json_path:
            return
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            notify_user(self.iface, "GeolRouteMapper", "再描画先のDEMレイヤを選択してください。")
            return
        if not self._dem_usable(dem):
            return

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            trial_data = load_trial_json(json_path)
            if not self._apply_trial_data_to_ui(trial_data):
                return
            group_name = self._execute_structure_trial(dem, trial_data, save_json=False)
            caution = self._no_boundary_note + self._show_run_warnings()
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"試行JSONから「{group_name}」を再描画しました。" + caution,
                level=Qgis.Warning if caution else Qgis.Success,
                duration=10 if caution else 5,
            )
        except CancelledError as exc:
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Warning)
        except Exception as exc:
            log_error("Failed to reload trial JSON", exc)
            notify_user(
                self.iface,
                "GeolRouteMapper",
                f"試行JSON読込エラー: {exc}",
                level=Qgis.Critical,
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _apply_trial_data_to_ui(self, trial_data, table_policy="ask", stratigraphy_policy="ask"):
        """Put a trial's settings back into the inputs; False when the person cancelled.

        A plane becomes one table row: ``table_policy`` is ``"ask"`` (UI) or ``"append"``
        (API, never a dialog) and only matters when the table already has several rows.
        ``stratigraphy_policy`` (``"ask"``, ``"keep"`` or ``"replace"``) says what to do when the
        trial's stratigraphy differs from the panel's; only ``"ask"`` opens a dialog.
        """
        p = trial_data.get("params", {})
        crs = trial_data.get("crs", "")
        if trial_data.get("mode") != "planar" and table_policy == "ask" and not self._confirm_table_replace():
            return False
        decision = self._resolve_stratigraphy_policy(trial_data, stratigraphy_policy)
        if decision is None:
            return False
        if trial_data.get("mode") == "planar":
            source = QgsCoordinateReferenceSystem(crs)
            if not source.isValid():
                source = self._require_model_crs()
            if not self._show_planar_trial(p, source, table_policy):
                return False
            self.st_radio_planar.setChecked(True)
        self.st_contour_interval.setValue(float(trial_data.get("contour_interval", 10.0)))
        self.st_declination.setValue(float(trial_data.get("declination_west_deg", 0.0)))
        contour_colour, boundary_colour = trial_colours(trial_data)
        self.st_contour_colour.setColor(QColor(contour_colour))
        self.st_boundary_colour.setColor(QColor(boundary_colour))
        extent = trial_data.get("extent")
        self.st_range.set_extent(
            (QgsRectangle(*extent), crs or crs_text(self._require_model_crs())) if extent else None
        )
        if trial_data.get("mode") != "planar":
            self.st_radio_curved.setChecked(True)
            self._fill_table(_table_rows(p), QgsCoordinateReferenceSystem(crs))
            if trial_data.get("mode") == "boundary":
                self._restore_boundary_choice(
                    p.get("target_boundary"),
                    p.get("attitude_labels"),
                    p.get("smoothness"),
                    p.get("suppress_outliers", True),
                    p.get("integration"),
                )
        if decision == "replace":
            self.set_stratigraphy(trial_data["stratigraphy"])
        return True

    def _confirm_table_replace(self):
        """True when the table is empty or the person agrees to replace it with the trial's outcrops."""
        if self._data_row_count() == 0:
            return True
        answer = QMessageBox.question(
            self, "露頭テーブルの置き換え",
            "試行の露頭で、いま入力中の露頭テーブルを置き換えます。よろしいですか？",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        return answer == QMessageBox.Yes

    def _summarise(self, trial_data):
        """One line describing a trial in the list."""
        return get_model(trial_data["mode"]).summary(trial_data["params"])

    def _trial_group(self, name):
        for group in trial_groups.list_trials(QgsProject.instance().layerTreeRoot()):
            if group.name() == name:
                return group
        return None

    def sync_hypothesis_groups(self, active_group_name=None):
        """Rebuild the trial list from the layer tree."""
        groups = trial_groups.list_trials(QgsProject.instance().layerTreeRoot())
        names = [group.name() for group in groups]

        active = active_group_name or self._active_trial
        if active not in names:
            visible = [group.name() for group in groups if group.isVisible()]
            active = visible[0] if visible else (names[-1] if names else None)

        tree = self.st_hyp_tree
        tree.blockSignals(True)
        tree.clear()
        for group in groups:
            name = group.name()
            label = str(group.customProperty(LABEL_KEY, ""))
            summary = str(group.customProperty(trial_groups.SUMMARY_KEY, ""))
            item = QTreeWidgetItem(tree, [name, f"{label}: {summary}" if label else summary])
            item.setData(0, Qt.UserRole, ("trial", name))
            if name == active:
                tree.setCurrentItem(item)
        tree.blockSignals(False)

        self._active_trial = active
        if active is not None:
            self.set_exclusive_hypothesis_visibility(active)

    def set_exclusive_hypothesis_visibility(self, active_group_name):
        """Show only the selected trial and hide all other trials."""
        for group in trial_groups.list_trials(QgsProject.instance().layerTreeRoot()):
            shown = group.name() == active_group_name
            group.setItemVisibilityChecked(shown)
            if shown and group.parent() is not None:
                group.parent().setItemVisibilityChecked(True)

    def _on_hypothesis_selected(self, item, _previous=None):
        if item is None:
            return
        kind, name = item.data(0, Qt.UserRole)
        if kind == "trial":
            # Ctrl-clicking more trials only selects them for comparison.
            if QApplication.keyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
                return
            self._end_comparison()
            self._active_trial = name
            self.set_exclusive_hypothesis_visibility(name)

    def _forget_trials(self, names):
        for name in names:
            self._trial_rasters.pop(name, None)

    def _on_delete_hypothesis(self):
        item = self.st_hyp_tree.currentItem()
        if item is None:
            return
        _, name = item.data(0, Qt.UserRole)
        answer = QMessageBox.question(
            self,
            "試行の削除",
            f"試行「{name}」を地図から削除します。JSON は残ります。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        group = self._trial_group(name)
        if group is not None:
            trial_groups.remove_trial(group)
        self._forget_trials([name])
        self.sync_hypothesis_groups()
