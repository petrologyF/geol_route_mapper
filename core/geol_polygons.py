# -*- coding: utf-8 -*-
"""Polygons of the units that crop out, from the unit grid of ``surface_cutting``.

The grid is polygonised as it is: edges follow the pixel borders, so neighbouring units
share their edges exactly (no gaps, no overlaps) and stay within one pixel of the boundary
lines. Edges are not simplified for that reason; only small islands are merged away.
"""

from osgeo import gdal, ogr
from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsPalLayerSettings,
    QgsRendererCategory,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor

from .fonts import map_font
from .stratigraphy import unit_colour
from .surface_cutting import NO_UNIT
from .utils import make_field

LAYER_PREFIX = "Geology_Polygons"
MIN_AREA_M2 = 100.0  # smaller islands are merged into their largest neighbour
LABEL_MIN_AREA_M2 = 2000.0  # smaller polygons carry no unit symbol
FILL_OPACITY = 0.65  # contours of the base map stay readable under the fill
FILL_WHITE = 0.6  # share of white in the fill of a unit with no colour of its own


def _pale(colour):
    base = QColor(colour)
    mixed = (round(v + (255 - v) * FILL_WHITE) for v in (base.red(), base.green(), base.blue()))
    return "#{:02X}{:02X}{:02X}".format(*mixed)


def unit_colours(legend):
    """``{unit label: "#RRGGBB"}``: the unit's own colour, else a pale shade of its mark colour."""
    return {entry["label"]: entry.get("colour") or _pale(unit_colour(entry)) for entry in legend}


def _memory_raster(grid, geotransform, projection):
    dataset = gdal.GetDriverByName("MEM").Create("", grid.shape[1], grid.shape[0], 1, gdal.GDT_Int16)
    dataset.SetGeoTransform(geotransform)
    dataset.SetProjection(projection)
    band = dataset.GetRasterBand(1)
    band.SetNoDataValue(NO_UNIT)
    band.WriteArray(grid)
    return dataset


def polygonize_units(grid, geotransform, projection, min_area_m2=MIN_AREA_M2):
    """``[(unit order, QgsGeometry)]`` of the connected areas of ``grid`` (``NO_UNIT`` is left out)."""
    source = _memory_raster(grid, geotransform, projection)
    band = source.GetRasterBand(1)
    mask = _memory_raster((grid != NO_UNIT).astype("int16"), geotransform, projection)
    mask_band = mask.GetRasterBand(1)
    pixel_area = abs(geotransform[1] * geotransform[5] - geotransform[2] * geotransform[4])
    threshold = int(round(min_area_m2 / pixel_area)) if pixel_area > 0 else 0
    if threshold > 1:
        gdal.SieveFilter(band, mask_band, band, threshold, 4)
    driver = ogr.GetDriverByName("MEM") or ogr.GetDriverByName("Memory")
    store = driver.CreateDataSource("units")
    layer = store.CreateLayer("units", geom_type=ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("unit", ogr.OFTInteger))
    gdal.Polygonize(band, mask_band, layer, 0, [])
    found = []
    for feature in layer:
        geometry = QgsGeometry()
        geometry.fromWkb(bytes(feature.GetGeometryRef().ExportToWkb()))
        if not geometry.isGeosValid():
            geometry = geometry.makeValid()
        order = feature.GetField("unit")
        if order != NO_UNIT and not geometry.isEmpty():
            found.append((order, geometry))
    return found


def create_unit_layer(grid, legend, geotransform, projection, crs_text, name, min_area_m2=MIN_AREA_M2):
    """A styled and labelled memory layer of unit polygons, or None when no pixel has a unit."""
    polygons = polygonize_units(grid, geotransform, projection, min_area_m2)
    if not polygons:
        return None
    layer = QgsVectorLayer("Polygon", name, "memory")
    layer.setCrs(QgsCoordinateReferenceSystem(crs_text))
    layer.dataProvider().addAttributes([
        make_field("unit_label", "string"), make_field("unit_order", "int"),
        make_field("colour", "string"), make_field("area_m2", "double"),
    ])
    layer.updateFields()
    labels = {entry["id"]: entry["label"] for entry in legend}
    colours = unit_colours(legend)
    features = []
    for order, geometry in sorted(polygons, key=lambda item: item[0]):
        label = labels[order]
        feature = QgsFeature(layer.fields())
        feature.setGeometry(geometry)
        feature.setAttributes([label, int(order), colours[label], round(geometry.area(), 1)])
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    style_units(layer, legend)
    return layer


def style_units(layer, legend):
    """Flat fills by unit (youngest first in the layer legend) with the unit symbol on each area."""
    colours = unit_colours(legend)
    present = {f["unit_label"] for f in layer.getFeatures()}
    categories = [
        QgsRendererCategory(
            label,
            QgsFillSymbol.createSimple({"color": colour, "outline_style": "no"}),
            label,
        )
        for label, colour in colours.items() if label in present
    ]
    layer.setRenderer(QgsCategorizedSymbolRenderer("unit_label", categories))
    layer.setOpacity(FILL_OPACITY)
    layer.setLabeling(_unit_labeling())
    layer.setLabelsEnabled(True)
    layer.setMapTipTemplate('地層　<b>[% "unit_label" %]</b><br>面積 [% format_number("area_m2", 0) %] m²')
    return layer


def _unit_labeling():
    settings = QgsPalLayerSettings()
    settings.fieldName = f'if("area_m2" >= {LABEL_MIN_AREA_M2:g}, "unit_label", \'\')'
    settings.isExpression = True
    over = getattr(getattr(Qgis, "LabelPlacement", None), "OverPoint", None)
    settings.placement = over if over is not None else QgsPalLayerSettings.OverPoint
    text = QgsTextFormat()
    text.setFont(map_font())
    text.setSize(10)
    text.setColor(QColor("#111111"))
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(0.8)
    buffer.setColor(QColor("#FFFFFF"))
    text.setBuffer(buffer)
    settings.setFormat(text)
    return QgsVectorLayerSimpleLabeling(settings)
