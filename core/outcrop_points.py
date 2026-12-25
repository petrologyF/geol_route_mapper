# -*- coding: utf-8 -*-
"""The outcrops a trial was built from, with their misfit to the modeled surface."""

import re
import zlib

import numpy as np
from osgeo import gdal
from qgis.PyQt.QtGui import QColor
from qgis.core import (
    Qgis,
    QgsProject,
    QgsRuleBasedLabeling,
    QgsRuleBasedRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsUnitTypes,
    QgsPointXY,
    QgsProperty,
    QgsSimpleMarkerSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSymbolLayer,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)

from .fonts import map_font
from .boundary_rows import (
    DIP, KIND, LABEL, STRIKE, TABLE_ROW, X, Y, Z,
    default_attitude_labels, normalise_rows, reference_rows, target_rows,
)
from .structure_modeler import _bilinear_sample
from .utils import make_field


def trial_outcrops(trial_data):
    """``(x, y, z, strike, dip)`` per input outcrop; unknown attitudes are None.

    A trial drawn from a strike line has no single reference outcrop.
    """
    params = trial_data["params"]
    if trial_data["mode"] == "planar":
        if params.get("line_xy"):
            return []
        return [tuple(params[key] for key in ("x0", "y0", "z0", "strike_deg", "dip_deg"))]
    if trial_data["mode"] == "boundary":
        rows = normalise_rows(params.get("outcrops") or [])
        return [tuple(row[:5]) for row in target_rows(rows, params.get("target_boundary", ""))]
    attitudes = {
        (att[0], att[1]): (att[3], att[4])
        for att in params.get("outcrop_attitudes") or []
    }
    return [
        (x, y, z, *attitudes.get((x, y), (None, None)))
        for x, y, z in params.get("control_points") or []
    ]


def trial_attitudes(trial_data, grid_params=None):
    """Readings a boundary trial followed, as dicts (``no`` is the table row).

    ``grid_params`` are the params after the azimuth correction (they turn the symbols);
    without them the stored strikes are used. Other modes have no such readings.
    """
    if trial_data["mode"] != "boundary":
        return []
    params = trial_data["params"]
    rows = normalise_rows(params.get("outcrops") or [])
    target = params.get("target_boundary", "")
    labels = params.get("attitude_labels")
    if labels is None:
        labels = default_attitude_labels(rows, target)
    used = reference_rows(rows, labels)
    grid_rows = {r[TABLE_ROW]: r for r in normalise_rows((grid_params or params).get("outcrops") or [])}
    return [
        {
            "no": row[TABLE_ROW], "x": row[X], "y": row[Y], "z": row[Z], "strike": row[STRIKE],
            "dip": row[DIP], "unit": row[LABEL], "kind": row[KIND],
            "grid_strike": grid_rows[row[TABLE_ROW]][STRIKE],
        }
        for row in used
    ]


def surface_elevations(raster_path, points):
    """Modeled surface elevation under each point (NaN outside the raster)."""
    dataset = gdal.Open(raster_path, gdal.GA_ReadOnly)
    if dataset is None:
        raise RuntimeError(f"Unable to open raster: {raster_path}")
    band = dataset.GetRasterBand(1)
    return _bilinear_sample(
        band.ReadAsArray().astype(np.float64),
        band.GetNoDataValue(),
        dataset.GetGeoTransform(),
        np.array([point[0] for point in points], dtype=np.float64),
        np.array([point[1] for point in points], dtype=np.float64),
    )


# Colours of the attitude marks: ordinary reading, boundary reading, flagged reading.
COLOUR_UNIT, COLOUR_BOUNDARY, COLOUR_FLAGGED = "#4D4D4D", "#111111", "#D95F02"
# One colour per unit (colour-blind safe, none orange: orange means "check this reading").
# The unit is told by colour, so A is always blue and B always green; a boundary is black.
UNIT_PALETTE = ("#0072B2", "#009E73", "#CC79A7", "#56B4E9", "#7B3294", "#8C564B", "#B8860B", "#2C7FB8")


def label_colour(label, kind=None):
    """Colour of a reading: black for a boundary, else the unit's own colour.

    A is blue, B green, ...; a trailing number steps on from there (A1 blue, A2 green, ...).
    """
    label = str(label or "").strip()
    if kind in ("boundary", "境界") or "/" in label:
        return COLOUR_BOUNDARY
    if not label:
        return COLOUR_UNIT
    first = label[0].upper()
    index = ord(first) - ord("A") if "A" <= first <= "Z" else zlib.crc32(label.encode("utf-8"))
    number = re.search(r"\d+$", label)
    if number and "A" <= first <= "Z":
        index += int(number.group()) - 1
    return UNIT_PALETTE[index % len(UNIT_PALETTE)]


