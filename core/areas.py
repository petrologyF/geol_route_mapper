# -*- coding: utf-8 -*-
"""Named survey areas, kept in the project or shared by all projects.

A stored value that cannot be read is never dropped: it is moved aside to a
key of its own (``areas_broken_<date>_<time>``) and the dock tells the person
once (``take_notices``). Entries without a usable name, extent or CRS are moved
aside the same way and the rest stay in use.
"""

import datetime
import json
import math

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsMessageLog,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QSettings, QVariant

from .basemap_generator import LEGACY_BASEMAP_GROUP_NAMES
from .trial_groups import BASEMAP_PREFIX
from .utils import LOG_TAG, make_field

SCOPE, KEY = "geol_route_mapper", "areas"
SETTINGS_KEY = "GeolRouteMapper/areas"
BROKEN_SUFFIX = "_broken"
SHARED_SUFFIX = "（共有）"  # the list shows a shared area as its name plus this
# The name goes into the file name of the area's basemap; longer ones can pass the
# path length Windows allows.
MAX_NAME_LENGTH = 64
_notices = []


def name_error(name):
    """Why ``name`` cannot be given to a new area (a message for the person), or None.

    Only for names being registered: areas already stored are read whatever they are called.
    """
    if name.endswith(SHARED_SUFFIX):
        return f"名前の末尾に「{SHARED_SUFFIX}」は使えません（共有の調査範囲の表示と区別できなくなります）。"
    if len(name) > MAX_NAME_LENGTH:
        return f"名前は {MAX_NAME_LENGTH} 文字以内にしてください（{len(name)} 文字です）。"
    # A basemap run without an area removes these groups of earlier versions.
    if BASEMAP_PREFIX + name in LEGACY_BASEMAP_GROUP_NAMES:
        return f"「{name}」は以前のベースマップのグループ名と重なるため、使えません。"
    return None


def take_notices():
    """Messages since the last call (values moved aside, outlines repaired on import); each is given once."""
    notices = list(_notices)
    _notices.clear()
    return notices


def _stored(shared):
    if shared:
        return QSettings().value(SETTINGS_KEY, "")
    return QgsProject.instance().readEntry(SCOPE, KEY, "")[0]


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _usable(name, area):
    if not (isinstance(name, str) and name.strip() and isinstance(area, dict)):
        return False
    extent, authid, wkt = area.get("extent"), area.get("crs"), area.get("polygon_wkt")
    return (
        isinstance(extent, list)
        and len(extent) == 4
        and all(_is_number(v) for v in extent)
        and isinstance(authid, str)
        and bool(authid.strip())
        and (wkt is None or isinstance(wkt, str))
    )


def _move_aside(shared, value):
    """Keep ``value`` under a new dated key next to the areas; returns where it went."""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{SETTINGS_KEY if shared else KEY}{BROKEN_SUFFIX}_{stamp}"
    key, count = base, 1
    while (QSettings().contains(key) if shared else QgsProject.instance().readEntry(SCOPE, key, "")[1]):
        count += 1
        key = f"{base}_{count}"
    if shared:
        QSettings().setValue(key, value)
        return f"QGIS の設定「{key}」"
    QgsProject.instance().writeEntry(SCOPE, key, value)
    return f"プロジェクトの「{SCOPE}/{key}」"


def _tell(shared, what, place):
    store = "共有の調査範囲" if shared else "このプロジェクトの調査範囲"
    message = f"{store}に{what}があったため、一覧から外しました。元の値は{place}に残しています。"
    _notices.append(message)
    QgsMessageLog.logMessage(message, tag=LOG_TAG, level=Qgis.Warning)


def _read(shared):
    stored = _stored(shared)
    if stored is None or stored == "":
        return {}
    try:
        areas = json.loads(stored)
    except (TypeError, ValueError):
        areas = None
    if not isinstance(areas, dict):
        place = _move_aside(shared, stored)
        _write(shared, {})
        _tell(shared, "読めない値", place)
        return {}
    usable = {name: area for name, area in areas.items() if _usable(name, area)}
    if len(usable) < len(areas):
        unusable = {name: area for name, area in areas.items() if name not in usable}
        place = _move_aside(shared, json.dumps(unusable, ensure_ascii=False))
        _write(shared, usable)
        names = "、".join(f"「{name}」" for name in unusable)
        _tell(shared, f"名前・範囲・座標系が読めない項目（{names}）", place)
    return usable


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
    """Add or replace the area ``name``; ``extent`` is ``(xmin, ymin, xmax, ymax)``.

    Raises:
        ValueError: If ``name`` cannot be used (``name_error``).
    """
    error = name_error(name)
    if error:
        raise ValueError(error)
    areas = _read(shared)
    areas[name] = {"extent": [float(v) for v in extent], "crs": authid}
    if polygon_wkt:
        areas[name]["polygon_wkt"] = polygon_wkt
    _write(shared, areas)


