# -*- coding: utf-8 -*-
"""Basemap generation from DEM: contours, hillshade, GRASS streams, and OSM/local roads."""

import hashlib
import json
import math
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import processing
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsLineSymbol,
    QgsPalLayerSettings,
    QgsProject,
    QgsReferencedRectangle,
    QgsRasterLayer,
    QgsRuleBasedLabeling,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor

from .contour_input import with_exact_range
from .gsi_roads import fetch_gsi_roads
from .road_credit import set_credit
from .utils import log_error, log_info, notify_user, resolve_algorithm_id

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
OVERPASS_ENDPOINT = OVERPASS_ENDPOINTS[0]
MAX_RECOMMENDED_AREA_KM2 = 200.0

BASEMAP_GROUP_NAME = "Basemap"
# Replaced on regeneration: the earlier two-group layout and its Japanese names.
LEGACY_BASEMAP_GROUP_NAMES = (
    "Basemap_Contours_Only",
    "Basemap_Streams_Roads",
    "ベースマップ_等高線のみ",
    "ベースマップ_沢・道入り",
)

# name -> (stream colour, road colour)
LINE_PRESETS = {
    "標準（青・赤）": ("#0050FF", "#E60000"),
    "淡色": ("#5B9BD5", "#E57373"),
    "濃色（青・橙）": ("#0030A0", "#E06C00"),
    "色覚に配慮": ("#0072B2", "#D55E00"),
}
DEFAULT_LINE_OPACITY = 0.4  # 60 % transparent

# name -> contour colour; the first one is the default. All stay readable as
# label text on a white buffer.
CONTOUR_COLOURS = {
    "黒": "#000000",
    "濃灰": "#404040",
    "灰": "#808080",
    "茶": "#8B5A2B",
    "焦茶": "#5C3A1E",
    "黄土": "#B8732E",
    "赤茶": "#A0392E",
    "緑": "#2E7D32",
    "紺": "#1F3A68",
    "紫": "#6A3D9A",
}

LOCAL_ROAD_FILE_FILTER = (
    "Vector Files (*.geojson *.json *.gml *.gpkg *.shp *.fgb);;All Files (*)"
)
LOCAL_ROAD_FORMATS_TEXT = "GeoJSON / GML / GeoPackage / Shapefile / FlatGeobuf"

LABEL_NONE = "none"
LABEL_INDEX = "index"
LABEL_ALL = "all"
CONTOUR_LABEL_REPEAT_MM = 120.0


def index_expression(field_name, interval):
    """True for multiples of ``interval``, also when it is not a whole number."""
    if float(interval).is_integer():
        return f'"{field_name}" % {int(interval)} = 0'
    ratio = f'"{field_name}" / {float(interval)!r}'
    return f"abs({ratio} - round({ratio})) < 0.000001"


def apply_contour_labels(
    contour_layer,
    index_interval=50.0,
    field_name="ELEV",
    mode=LABEL_INDEX,
    repeat_distance_mm=CONTOUR_LABEL_REPEAT_MM,
    label_colour="#000000",
):
    """Label contours with their elevation, repeated along each line.

    Args:
        contour_layer (QgsVectorLayer): Contour line layer.
        index_interval (float): Index contour interval (used when ``mode`` is index).
        field_name (str): Elevation attribute field name.
        mode (str): ``LABEL_NONE``, ``LABEL_INDEX`` (index contours only) or ``LABEL_ALL``.
        repeat_distance_mm (float): Distance between repeated labels on one line (mm).
    """
    if mode == LABEL_NONE:
        contour_layer.setLabelsEnabled(False)
        contour_layer.setLabeling(None)
        contour_layer.triggerRepaint()
        return

    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(0.9)
    buffer.setColor(QColor("#FFFFFF"))

    text_format = QgsTextFormat()
    text_format.setSize(8.0)
    text_format.setColor(QColor(label_colour))
    text_format.setBuffer(buffer)

    settings = QgsPalLayerSettings()
    settings.fieldName = (
        f'if("{field_name}" = round("{field_name}"), to_int("{field_name}"), '
        f'round("{field_name}", 2))'
    )
    settings.isExpression = True
    settings.setFormat(text_format)
    curved = (
        Qgis.LabelPlacement.Curved
        if hasattr(Qgis, "LabelPlacement")
        else QgsPalLayerSettings.Curved
    )
    settings.placement = curved
    settings.repeatDistance = float(repeat_distance_mm)
    try:
        settings.repeatDistanceUnit = Qgis.RenderUnit.Millimeters
    except AttributeError:  # QGIS < 3.30
        from qgis.core import QgsUnitTypes

        settings.repeatDistanceUnit = QgsUnitTypes.RenderMillimeters

    root = QgsRuleBasedLabeling.Rule(None)
    rule = QgsRuleBasedLabeling.Rule(settings)
    if mode == LABEL_INDEX:
        rule.setFilterExpression(index_expression(field_name, index_interval))
    root.appendChild(rule)
    contour_layer.setLabeling(QgsRuleBasedLabeling(root))
    contour_layer.setLabelsEnabled(True)
    contour_layer.triggerRepaint()


