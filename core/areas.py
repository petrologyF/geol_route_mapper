# -*- coding: utf-8 -*-
"""Named survey areas, kept in the project or shared by all projects."""

import json

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QSettings

SCOPE, KEY = "geol_route_mapper", "areas"
SETTINGS_KEY = "GeolRouteMapper/areas"


def _read(shared):
    if shared:
        stored = QSettings().value(SETTINGS_KEY, "")
    else:
        stored = QgsProject.instance().readEntry(SCOPE, KEY, "")[0]
    return json.loads(stored) if stored else {}


def _write(shared, areas):
    text = json.dumps(areas, ensure_ascii=False)
    if shared:
        QSettings().setValue(SETTINGS_KEY, text)
    else:
        QgsProject.instance().writeEntry(SCOPE, KEY, text)
        QgsProject.instance().setDirty(True)


def list_areas():
    """Return named areas, including optional polygon WKT, project entries first."""
    return [
        (name, shared, area["extent"], area["crs"], area.get("polygon_wkt"))
        for shared in (False, True)
        for name, area in sorted(_read(shared).items())
    ]


def save_area(name, extent, authid, shared=False, polygon_wkt=None):
    """Add or replace the area ``name``."""
    areas = _read(shared)
    areas[name] = {"extent": [float(v) for v in extent], "crs": authid}
    if polygon_wkt:
        areas[name]["polygon_wkt"] = polygon_wkt
    _write(shared, areas)


def remove_area(name, shared=False):
    areas = _read(shared)
    if areas.pop(name, None) is not None:
        _write(shared, areas)
