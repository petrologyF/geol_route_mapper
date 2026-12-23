"""Monochrome line icons of the dock, drawn in the palette's button text colour."""

from qgis.PyQt.QtCore import QByteArray, QRectF, Qt
from qgis.PyQt.QtGui import QIcon, QPainter, QPalette, QPixmap
from qgis.PyQt.QtSvg import QSvgRenderer
from qgis.PyQt.QtWidgets import QApplication

# 24 x 24, stroked paths only
PATHS = {
    "plus": "M12 5v14M5 12h14",
    "trash": "M4 7h16M10 7V4h4v3M6 7l1 13h10l1-13M10 11v6M14 11v6",
    "clear": "M4 20h16M7 16l-3-3 9-9 7 7-5 5H7zM9 8l7 7",
    "elevation": "M3 20l6-10 4 6 3-4 5 8zM18 3v7M15 6l3-3 3 3",
    "up": "M12 19V5M6 11l6-6 6 6",
    "down": "M12 5v14M6 13l6 6 6-6",
    "folder": "M3 6h6l2 2h10v11H3z",
    "rectangle": "M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M10 4h4M10 20h4M4 10v4M20 10v4",
    "viewport": "M3 5h18v12H3zM8 21h8M12 17v4",
    "whole": "M9 4H4v5M15 4h5v5M20 15v5h-5M9 20H4v-5M4 4l6 6M20 4l-6 6M20 20l-6-6M4 20l6-6",
    "polygon": "M5 19L3 9l9-6 9 7-4 9z",
    "sync": "M4 11a8 8 0 0 1 14-4l2 2M20 4v5h-5M20 13a8 8 0 0 1-14 4l-2-2M4 20v-5h5",
    "overlay": "M12 3l9 5-9 5-9-5zM3 13l9 5 9-5",
    "pencil": "M4 20l1-5L16 4l4 4L9 19zM14 6l4 4",
    "recall": "M9 14L4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3",
}
SIZE = 48  # drawn large, scaled down by Qt: sharp at 150 %


def icon(name):
    """The ``name`` icon of PATHS in the current palette's button text colour."""
    colour = QApplication.palette().color(QPalette.ButtonText).name()
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{colour}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        f'<path d="{PATHS[name]}"/></svg>'
    )
    pixmap = QPixmap(SIZE, SIZE)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter, QRectF(0, 0, SIZE, SIZE))
    painter.end()
    return QIcon(pixmap)