LINE_OPACITY = DEFAULT_LINE_OPACITY  # streams and roads


def style_contour_layer(
    contour_layer,
    index_interval=50.0,
    field_name="ELEV",
    label_mode=LABEL_INDEX,
    index_colour="#000000",
    intermediate_colour="#000000",
):
    """Apply QgsRuleBasedRenderer to distinguish index and intermediate contours.

    Args:
        contour_layer (QgsVectorLayer): Contour line layer.
        index_interval (float): Interval for thick index contours (default 50 m).
        field_name (str): Elevation attribute field name.
        label_mode (str): Elevation label mode (``LABEL_NONE`` / ``LABEL_INDEX`` / ``LABEL_ALL``).
    """
    root_rule = QgsRuleBasedRenderer.Rule(None)

    index_sym = QgsLineSymbol.createSimple(
        {"color": QColor(index_colour).name(), "width": "0.55", "line_style": "solid"}
    )
    index_rule = QgsRuleBasedRenderer.Rule(index_sym)
    index_rule.setLabel(f"Index contour ({index_interval:g} m)")
    index_rule.setFilterExpression(index_expression(field_name, index_interval))
    root_rule.appendChild(index_rule)

    inter_sym = QgsLineSymbol.createSimple(
        {"color": QColor(intermediate_colour).name(), "width": "0.22", "line_style": "solid"}
    )
    inter_rule = QgsRuleBasedRenderer.Rule(inter_sym)
    inter_rule.setLabel("Intermediate contour")
    inter_rule.setIsElse(True)
    root_rule.appendChild(inter_rule)

    contour_layer.setRenderer(QgsRuleBasedRenderer(root_rule))
    apply_contour_labels(
        contour_layer,
        index_interval=index_interval,
        field_name=field_name,
        mode=label_mode,
        label_colour=QColor(index_colour).name(),
    )
    contour_layer.triggerRepaint()


def _simplify_contours(path, dem_layer):
    """Thin contour vertices; redrawing a 1 m DEM gets about 15 times faster.

    The line moves by at most half a pixel, and never by more than 1 m.
    """
    tolerance = min(0.5 * dem_layer.rasterUnitsPerPixelX(), 1.0)
    simplified = os.path.splitext(path)[0] + "_simplified.gpkg"
    return processing.run(
        "native:simplifygeometries",
        {"INPUT": path, "METHOD": 0, "TOLERANCE": tolerance, "OUTPUT": simplified},
    )["OUTPUT"]


