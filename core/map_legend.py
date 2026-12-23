# -*- coding: utf-8 -*-
"""Title block and geological legend in a panel to the right of each printed map.

The panel follows the convention for geological maps: the legend is outside the map frame,
units run from youngest (top) to oldest, and the symbols drawn on the map follow as their own
group, each named in Japanese with the English wording under it.
"""

import math
import re

from qgis.core import (
    QgsFillSymbol,
    QgsLayoutItemLabel,
    QgsLayoutItemPolyline,
    QgsLayoutItemShape,
    QgsLineSymbol,
    QgsProject,
)
from qgis.PyQt.QtCore import QPointF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QPolygonF

from .map_layers import ENTERED_PROPERTY
from .fonts import map_font, print_font
from .geol_polygons import LAYER_PREFIX
from .layer_select import visible_layers
from .outcrop_points import (
    BAR_MM, BAR_WIDTH_MM, DIP_NUMBER_MM, DIP_NUMBER_PT, DOT_MM, HORIZONTAL_MAX_DIP, TICK_MM, VERTICAL_MIN_DIP,
)

PANEL_MM = 68.0  # taken from the map frame's width, including the gap for latitude labels
GAP_MM = 12.0
DEFAULT_TITLE = "地質図"
BOX_W, BOX_H, ROW_MM = 10.0, 6.0, 8.0
SYMBOL_W, SYMBOL_H = 10.0, 6.4
TEXT_JA, TEXT_EN = 8.0, 6.5  # point sizes of the two lines of a symbol's name
ENTRY_GAP = 2.4
TEXT_GAP_MM = 3.0  # between a unit box or a symbol and its name
HEADING_MM = 9.0  # room kept for the "Symbols" heading
TITLE_PT, SUBTITLE_PT, BODY_PT, NOTE_PT = 15, 8.5, 9, 7
INK = "#000000"

# key: (name, English name), in the order of the legend
SYMBOLS = {
    "contact": ("地層・岩体の境界（存在確実，位置正確）",
                "Boundary of geologic unit (identity and existence certain, location accurate)"),
    "fault": ("断層（存在確実，位置正確）", "Fault (identity and existence certain, location accurate)"),
    "dipping": ("層理面の走向及び傾斜", "Strike and dip of bedding plane"),
    "horizontal": ("水平な層理面", "Horizontal bedding plane"),
    "vertical": ("直立した層理面の走向", "Strike of vertical bedding plane"),
}
LINE_WIDTHS = {"contact": 0.3, "fault": 1.2}


def _drawn(project, layers):
    return list(layers) if layers is not None else visible_layers(project)


def has_geology(project, layers=None):
    """True when unit polygons are among the layers the map draws."""
    return any(layer.name().startswith(LAYER_PREFIX) for layer in _drawn(project, layers))


def panel_width(project=None, layers=None, title=None, legend=None):
    """Width in mm taken for the panel: 0 with no title and no legend.

    ``legend=None`` follows the layers: on when unit polygons are drawn.
    """
    project = project or QgsProject.instance()
    wanted = has_geology(project, layers) if legend is None else bool(legend)
    return PANEL_MM if wanted or title else 0.0


def legend_entries(project=None, layers=None):
    """``{"units": [(label, colour)], "symbols": [key]}`` of the drawn layers.

    ``key`` is a key of ``SYMBOLS``; only what the layers actually hold is listed. Units keep
    the order of the polygon layer's categories (youngest first).
    """
    project = project or QgsProject.instance()
    units, symbols = {}, set()
    for layer in _drawn(project, layers):
        name = layer.name()
        if name.startswith(LAYER_PREFIX):
            # a person may have restyled the layer: only a categorised one lists its units
            for category in getattr(layer.renderer(), "categories", list)():
                units.setdefault(str(category.value()), category.symbol().color().name())
        elif name.startswith("Fault_"):
            symbols.add("fault")
        elif name.startswith("Geologic_Boundary"):
            symbols.add("contact")
        elif name.startswith(("Attitudes_", "Outcrops_")) or layer.customProperty(ENTERED_PROPERTY):
            symbols |= _attitude_kinds(layer)
    return {"units": list(units.items()), "symbols": [k for k in SYMBOLS if k in symbols]}


def _attitude_kinds(layer):
    """Which bedding symbols a layer of readings draws; a reading without a dip draws none."""
    index = layer.fields().indexFromName("dip")
    if index < 0:
        return set()
    kinds = set()
    for feature in layer.getFeatures():
        try:
            dip = float(feature[index])
        except (TypeError, ValueError):
            continue
        if dip <= HORIZONTAL_MAX_DIP:
            kinds.add("horizontal")
        elif dip >= VERTICAL_MIN_DIP:
            kinds.add("vertical")
        else:
            kinds.add("dipping")
    return kinds


