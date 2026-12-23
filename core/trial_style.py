# -*- coding: utf-8 -*-
"""Styles of a trial's lines: the boundary stands out, stratum contours stay quiet, index ones are labelled."""

from qgis.core import (
    Qgis,
    QgsLineSymbol,
    QgsPalLayerSettings,
    QgsRuleBasedRenderer,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

from .fonts import map_font

CONTOUR_COLOUR = "#7B1FA2"
BOUNDARY_COLOUR = "#D32F2F"
INDEX_EVERY = 5  # every fifth stratum contour is thicker and labelled


def contour_step(layer, field="STRAT_ELEV"):
    """Smallest gap between the elevations in ``layer``, or None with fewer than two levels."""
    values = sorted({round(float(v), 3) for v in layer.uniqueValues(layer.fields().indexFromName(field)) if v is not None})
    gaps = [b - a for a, b in zip(values, values[1:]) if b - a > 1e-6]
    return min(gaps) if gaps else None


def _is_index(major):
    return f'abs(round("STRAT_ELEV" / {major}) * {major} - "STRAT_ELEV") < 0.01'


def _contour_labeling(major):
    settings = QgsPalLayerSettings()
    settings.fieldName = f'if({_is_index(major)}, format_number("STRAT_ELEV", 0), \'\')'
    settings.isExpression = True
    settings.placement = getattr(getattr(Qgis, "LabelPlacement", None), "Line", None) or QgsPalLayerSettings.Line
    text = QgsTextFormat()
    text.setFont(map_font())
    text.setSize(7)
    text.setColor(QColor(CONTOUR_COLOUR))
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(0.8)
    buffer.setColor(QColor("#FFFFFF"))
    text.setBuffer(buffer)
    settings.setFormat(text)
    return QgsVectorLayerSimpleLabeling(settings)


def style_stratum_contours(layer):
    """Thin solid lines; every fifth is thicker and carries its elevation (no labels when there is one level)."""
    step = contour_step(layer)
    if step is None:
        layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": CONTOUR_COLOUR, "width": "0.3"})))
        return layer
    major = step * INDEX_EVERY
    root = QgsRuleBasedRenderer.Rule(None)
    for label, expression, colour, width in (
        (f"Index contour ({major:g} m)", _is_index(major), CONTOUR_COLOUR, "0.4"),
        (f"Stratum contour ({step:g} m)", "ELSE", "#B98FCB", "0.15"),
    ):
        symbol = QgsLineSymbol.createSimple({"color": colour, "width": width})
        root.appendChild(QgsRuleBasedRenderer.Rule(symbol, 0, 0, expression, label))
    layer.setRenderer(QgsRuleBasedRenderer(root))
    layer.setLabeling(_contour_labeling(major))
    layer.setLabelsEnabled(True)
    layer.setMapTipTemplate('地層等高線　標高 <b>[% "STRAT_ELEV" %]</b> m')
    return layer


def _line_layer(colour, width):
    layer = QgsSimpleLineSymbolLayer(QColor(colour), width)
    layer.setPenCapStyle(Qt.RoundCap)
    layer.setPenJoinStyle(Qt.RoundJoin)
    return layer


FAULT_COLOUR = "#2A0A3D"


def style_fault(layer):
    """A heavy dark-violet line on a white casing: apart from the red boundaries on any background."""
    symbol = QgsLineSymbol([_line_layer("#FFFFFF", 2.1), _line_layer(FAULT_COLOUR, 1.2)])
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return layer


CONTACT_COLOUR = "#111111"


def style_geologic_contact(layer):
    """Geological map line of a unit boundary, conformable or not: thin solid black."""
    layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol([_line_layer(CONTACT_COLOUR, 0.3)])))
    return layer


def style_boundary(layer):
    """Red line on a white casing, so it reads over any contours."""
    symbol = QgsLineSymbol([_line_layer("#FFFFFF", 1.7), _line_layer(BOUNDARY_COLOUR, 0.85)])
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    layer.setMapTipTemplate('<b>地質境界</b>　[% @layer_name %]<br>長さ [% round($length) %] m')
    return layer