def generate_contours(
    dem_layer,
    interval=10.0,
    index_interval=50.0,
    output_path=None,
    field_name="ELEV",
    label_mode=LABEL_INDEX,
    index_colour="#000000",
    intermediate_colour="#000000",
):
    """Generate styled contour lines from a DEM into a physical GeoPackage via gdal:contour.

    Always writes to a physical ``.gpkg`` file (never a memory layer) so that
    multiple layer instances can safely reference the same geometry source.

    Args:
        dem_layer (QgsRasterLayer): Input DEM layer.
        interval (float): Contour interval in DEM vertical units (default 10 m).
        index_interval (float): Index contour interval (default 50 m).
        output_path (str, optional): Output ``.gpkg`` path; temporary ``.gpkg`` if omitted.
        field_name (str): Attribute field name for elevation.

    Returns:
        QgsVectorLayer: Styled contour vector layer.
    """
    if output_path:
        out_target = output_path
        os.makedirs(os.path.dirname(os.path.abspath(out_target)), exist_ok=True)
    else:
        tmp_dir = tempfile.mkdtemp(prefix="geol_contours_")
        out_target = os.path.join(tmp_dir, f"contours_{interval:g}m.gpkg")

    result = processing.run(
        "gdal:contour",
        {
            "INPUT": with_exact_range(dem_layer.source()),
            "BAND": 1,
            "INTERVAL": float(interval),
            "FIELD_NAME": field_name,
            "CREATE_3D": False,
            "IGNORE_NODATA": False,
            "NODATA": None,
            "OFFSET": 0.0,
            "EXTRA": "",
            "OPTIONS": "",
            "OUTPUT": out_target,
        },
    )
    out = _simplify_contours(result["OUTPUT"], dem_layer)
    layer = QgsVectorLayer(out, f"Contours_{interval:g}m", "ogr")
    if not layer.isValid():
        raise RuntimeError(f"Failed to load generated contour layer from {out}")
    layer.setName(f"Contours_{interval:g}m")
    style_contour_layer(
        layer,
        index_interval=index_interval,
        field_name=field_name,
        label_mode=label_mode,
        index_colour=index_colour,
        intermediate_colour=intermediate_colour,
    )
    return layer


def generate_hillshade(
    dem_layer,
    azimuth=315.0,
    altitude=45.0,
    opacity=0.40,
    output_path=None,
):
    """Generate a hillshade raster layer from DEM using gdal:hillshade.

    Args:
        dem_layer (QgsRasterLayer): Input projected DEM layer.
        azimuth (float): Light azimuth in degrees (default 315).
        altitude (float): Light altitude in degrees (default 45).
        opacity (float): Layer opacity in [0, 1] (default 0.40).
        output_path (str, optional): Output GeoTIFF path; temporary if omitted.

    Returns:
        QgsRasterLayer: Styled hillshade raster layer.
    """
    if output_path:
        out_target = output_path
        os.makedirs(os.path.dirname(os.path.abspath(out_target)), exist_ok=True)
    else:
        tmp_dir = tempfile.mkdtemp(prefix="geol_hillshade_")
        out_target = os.path.join(tmp_dir, "hillshade.tif")

    result = processing.run(
        "gdal:hillshade",
        {
            "INPUT": dem_layer.source(),
            "BAND": 1,
            "Z_FACTOR": 1.0,
            "SCALE": 1.0,
            "AZIMUTH": float(azimuth),
            "ALTITUDE": float(altitude),
            "COMPUTE_EDGES": True,
            "ZEVENBERGEN": False,
            "COMBINED": False,
            "MULTIDIRECTIONAL": False,
            "OPTIONS": "",
            "EXTRA": "",
            "OUTPUT": out_target,
        },
    )
    layer = QgsRasterLayer(result["OUTPUT"], "Hillshade")
    if not layer.isValid():
        raise RuntimeError(f"Failed to load hillshade layer from {result['OUTPUT']}")
    if layer.renderer() is not None:
        layer.renderer().setOpacity(float(opacity))
    layer.triggerRepaint()
    return layer