# How the marks are coloured. ``black_dot``: black bar, tick and dip number with the unit
# told by the centre dot (reads on coloured geology). ``unit``: the whole mark in the unit's
# colour. ``black``: all black, as printed.
BLACK_DOT, UNIT, BLACK = "black_dot", "unit", "black"
SYMBOL_COLOUR_MODES = (BLACK_DOT, UNIT, BLACK)
DEFAULT_SYMBOL_MODE = BLACK_DOT
_MODE_KEY = ("GeolRouteMapper", "symbol_colour_mode")
# Custom property of a styled layer: which styling function redraws it.
STYLE_PROPERTY = "grm/marks"
INK, HALO = "#000000", "#FFFFFF"
# Size of a mark in millimetres; the printed legend draws the same symbol.
BAR_MM, TICK_MM, DOT_MM, BAR_WIDTH_MM = 7.0, 2.5, 2.2, 0.5
HALO_MM = 0.3  # white margin on each side of a bar or tick
DIP_NUMBER_MM = 4.3  # from the point to the middle of the dip number, past the tick
DIP_NUMBER_PT = 8.0


def check_symbol_mode(mode):
    if mode not in SYMBOL_COLOUR_MODES:
        raise ValueError(f"symbol_colour_mode は {' / '.join(SYMBOL_COLOUR_MODES)} のどれかです（入力値: {mode}）。")
    return mode


def symbol_mode():
    """The mode kept in the project (``black_dot`` when none or unknown)."""
    mode = QgsProject.instance().readEntry(*_MODE_KEY, DEFAULT_SYMBOL_MODE)[0]
    return mode if mode in SYMBOL_COLOUR_MODES else DEFAULT_SYMBOL_MODE


def set_project_symbol_mode(mode):
    QgsProject.instance().writeEntry(*_MODE_KEY, check_symbol_mode(mode))


def legible(colour, limit=140):
    """``colour``, darkened if it is too pale to read as a thin line on paper."""
    result = QColor(colour)
    while 0.299 * result.red() + 0.587 * result.green() + 0.114 * result.blue() > limit:
        result = result.darker(115)
    return result.name().upper()


UNIT_MARK_LUMA = 90  # unit marks sit on a fill of their own hue


def mark_colours(colour, mode):
    """``(bar and tick, centre dot)`` colours of a mark whose own colour is ``colour``."""
    if mode == UNIT:
        # a flagged reading keeps its orange; the others darken against their unit's fill
        shade = legible(colour, 140 if colour == COLOUR_FLAGGED else UNIT_MARK_LUMA)
        return shade, shade
    if mode == BLACK:
        return INK, INK
    return INK, colour


def _quoted(text):
    return "'" + str(text).replace("'", "''") + "'"
KIND_TEXT = {"boundary": "境界", "attitude": "姿勢"}
FLAG_OK = "正常"


CORRECTION_VARIABLE = "grm_azimuth_correction"
INPUT_STRIKE_EXPRESSION = f'"strike" + coalesce(@{CORRECTION_VARIABLE}, 0)'
# The marks of a trial turn by the strike as entered plus the published correction, so they
# follow the declination in Tab 2 the same way a readings layer does.
TRIAL_STRIKE_EXPRESSION = INPUT_STRIKE_EXPRESSION
TRIAL_MARK_PREFIXES = ("Attitudes_Trial_", "Outcrops_Trial_")


# Beds this close to level or upright get their own mark (the usual map symbols).
HORIZONTAL_MAX_DIP, VERTICAL_MIN_DIP = 0.5, 89.5
_DIP = "attribute(@feature, 'dip')"  # NULL on a layer without a dip field: the ordinary mark
_LEVEL = f"coalesce({_DIP} <= {HORIZONTAL_MAX_DIP}, false)"
_UPRIGHT = f"coalesce({_DIP} >= {VERTICAL_MIN_DIP}, false)"


