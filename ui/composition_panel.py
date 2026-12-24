# -*- coding: utf-8 -*-
"""Tab 2: draw every contact of the stratigraphy at once ("層序モデルを一括作図").

The button asks ``core/composition.py`` for a plan, shows what is wrong or what will happen,
and runs it after one confirmation. The API calls the same methods without any dialog.
"""

import os

from qgis.core import Qgis
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QMessageBox, QProgressDialog

from ..core import composition
from ..core.attitude_field import DEFAULT_INTEGRATION, DEFAULT_SMOOTHNESS
from ..core.azimuth import azimuth_correction
from ..core.boundary_rows import normalise_rows
from ..core.persistence import outputs_dir
from ..core.trials import default_trials_dir
from ..core.utils import ensure_projected_dem, log_error, notify_user

TITLE = "層序モデルを一括作図"


def describe_plan(plan):
    """The confirmation text: what is drawn, what cuts what, what is left out."""
    lines = [f"作図する境界: {'、'.join(c['label'] for c in plan['contacts'] if c['status'] == 'run')}"]
    lines += [f"切断: 「{c['target']}」を不整合・断層「{c['by']}」の{'下側' if c['side'] == 'below' else '上側'}だけ残す" for c in plan["cuts"]]
    lines += [f"分割: 断層「{s['fault']}」が「{s['target']}」を 2 つのブロックに分ける" for s in plan["splits"]]
    if plan["skipped"]:
        lines.append(f"境界なし（線を引かない）: {'、'.join(plan['skipped'])}")
    lines += plan["warnings"]
    return "\n".join(lines)