def _dem_cache_key(dem_source):
    """Compute a deterministic cache key from DEM path and modification time."""
    norm = os.path.abspath(dem_source) if os.path.exists(dem_source) else str(dem_source)
    mtime = os.path.getmtime(dem_source) if os.path.exists(dem_source) else 0.0
    raw = f"{norm}|{mtime}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def mask_flat_stream_cells(stream_raster_path, dem_path, output_path, min_slope_deg):
    """Remove stream cells whose local DEM slope is below ``min_slope_deg``.

    Flow accumulation on plains routes water along arbitrary paths, producing
    stream lines where no real channel exists. Masking by slope drops them.
    The DEM is resampled (bilinear) onto the stream raster grid before the slope
    is computed, so the two rasters need not share a grid.

    Args:
        stream_raster_path (str): Stream raster (positive ids on stream cells).
        dem_path (str): Projected DEM (horizontal and vertical units in metres).
        output_path (str): Output Int32 GeoTIFF (masked cells are nodata = 0).
        min_slope_deg (float): Slope threshold in degrees.

    Returns:
        int: Number of stream cells kept.
    """
    import numpy as np
    from osgeo import gdal

    stream_ds = gdal.Open(stream_raster_path)
    if stream_ds is None:
        raise RuntimeError(f"Cannot open stream raster: {stream_raster_path}")
    band = stream_ds.GetRasterBand(1)
    stream = band.ReadAsArray()
    nodata = band.GetNoDataValue()
    gt = stream_ds.GetGeoTransform()
    cols, rows = stream_ds.RasterXSize, stream_ds.RasterYSize
    xmin = gt[0]
    ymax = gt[3]
    xmax = xmin + gt[1] * cols
    ymin = ymax + gt[5] * rows

    dem_ds = gdal.Warp(
        "",
        dem_path,
        format="MEM",
        width=cols,
        height=rows,
        outputBounds=(xmin, ymin, xmax, ymax),
        resampleAlg="bilinear",
        dstNodata=-9999.0,
        outputType=gdal.GDT_Float32,
    )
    if dem_ds is None:
        raise RuntimeError(f"Cannot resample DEM onto stream grid: {dem_path}")
    dem = dem_ds.GetRasterBand(1).ReadAsArray().astype("float64")
    dem[dem <= -9998.0] = np.nan

    dz_dy, dz_dx = np.gradient(dem, abs(gt[5]), gt[1])
    slope_deg = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))

    is_stream = stream > 0
    if nodata is not None:
        is_stream &= stream != nodata
    # NaN slope (nodata neighbourhood) compares False and is dropped.
    keep = is_stream & (slope_deg >= float(min_slope_deg))

    out = np.where(keep, stream, 0).astype("int32")
    driver = gdal.GetDriverByName("GTiff")
    out_ds = driver.Create(output_path, cols, rows, 1, gdal.GDT_Int32)
    out_ds.SetGeoTransform(gt)
    out_ds.SetProjection(stream_ds.GetProjection())
    out_band = out_ds.GetRasterBand(1)
    out_band.SetNoDataValue(0)
    out_band.WriteArray(out)
    out_band.FlushCache()
    out_ds = None
    stream_ds = None
    dem_ds = None
    return int(keep.sum())


def area_ha_to_cells(dem_layer, area_ha, minimum=50):
    """Convert drainage area threshold in hectares (1 ha = 10,000 m^2) to DEM cells."""
    px = abs(float(dem_layer.rasterUnitsPerPixelX()))
    py = abs(float(dem_layer.rasterUnitsPerPixelY()))
    cell_area_m2 = px * py
    if cell_area_m2 <= 0:
        raise ValueError("DEM の解像度（セル面積）を取得できませんでした。")
    return max(int(minimum), int(round((float(area_ha) * 10000.0) / cell_area_m2)))


