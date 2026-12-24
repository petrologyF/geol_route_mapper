# -*- coding: utf-8 -*-
"""Roads for the basemap: GSI vector tiles, OSM (Overpass) or a local file, plus source credits.

OSM credit: https://www.openstreetmap.org/copyright (ODbL).
GSI: https://github.com/gsi-cyberjapan/gsimaps-vector-experiment (the tile set is
experimental; credit "国土地理院ベクトルタイル" when sharing maps).
"""

import json
import math
import os
import shutil
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing

import processing
from osgeo import gdal
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsGeometry,
    QgsLineSymbol,
    QgsProject,
    QgsReferencedRectangle,
    QgsRuleBasedRenderer,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

from .utils import log_error, log_info, notify_user

# One grey for every road class: it stays quiet under hand-written notes in a
# black-and-white print. A road of unknown class (e.g. a local file) is one thin line.
ROAD_COLOUR, ROAD_WIDTH, ROAD_OPACITY = "#555555", 0.35, 0.9

# Road classes after the GSI Maps standard style (gsimaps-vector-experiment, data/std.json):
# the line width at its zoom-15 stop in CSS pixels (1 px = 1/96 inch) and the dash pattern
# in line widths, as in MapLibre "line-dasharray". GSI tells national, prefectural and
# motorway roads apart only by colour; in grey they differ by width only.
PX_MM = 25.4 / 96
ROAD_CLASSES = {  # key: (label, width px, dash or None); the first one is the export style
    "road_narrow": ("道路（幅3m未満・不明）", 1.5, None),
    "road_3m": ("道路（幅3〜5.5m）", 2, None),
    "road_5_5m": ("道路（幅5.5〜13m）", 3, None),
    "road_13m": ("道路（幅13〜19.5m）", 4, None),
    "road_19_5m": ("道路（幅19.5m以上）", 9, None),
    "trail": ("徒歩道・石段", 1, (6, 1)),
    "tunnel": ("トンネル内の道路", 0.5, (10, 8)),
    "edge": ("道路縁・分離帯（地理院のズーム17用、非表示）", 2, None),
}
# GSI feature codes (ftCode) as the GSI style groups them: roads 2701-2703 and garden paths
# 2711-2714 (normal, snow shed, bridge), footpaths 2721-2723, stone steps 2731-2734, roads in
# tunnels 2704 and 2724. Road edges (22xx) and road structure lines (24xx) are drawn by GSI
# only at zoom 17, in place of the centre lines.
GSI_CAR_CODES = (2701, 2702, 2703, 2711, 2712, 2713, 2714)
GSI_TRAIL_CODES = (2721, 2722, 2723, 2731, 2732, 2733, 2734)
GSI_TUNNEL_CODES = (2704, 2724)
GSI_EDGE_FILTER = 'coalesce("ft_code", 0) >= 2200 AND coalesce("ft_code", 0) < 2500'
GSI_RANK_CLASSES = {1: "road_3m", 2: "road_5_5m", 3: "road_13m", 4: "road_19_5m"}  # rnkWidth
# OSM highway values per class. OSM has no width rank, so this grouping is ours, not GSI's.
OSM_CLASSES = {
    "road_narrow": ("unclassified", "residential", "living_street", "service", "road", "track"),
    "road_3m": ("tertiary", "tertiary_link"),
    "road_5_5m": ("primary", "primary_link", "secondary", "secondary_link"),
    "road_13m": ("motorway", "motorway_link", "trunk", "trunk_link"),
    "trail": ("path", "footway", "steps", "bridleway", "cycleway", "pedestrian"),
}

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
OVERPASS_ENDPOINT = OVERPASS_ENDPOINTS[0]
MAX_RECOMMENDED_AREA_KM2 = 200.0

LOCAL_ROAD_FILE_FILTER = (
    "Vector Files (*.geojson *.json *.gml *.gpkg *.shp *.fgb);;All Files (*)"
)
LOCAL_ROAD_FORMATS_TEXT = "GeoJSON / GML / GeoPackage / Shapefile / FlatGeobuf"


# -- GSI vector tiles ---------------------------------------------------



TILE_URL = "https://cyberjapandata.gsi.go.jp/xyz/experimental_bvmap/{z}/{x}/{y}.pbf"
ZOOM = 16
MAX_TILES = 600
JAPAN = (122.0, 20.0, 154.0, 46.0)  # lon/lat bounds