def _attitude_symbol(colour="#000000", width=0.5, strike_field="symbol_strike", strike_expression=None):
    """Dot with a strike bar and a dip tick, turned by ``strike_expression`` (default: the field).

    Horizontal beds are drawn as an upright cross (no direction), vertical beds with the tick
    on both sides of the bar.
    """
    turn_by = strike_expression or f'coalesce("{strike_field}", 0)'

    symbol = QgsMarkerSymbol.createSimple(
        {"name": "circle", "color": colour, "outline_color": HALO, "size": str(DOT_MM)}
    )
    # the strike bar, centred on the point, then the dip tick running from the point down dip
    tick_offset = f"0,{-TICK_MM / 2:g}"
    for size, turn, offset in ((BAR_MM, 0, "0,0"), (TICK_MM, 90, tick_offset)):
        tick = QgsSimpleMarkerSymbolLayer.create(
            {"name": "line", "outline_color": colour, "outline_width": str(width),
             "size": str(size), "offset": offset}
        )
        # An unknown attitude draws no bar (size 0).
        length = f"CASE WHEN {_LEVEL} THEN {BAR_MM} WHEN {_UPRIGHT} THEN {2 * TICK_MM} ELSE {size} END" if turn else str(size)
        tick.setDataDefinedProperty(
            QgsSymbolLayer.PropertySize,
            QgsProperty.fromExpression(f'if("{strike_field}" IS NULL, 0, {length})'),
        )
        tick.setDataDefinedProperty(
            QgsSymbolLayer.PropertyAngle,
            QgsProperty.fromExpression(f'if({_LEVEL}, 0, {turn_by}) + {turn}'),
        )
        if turn:
            tick.setDataDefinedProperty(
                QgsSymbolLayer.PropertyOffset,
                QgsProperty.fromExpression(f"if({_LEVEL} OR {_UPRIGHT}, '0,0', '{offset}')"),
            )
        symbol.appendSymbolLayer(tick)
    return symbol


def _mark_symbol(colour, width, mode, strike_field="symbol_strike", strike_expression=None):
    """``_attitude_symbol`` coloured by ``mode``, with a white halo and the dot on top.

    Layers from the bottom: tick halo, bar halo, bar, tick, dot.
    """
    line, dot = mark_colours(colour, mode)
    if mode != UNIT:  # one weight as printed, so that every mark matches the legend
        width = BAR_WIDTH_MM
    symbol = _attitude_symbol(line, width, strike_field, strike_expression)
    halos = _attitude_symbol(HALO, width + 2 * HALO_MM, strike_field, strike_expression)
    top = symbol.takeSymbolLayer(0)  # the dot goes back on last
    for index in (1, 2):  # bar first, so that the tick halo ends up underneath it
        symbol.insertSymbolLayer(0, halos.symbolLayer(index).clone())
    top.setColor(QColor(dot))
    top.setStrokeColor(QColor(HALO))
    top.setStrokeWidth(0.3)
    symbol.appendSymbolLayer(top)
    # QgsSymbol.color() is the first unlocked layer's: keep it the dot, the colour that tells the unit
    for index in range(symbol.symbolLayerCount() - 1):
        symbol.symbolLayer(index).setLocked(True)
    return symbol


def _trial_symbol(colour, width, mode=BLACK):
    return _mark_symbol(colour, width, mode, "strike", TRIAL_STRIKE_EXPRESSION)


_INCLINED = f'"dip" > {HORIZONTAL_MAX_DIP} AND "dip" < {VERTICAL_MIN_DIP}'
_DIP_TEXT = f'CASE WHEN {_INCLINED} THEN to_string(round("dip")) END'


def _dip_settings(strike, colour_expression=None):
    """Label settings writing the dip in degrees past the tip of the dip tick."""
    text = QgsTextFormat()
    text.setFont(map_font())
    text.setSize(DIP_NUMBER_PT)
    text.setColor(QColor(INK))
    halo = QgsTextBufferSettings()
    halo.setEnabled(True)
    halo.setSize(0.7)
    halo.setColor(QColor(HALO))
    text.setBuffer(halo)
    settings = QgsPalLayerSettings()
    settings.fieldName = _DIP_TEXT
    settings.isExpression = True
    settings.placement = Qgis.LabelPlacement.OverPoint
    settings.quadOffset = Qgis.LabelQuadrantPosition.Over
    settings.offsetUnits = QgsUnitTypes.RenderMillimeters
    settings.displayAll = True  # a number is never dropped because another mark is near
    settings.setFormat(text)
    properties = settings.dataDefinedProperties()
    across = f"radians(coalesce({strike}, 0) + 90)"
    properties.setProperty(
        QgsPalLayerSettings.OffsetXY,
        QgsProperty.fromExpression(
            f"to_string({DIP_NUMBER_MM} * sin({across})) || ',' || to_string(-{DIP_NUMBER_MM} * cos({across}))"
        ),
    )
    if colour_expression:
        properties.setProperty(QgsPalLayerSettings.Color, QgsProperty.fromExpression(colour_expression))
    settings.setDataDefinedProperties(properties)
    return settings