def extract_streams(
    dem_layer, threshold=500, output_dir=None, use_cache=True, min_slope=2.0
):
    """Extract stream network from DEM via r.fill.dir -> r.watershed -> r.to.vect.

    Caches the sink-filled DEM (``dem_filled_<hash>.tif``) keyed by DEM path and
    mtime so repeated runs with different thresholds skip ``r.fill.dir``.

    Args:
        dem_layer (QgsRasterLayer): Input projected DEM layer.
        threshold (int): Minimum watershed accumulation threshold in cells.
        output_dir (str, optional): Directory for intermediate/output files.
        use_cache (bool): Reuse cached filled DEM if available (default True).
        min_slope (float): Stream cells on terrain flatter than this slope
            (degrees) are removed, so plains get no stream lines. 0 disables.

    Returns:
        QgsVectorLayer: Styled stream LineString vector layer.
    """
    work_dir = output_dir or tempfile.mkdtemp(prefix="geol_streams_")
    os.makedirs(work_dir, exist_ok=True)

    cache_dir = output_dir or os.path.join(
        tempfile.gettempdir(), "geol_route_mapper_cache"
    )
    os.makedirs(cache_dir, exist_ok=True)
    cache_key = _dem_cache_key(dem_layer.source())

    alg_fill = resolve_algorithm_id(["grass7:r.fill.dir", "grass:r.fill.dir"])
    alg_ws = resolve_algorithm_id(["grass7:r.watershed", "grass:r.watershed"])
    alg_tovect = resolve_algorithm_id(["grass7:r.to.vect", "grass:r.to.vect"])

    filled_path = os.path.join(cache_dir, f"dem_filled_{cache_key}.tif")
    dir_path = os.path.join(cache_dir, f"flow_dir_{cache_key}.tif")
    areas_path = os.path.join(cache_dir, f"problem_areas_{cache_key}.tif")
    stream_raster_path = os.path.join(work_dir, "streams.tif")
    stream_vect_path = os.path.join(work_dir, "streams.gpkg")

    if use_cache and os.path.exists(filled_path) and os.path.getsize(filled_path) > 0:
        log_info(f"Reusing cached sink-filled DEM: {filled_path}")
        filled_dem_src = filled_path
    else:
        fill_res = processing.run(
            alg_fill,
            {
                "input": dem_layer.source(),
                "format": 0,
                "output": filled_path,
                "direction": dir_path,
                "areas": areas_path,
            },
        )
        filled_dem_src = fill_res["output"]

    ws_res = processing.run(
        alg_ws,
        {
            "elevation": filled_dem_src,
            "threshold": int(threshold),
            "stream": stream_raster_path,
        },
    )

    stream_input = ws_res["stream"]
    if min_slope and float(min_slope) > 0:
        masked_path = os.path.join(work_dir, "streams_masked.tif")
        kept = mask_flat_stream_cells(
            stream_input, dem_layer.source(), masked_path, float(min_slope)
        )
        log_info(f"Stream cells kept after slope mask (>= {min_slope} deg): {kept}")
        if kept == 0:
            raise RuntimeError(
                "平地除外の傾斜閾値で全ての沢が除外されました。閾値を下げてください。"
            )
        stream_input = masked_path

    vect_res = processing.run(
        alg_tovect,
        {
            "input": stream_input,
            "type": 0,  # line
            "column": "value",
            "-s": True,
            "output": stream_vect_path,
        },
    )

    layer = QgsVectorLayer(vect_res["output"], "Streams", "ogr")
    if not layer.isValid():
        raise RuntimeError(f"Failed to load stream vector layer from {vect_res['output']}")

    stream_sym = QgsLineSymbol.createSimple(
        {"color": "#0050FF", "width": "0.45", "line_style": "solid"}
    )
    layer.setRenderer(QgsSingleSymbolRenderer(stream_sym))
    layer.setOpacity(LINE_OPACITY)
    layer.triggerRepaint()
    return layer


def _overpass_json_to_geojson(overpass_data):
    """Convert Overpass API JSON ways/nodes into a GeoJSON FeatureCollection."""
    nodes = {}
    features = []
    for elem in overpass_data.get("elements", []):
        if elem.get("type") == "node":
            nodes[elem["id"]] = [elem["lon"], elem["lat"]]

    for elem in overpass_data.get("elements", []):
        if elem.get("type") != "way":
            continue
        coords = [nodes[nid] for nid in elem.get("nodes", []) if nid in nodes]
        if len(coords) < 2:
            continue
        tags = elem.get("tags", {})
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "osm_id": elem.get("id"),
                    "highway": tags.get("highway", ""),
                    "name": tags.get("name", ""),
                },
                "geometry": {"type": "LineString", "coordinates": coords},
            }
        )

    return {"type": "FeatureCollection", "features": features}


class OverpassError(RuntimeError):
    """Raised when every Overpass endpoint failed."""