class CompositionMixin:
    """Dock methods of the composition: inputs, plan, run, and the button."""

    def _projected_dem(self, dem):
        """``dem`` in ground metres; a reprojected copy is made once and reused while the layer is unchanged."""
        key = (dem.id(), dem.source(), dem.crs().authid(), dem.crs().toWkt())
        cached = getattr(self, "_projected_dem_cache", None)
        if cached and cached[0] == key and cached[1].isValid() and os.path.exists(cached[1].source()):
            return cached[1]
        projected = ensure_projected_dem(dem, iface=self.iface)
        self._projected_dem_cache = (key, projected)
        return projected

    def composition_inputs(self, dem, smoothness=None, integration=None, interval=None, declination_west_deg=None, polygons=True):
        """``(projected DEM, stratigraphy, rows, options)`` from the panel (arguments override it)."""
        proj_dem = self._projected_dem(dem)
        rows = normalise_rows(self._read_boundary_outcrops())
        if not rows:
            raise ValueError("露頭テーブルに行がありません。")
        west = self.st_declination.value() if declination_west_deg is None else float(declination_west_deg)
        options = {
            "smoothness": smoothness or self.bd_smoothness.currentData() or DEFAULT_SMOOTHNESS,
            "integration": integration or self.bd_integration.currentData() or DEFAULT_INTEGRATION,
            "contour_interval": self.st_contour_interval.value() if interval is None else float(interval),
            "declination_west_deg": west,
            "azimuth_correction_deg": azimuth_correction(west, rows[0][0], rows[0][1], proj_dem.crs()),
            "polygons": bool(polygons),
        }
        return proj_dem, self.stratigraphy_for_run(), rows, options

    def plan_composition_for(self, dem, **choices):
        """The plan of a composition with the panel's table and stratigraphy (nothing is drawn)."""
        proj_dem, strat, rows, options = self.composition_inputs(dem, **choices)
        plan, _ = composition.plan_for(strat, rows, options)
        return plan

    def run_composition_for(self, dem, executed_by="ui", save_json=True, progress=None, **choices):
        """Plan and draw; ``ValueError`` (the messages, one per line) when the plan has errors.

        With the scratch box on (panel runs only), the layers stay in memory and no record is written.
        """
        proj_dem, strat, rows, options = self.composition_inputs(dem, **choices)
        scratch = self._use_scratch(executed_by)
        result = composition.run_composition(
            proj_dem, strat, rows, proj_dem.crs().authid(), options,
            None if scratch else outputs_dir(default_trials_dir()), self._trials_dir(), executed_by=executed_by,
            save_json=save_json and not scratch, progress=progress, source_layer=dem,
        )
        self._last_composition = result
        self.sync_hypothesis_groups()
        self._refresh_export_list()
        return result

    def reload_composition_for(self, dem, json_path, executed_by="ui"):
        """Draw a saved ``composition_NN.json`` again; ValueError (Japanese) when it is unusable."""
        record = composition.load_composition_json(json_path)
        proj_dem = self._projected_dem(dem)
        result = composition.reload_composition(
            proj_dem, record, proj_dem.crs().authid(),
            None if self._use_scratch(executed_by) else outputs_dir(default_trials_dir()), self._trials_dir(),
            executed_by=executed_by,
        )
        self._last_composition = result
        self.sync_hypothesis_groups()
        self._refresh_export_list()
        return result

    # Dialogs: separate methods so that a test can answer them.
    def _show_composition_errors(self, errors):
        QMessageBox.warning(self, TITLE, "作図できません。\n\n" + "\n".join(errors))

    def _confirm_composition(self, plan):
        answer = QMessageBox.question(
            self, TITLE, describe_plan(plan) + "\n\nこの内容で作図しますか？", QMessageBox.Ok | QMessageBox.Cancel
        )
        return answer == QMessageBox.Ok

    def _on_compose_clicked(self):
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
            plan = self.plan_composition_for(dem)
            QApplication.restoreOverrideCursor()
            if plan["errors"]:
                self._show_composition_errors(plan["errors"])
                return
            if not self._confirm_composition(plan):
                return
            QApplication.setOverrideCursor(Qt.WaitCursor)
            self._compose_with_progress(dem)
        except composition.CompositionCancelled as exc:
            self.st_status.setText(str(exc))
            notify_user(self.iface, "GeolRouteMapper", str(exc), level=Qgis.Info)
        except Exception as exc:  # noqa: BLE001 - shown to the person, not raised into Qt
            log_error("Composition failed", exc)
            self._highlight_error(exc)
            notify_user(self.iface, "GeolRouteMapper", f"層序モデルの作図エラー: {exc}", level=Qgis.Critical)
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

    def _compose_with_progress(self, dem):
        """Run with a cancellable progress dialog (same thread: nothing in QGIS is touched from another)."""
        dialog = QProgressDialog("作図を準備中…", "中止", 0, 0, self)
        dialog.setWindowTitle(TITLE)
        dialog.setWindowModality(Qt.ApplicationModal)  # also holds the QGIS window while the dialog is up
        dialog.setMinimumDuration(500)

        def progress(done, total, text):
            dialog.setMaximum(total)
            dialog.setValue(done)
            dialog.setLabelText(text)
            QApplication.processEvents()
            return not dialog.wasCanceled()

        buttons = (self.st_compose_btn, self.st_recompose_btn)
        for button in buttons:  # the dialog is modal only after 0.5 s; until then a second click would re-enter
            button.setEnabled(False)
        try:
            result = self.run_composition_for(dem, progress=progress)
        finally:
            for button in buttons:
                button.setEnabled(True)
            dialog.reset()  # stops the timer that would show it late
            dialog.close()
            dialog.deleteLater()
        self._announce_composition(result)

    def _choose_composition_file(self):
        """The ``composition_NN.json`` the person picks ('' when cancelled); a test overrides this."""
        path, _ = QFileDialog.getOpenFileName(self, TITLE, self._trials_dir(), "composition (composition_*.json);;JSON (*.json)")
        return path

    def _on_reload_composition_clicked(self):
        self._clear_error_highlight()
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._highlight_error("入力DEMを選択してください。")
            self._notify_missing_dem()
            return
        if not self._dem_usable(dem):
            return
        path = self._choose_composition_file()
        if not path:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self._announce_composition(self.reload_composition_for(dem, path))
        except Exception as exc:  # noqa: BLE001 - shown to the person, not raised into Qt
            log_error("Composition reload failed", exc)
            self._highlight_error(exc)
            notify_user(self.iface, "GeolRouteMapper", f"作図の再描画エラー: {exc}", level=Qgis.Critical)
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

    def _announce_composition(self, result):
        """One quiet line in the status label and the message bar."""
        eroded = max((c["eroded_share"] for c in result["contacts"]), default=0.0)
        outside = max((c["outside_hull_share"] for c in result["contacts"]), default=0.0)
        text = (
            f"{result['group_name']}: {len(result['contacts'])} 境界。"
            f"切断された面積は最大 {eroded:.0%}、露頭の外側（外挿）は最大 {outside:.0%}。"
        )
        if result["warnings"]:
            text += " " + " ".join(result["warnings"])
        self.st_status.setText(text)
        notify_user(self.iface, "GeolRouteMapper", text, level=Qgis.Warning if result["warnings"] else Qgis.Info)