def _set_dip_labels(layer, strike, colour_expression=None):
    layer.setLabeling(QgsVectorLayerSimpleLabeling(_dip_settings(strike, colour_expression)))
    layer.setLabelsEnabled(True)


def _number_colour(mode, by_field, colours, extra=""):
    """Expression colouring the dip numbers like their marks; None for black numbers."""
    if mode != UNIT:
        return None
    cases = "".join(
        f" WHEN {by_field} = {_quoted(label)} THEN {_quoted(legible(colour))}"
        for label, colour in sorted(colours.items())
    )
    return f"CASE {extra}{cases} ELSE '{legible(COLOUR_UNIT)}' END"


def _unit_colours(labels, colours):
    """``{unit: colour}`` for ``labels``: the stratigraphy's colour, else the label's own."""
    return {label: (colours or {}).get(label) or label_colour(label) for label in labels if "/" not in label}


def _rule_renderer(rules, symbol_of):
    """A rule-based renderer from ``(label, filter, colour, width)`` rules."""
    root = QgsRuleBasedRenderer.Rule(None)
    for label, expression, colour, width in rules:
        root.appendChild(QgsRuleBasedRenderer.Rule(symbol_of(colour, width), 0, 0, expression, label))
    return QgsRuleBasedRenderer(root)


def _attitude_renderer(units=(), mode=DEFAULT_SYMBOL_MODE, colours=None):
    """Flagged readings (orange) first, then boundary readings (black), then one rule per unit."""
    rules = [
        ("Flagged (outlier / direction)", f'"flag" <> \'{FLAG_OK}\'', COLOUR_FLAGGED, 0.8),
        # Rules are all drawn when they match, so each one excludes the flagged readings.
        ("Boundary outcrop", f'"kind" = \'{KIND_TEXT["boundary"]}\' AND "flag" = \'{FLAG_OK}\'', COLOUR_BOUNDARY, 0.8),
    ]
    for unit, colour in sorted(_unit_colours(set(units), colours).items()):  # boundary readings have their own rule
        rules.append((f"Attitude {unit}", f'"unit" = {_quoted(unit)} AND "kind" <> \'{KIND_TEXT["boundary"]}\' AND "flag" = \'{FLAG_OK}\'', colour, 0.5))
    rules.append(("Other attitudes", "ELSE", COLOUR_UNIT, 0.5))

    def symbol_of(colour, width):
        # a flagged reading stays wholly orange in every mode: it asks to be checked
        return _trial_symbol(colour, width, UNIT if colour == COLOUR_FLAGGED else mode)

    return _rule_renderer(rules, symbol_of)


def style_attitude_layer(layer, mode=None, colours=None):
    """Marks and dip numbers of an ``Attitudes_`` layer in ``mode`` (default: the project's)."""
    mode = check_symbol_mode(mode or symbol_mode())
    units = [str(v) for v in layer.uniqueValues(layer.fields().indexFromName("unit")) if v]
    layer.setRenderer(_attitude_renderer(units, mode, colours))
    extra = (
        f'WHEN "flag" <> \'{FLAG_OK}\' THEN {_quoted(legible(COLOUR_FLAGGED))}'
        f' WHEN "kind" = \'{KIND_TEXT["boundary"]}\' THEN {_quoted(COLOUR_BOUNDARY)}'
    )
    _set_dip_labels(
        layer, TRIAL_STRIKE_EXPRESSION,
        _number_colour(mode, '"unit"', _unit_colours(units, colours), extra),
    )
    layer.setCustomProperty(STYLE_PROPERTY, "attitudes")
    return layer


OUTCROP_TIP = (
    '<b>露頭 [% "no" %] 行目</b><br>走向 [% coalesce("strike", \'―\') %]°　傾斜 [% coalesce("dip", \'―\') %]°<br>'
    '標高 [% round("elev_m", 1) %] m　モデル面 [% coalesce(round("surface_m", 1), \'―\') %] m'
    '　差 [% coalesce(round("misfit_m", 2), \'―\') %] m'
)

