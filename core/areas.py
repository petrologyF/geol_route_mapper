# -*- coding: utf-8 -*-
"""Named survey areas, kept in the project or shared by all projects."""

import json

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QSettings

from .utils import make_field

SCOPE, KEY = "geol_route_mapper", "areas"
SETTINGS_KEY = "GeolRouteMapper/areas"


def _read(shared):
    if shared:
        stored = QSettings().value(SETTINGS_KEY, "")
    else:
        stored = QgsProject.instance().readEntry(SCOPE, KEY, "")[0]
    try:
        areas = json.loads(stored) if stored else {}
    except ValueError:
        return {}
    return areas if isinstance(areas, dict) else {}


def _write(shared, areas):
    text = json.dumps(areas, ensure_ascii=False)
    if shared:
        QSettings().setValue(SETTINGS_KEY, text)
    else:
        QgsProject.instance().writeEntry(SCOPE, KEY, text)
        QgsProject.instance().setDirty(True)


def list_areas():
    """``[(name, shared, extent, authid, polygon_wkt or None), ...]``, project entries first.

    ``extent`` is ``[xmin, ymin, xmax, ymax]`` in the CRS ``authid``.
    """
    return [
        (name, shared, area["extent"], area["crs"], area.get("polygon_wkt"))
        for shared in (False, True)
        for name, area in sorted(_read(shared).items())
    ]


def save_area(name, extent, authid, shared=False, polygon_wkt=None):
    """Add or replace the area ``name``; ``extent`` is ``(xmin, ymin, xmax, ymax)``."""
    areas = _read(shared)
    areas[name] = {"extent": [float(v) for v in extent], "crs": authid}
    if polygon_wkt:
        areas[name]["polygon_wkt"] = polygon_wkt
    _write(shared, areas)


def area_layer(name, extent, authid, polygon_wkt=None):
    """A memory polygon layer holding the area ``name`` in one feature with a "name" column.

    The polygon is used when there is one, else the rectangle ``extent``.
    An outline that crosses itself is repaired.

    Raises:
        RuntimeError: If no usable shape is left.
    """
    geometry = QgsGeometry.fromWkt(polygon_wkt) if polygon_wkt else None
    if geometry is None or geometry.isNull() or geometry.isEmpty():
        geometry = QgsGeometry.fromRect(QgsRectangle(*extent))
    if not geometry.isGeosValid():
        geometry = geometry.makeValid().convertToType(QgsWkbTypes.PolygonGeometry, True)
    if geometry is None or geometry.isNull() or geometry.isEmpty():
        raise RuntimeError(f"調査範囲「{name}」の形が正しくありません。")
    geometry.convertToMultiType()
    layer = QgsVectorLayer("MultiPolygon", name, "memory")
    layer.setCrs(QgsCoordinateReferenceSystem(authid))
    layer.dataProvider().addAttributes([make_field("name", "string")])
    layer.updateFields()
    feature = QgsFeature(layer.fields())
    feature.setGeometry(geometry)
    feature["name"] = name
    layer.dataProvider().addFeatures([feature])
    layer.updateExtents()
    symbol = QgsFillSymbol.createSimple(
        {"color": "0,0,0,0", "outline_color": "#D32F2F", "outline_width": "0.8"}
    )
    layer.renderer().setSymbol(symbol)
    return layer


def remove_area(name, shared=False):
    areas = _read(shared)
    if areas.pop(name, None) is not None:
        _write(shared, areas)
