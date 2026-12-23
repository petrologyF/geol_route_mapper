# -*- coding: utf-8 -*-
"""Longitude/latitude ticks outside the map frame of a print layout.

``choose_graticule_interval`` is pure arithmetic. ``add_graticule`` puts a
``QgsLayoutItemMapGrid`` on a map item: the grid CRS is EPSG:4326 while the map item
keeps its projected CRS, no line is drawn inside the frame (so the printout can be
written on), and degree-minute-second labels sit outside the frame.
"""

import math

_ARC_MINUTE = 1.0 / 60.0
_ARC_SECOND = 1.0 / 3600.0
# 1", 2", 5", 10", 15", 30", 1', 2', 5', 10', 15', 30', 1 degree (in degrees)
GRATICULE_STEPS_DEG = tuple(
    [s * _ARC_SECOND for s in (1, 2, 5, 10, 15, 30)]
    + [m * _ARC_MINUTE for m in (1, 2, 5, 10, 15, 30)]
    + [1.0]
)
TARGET_TICKS = 4  # ticks per side the interval aims at (3 to 5 are fine)
GRID_CRS = "EPSG:4326"


def choose_graticule_interval(span_deg, target_count=TARGET_TICKS):
    """The round degree-minute-second step that gives about ``target_count`` ticks.

    Args:
        span_deg (float): Length of one side of the map frame, in degrees.
        target_count (int): Wanted ticks on that side; 3 to 5 for the default 4.

    Returns:
        float: The step in degrees, one of ``GRATICULE_STEPS_DEG``.
    """
    if span_deg <= 0:
        raise ValueError("経緯度の範囲が 0 です。")
    low, high = target_count - 1, target_count + 1
    inside = [s for s in GRATICULE_STEPS_DEG if low <= math.floor(span_deg / s + 1e-9) <= high]
    pool = inside or list(GRATICULE_STEPS_DEG)
    return min(pool, key=lambda step: abs(span_deg / step - target_count))


def frame_span_deg(rect, crs):
    """``(lon_span, lat_span)`` in degrees of the ground rectangle ``rect`` in ``crs``."""
    from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRectangle

    box = QgsCoordinateTransform(
        crs, QgsCoordinateReferenceSystem(GRID_CRS), QgsProject.instance()
    ).transformBoundingBox(QgsRectangle(*rect))
    return box.width(), box.height()


def choose_page_intervals(rect, crs):
    """``(interval_x, interval_y)`` in degrees for a page covering ``rect``."""
    lon_span, lat_span = frame_span_deg(rect, crs)
    return choose_graticule_interval(lon_span), choose_graticule_interval(lat_span)


def add_graticule(map_item, interval_x, interval_y, font_size=7):
    """Add an EPSG:4326 grid with outside DMS labels and exterior ticks to ``map_item``."""
    from qgis.core import QgsCoordinateReferenceSystem, QgsLayoutItemMapGrid
    from qgis.PyQt.QtGui import QColor

    from .fonts import print_font

    grid = QgsLayoutItemMapGrid("Graticule", map_item)
    map_item.grids().addGrid(grid)
    grid.setCrs(QgsCoordinateReferenceSystem(GRID_CRS))
    grid.setUnits(QgsLayoutItemMapGrid.MapUnit)
    grid.setIntervalX(interval_x)
    grid.setIntervalY(interval_y)
    grid.setStyle(QgsLayoutItemMapGrid.FrameAnnotationsOnly)  # no line inside the frame
    grid.setFrameStyle(QgsLayoutItemMapGrid.ExteriorTicks)
    grid.setFrameWidth(1.2)
    grid.setFramePenSize(0.25)
    grid.setFramePenColor(QColor("black"))
    grid.setAnnotationEnabled(True)
    grid.setAnnotationFormat(QgsLayoutItemMapGrid.DegreeMinuteSecond)
    grid.setAnnotationPrecision(0)
    grid.setAnnotationFont(print_font(font_size))
    grid.setAnnotationFontColor(QColor("#222222"))
    grid.setAnnotationFrameDistance(1.2)
    _place_annotations(grid)
    return grid


def _place_annotations(grid):
    from qgis.core import QgsLayoutItemMapGrid as Grid

    for side in (Grid.Left, Grid.Right, Grid.Top, Grid.Bottom):
        grid.setAnnotationPosition(Grid.OutsideMapFrame, side)
        grid.setAnnotationDisplay(Grid.ShowAll, side)
    for side in (Grid.Left, Grid.Right):  # latitudes run along the frame
        grid.setAnnotationDirection(Grid.BoundaryDirection, side)
    for side in (Grid.Top, Grid.Bottom):
        grid.setAnnotationDirection(Grid.Horizontal, side)