def _metrics(size, bold=False):
    """Font metrics on a 100 px font and the factor that turns them into mm at ``size`` points."""
    font = print_font(size, bold)
    font.setPixelSize(100)
    return QFontMetricsF(font), size * 0.3528 / 100.0


_NO_LINE_START = "）)」』】，、。・：；！？,.:;!?"


def wrap(text, size, width, bold=False):
    """``text`` broken into lines no wider than ``width`` mm.

    Latin words stay whole; Japanese breaks between characters, preferably before a bracket.
    """
    metrics, mm = _metrics(size, bold)

    def fits(part):
        return metrics.horizontalAdvance(part.rstrip()) * mm <= width

    lines, line = [], ""
    tokens = re.findall(r"（[^（）]*）|[!-~]+ *|.", text)
    parts = []
    for token in tokens:  # a token wider than the line is broken between characters
        parts.extend([token] if fits(token) else token)
    for token in parts:
        if fits(line + token):
            line += token
            continue
        carried = ""  # punctuation may not open a line: take the character before it down too
        while len(line) > 1 and (carried + token)[0] in _NO_LINE_START:
            line, carried = line[:-1], line[-1] + carried
        if line.strip():
            lines.append(line.rstrip())
        line = carried + token
    return lines + [line.rstrip()] if line else lines


def text_block(text, size, width, bold=False):
    """``(text with line breaks, height in mm)`` of a label ``width`` mm wide."""
    lines = wrap(text, size, width - 2.0, bold)
    metrics, mm = _metrics(size, bold)
    return "\n".join(lines), len(lines) * metrics.lineSpacing() * mm + 1.0


def _symbol_block(key, width):
    ja, en = SYMBOLS[key]
    ja, ja_h = text_block(ja, TEXT_JA, width)
    en, en_h = text_block(en, TEXT_EN, width)
    return ja, ja_h, en, en_h, max(ja_h + en_h, SYMBOL_H)


def add_panel(layout, index, page_size, margin, title, subtitle, scale, entries):
    """The title block and legend of page ``index``, at the right edge of the page."""
    width = PANEL_MM - GAP_MM
    left = page_size[0] - margin - width
    bottom = page_size[1] - margin
    y = _text(layout, index, left, margin, width, title or DEFAULT_TITLE, TITLE_PT, bold=True)
    if subtitle:
        y = _text(layout, index, left, y, width, subtitle, SUBTITLE_PT)
    y = _text(layout, index, left, y, width, f"縮尺 1:{scale:,}", BODY_PT) + 1.5
    if entries is None:
        return
    _line(layout, index, [(left, y), (left + width, y)], INK, 0.3)
    y += 2.5

    text_w = width - SYMBOL_W - TEXT_GAP_MM
    blocks = [(key, _symbol_block(key, text_w)) for key in entries["symbols"]]
    # the symbols below the units keep their room however long the column is
    reserved = sum(block[-1] + ENTRY_GAP for _, block in blocks) + (HEADING_MM if blocks else 0.0)
    if entries["units"]:
        y = _add_units(layout, index, (left, y, width), bottom - reserved, entries["units"])
    if blocks:
        _add_symbols(layout, index, (left, y, width), bottom, blocks)


def _add_units(layout, index, area, limit, units):
    """The column of unit boxes in ``area`` (left, top, width); returns the y below it."""
    left, y, width = area
    y = _text(layout, index, left, y, width, "地層（上が新しい）", BODY_PT, bold=True) + 1.0
    name_w = width - BOX_W - TEXT_GAP_MM
    for number, (label, colour) in enumerate(units):
        name, height = text_block(label, BODY_PT, name_w)
        height = max(BOX_H, height)
        last = number == len(units) - 1
        if y + height + (0.0 if last else ROW_MM) > limit:  # say so instead of dropping silently
            left_out = len(units) - number
            return _text(layout, index, left, y, width, f"ほか {left_out} 層は欄に入りません", 8) + 1.0
        _unit_box(layout, index, left, y, label, colour)
        _label(layout, index, left + BOX_W + TEXT_GAP_MM, y, name_w, height, name, BODY_PT)
        y += height + (ROW_MM - BOX_H)
    return y


def _add_symbols(layout, index, area, bottom, blocks):
    """The symbol list in ``area`` (left, top, width), stopping above ``bottom``."""
    left, y, width = area
    text_left = left + SYMBOL_W + TEXT_GAP_MM
    text_w = width - SYMBOL_W - TEXT_GAP_MM
    y = _text(layout, index, left, y + 2.0, width, "凡例　Symbols", BODY_PT, bold=True) + 1.5
    for number, (key, (ja, ja_h, en, en_h, height)) in enumerate(blocks):
        if y + height > bottom:
            if y + 4.0 <= bottom:
                note = f"ほか {len(blocks) - number} 件の記号は欄に入りません"
                _text(layout, index, left, y, width, note, NOTE_PT)
            return
        _symbol(layout, index, key, left, y)
        _label(layout, index, text_left, y, text_w, ja_h, ja, TEXT_JA)
        _label(layout, index, text_left, y + ja_h, text_w, en_h, en, TEXT_EN)
        y += height + ENTRY_GAP


