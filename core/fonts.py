"""Fonts of the printed map and of the labels on it, with fallbacks for other systems."""
from qgis.PyQt.QtGui import QFont, QFontDatabase

# The sheet (title, legend, page number, grid) is set in a Mincho face, labels on
# the map in a Gothic one. Each list ends in faces a Linux system is likely to have.
SERIF_FAMILIES = (
    "Yu Mincho", "MS PMincho", "Noto Serif CJK JP", "IPAexMincho", "Hiragino Mincho ProN",
    "Noto Sans CJK JP", "IPAexGothic",
)
SANS_FAMILIES = (
    "Yu Gothic UI", "Yu Gothic", "Meiryo", "Noto Sans CJK JP", "IPAexGothic", "Hiragino Sans", "VL Gothic",
)


def _first_installed(families, generic):
    installed = set(QFontDatabase().families())
    return next((family for family in families if family in installed), generic)


def serif_family():
    return _first_installed(SERIF_FAMILIES, "serif")


def sans_family():
    return _first_installed(SANS_FAMILIES, "sans-serif")


def print_font(size, bold=False, italic=False):
    """The face of the printed sheet at ``size`` points."""
    font = QFont(serif_family())
    font.setStyleHint(QFont.Serif)
    font.setPointSizeF(size)
    font.setBold(bold)
    font.setItalic(italic)
    return font


def map_font():
    """The face of the labels on the map; set the size on the text format."""
    font = QFont(sans_family())
    font.setStyleHint(QFont.SansSerif)
    return font