def _bbox_area_km2(bbox):
    """Approximate area (km2) of a WGS84 degree bounding box."""
    mid_lat = (bbox.yMinimum() + bbox.yMaximum()) / 2.0
    width_km = abs(bbox.width()) * 111.32 * math.cos(math.radians(mid_lat))
    height_km = abs(bbox.height()) * 110.57
    return width_km * height_km


def compute_overpass_timeout(area_km2, base=15):
    """Extend the base timeout (s) for larger areas: +0.25 s per km2, at most +45 s."""
    return int(base + min(45.0, max(0.0, area_km2) * 0.25))


def _query_overpass(query, timeout, endpoints=OVERPASS_ENDPOINTS):
    """POST ``query`` to each Overpass endpoint in turn and return the parsed JSON.

    Raises:
        OverpassError: All endpoints failed. The message lists each failure
            (exception class and text) so the cause can be told apart.
    """
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    errors = []
    for endpoint in endpoints:
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={"User-Agent": "GeolRouteMapper-QGIS-Plugin/0.1"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            # A server-side timeout still answers 200, with partial data.
            remark = str(payload.get("remark", ""))
            if "error" in remark.lower():
                raise ValueError(remark)
            return payload
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            log_error(f"Overpass request failed at {endpoint} ({type(exc).__name__})", exc)
            errors.append(f"{type(exc).__name__}: {exc}")
    raise OverpassError(" / ".join(errors))


def _prepare_local_roads(path, dem_layer, work_dir, iface=None):
    """Load a local road file, clip it to the DEM extent and match the DEM CRS.

    Returns:
        QgsVectorLayer | None: Prepared layer (possibly invalid when the file cannot
        be read, so the caller can report it), or None when no road lies inside the DEM.
    """
    layer = QgsVectorLayer(path, "Roads_Local", "ogr")
    if not layer.isValid():
        return layer
    if not layer.crs().isValid():
        layer.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        notify_user(
            iface,
            "GeolRouteMapper",
            "道路ファイルの座標系が不明なため、EPSG:4326 として扱います。",
            level=Qgis.Warning,
            duration=8,
        )

    dem_crs = dem_layer.crs()
    ext = dem_layer.extent()
    try:
        clipped = processing.run(
            "native:extractbyextent",
            {
                "INPUT": layer,
                "EXTENT": QgsReferencedRectangle(ext, dem_crs),
                "CLIP": False,
                "OUTPUT": os.path.join(work_dir, "roads_local_clipped.gpkg"),
            },
        )["OUTPUT"]
        result = QgsVectorLayer(clipped, "Roads_Local", "ogr")
        if result.isValid() and layer.crs() != dem_crs:
            reprojected = processing.run(
                "native:reprojectlayer",
                {
                    "INPUT": result,
                    "TARGET_CRS": dem_crs,
                    "OUTPUT": os.path.join(work_dir, "roads_local_reprojected.gpkg"),
                },
            )["OUTPUT"]
            result = QgsVectorLayer(reprojected, "Roads_Local", "ogr")
    except Exception as exc:  # processing failures vary by backend
        log_error("Local road clip/reproject failed; using the file as is", exc)
        notify_user(
            iface,
            "GeolRouteMapper",
            "道路ファイルの範囲切り出し・座標変換に失敗したため、元のファイルをそのまま使います。",
            level=Qgis.Warning,
            duration=8,
        )
        return layer

    if result.isValid() and result.featureCount() == 0:
        notify_user(
            iface,
            "GeolRouteMapper",
            "選択した道路ファイルに、DEM の範囲内の道路がありませんでした。道路なしで生成します。",
            level=Qgis.Warning,
            duration=10,
        )
        return None
    return result


def _gsi_substitute(dem_layer, timeout, iface):
    """GSI roads for the DEM extent, or None (with the reason logged)."""
    try:
        layer = fetch_gsi_roads(dem_layer.extent(), dem_layer.crs(), timeout)
    except (OSError, ValueError) as exc:
        log_error("GSI road download failed", exc)
        return None
    notify_user(
        iface,
        "GeolRouteMapper",
        "OpenStreetMap に接続できないため、国土地理院ベクトルタイルの道路を使いました。",
        level=Qgis.Warning,
        duration=10,
    )
    return layer


def fetch_osm_roads(
    dem_layer,
    timeout=15,
    iface=None,
    fallback_file_picker=None,
    output_dir=None,
    gsi_fallback=False,
    prefer_gsi=False,
):
    """Fetch OSM highway vectors within DEM extent via Overpass API, with local fallback.

    Args:
        dem_layer (QgsRasterLayer): Reference DEM layer.
        timeout (int): HTTP request timeout in seconds (default 15).
        iface: Optional QgisInterface for messageBar alerts.
        fallback_file_picker (callable, optional): Callback returning a local GeoJSON/GML path.
        output_dir (str, optional): Directory to save temporary road GeoJSON.
        gsi_fallback (bool): If Overpass fails, use GSI vector tiles (Japan only)
            before asking for a local file.
        prefer_gsi (bool): Try GSI first, then OSM (and the local file).

    Returns:
        QgsVectorLayer | None: Road vector layer, or None if cancelled.
    """
    if prefer_gsi:
        try:
            return _style_roads(
                fetch_gsi_roads(dem_layer.extent(), dem_layer.crs(), timeout)
            )
        except (OSError, ValueError) as exc:
            log_error("GSI road download failed; trying OSM", exc)
            gsi_fallback = False

    work_dir = output_dir or tempfile.mkdtemp(prefix="geol_roads_")
    os.makedirs(work_dir, exist_ok=True)
    road_geojson_path = os.path.join(work_dir, "osm_roads.geojson")

    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    xform = QgsCoordinateTransform(dem_layer.crs(), wgs84, QgsProject.instance())
    bbox = xform.transformBoundingBox(dem_layer.extent())

    area_km2 = _bbox_area_km2(bbox)
    if area_km2 > MAX_RECOMMENDED_AREA_KM2:
        notify_user(
            iface,
            "GeolRouteMapper",
            f"DEM の範囲が約 {area_km2:.0f} km² と広く、OSM 道路の取得に時間がかかるか失敗する可能性があります。",
            level=Qgis.Warning,
            duration=8,
        )
    effective_timeout = compute_overpass_timeout(area_km2, timeout)

    query = (
        f"[out:json][timeout:{effective_timeout}];"
        f'(way["highway"]({bbox.yMinimum():.6f},{bbox.xMinimum():.6f},'
        f"{bbox.yMaximum():.6f},{bbox.xMaximum():.6f}););"
        "out body;>;out skel qt;"
    )

    road_layer = None
    try:
        log_info(
            f"Querying Overpass API for roads in bbox {bbox.toString(4)} "
            f"(area {area_km2:.1f} km2, timeout {effective_timeout} s)"
        )
        payload = _query_overpass(query, effective_timeout)
        geojson = _overpass_json_to_geojson(payload)
        with open(road_geojson_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(geojson, f, ensure_ascii=False)
        road_layer = QgsVectorLayer(road_geojson_path, "Roads_OSM", "ogr")
    except (OverpassError, ValueError, KeyError) as exc:
        log_error("Overpass API request failed", exc)
        road_layer = _gsi_substitute(dem_layer, effective_timeout, iface) if gsi_fallback else None
        if road_layer is None:
            notify_user(
                iface,
                "GeolRouteMapper",
                f"Overpass API取得に失敗しました（{exc}）。ローカルの道路ベクタファイル"
                f"（{LOCAL_ROAD_FORMATS_TEXT}）を選択してください。",
                level=Qgis.Warning,
                duration=10,
            )
            local_path = fallback_file_picker() if fallback_file_picker is not None else ""
            if local_path:
                road_layer = _prepare_local_roads(local_path, dem_layer, work_dir, iface)
            else:
                notify_user(
                    iface,
                    "GeolRouteMapper",
                    "道路ファイルが選択されなかったため、道路なしでベースマップを生成します。",
                    level=Qgis.Info,
                    duration=6,
                )
                return None

    if road_layer is None:
        return None

    if not road_layer.isValid():
        log_error("Loaded road vector layer is invalid.")
        notify_user(
            iface,
            "GeolRouteMapper",
            "道路レイヤを読み込めませんでした。道路なしで生成します。ファイルの形式と内容を確認してください。",
            level=Qgis.Critical,
            duration=10,
        )
        return None

    return _style_roads(road_layer)


def _style_roads(road_layer):
    road_sym = QgsLineSymbol.createSimple(
        {"color": "#E60000", "width": "0.50", "line_style": "solid"}
    )
    road_layer.setRenderer(QgsSingleSymbolRenderer(road_sym))
    road_layer.setOpacity(LINE_OPACITY)
    road_layer.triggerRepaint()
    return road_layer


def create_basemap_groups(
    contour_layer,
    stream_layer=None,
    road_layer=None,
    hillshade_layer=None,
    project=None,
):
    """Register the layers in one 'Basemap' group, each of them once.

    Top to bottom: roads, streams, contours, hillshade. A previous basemap
    (including the older two-group layout) is replaced.

    Returns:
        QgsLayerTreeGroup: The created group.
    """
    proj = project or QgsProject.instance()
    root = proj.layerTreeRoot()
    for name in (BASEMAP_GROUP_NAME,) + LEGACY_BASEMAP_GROUP_NAMES:
        existing = root.findGroup(name)
        if existing is not None:
            root.removeChildNode(existing)

    group = root.addGroup(BASEMAP_GROUP_NAME)
    if road_layer is not None:
        set_credit(road_layer)
    for layer in (road_layer, stream_layer, contour_layer, hillshade_layer):
        if layer is not None and layer.isValid():
            proj.addMapLayer(layer, False)
            group.addLayer(layer)
    return group


def apply_line_style(preset, opacity, project=None):
    """Recolour the basemap's streams and roads in place; returns the layer count."""
    stream_colour, road_colour = LINE_PRESETS[preset]
    group = (project or QgsProject.instance()).layerTreeRoot().findGroup(BASEMAP_GROUP_NAME)
    if group is None:
        return 0
    changed = 0
    for node in group.findLayers():
        layer = node.layer()
        if layer is None:
            continue
        if _basemap_layer_role(layer.name()) == "Streams":
            colour = stream_colour
        elif _basemap_layer_role(layer.name()) == "Roads":
            colour = road_colour
        else:
            continue
        renderer = layer.renderer().clone()
        renderer.symbol().setColor(QColor(colour))
        layer.setRenderer(renderer)
        layer.setOpacity(opacity)
        layer.triggerRepaint()
        changed += 1
    return changed


def _basemap_layer_role(layer_name):
    """Return the known basemap role from default or user-prefixed layer names."""
    for role in ("Contours", "Streams", "Roads"):
        if layer_name.startswith(role) or f" — {role}" in layer_name:
            return role
    return None


def apply_contour_colours(index_colour, intermediate_colour, project=None):
    """Recolour index/intermediate contours and their labels independently."""
    index_colour = QColor(index_colour)
    intermediate_colour = QColor(intermediate_colour)
    group = (project or QgsProject.instance()).layerTreeRoot().findGroup(BASEMAP_GROUP_NAME)
    if group is None:
        return
    for node in group.findLayers():
        layer = node.layer()
        if layer is None or _basemap_layer_role(layer.name()) != "Contours":
            continue
        renderer = layer.renderer().clone()
        for rule in renderer.rootRule().children():
            colour = index_colour if rule.label().startswith("Index contour") else intermediate_colour
            rule.symbol().setColor(colour)
        layer.setRenderer(renderer)
        if layer.labeling() is not None:
            labeling = layer.labeling().clone()
            for rule in labeling.rootRule().children():
                settings = rule.settings()
                text_format = settings.format()
                text_format.setColor(index_colour)
                settings.setFormat(text_format)
            layer.setLabeling(labeling)
        layer.triggerRepaint()


def apply_contour_colour(name, project=None):
    """Apply one named preset to both contour classes (backward-compatible API)."""
    colour = CONTOUR_COLOURS[name]
    apply_contour_colours(colour, colour, project=project)
