# -*- coding: utf-8 -*-
"""Print layout for a black-and-white field map: one layout, one page per tile.

``plan_pages`` is pure arithmetic (testable without QGIS). ``create_print_layout``
builds the ``QgsPrintLayout``. Ground distances are in metres of a projected CRS,
so the scale of every map item is exact.
"""

import math

from .basemap_generator import print_contour_layers
from .fonts import print_font
from . import graticule, layer_select, north_mark

# Paper in mm, portrait (width, height). B4 is JIS B4.
PAPERS = {"A4": (210.0, 297.0), "B4": (257.0, 364.0), "A3": (297.0, 420.0)}
SCALES = (2500, 5000, 10000)
MARGIN_MM = 18.0  # blank border: longitude/latitude labels next to the frame, page numbers outside them
GUIDE_BAND_MM = 10.0  # outer strip (from the paper edge) for the neighbour page numbers
OVERLAP_RATIO = 0.05  # shared strip between neighbouring pages, as a share of the map frame
MAX_OVERLAP_RATIO = 0.25
NORTH_MARK_MM = 24.0  # side of the square north mark inside the map frame
CONFIRM_ABOVE = 20  # more pages than this need a confirmation
_EPS = 1e-6


def page_size_mm(paper, landscape):
    """``(width, height)`` in mm of ``paper`` in the chosen orientation."""
    width, height = PAPERS[paper]
    return (height, width) if landscape else (width, height)


def map_size_mm(paper, landscape, margin=MARGIN_MM, panel=0.0):
    """Size of the map frame on one page; ``panel`` mm are kept free at the right."""
    width, height = page_size_mm(paper, landscape)
    return width - 2 * margin - panel, height - 2 * margin


def check_overlap_ratio(ratio):
    """``ratio`` as a float; ValueError unless ``0 <= ratio <= 0.25``."""
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        raise ValueError("overlap_ratio は 0 から 0.25 の数値です。") from None
    if not 0.0 <= value <= MAX_OVERLAP_RATIO:
        raise ValueError(f"overlap_ratio は 0 から {MAX_OVERLAP_RATIO} の範囲です（{ratio}）。")
    return value


def tile_steps_m(scale, paper, landscape, margin=MARGIN_MM, overlap_ratio=OVERLAP_RATIO, panel=0.0):
    """``(tile_w, tile_h, step_w, step_h)``: ground size of a page and the shift to the next.

    The shared strip is ``overlap_ratio`` of the page's own width and height, so every
    paper size and orientation overlaps by the same share.
    """
    ratio = check_overlap_ratio(overlap_ratio)
    map_w, map_h = map_size_mm(paper, landscape, margin, panel)
    tile_w, tile_h = map_w / 1000.0 * scale, map_h / 1000.0 * scale
    return tile_w, tile_h, tile_w * (1.0 - ratio), tile_h * (1.0 - ratio)


def _count(total, tile, step):
    if total <= tile + _EPS:
        return 1
    return int(math.ceil((total - tile) / step - _EPS)) + 1


def plan_pages(
    width_m, height_m, scale, paper="A4", landscape=False, margin=MARGIN_MM, overlap_ratio=OVERLAP_RATIO, panel=0.0
):
    """How many pages cover a ground area of ``width_m`` x ``height_m``.

    Returns:
        tuple: ``(rows, cols)``. 1 x 1 when the area fits on one page.
    """
    if width_m <= 0 or height_m <= 0:
        raise ValueError("対象範囲の大きさが 0 です。")
    tile_w, tile_h, step_w, step_h = tile_steps_m(scale, paper, landscape, margin, overlap_ratio, panel)
    return _count(height_m, tile_h, step_h), _count(width_m, tile_w, step_w)


def page_extents(
    extent, scale, paper="A4", landscape=False, margin=MARGIN_MM, overlap_ratio=OVERLAP_RATIO, panel=0.0
):
    """Ground rectangle of every page, row by row from the top left.

    The first page has its top left corner on the top left corner of ``extent``
    ``(xmin, ymin, xmax, ymax)`` (metres). Later pages follow to the right and downward,
    overlapping by ``overlap_ratio`` of the page; whatever is left over falls beyond the right and
    bottom edges of the last column and row. The scale never changes. An area that
    fits on one page is placed the same way (top left, not centred).

    Returns:
        list: ``[(row, col, (xmin, ymin, xmax, ymax)), ...]`` with 1-based row/col.
    """
    xmin, ymin, xmax, ymax = extent
    rows, cols = plan_pages(xmax - xmin, ymax - ymin, scale, paper, landscape, margin, overlap_ratio, panel)
    tile_w, tile_h, step_w, step_h = tile_steps_m(scale, paper, landscape, margin, overlap_ratio, panel)
    pages = []
    for row in range(rows):
        for col in range(cols):
            x0 = xmin + col * step_w
            y1 = ymax - row * step_h
            pages.append((row + 1, col + 1, (x0, y1 - tile_h, x0 + tile_w, y1)))
    return pages


