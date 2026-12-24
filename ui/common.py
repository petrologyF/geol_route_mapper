# -*- coding: utf-8 -*-
"""Constants and small widgets shared by the three tabs."""

from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QStackedWidget,
)
from qgis.gui import QgsColorButton
from osgeo import gdal

from .theme import mark_primary

def _style_primary(button):
    """Give a main-action button the solid style (see ``ui/theme.py``)."""
    mark_primary(button)


def colour_button(parent, colour, title, tip):
    """A colour button starting at ``colour``, which its menu also offers as the default."""
    button = QgsColorButton(parent, title)
    button.setColor(QColor(colour))
    button.setDefaultColor(QColor(colour))
    button.setAllowOpacity(False)
    button.setShowNoColor(False)
    button.setToolTip(tip)
    return button


COORD_LATLON = "latlon"


COORD_PROJECTED = "projected"


WGS84 = "EPSG:4326"


FROM_DEM = "（DEM から取得）"


OUTCROPS_KEY = "geol_route_mapper/profile_outcrops"


SCRATCH_NOTE = "（一時スクラッチレイヤで作りました。ファイルには保存していません。QGIS を閉じると消えます）"


def _shrinkable(combo):
    """Let a combo box be narrower than its longest item."""
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(12)


def _value_range(path):
    """Exact minimum and maximum of a raster."""
    dataset = gdal.Open(path)
    return dataset.GetRasterBand(1).ComputeRasterMinMax(False)


def _table_rows(params):
    """Every stored outcrop; strike and dip are blank where none was entered."""
    if params.get("outcrops"):
        return [list(row) for row in params["outcrops"]]
    attitudes = params.get("outcrop_attitudes") or []
    points = params.get("control_points") or []
    if not points:
        return attitudes
    known = {(a[0], a[1]): (a[3], a[4]) for a in attitudes}
    return [[x, y, z, *known.get((x, y), ("", ""))] for x, y, z in points]


def _is_float(text):
    try:
        float(text)
    except ValueError:
        return False
    return True


class _CurrentPageStack(QStackedWidget):
    """A stack that takes the size of the visible page, not of the largest one."""

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

    def hasHeightForWidth(self):
        return False