def area_layer(name, extent, authid, polygon_wkt=None):
    """A memory polygon layer holding the area ``name`` in one feature with a "name" column.

    The polygon is used when there is one, else the rectangle ``extent``.
    An outline that crosses itself or has a whisker is repaired as on import.

    Raises:
        RuntimeError: If no usable shape is left.
    """
    geometry = QgsGeometry.fromWkt(polygon_wkt) if polygon_wkt else None
    if geometry is None or geometry.isNull() or geometry.isEmpty():
        geometry = QgsGeometry.fromRect(QgsRectangle(*extent))
    if not geometry.isGeosValid():
        geometry = _repaired(geometry)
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


def _repaired(geometry):
    """``geometry`` made valid and kept to its polygons, or None when no area is left.

    When a line is left over (a whisker on the outline, parts that overlap...),
    ``makeValid`` gives a GeometryCollection: its polygons are kept and joined.
    """
    fixed = geometry.makeValid()
    if QgsWkbTypes.flatType(fixed.wkbType()) == QgsWkbTypes.GeometryCollection:
        polygons = [
            part for part in fixed.asGeometryCollection()
            if part.type() == QgsWkbTypes.PolygonGeometry
        ]
        fixed = QgsGeometry.unaryUnion(polygons) if polygons else None
    else:
        fixed = fixed.convertToType(QgsWkbTypes.PolygonGeometry, True)
    if fixed is None or fixed.isNull() or fixed.isEmpty() or not fixed.isGeosValid():
        return None
    return fixed


def _tell_repairs(layer_name, repaired, skipped):
    parts = []
    if repaired:
        parts.append(f"{repaired} 件は直して使い")
    if skipped:
        parts.append(f"{skipped} 件は直せないため外し")
    message = f"「{layer_name}」の形が正しくないポリゴンのうち、{'、'.join(parts)}ました。"
    _notices.append(message)
    QgsMessageLog.logMessage(message, tag=LOG_TAG, level=Qgis.Warning)


def _name_of(value):
    """The text of a "name" value; "" when it is NULL or blank (0 is a name too)."""
    if value is None or (isinstance(value, QVariant) and value.isNull()):
        return ""
    return str(value).strip()


def areas_from_layer(layer):
    """Areas held by the polygons of ``layer``: ``[(name, extent, authid, wkt), ...]``.

    Each polygon becomes one area, named by its "name" column (as written by
    ``area_layer``) or else, when the column is missing, NULL or blank,
    "<layer name>_<number>". Holes and extra parts are
    kept in the WKT. An outline that is not valid (crossing itself...) is
    repaired with ``makeValid``; one that leaves no polygon is skipped. The
    numbers repaired and skipped are told once (``take_notices``).

    Raises:
        RuntimeError: If the layer has no polygons, or its CRS has no EPSG-style
            id (areas are stored with the id, e.g. "EPSG:6676").
    """
    if (
        layer is None
        or not layer.isValid()
        or layer.geometryType() != QgsWkbTypes.PolygonGeometry
    ):
        raise RuntimeError("ポリゴンのレイヤを選んでください。")
    authid = layer.crs().authid()
    if not authid or authid.upper().startswith("USER:"):
        raise RuntimeError(
            f"「{layer.name()}」の座標系に EPSG 番号が無いため、取り込めません。"
            "QGIS の「レイヤを再投影」で EPSG の座標系にしてから取り込んでください。"
        )
    has_name = layer.fields().indexOf("name") >= 0
    found = []
    repaired = skipped = 0
    for number, feature in enumerate(layer.getFeatures(), start=1):
        geometry = feature.geometry()
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            continue
        if not geometry.isGeosValid():
            geometry = _repaired(geometry)
            if geometry is None:
                skipped += 1
                continue
            repaired += 1
        name = _name_of(feature["name"]) if has_name else ""
        box = geometry.boundingBox()
        extent = (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum())
        found.append((name or f"{layer.name()}_{number}", extent, authid, geometry.asWkt()))
    if not found:
        reason = f"（形が正しくなく直せないもの {skipped} 件）" if skipped else ""
        raise RuntimeError(f"「{layer.name()}」にポリゴンがありません{reason}。")
    if repaired or skipped:
        _tell_repairs(layer.name(), repaired, skipped)
    return found


def remove_area(name, shared=False):
    areas = _read(shared)
    if areas.pop(name, None) is not None:
        _write(shared, areas)