ATTITUDE_TIP = (
    '<b>[% "unit" %]</b>　[% "kind" %]　[% "no" %] 行目<br>'
    '走向 [% "strike" %]°　傾斜 [% "dip" %]°　標高 [% round("elev_m", 1) %] m<br>'
    '重み [% round("weight", 2) %]　[% "flag" %]'
)


def create_attitude_layer(marks, crs, name, outlier_checks=None, colours=None, mode=None):
    """Point layer with a strike bar and dip tick per reading (see ``trial_attitudes``).

    ``outlier_checks`` (from the model) adds ``weight``, ``type_weight``, ``theta_loo_deg``
    and ``flag`` to each point, found by table row. ``colours`` is ``{unit: "#RRGGBB"}``
    and ``mode`` one of ``SYMBOL_COLOUR_MODES`` (default: the project's).
    """
    layer = QgsVectorLayer(
        "Point?field=no:integer&field=elev_m:double&field=strike:double&field=dip:double"
        "&field=unit:string(32)&field=kind:string(8)&field=weight:double&field=type_weight:double"
        "&field=theta_loo_deg:double&field=flag:string(16)&field=label:string(48)",
        name,
        "memory",
    )
    layer.setCrs(QgsCoordinateReferenceSystem(crs))
    checks = {i["no"]: i for i in (outlier_checks or {}).get("items", [])}
    features = []
    for mark in marks:
        check = checks.get(mark["no"], {})
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(mark["x"], mark["y"])))
        feature.setAttributes([
            mark["no"], mark["z"], mark["strike"], mark["dip"], mark["unit"], KIND_TEXT[mark["kind"]],
            check.get("weight"), check.get("type_weight"), check.get("theta_loo_deg"),
            check.get("flag") or FLAG_OK, f"{mark['unit']} {mark['dip']:.0f}°",
        ])
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    style_attitude_layer(layer, mode, colours)
    layer.setMapTipTemplate(ATTITUDE_TIP)
    layer.setDisplayExpression('"label"')
    return layer


def _number_and_dip_labels(layer):
    """The point's number, and beside it the dip where the point carries an attitude."""
    number = QgsPalLayerSettings()
    number.fieldName = "label"
    root = QgsRuleBasedLabeling.Rule(None)
    root.appendChild(QgsRuleBasedLabeling.Rule(number))
    root.appendChild(QgsRuleBasedLabeling.Rule(_dip_settings(TRIAL_STRIKE_EXPRESSION), 0, 0, _INCLINED))
    layer.setLabeling(QgsRuleBasedLabeling(root))


def create_outcrop_layer(outcrops, stratum_path, crs, name, modeled=None):
    """Point layer of ``outcrops``; ``misfit_m`` is outcrop minus surface elevation.

    ``modeled`` gives the surface elevations when a model can compute them exactly at
    the points; otherwise they are read from the raster.

    Returns:
        tuple[QgsVectorLayer, float | None]: Layer and largest absolute misfit.
    """
    layer = QgsVectorLayer(
        "Point?field=no:integer&field=elev_m:double"
        "&field=strike:double&field=dip:double&field=surface_m:double"
        "&field=misfit_m:double&field=label:string(32)",
        name,
        "memory",
    )
    layer.setCrs(QgsCoordinateReferenceSystem(crs))
    features, worst = [], None
    surface = surface_elevations(stratum_path, outcrops) if modeled is None else modeled
    for number, ((x, y, z, strike, dip), modeled) in enumerate(
        zip(outcrops, surface), start=1
    ):
        known = not np.isnan(modeled)
        misfit = float(z - modeled) if known else None
        if known:
            worst = abs(misfit) if worst is None else max(worst, abs(misfit))
        label = str(number)  # the numbers are in the hover text
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        feature.setAttributes(
            [number, z, strike, dip, float(modeled) if known else None, misfit, label]
        )
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()

    layer.setRenderer(QgsSingleSymbolRenderer(_trial_symbol("#000000", 0.5)))
    if any(dip is not None for *_, dip in outcrops):
        _number_and_dip_labels(layer)
    else:
        settings = QgsPalLayerSettings()
        settings.fieldName = "label"
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    layer.setMapTipTemplate(OUTCROP_TIP)
    layer.setDisplayExpression('"no"')
    return layer, worst