def _symbol(layout, index, key, left, top):
    """The graphic of ``key`` in a box ``SYMBOL_W`` by ``SYMBOL_H`` mm, lines rising at 30 degrees."""
    cx, cy = left + SYMBOL_W / 2, top + SYMBOL_H / 2
    along = (math.cos(math.radians(30)), -math.sin(math.radians(30)))
    down = (-along[1], along[0])  # across the strike, to the lower right

    def at(a, d=0.0):
        return (cx + along[0] * a + down[0] * d, cy + along[1] * a + down[1] * d)

    if key in LINE_WIDTHS:
        half = SYMBOL_W / 2 / along[0]
        _line(layout, index, [at(-half), at(half)], INK, LINE_WIDTHS[key])
        return
    half = BAR_MM / 2
    if key == "horizontal":
        _line(layout, index, [(cx - half, cy), (cx + half, cy)], INK, BAR_WIDTH_MM)
        _line(layout, index, [(cx, cy - half), (cx, cy + half)], INK, BAR_WIDTH_MM)
    else:
        _line(layout, index, [at(-half), at(half)], INK, BAR_WIDTH_MM)
        _line(layout, index, [at(0, -TICK_MM if key == "vertical" else 0.0), at(0, TICK_MM)], INK, BAR_WIDTH_MM)
    _dot(layout, index, cx, cy, DOT_MM)  # the marks of the map, at their size
    if key == "dipping":
        x, y = at(0, DIP_NUMBER_MM)
        _label(layout, index, x - 2.5, y - 2.0, 5.0, 4.0, "35", DIP_NUMBER_PT, align=Qt.AlignHCenter, font=map_font())


def _position(layout, index, x, y):
    from qgis.core import QgsLayoutPoint, QgsUnitTypes

    point = QgsLayoutPoint(x, y, QgsUnitTypes.LayoutMillimeters)
    return layout.pageCollection().pagePositionToLayoutPosition(index, point)


def _place(layout, item, index, x, y, w, h):
    from qgis.core import QgsLayoutPoint, QgsLayoutSize, QgsUnitTypes

    mm = QgsUnitTypes.LayoutMillimeters
    point = _position(layout, index, x, y)
    item.attemptMove(QgsLayoutPoint(point.x(), point.y(), mm))
    item.attemptResize(QgsLayoutSize(w, h, mm))
    layout.addLayoutItem(item)


def _label(layout, index, x, y, w, h, text, size, bold=False, italic=False, align=Qt.AlignLeft, font=None):
    """A label; returns the y below it."""
    item = QgsLayoutItemLabel(layout)
    item.setText(text)
    if font is None:
        font = print_font(size, bold, italic)
    font.setPointSizeF(size)
    item.setFont(font)
    item.setFontColor(QColor(INK))
    item.setHAlign(align)
    item.setVAlign(Qt.AlignVCenter)
    _place(layout, item, index, x, y, w, h)
    return y + h


def _text(layout, index, x, y, w, text, size, bold=False):
    """A label as tall as its wrapped text needs; returns the y below it."""
    text, height = text_block(text, size, w, bold)
    return _label(layout, index, x, y, w, height, text, size, bold)


def _dot(layout, index, x, y, size=1.0):
    dot = QgsLayoutItemShape(layout)
    dot.setShapeType(QgsLayoutItemShape.Ellipse)
    dot.setSymbol(QgsFillSymbol.createSimple({"color": INK, "outline_style": "no"}))
    _place(layout, dot, index, x - size / 2, y - size / 2, size, size)


def _unit_box(layout, index, x, y, label, colour):
    box = QgsLayoutItemShape(layout)
    box.setShapeType(QgsLayoutItemShape.Rectangle)
    box.setSymbol(QgsFillSymbol.createSimple({"color": colour, "outline_color": "#111111", "outline_width": "0.2"}))
    _place(layout, box, index, x, y, BOX_W, BOX_H)
    metrics, mm = _metrics(8)
    if metrics.horizontalAdvance(label) * mm <= BOX_W - 1.0:  # a long name is only written beside the box
        _label(layout, index, x, y, BOX_W, BOX_H, label, 8, align=Qt.AlignHCenter)


def _line(layout, index, points, colour, width):
    polygon = QPolygonF()
    for x, y in points:
        point = _position(layout, index, x, y)
        polygon.append(QPointF(point.x(), point.y()))
    item = QgsLayoutItemPolyline(polygon, layout)
    item.setSymbol(QgsLineSymbol.createSimple({"color": colour, "width": str(width)}))
    layout.addLayoutItem(item)