def page_label(number, total, row, col):
    """Text such as ``1/4 (R1-C1)``."""
    return f"{number}/{total} (R{row}-C{col})"


def neighbour_pages(row, col, rows, cols):
    """Page numbers (1, 2, 3 ... row by row) reached by leaving page ``(row, col)``.

    Returns:
        dict: ``{"north", "south", "east", "west"}``; None where the grid ends
        (so a one-page layout has no neighbours).
    """
    def number(r, c):
        return (r - 1) * cols + c

    return {
        "north": number(row - 1, col) if row > 1 else None,
        "south": number(row + 1, col) if row < rows else None,
        "east": number(row, col + 1) if col < cols else None,
        "west": number(row, col - 1) if col > 1 else None,
    }


_ARROWS = {"north": "↑", "south": "↓", "east": "→", "west": "←"}


def neighbour_texts(row, col, rows, cols):
    """``{"north": "↑ 1", ...}`` for the sides that have a neighbour."""
    found = neighbour_pages(row, col, rows, cols)
    return {side: f"{_ARROWS[side]} {number}" for side, number in found.items() if number is not None}


def plan_text(rows, cols):
    """Text such as ``予定: 2 枚（縦 1 × 横 2）``."""
    return f"予定: {rows * cols} 枚（縦 {rows} × 横 {cols}）"


def needs_confirmation(rows, cols):
    return rows * cols > CONFIRM_ABOVE


def resolve_print_area(dem_layer=None, extent=None, view=None):
    """The ground area to print, as ``((xmin, ymin, xmax, ymax), crs)`` in metres.

    Uses ``extent`` ``(QgsRectangle, authid)`` if given, else the whole DEM, else
    ``view`` ``(QgsRectangle, QgsCoordinateReferenceSystem)`` (the map view).
    A geographic source is converted to the DEM's metre CRS, or the local UTM zone,
    so that page counts and scales are right.

    Returns:
        tuple | None: None when there is nothing usable.
    """
    from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject

    from .utils import compute_utm_crs, working_crs

    if dem_layer is not None and dem_layer.isValid():
        crs = working_crs(dem_layer)
        if extent is not None:
            rect, source = extent[0], QgsCoordinateReferenceSystem(extent[1])
        else:
            rect, source = dem_layer.extent(), dem_layer.crs()
    elif view is not None:
        rect, source = view
        if not source.isValid():
            return None
        crs = source
        if source.isGeographic():
            crs = compute_utm_crs(rect.center().x(), rect.center().y())
    else:
        return None
    if source != crs:
        rect = QgsCoordinateTransform(source, crs, QgsProject.instance()).transformBoundingBox(rect)
    if rect.isEmpty():
        return None
    return (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()), crs


def layout_name(paper, landscape, scale):
    """``Print_A4_P_5000`` (``P`` portrait, ``L`` landscape)."""
    return f"Print_{paper}_{'L' if landscape else 'P'}_{int(scale)}"


def _new_layout(project, name, page_size, page_count):
    """A layout of ``page_count`` pages of ``page_size`` mm, under a name not yet used."""
    from qgis.core import QgsLayoutItemPage, QgsLayoutSize, QgsPrintLayout, QgsUnitTypes

    size = QgsLayoutSize(*page_size, QgsUnitTypes.LayoutMillimeters)
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(_free_name(project, name))
    collection = layout.pageCollection()
    collection.page(0).setPageSize(size)
    for _ in range(page_count - 1):
        page = QgsLayoutItemPage(layout)
        page.setPageSize(size)
        collection.addPage(page)
    return layout


