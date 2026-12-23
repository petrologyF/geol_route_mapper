# -*- coding: utf-8 -*-
"""Shared utilities for GeolRouteMapper."""

import collections
import datetime
import os
import re
import tempfile
import traceback
import uuid
import processing
from osgeo import gdal
from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsField,
    QgsMessageLog,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsUnitTypes,
)

LOG_TAG = "GeolRouteMapper"
RECENT_MESSAGES = collections.deque(maxlen=50)


def _remember(kind, text):
    time = datetime.datetime.now().strftime("%H:%M:%S")
    RECENT_MESSAGES.append(f"{time} [{kind}] {text}")


def log_info(message):
    """Log an informational message to QgsMessageLog."""
    _remember("info", message)
    QgsMessageLog.logMessage(str(message), tag=LOG_TAG, level=Qgis.Info)


def log_error(message, exc=None):
    """Log an error message (and optional exception) to QgsMessageLog."""
    detail = f"{message}: {exc}" if exc is not None else str(message)
    QgsMessageLog.logMessage(detail, tag=LOG_TAG, level=Qgis.Critical)
    trace = (
        "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        if isinstance(exc, BaseException)
        else ""
    )
    _remember("error", f"{detail}\n{trace}".strip())


def notify_user(iface, title, message, level=Qgis.Warning, duration=8):
    """Push a notification to the QGIS message bar if iface is available."""
    _remember("message", message)
    if iface is not None:
        try:
            iface.messageBar().pushMessage(title, message, level=level, duration=duration)
        except Exception as exc:
            log_error("Failed to push messageBar notification", exc)


def resolve_algorithm_id(candidates):
    """Return the first registered Processing algorithm ID from candidates.

    Handles the ID differences between QGIS versions (for example qgis: and native:).
    """
    registry = QgsApplication.processingRegistry()
    for alg_id in candidates:
        if registry.algorithmById(alg_id) is not None:
            return alg_id
    raise RuntimeError(
        f"None of the required Processing algorithms are available: {candidates}"
    )


def compute_utm_crs(lon, lat):
    """Compute the WGS 84 UTM QgsCoordinateReferenceSystem for a lon/lat point."""
    zone = int((lon + 180.0) / 6.0) + 1
    zone = max(1, min(60, zone))
    epsg = (32600 + zone) if lat >= 0.0 else (32700 + zone)
    return QgsCoordinateReferenceSystem(f"EPSG:{epsg}")


# A projected CRS whose map distances differ more than this from ground
# distances (Web Mercator, for example) is not used for modeling.
MAX_SCALE_ERROR = 0.01


def crs_text(crs):
    """A string that recreates ``crs``, also when it has no authority id."""
    if crs.authid():
        return crs.authid()
    return f"WKT:{crs.toWkt()}" if crs.isValid() else ""


def distorts_distances(crs, point):
    """True if map units near ``point`` are not ground metres."""
    if crs.isGeographic() or crs.mapUnits() != QgsUnitTypes.DistanceMeters:
        return True
    measure = QgsDistanceArea()
    measure.setSourceCrs(crs, QgsProject.instance().transformContext())
    measure.setEllipsoid(crs.ellipsoidAcronym() or "EPSG:7030")
    for dx, dy in ((1000.0, 0.0), (0.0, 1000.0)):
        ground = measure.measureLine(point, QgsPointXY(point.x() + dx, point.y() + dy))
        if ground and abs(ground / 1000.0 - 1.0) > MAX_SCALE_ERROR:
            return True
    return False


def working_crs(dem_layer):
    """The metre CRS used for ``dem_layer``: its own, else the local UTM zone."""
    crs = dem_layer.crs()
    center = dem_layer.extent().center()
    if not crs.isValid() or not distorts_distances(crs, center):
        return crs
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    if crs != wgs84:
        center = QgsCoordinateTransform(crs, wgs84, QgsProject.instance()).transform(center)
    return compute_utm_crs(center.x(), center.y())


def ensure_projected_dem(dem_layer, output_dir=None, iface=None):
    """Ensure the DEM layer uses a CRS whose units are ground metres.

    A geographic, non-metre or strongly distorted CRS (see ``distorts_distances``)
    is reprojected to the local WGS 84 UTM zone using ``gdal:warpreproject``.
    Cells outside the source are NoData, never 0 m.

    Args:
        dem_layer (QgsRasterLayer): Input DEM raster layer.
        output_dir (str, optional): Directory for reprojected GeoTIFF.
        iface: Optional QgisInterface for user notifications.

    Returns:
        QgsRasterLayer: Metre-based DEM layer (original or reprojected).
    """
    if dem_layer is None or not dem_layer.isValid():
        raise ValueError("Invalid DEM raster layer.")

    crs = dem_layer.crs()
    target_crs = working_crs(dem_layer)
    if target_crs == crs:
        return dem_layer

    target_dir = output_dir or tempfile.mkdtemp(prefix="geol_dem_")
    os.makedirs(target_dir, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", dem_layer.name()).strip("_") or "dem"
    reproj_path = os.path.join(
        target_dir, f"{safe_name}_utm_{uuid.uuid4().hex[:6]}.tif"
    )

    log_info(
        f"DEM CRS {crs.authid()} is not in ground metres; reprojecting to {target_crs.authid()}."
    )
    notify_user(
        iface,
        LOG_TAG,
        f"DEM の座標系 ({crs.authid()}) は地上の距離が m にならないため、{target_crs.authid()} へ自動変換しました。",
        level=Qgis.Info,
        duration=5,
    )

    source = gdal.Open(dem_layer.source())
    has_nodata = source is not None and source.GetRasterBand(1).GetNoDataValue() is not None
    source = None

    result = processing.run(
        "gdal:warpreproject",
        {
            "INPUT": dem_layer.source(),
            "SOURCE_CRS": crs,
            "TARGET_CRS": target_crs,
            "RESAMPLING": 1,  # Bilinear
            "NODATA": None if has_nodata else -9999.0,
            "TARGET_RESOLUTION": None,
            "OPTIONS": "",
            # Integer types may not hold -9999: write Float32 then.
            "DATA_TYPE": 0 if has_nodata else 6,
            "TARGET_EXTENT": None,
            "TARGET_EXTENT_CRS": None,
            "MULTITHREADING": False,
            "EXTRA": "",
            "OUTPUT": reproj_path,
        },
    )
    out_layer = QgsRasterLayer(result["OUTPUT"], f"{dem_layer.name()}_UTM")
    if not out_layer.isValid():
        raise RuntimeError(f"Failed to load reprojected DEM from {result['OUTPUT']}")
    return out_layer


# QGIS 3.38+ expects QMetaType.Type for QgsField; older versions need QVariant.Type.
_USE_QMETATYPE = Qgis.versionInt() >= 33800


def make_field(name, kind, length=0):
    """Create a ``QgsField`` without the QVariant deprecation warning (QGIS 3.38+).

    Args:
        name (str): Field name.
        kind (str): ``"string"``, ``"int"`` or ``"double"``.
        length (int): Field length (0 for default).
    """
    if _USE_QMETATYPE:
        from qgis.PyQt.QtCore import QMetaType

        type_id = {"string": QMetaType.Type.QString, "int": QMetaType.Type.Int, "double": QMetaType.Type.Double}[kind]
    else:
        type_id = {"string": QVariant.String, "int": QVariant.Int, "double": QVariant.Double}[kind]
    return QgsField(name, type_id, len=length) if length else QgsField(name, type_id)
