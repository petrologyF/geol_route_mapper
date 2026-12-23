# -*- coding: utf-8 -*-
"""Add outcrops by clicking the map: the toggle button, the map tool and the click handler."""

from qgis.core import Qgis
from qgis.PyQt.QtWidgets import QDialog, QPushButton

from ..core.outcrop_entry import EntryMemory, entry_cells
from ..core.outcrop_import import locate_on_dem
from ..core.utils import log_error, notify_user
from .map_tools import OutcropPickTool
from .outcrop_entry_dialog import OutcropEntryDialog

TITLE = "GeolRouteMapper"


class OutcropPickerMixin:
    """Methods of the dock for "地図で露頭を追加" (continuous entry)."""

    def _build_pick_button(self, parent):
        self._entry_memory = EntryMemory()
        self._pick_tool = None
        self._pick_prev_tool = None
        button = QPushButton("地図で露頭追加", parent)
        button.setCheckable(True)
        button.setProperty("kind", "pick")
        button.setToolTip(
            "クリックするたびに、種別・区分・走向傾斜を入力して表に追加します。\n"
            "終了: このボタンをもう一度押す／右クリック／Esc。"
        )
        button.clicked.connect(self._toggle_pick)
        self.cv_pick_btn = button
        return button

    def _toggle_pick(self, checked):
        if checked:
            self._start_pick()
        else:
            self._end_pick()

    def _start_pick(self):
        self._finish_rect_pick()
        dem = self.st_dem_combo.currentLayer()
        if dem is None or not self._dem_usable(dem):
            self.cv_pick_btn.setChecked(False)
            if dem is None:
                self._notify_missing_dem()
            return
        canvas = self.iface.mapCanvas()
        self._pick_prev_tool = canvas.mapTool()
        tool = OutcropPickTool(canvas)
        tool.canvasClicked.connect(self._on_pick_clicked)
        tool.finished.connect(self._end_pick)
        tool.deactivated.connect(self._on_pick_deactivated)
        self._pick_tool = tool
        canvas.setMapTool(tool)
        self.cv_pick_btn.setChecked(True)
        notify_user(self.iface, TITLE, "地図で露頭をクリックしてください。右クリック・Esc で終了します。", level=Qgis.Info, duration=4)

    def _end_pick(self):
        """Stop picking and give the canvas its earlier tool back."""
        tool, self._pick_tool = self._pick_tool, None
        self.cv_pick_btn.setChecked(False)
        if tool is None:
            return
        canvas = self.iface.mapCanvas()
        if canvas.mapTool() is tool:
            previous, self._pick_prev_tool = self._pick_prev_tool, None
            canvas.setMapTool(previous) if previous is not None else canvas.unsetMapTool(tool)

    def _on_pick_deactivated(self):
        """Another tool (pan, zoom) took over: the toggle must not stay pressed."""
        self._pick_tool = None
        self._pick_prev_tool = None
        self.cv_pick_btn.setChecked(False)

    def _on_pick_clicked(self, point, _button=None):
        dem = self.st_dem_combo.currentLayer()
        if dem is None:
            self._end_pick()
            return
        try:
            crs = self.iface.mapCanvas().mapSettings().destinationCrs()
            status, z = locate_on_dem(dem, point.x(), point.y(), crs)
            if status == "outside":
                notify_user(self.iface, TITLE, "クリックした点は DEM の範囲外です。DEM の範囲内をクリックしてください。", level=Qgis.Warning)
                return
            first, second = self._coord_texts(point.x(), point.y(), crs)
            self._add_clicked_outcrop(first, second, z)
        except Exception as exc:
            log_error("Picking an outcrop failed", exc)
            notify_user(self.iface, TITLE, f"地点の取得に失敗: {exc}", level=Qgis.Warning)

    def _add_clicked_outcrop(self, first, second, z):
        """Ask for the outcrop at ``(first, second)``; add it to the table when accepted."""
        labels = list(dict.fromkeys([*(label for _, label, _ in self._table_units()), *self._registered_labels()]))
        where = f"{first}, {second}"
        dialog = OutcropEntryDialog(self, self._entry_memory, labels, z, where)
        if dialog.exec_() != QDialog.Accepted:
            return
        entry = dialog.entry
        self._append_row(entry_cells(entry, first, second))
        self._entry_memory.remember(entry)