def _add_map(layout, index, frame_mm, view, layers):
    """The framed map of page ``index``; ``view`` is ``(crs, rect, scale)``.

    ``layers`` fixes what the map draws; None follows the visible layers.
    """
    from qgis.core import QgsLayoutItemMap, QgsRectangle

    crs, rect, scale = view
    map_item = QgsLayoutItemMap(layout)
    _place(layout, map_item, index, MARGIN_MM, MARGIN_MM, *frame_mm)
    map_item.setCrs(crs)
    map_item.setExtent(QgsRectangle(*rect))
    map_item.setScale(float(scale))
    if layers is not None:
        map_item.setLayers(layers)
        map_item.setKeepLayerSet(True)
    _style_map_frame(map_item)
    return map_item


def create_print_layout(
    project,
    extent,
    crs,
    paper="A4",
    landscape=False,
    scale=5000,
    name=None,
    layers=None,
    overlap_ratio=OVERLAP_RATIO,
    declination_west_deg=0.0,
    title=None,
    subtitle=None,
    legend=None,
    fine_contours=True,
):
    """Build a layout with one page per tile and register it in the project.

    Args:
        project (QgsProject): Project whose layers are drawn and that gets the layout.
        extent (tuple): ``(xmin, ymin, xmax, ymax)`` in ``crs`` (metres).
        crs (QgsCoordinateReferenceSystem): Projected CRS of ``extent``. The map
            items use it, whatever the project CRS is, so the scale is exact.
        paper (str): ``A4``, ``B4`` or ``A3``.
        landscape (bool): Page orientation.
        scale (int): Scale denominator.
        name (str, optional): Layout name (default ``Print_A4_P_5000``); ``_02``, ``_03`` ... is added if it exists.
        layers (list, optional): Layers every map item draws, fixed in the layout
            (front first, like the layer tree). ``None`` follows the visible
            layers (a shown "Target range" guide is left out by fixing the
            others); an empty list is an error.
        overlap_ratio (float): Share of the page shared with its neighbour, 0 to 0.25.
        declination_west_deg (float): Magnetic declination (west positive) for the
            north mark of every page.
        title, subtitle (str, optional): Title block in a panel right of the map.
        legend (bool, optional): Geological legend in that panel; ``None`` adds it when unit
            polygons are drawn. The panel narrows the map frame, never the scale.
        fine_contours (bool): Draw the auxiliary (1 m) contours of a basemap, which
            are hidden on screen. The map canvas is not changed; with such a layer in the
            project, ``layers=None`` fixes the visible layers into the layout.

    Returns:
        QgsPrintLayout: The registered layout.
    """
    from . import map_legend

    if layers is not None and not layers:
        raise ValueError("印刷するレイヤが 1 つも指定されていません。")
    if not crs.isValid() or crs.isGeographic():
        raise ValueError("印刷レイアウトには、メートル単位の投影座標系が必要です。")
    layers = print_contour_layers(project, layers, bool(fine_contours))
    layers = layer_select.without_guides(project, layers)
    panel = map_legend.panel_width(project, layers, title or subtitle, legend)
    with_legend = map_legend.has_geology(project, layers) if legend is None else bool(legend)
    entries = map_legend.legend_entries(project, layers) if with_legend else None
    pages = page_extents(extent, scale, paper, landscape, overlap_ratio=overlap_ratio, panel=panel)
    page_w, page_h = page_size_mm(paper, landscape)
    fixed_layers = None if layers is None else layer_select.order_like_tree(project, layers)
    layout = _new_layout(
        project, name or layout_name(paper, landscape, scale), (page_w, page_h), len(pages)
    )
    rows, cols = max(p[0] for p in pages), max(p[1] for p in pages)
    interval = graticule.choose_page_intervals(pages[0][2], crs)  # one step for every page
    for index, (row, col, rect) in enumerate(pages):
        frame = map_size_mm(paper, landscape, panel=panel)
        map_item = _add_map(layout, index, frame, (crs, rect, scale), fixed_layers)
        graticule.add_graticule(map_item, *interval)
        label = page_label(index + 1, len(pages), row, col)
        _add_page_furniture(
            layout, map_item, index, rect, crs, (page_w, page_h), scale, label, declination_west_deg, panel
        )
        if panel:
            map_legend.add_panel(layout, index, (page_w, page_h), MARGIN_MM, title, subtitle, int(scale), entries)
        _add_neighbour_guides(layout, index, (page_w, page_h), neighbour_texts(row, col, rows, cols))
    project.layoutManager().addLayout(layout)
    return layout


def _free_name(project, base):
    """``base``, or ``base_02``, ``base_03`` ... if a layout already has that name."""
    final, number = base, 2
    while project.layoutManager().layoutByName(final) is not None:
        final, number = f"{base}_{number:02d}", number + 1
    return final