def tile_range(west, south, east, north, zoom=ZOOM):
    """``(x, y)`` of every tile touching the lon/lat box."""
    count = 2 ** zoom

    def column(lon):
        return int((lon + 180.0) / 360.0 * count)

    def row(lat):
        return int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * count)

    return [
        (x, y)
        for x in range(column(west), column(east) + 1)
        for y in range(row(north), row(south) + 1)
    ]


def _download(url, timeout):
    """Tile bytes, or None where there is no tile (sea, outside coverage)."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "GeolRouteMapper-QGIS-Plugin/0.1"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def fetch_gsi_roads(extent, crs, timeout=15, download=_download):
    """Road lines inside ``extent`` as a memory layer in ``crs``.

    Raises:
        ValueError: Outside Japan, too large, or no road found.
        OSError: A tile could not be downloaded.
    """
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    box = QgsCoordinateTransform(crs, wgs84, QgsProject.instance()).transformBoundingBox(extent)
    if not (
        JAPAN[0] <= box.xMinimum() and box.xMaximum() <= JAPAN[2]
        and JAPAN[1] <= box.yMinimum() and box.yMaximum() <= JAPAN[3]
    ):
        raise ValueError("国土地理院の道路データは日本国内だけです。")
    tiles = tile_range(box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum())
    if len(tiles) > MAX_TILES:
        raise ValueError("範囲が広すぎます。生成する範囲を狭くしてください。")

    to_target = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:3857"), crs, QgsProject.instance()
    )
    clip = QgsGeometry.fromRect(extent)
    layer = QgsVectorLayer("MultiLineString?field=ft_code:integer&field=rnk_width:integer", "Roads_GSI", "memory")
    layer.setCrs(crs)
    features = []
    folder = tempfile.mkdtemp(prefix="geol_gsi_")
    try:
        for x, y in tiles:
            data = download(TILE_URL.format(z=ZOOM, x=x, y=y), timeout)
            if not data:
                continue
            path = os.path.join(folder, f"{x}_{y}.pbf")
            with open(path, "wb") as handle:
                handle.write(data)
            dataset = gdal.OpenEx(path, open_options=[f"X={x}", f"Y={y}", f"Z={ZOOM}"])
            road = None if dataset is None else dataset.GetLayerByName("road")
            if road is None:
                continue
            for item in road:
                geometry = QgsGeometry.fromWkt(item.GetGeometryRef().ExportToWkt())
                geometry.transform(to_target)
                geometry = geometry.intersection(clip)
                if geometry.isEmpty():
                    continue
                geometry.convertToMultiType()
                feature = QgsFeature(layer.fields())
                feature.setGeometry(geometry)
                values = item.items()
                feature.setAttributes([values.get("ftCode"), values.get("rnkWidth")])
                features.append(feature)
    finally:  # the tiles are only read here; the road lines are in memory
        dataset = road = item = None
        shutil.rmtree(folder, ignore_errors=True)
    if not features:
        raise ValueError("範囲内の道路が見つかりません。")
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    return layer


# -- source credits ------------------------------------------------------


CREDITS = {
    "Roads_OSM": "© OpenStreetMap contributors (ODbL) https://www.openstreetmap.org/copyright",
    "Roads_GSI": "国土地理院ベクトルタイル提供実験 "
    "https://github.com/gsi-cyberjapan/gsimaps-vector-experiment",
}


def set_credit(layer):
    """Record the credit in the layer metadata; other layers are left alone."""
    credit = CREDITS.get(layer.name())
    if credit:
        metadata = layer.metadata()
        metadata.setRights([credit])
        layer.setMetadata(metadata)


def is_road_layer(layer):
    """True for the road layers of the Basemap (``Roads_GSI``, ``Roads_OSM``, ``Roads_Local``)."""
    return layer.name().startswith("Roads_")


def credit_of(layer):
    """The recorded credit, or an empty string."""
    return "; ".join(layer.metadata().rights())


def credits_of(layers):
    """Distinct credits of ``layers`` in order."""
    return list(dict.fromkeys(filter(None, (credit_of(layer) for layer in layers))))


def write_mbtiles_attribution(path, credits):
    """Store the credits under the ``attribution`` key of an MBTiles file."""
    if not credits:
        return
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("DELETE FROM metadata WHERE name = 'attribution'")
        database.execute(
            "INSERT INTO metadata (name, value) VALUES ('attribution', ?)",
            ("; ".join(credits),),
        )


# -- OSM / local file ----------------------------------------------------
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
            return style_roads(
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

    return style_roads(road_layer)


def _line_symbol(width, dash=None):
    """One grey line ``width`` mm wide; ``dash`` is a dash/gap pattern in mm."""
    colour = QColor(ROAD_COLOUR)
    colour.setAlphaF(ROAD_OPACITY)
    line = QgsSimpleLineSymbolLayer(colour, width)
    line.setPenJoinStyle(Qt.RoundJoin)
    if dash:
        line.setPenCapStyle(Qt.FlatCap)  # round caps would close the short gaps
        line.setUseCustomDashPattern(True)
        line.setCustomDashVector(list(dash))
    else:
        line.setPenCapStyle(Qt.RoundCap)
    symbol = QgsLineSymbol()
    symbol.deleteSymbolLayer(0)
    symbol.appendSymbolLayer(line)
    return symbol


def _class_symbol(key):
    """Symbol of a road class of ``ROAD_CLASSES``."""
    width_px, dash = ROAD_CLASSES[key][1:]
    return _line_symbol(
        width_px * PX_MM, dash and [d * width_px * PX_MM for d in dash]
    )


def _in(field, values):
    return f'coalesce("{field}", \'\') IN ({", ".join(repr(v) for v in values)})'


def _gsi_filters(fields):
    """``{class: expression}`` for a GSI layer (``ft_code``; ``rnk_width`` when present)."""

    def codes(values):
        return f'coalesce("ft_code", 0) IN ({", ".join(map(str, values))})'

    rank = '"rnk_width"' if fields.indexOf("rnk_width") >= 0 else "NULL"
    car = codes(GSI_CAR_CODES)
    filters = {
        "road_narrow": f"{car} AND coalesce({rank}, 0) NOT IN (1, 2, 3, 4)",
        **{key: f"{car} AND {rank} = {value}" for value, key in GSI_RANK_CLASSES.items()},
        "trail": codes(GSI_TRAIL_CODES),
        "tunnel": codes(GSI_TUNNEL_CODES),
        "edge": GSI_EDGE_FILTER,
    }
    known = GSI_CAR_CODES + GSI_TRAIL_CODES + GSI_TUNNEL_CODES
    filters["other"] = f"NOT ({codes(known)}) AND NOT ({GSI_EDGE_FILTER})"
    return filters


def _osm_filters():
    """``{class: expression}`` for an OSM layer (``highway``)."""
    filters = {key: _in("highway", values) for key, values in OSM_CLASSES.items()}
    known = [value for values in OSM_CLASSES.values() for value in values]
    filters["other"] = f"NOT ({_in('highway', known)})"
    return filters


def style_roads(road_layer):
    """Grey road lines by class, after the GSI Maps road style.

    GSI roads (``ft_code``) and OSM roads (``highway``) get one rule per class, so each
    class can be restyled by hand; the road edges of GSI zoom 17 are kept as a rule that
    is switched off. A layer with neither field (a local file) keeps one thin line.
    """
    fields = road_layer.fields()
    if fields.indexOf("ft_code") >= 0:
        filters = _gsi_filters(fields)
    elif fields.indexOf("highway") >= 0:
        filters = _osm_filters()
    else:
        filters = None
    if filters is None:
        road_layer.setRenderer(QgsSingleSymbolRenderer(_line_symbol(ROAD_WIDTH)))
    else:
        root = QgsRuleBasedRenderer.Rule(None)
        for key, expression in filters.items():
            if key == "other":
                symbol, label = _line_symbol(ROAD_WIDTH), "その他（分類なし）"
            else:
                symbol, label = _class_symbol(key), ROAD_CLASSES[key][0]
            rule = QgsRuleBasedRenderer.Rule(symbol, 0, 0, expression, label)
            rule.setActive(key != "edge")
            root.appendChild(rule)
        road_layer.setRenderer(QgsRuleBasedRenderer(root))
    road_layer.setOpacity(1.0)
    road_layer.triggerRepaint()
    return road_layer