MAP_TIP = (
    '<b>[% "label" %]</b>　[% "kind" %]<br>'
    '走向 [% "strike" %]°　傾斜 [% "dip" %]°<br>[% coalesce("name", \'\') %]'
)


def publish_azimuth_correction(correction_deg):
    """Store the azimuth correction (declination and grid convergence) as a project variable.

    A layer of readings and the marks of every trial turn their symbols by this value, so
    they all follow the declination in Tab 2 and lie on top of each other.

    The value follows from the Tab 2 inputs and is worked out again whenever a project is
    read, so storing it does not mark the project as modified (QGIS would otherwise ask to
    save a new, empty project as soon as the plugin starts).
    """
    from qgis.core import QgsExpressionContextUtils, QgsProject, QgsVectorLayer

    project = QgsProject.instance()
    was_modified = project.isDirty()
    QgsExpressionContextUtils.setProjectVariable(project, CORRECTION_VARIABLE, float(correction_deg))
    if not was_modified:
        project.setDirty(False)
    for layer in project.mapLayers().values():  # a changed variable does not redraw by itself
        if isinstance(layer, QgsVectorLayer) and layer.name().startswith(TRIAL_MARK_PREFIXES):
            layer.triggerRepaint()


def refresh_input_symbols(layer):
    """Make an existing readings layer follow the published correction. True if it was changed."""
    index = layer.fields().indexFromName("symbol_strike")
    if index < 0 or layer.fields().indexFromName("strike") < 0:
        return False
    if layer.fields().fieldOrigin(index) != layer.fields().OriginExpression:
        return False
    layer.updateExpressionField(index, INPUT_STRIKE_EXPRESSION)
    return True


def style_input_layer(layer, mode=None, colours=None):
    """T marks, dip numbers and a hover text for a point layer of readings (fields ``strike``, ``dip``, ``kind``, ``label``).

    ``kind`` is ``boundary`` or ``attitude`` (or ``境界`` / ``姿勢``). The strike is shown as
    it is entered; a virtual field ``symbol_strike`` carries it, turned by the published azimuth correction
    (project variable ``grm_azimuth_correction``), to the symbol so it lies on the trial's own marks.
    ``mode`` and ``colours`` as in ``create_attitude_layer``. Returns the layer.
    """
    mode = check_symbol_mode(mode or symbol_mode())
    if layer.fields().indexFromName("symbol_strike") < 0:
        layer.addExpressionField(INPUT_STRIKE_EXPRESSION, make_field("symbol_strike", "double"))
    boundary = "\"kind\" IN ('boundary', '境界')"
    labels = sorted({str(v) for v in layer.uniqueValues(layer.fields().indexFromName("label")) if v})
    units = _unit_colours(labels, colours)
    rules = [("Boundary outcrop", boundary, COLOUR_BOUNDARY, 0.8)]
    rules += [
        (f"Attitude {label}", f'"label" = {_quoted(label)} AND NOT ({boundary})', colour, 0.5)
        for label, colour in sorted(units.items())
    ]
    rules.append(("Other attitudes", "ELSE", COLOUR_UNIT, 0.5))
    layer.setRenderer(_rule_renderer(rules, lambda colour, width: _mark_symbol(colour, width, mode)))
    if layer.fields().indexFromName("dip") >= 0:
        _set_dip_labels(
            layer, '"symbol_strike"',
            _number_colour(mode, '"label"', units, f"WHEN {boundary} THEN {_quoted(COLOUR_BOUNDARY)}"),
        )
    layer.setMapTipTemplate(MAP_TIP)
    layer.setDisplayExpression('"label"')
    layer.setCustomProperty(STYLE_PROPERTY, "input")
    return layer


def restyle_marks(mode, colours=None, layers=None):
    """Keep ``mode`` for the project and redraw the styled layers of readings; their names.

    ``layers`` limits the redraw; None takes every layer styled by this module.
    """
    set_project_symbol_mode(mode)
    styles = {"input": style_input_layer, "attitudes": style_attitude_layer}
    if layers is None:
        layers = QgsProject.instance().mapLayers().values()
    done = []
    for layer in layers:
        style = styles.get(layer.customProperty(STYLE_PROPERTY))
        if style:
            style(layer, mode, colours)
            layer.triggerRepaint()
            done.append(layer.name())
    return sorted(done)