def _place(layout, item, index, x, y, w, h):
    """Put ``item`` at ``(x, y)`` mm from the top left corner of page ``index``."""
    from qgis.core import QgsLayoutPoint, QgsLayoutSize, QgsUnitTypes

    mm = QgsUnitTypes.LayoutMillimeters
    point = layout.pageCollection().pagePositionToLayoutPosition(index, QgsLayoutPoint(x, y, mm))
    item.attemptMove(QgsLayoutPoint(point.x(), point.y(), mm))
    item.attemptResize(QgsLayoutSize(w, h, mm))
    layout.addLayoutItem(item)


def _style_map_frame(map_item):
    from qgis.PyQt.QtGui import QColor

    map_item.setFrameEnabled(True)
    map_item.setFrameStrokeWidth(_mm(0.2))
    map_item.setFrameStrokeColor(QColor("#666666"))


def _add_page_furniture(layout, map_item, index, rect, crs, page_size, scale, label_text, declination, panel=0.0):
    """Page number, scale bar and north mark of one page."""
    from qgis.core import QgsLayoutItemLabel, QgsLayoutItemPicture, QgsLayoutItemScaleBar, QgsUnitTypes
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QColor

    from .azimuth import grid_convergence

    page_w, page_h = page_size
    map_w, map_h = page_w - 2 * MARGIN_MM - panel, page_h - 2 * MARGIN_MM
    label = QgsLayoutItemLabel(layout)
    label.setText(f"{label_text}    1:{scale:,}")
    label.setFont(print_font(8))
    label.setFontColor(QColor("#444444"))
    label.setHAlign(Qt.AlignRight)
    label.setVAlign(Qt.AlignVCenter)
    _place(layout, label, index, MARGIN_MM, 2.0, map_w, 6.0)

    bar = QgsLayoutItemScaleBar(layout)
    bar.setLinkedMap(map_item)
    bar.setStyle("Single Box")
    bar.setUnits(QgsUnitTypes.DistanceMeters)
    bar.setNumberOfSegmentsLeft(0)
    bar.setNumberOfSegments(2)
    bar.setUnitsPerSegment(scale / 1000.0 * 10.0)  # 10 mm on paper per segment
    bar.setUnitLabel("m")
    bar.setBackgroundEnabled(True)
    bar.setBackgroundColor(QColor(255, 255, 255, 200))
    _place(layout, bar, index, MARGIN_MM + 2.0, page_h - MARGIN_MM - 14.0, 50.0, 12.0)

    centre = ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)
    mark = QgsLayoutItemPicture(layout)
    svg = north_mark.north_mark_svg(declination, grid_convergence(centre[0], centre[1], crs))
    mark.setPicturePath(north_mark.svg_picture_path(svg))
    mark.setBackgroundEnabled(True)
    mark.setBackgroundColor(QColor(255, 255, 255, 200))
    _place(layout, mark, index, MARGIN_MM + map_w - NORTH_MARK_MM - 2.0, MARGIN_MM + 2.0, NORTH_MARK_MM, NORTH_MARK_MM)


def _add_neighbour_guides(layout, index, page_size, texts):
    """``↑ 1`` ... in the outer strip of each side, beyond the longitude/latitude labels."""
    from qgis.core import QgsLayoutItemLabel
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QColor

    page_w, page_h = page_size
    band, h = GUIDE_BAND_MM, 6.0
    spots = {  # side: (x, y, width, height) in mm on the page
        "north": ((page_w - 20.0) / 2, 2.0, 20.0, h),
        "south": ((page_w - 20.0) / 2, page_h - 2.0 - h, 20.0, h),
        "west": (1.5, (page_h - h) / 2, band, h),
        "east": (page_w - 1.5 - band, (page_h - h) / 2, band, h),
    }
    for side, text in texts.items():
        label = QgsLayoutItemLabel(layout)
        label.setText(text)
        label.setFont(print_font(9))
        label.setFontColor(QColor("black"))
        label.setHAlign(Qt.AlignHCenter)
        label.setVAlign(Qt.AlignVCenter)
        _place(layout, label, index, *spots[side])


def _mm(value):
    from qgis.core import QgsLayoutMeasurement, QgsUnitTypes

    return QgsLayoutMeasurement(value, QgsUnitTypes.LayoutMillimeters)
