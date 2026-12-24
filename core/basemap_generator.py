# -*- coding: utf-8 -*-
"""Basemap generation from a DEM: contours, streams (``streams.py``), and the roads from ``roads.py``.

The style is pale grey, for a black-and-white print that is written on by hand.
"""

import gc
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass

from osgeo import gdal, ogr, osr
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsRasterLayer,
    QgsLineSymbol,
    QgsPalLayerSettings,
    QgsProject,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor

from .fonts import map_font
from .dem import check_dem, fill_nodata, mosaic_dems, with_exact_range
from .persistence import outputs_dir, persist_layers
from .roads import fetch_osm_roads, set_credit
from .streams import STREAM_MIN_SLOPE, STREAM_THRESHOLD_HA, extract_streams
from .structure_modeler import clip_dem_to_extent
from .trials import default_trials_dir
from . import layer_select, trial_groups
from .utils import crs_text, ensure_projected_dem, log_info

BASEMAP_GROUP_NAME = "Basemap"
# Replaced on regeneration: the earlier two-group layout and its Japanese names.
LEGACY_BASEMAP_GROUP_NAMES = (
    "Basemap_Contours_Only",
    "Basemap_Streams_Roads",
    "ベースマップ_等高線のみ",
    "ベースマップ_沢・道入り",
)

# Pale grey styles for black-and-white printing and hand notes.
INDEX_COLOUR, INDEX_WIDTH = "#666666", 0.30
MAIN_COLOUR, MAIN_WIDTH = "#999999", 0.18
AUX_COLOUR, AUX_WIDTH = "#ADADAD", 0.08  # dark enough to survive a black-and-white print
LABEL_COLOUR = "#555555"
STREAM_COLOUR, STREAM_WIDTH = "#3FA9E0", 0.25  # light blue: told apart from contours and roads
STREAM_LAYER_NAME = "Streams"

# Each class of contour is a layer of its own, so it can be switched and restyled by hand.
ROLE_PROPERTY = "grm/contour_role"
ROLE_INDEX, ROLE_MAIN, ROLE_AUX = "index", "main", "aux"
ROLE_STYLES = {
    ROLE_INDEX: (INDEX_COLOUR, INDEX_WIDTH),
    ROLE_MAIN: (MAIN_COLOUR, MAIN_WIDTH),
    ROLE_AUX: (AUX_COLOUR, AUX_WIDTH),
}


LABEL_NONE = "none"
LABEL_INDEX = "index"  # index contours only
LABEL_MAIN = "main"  # main contours and index contours
CONTOUR_LABEL_REPEAT_MM = 120.0


def index_expression(field_name, interval):
    """True for multiples of ``interval``, also when it is not a whole number."""
    ratio = f'"{field_name}" / {float(interval)!r}'
    return f"abs({ratio} - round({ratio})) < 0.000001"


def apply_contour_labels(
    contour_layer,
    field_name="ELEV",
    mode=LABEL_INDEX,
    repeat_distance_mm=CONTOUR_LABEL_REPEAT_MM,
    role=ROLE_INDEX,
):
    """Label the contours of one class with their elevation, repeated along each line.

    Args:
        contour_layer (QgsVectorLayer): Contour line layer of one class.
        field_name (str): Elevation attribute field name.
        mode (str): ``LABEL_NONE``, ``LABEL_INDEX`` (index contours only) or
            ``LABEL_MAIN`` (main and index contours).
        repeat_distance_mm (float): Distance between repeated labels on one line (mm).
        role (str): Which class the layer holds; auxiliary contours are never labelled.
    """
    labelled = {LABEL_INDEX: (ROLE_INDEX,), LABEL_MAIN: (ROLE_INDEX, ROLE_MAIN)}.get(mode, ())
    if role not in labelled:
        contour_layer.setLabelsEnabled(False)
        contour_layer.setLabeling(None)
        contour_layer.triggerRepaint()
        return

    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(0.9)
    buffer.setColor(QColor("#FFFFFF"))

    text_format = QgsTextFormat()
    text_format.setFont(map_font())
    text_format.setSize(8.0)
    text_format.setColor(QColor(LABEL_COLOUR))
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

    contour_layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    contour_layer.setLabelsEnabled(True)
    contour_layer.triggerRepaint()


def style_contour_layer(contour_layer, role=ROLE_INDEX, field_name="ELEV", label_mode=LABEL_INDEX):
    """Give a layer holding one class of contour its line, labels and role mark."""
    colour, width = ROLE_STYLES[role]
    symbol = QgsLineSymbol.createSimple(
        {"color": colour, "width": f"{width:.2f}", "line_style": "solid"}
    )
    contour_layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    contour_layer.setCustomProperty(ROLE_PROPERTY, role)
    apply_contour_labels(contour_layer, field_name=field_name, mode=label_mode, role=role)


def contour_classes(interval, index_interval, aux_interval=None, field_name="ELEV"):
    """``[(role, step in metres, OGR filter)]``, index first.

    Multiples of ``index_interval`` are index contours, other multiples of
    ``interval`` main contours, and the rest auxiliary ones. The remainder test
    tolerates floating-point error. A class that cannot hold a line is left out.
    """
    index = index_expression(field_name, index_interval)
    main = index_expression(field_name, interval)
    classes = [(ROLE_INDEX, index_interval, index)]
    if index_interval != interval:
        classes.append((ROLE_MAIN, interval, f"{main} AND NOT ({index})"))
    if aux_interval:
        classes.append((ROLE_AUX, aux_interval, f"NOT ({main}) AND NOT ({index})"))
    return classes


def contour_role(layer):
    """The contour class of a basemap layer, or "" for every other layer."""
    return str(layer.customProperty(ROLE_PROPERTY, "") or "") if layer is not None else ""


def print_contour_layers(project, layers, include):
    """The layers a layout map draws, with the auxiliary contours added or left out.

    ``layers`` None means "the visible ones". The auxiliary layer is hidden on
    screen, so with ``include`` it joins the list whenever another contour layer
    of its group is printed. Returns None (follow the canvas) when the project
    has no auxiliary layer.
    """
    root = project.layerTreeRoot()
    auxiliary = [l for l in project.mapLayers().values() if contour_role(l) == ROLE_AUX]
    if not auxiliary:
        return layers
    drawn = layer_select.visible_layers(project) if layers is None else list(layers)
    ids = {layer.id() for layer in drawn}
    drawn = [layer for layer in drawn if contour_role(layer) != ROLE_AUX]
    if not include:
        return drawn
    for layer in auxiliary:
        node = root.findLayer(layer.id())
        if node is None:
            continue
        siblings = [n.layerId() for n in node.parent().findLayers() if contour_role(n.layer())]
        if ids.intersection(i for i in siblings if i != layer.id()):
            drawn.append(layer)
    return drawn


def _run_contour(dem_path, interval, field_name, out_path, tolerance=0.0):
    """Contour lines straight from the GDAL API (no Processing round trip).

    Vertices are thinned in the same pass (``tolerance`` in map units): redrawing a
    1 m DEM gets about 15 times faster, and the line moves by less than the
    tolerance. Levels are multiples of ``interval``. The elevation range is not read from
    stored statistics (``with_exact_range`` replaces them), so a stale ``.aux.xml``
    cannot drop contours.
    """
    vrt = with_exact_range(dem_path)
    try:
        return _contour_from_vrt(vrt, interval, field_name, out_path, tolerance)
    finally:  # the VRT is only an input of this run
        shutil.rmtree(os.path.dirname(vrt), ignore_errors=True)


def _contour_from_vrt(vrt_path, interval, field_name, out_path, tolerance):
    """The contour run of ``_run_contour`` on the exact-range VRT ``vrt_path``."""
    source = gdal.Open(vrt_path)
    if source is None:
        raise RuntimeError(f"DEM を読めません: {vrt_path}")
    band = source.GetRasterBand(1)
    srs = osr.SpatialReference()
    if source.GetProjection():
        srs.ImportFromWkt(source.GetProjection())
    scratch = ogr.GetDriverByName("Memory").CreateDataSource("")
    lines = scratch.CreateLayer("contours", srs=srs, geom_type=ogr.wkbLineString)
    lines.CreateField(ogr.FieldDefn(field_name, ogr.OFTReal))
    options = [f"LEVEL_INTERVAL={interval!r}", "LEVEL_BASE=0", "ELEV_FIELD=0"]
    nodata = band.GetNoDataValue()
    if nodata is not None:
        options.append(f"NODATA={nodata!r}")
    if gdal.ContourGenerateEx(band, lines, options=options) != 0:
        raise RuntimeError("等高線を作れませんでした。")
    target = ogr.GetDriverByName("GPKG").CreateDataSource(out_path)
    layer = target.CreateLayer("contours", srs=srs, geom_type=ogr.wkbLineString)
    layer.CreateField(ogr.FieldDefn(field_name, ogr.OFTReal))
    layer.StartTransaction()
    for feature in lines:
        geometry = feature.GetGeometryRef()
        if tolerance > 0 and geometry is not None:
            geometry = geometry.SimplifyPreserveTopology(tolerance)
        out = ogr.Feature(layer.GetLayerDefn())
        out.SetField(0, feature.GetField(0))
        out.SetGeometry(geometry)
        layer.CreateFeature(out)
    layer.CommitTransaction()
    target.FlushCache()
    layer = target = lines = scratch = source = None  # close the files
    return out_path


def generate_contours(
    dem_layer,
    interval=10.0,
    index_interval=50.0,
    output_path=None,
    field_name="ELEV",
    label_mode=LABEL_INDEX,
    aux_interval=None,
):
    """Generate contour layers from a DEM into a physical GeoPackage with the GDAL contour API.

    One ``gdal.ContourGenerateEx`` run at the smallest interval, then one layer per
    class over the same file, each showing its own lines.

    Args:
        dem_layer (QgsRasterLayer): Input DEM layer.
        interval (float): Main contour interval (default 10 m).
        index_interval (float): Index contour interval (default 50 m).
        output_path (str, optional): Output ``.gpkg`` path; temporary ``.gpkg`` if omitted.
        field_name (str): Attribute field name for elevation.
        label_mode (str): Elevation label mode.
        aux_interval (float, optional): Auxiliary contour interval, or None for none.

    Returns:
        list[QgsVectorLayer]: Styled layers, index contours first (the top of the tree).
    """
    base = float(aux_interval) if aux_interval else float(interval)
    if aux_interval and not (0 < aux_interval < interval):
        raise ValueError("補助曲線の間隔は、主曲線の間隔より小さくしてください。")
    if index_interval < interval:
        raise ValueError("計曲線の間隔は、主曲線の間隔以上にしてください。")
    if output_path:
        out_target = output_path
        os.makedirs(os.path.dirname(os.path.abspath(out_target)), exist_ok=True)
    else:
        tmp_dir = tempfile.mkdtemp(prefix="geol_contours_")
        out_target = os.path.join(tmp_dir, f"contours_{base:g}m.gpkg")

    # Half a pixel, and never more than 1 m.
    tolerance = min(0.5 * dem_layer.rasterUnitsPerPixelX(), 1.0)
    out = _run_contour(dem_layer.source(), base, field_name, out_target, tolerance)
    layers = []
    for role, step, expression in contour_classes(interval, index_interval, aux_interval, field_name):
        name = f"Contours_{step:g}m"
        layer = QgsVectorLayer(out, name, "ogr")
        if not layer.isValid() or not layer.setSubsetString(expression):
            raise RuntimeError(f"Failed to load generated contour layer from {out}")
        style_contour_layer(layer, role, field_name=field_name, label_mode=label_mode)
        layers.append(layer)
    return layers


def generate_streams(dem_layer, threshold_ha=STREAM_THRESHOLD_HA, min_slope=STREAM_MIN_SLOPE, output_path=None):
    """Stream lines of a metre-based DEM as a styled ``Streams`` layer (None when there are none).

    Args:
        dem_layer (QgsRasterLayer): Projected DEM layer.
        threshold_ha (float): Smallest catchment area of a stream (ha).
        min_slope (float): Cells flatter than this (degrees) get no stream; 0 keeps all.
        output_path (str, optional): Output ``.gpkg``; temporary if omitted.
    """
    if output_path:
        out = output_path
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    else:
        out = os.path.join(tempfile.mkdtemp(prefix="geol_streams_"), "streams.gpkg")
    count = extract_streams(dem_layer.source(), out, threshold_ha=threshold_ha, min_slope=min_slope)
    log_info(f"Streams: {count} lines (>= {threshold_ha:g} ha, >= {min_slope:g} deg)")
    if count == 0:
        if not output_path:
            _remove_folders({os.path.dirname(out)})
        return None
    layer = QgsVectorLayer(f"{out}|layername=streams", STREAM_LAYER_NAME, "ogr")
    if not layer.isValid():
        raise RuntimeError(f"沢のレイヤを読み込めません: {out}")
    symbol = QgsLineSymbol.createSimple(
        {"color": STREAM_COLOUR, "width": f"{STREAM_WIDTH:.2f}", "line_style": "solid"}
    )
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return layer


def create_basemap_groups(contour_layers, road_layer=None, project=None, stream_layer=None):
    """Register the layers in one 'Basemap' group at the top of the layer tree.

    Top to bottom: roads, streams, index, main and auxiliary contours; the auxiliary ones
    start switched off (print layouts add them). A previous basemap (including the older
    two-group layout) is replaced, and its layers are removed from the project so
    that none stay behind unseen. The group goes below trials and imported
    data, above any background map such as GSI tiles.

    Returns:
        QgsLayerTreeGroup: The created group.
    """
    proj = project or QgsProject.instance()
    root = proj.layerTreeRoot()
    group_shown, layer_shown = None, {}
    for name in (BASEMAP_GROUP_NAME,) + LEGACY_BASEMAP_GROUP_NAMES:
        existing = root.findGroup(name)
        if existing is not None:
            if group_shown is None:  # the person's choice survives a new run
                group_shown = existing.itemVisibilityChecked()
            for node in existing.findLayers():
                layer_shown.setdefault(node.name(), node.itemVisibilityChecked())
            proj.removeMapLayers([node.layerId() for node in existing.findLayers()])
            root.removeChildNode(existing)

    group = trial_groups.add_basemap_group(root)
    if road_layer is not None:
        set_credit(road_layer)
    for layer in (road_layer, stream_layer, *contour_layers):
        if layer is not None and layer.isValid():
            proj.addMapLayer(layer, False)
            node = group.addLayer(layer)
            shown = layer_shown.get(layer.name(), contour_role(layer) != ROLE_AUX)
            node.setItemVisibilityChecked(shown)
    if group_shown is not None:
        group.setItemVisibilityChecked(group_shown)
    return group


class StepClock:
    """How long each step of a long operation took."""

    def __init__(self, now=time.perf_counter):
        self._now = now
        self._last = now()
        self.steps = []

    def lap(self, name):
        """Record the time since the previous lap under ``name``."""
        current = self._now()
        self.steps.append((name, current - self._last))
        self._last = current

    def text(self):
        """Steps that took at least 0.1 s, then the total."""
        parts = [f"{name} {seconds:.1f}" for name, seconds in self.steps if seconds >= 0.1]
        total = sum(seconds for _, seconds in self.steps)
        return " / ".join([*parts, f"計 {total:.1f} 秒"])


@dataclass
class BasemapOptions:
    """What the basemap contains. Everything else uses the default style."""

    index_interval: float = 50.0
    contour_interval: float = 10.0  # main contours
    aux_interval: float = 1.0
    aux_enabled: bool = True
    label_mode: str = LABEL_INDEX
    fetch_roads: bool = True
    prefer_gsi: bool = True
    streams: bool = False  # off: the basemap is the same as without the option
    stream_threshold: float = STREAM_THRESHOLD_HA  # catchment area (ha)
    stream_min_slope: float = STREAM_MIN_SLOPE  # degrees


@dataclass
class BasemapResult:
    roads_missing: bool = False
    timing: str = ""
    streams_missing: bool = False  # streams were asked for but none was found


SCRATCH_PREFIXES = ("geol_contours_", "geol_streams_", "geol_roads_")


def _scratch_folders(layers):
    """Temporary folders of this plugin that hold the files of ``layers`` (before they are saved)."""
    temp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    folders = set()
    for layer in layers:
        if layer is None:
            continue
        folder = os.path.dirname(os.path.realpath(layer.source().split("|")[0]))
        if (
            os.path.normcase(os.path.dirname(folder)) == temp
            and os.path.basename(folder).startswith(SCRATCH_PREFIXES)
        ):
            folders.add(folder)
    return folders


def _remove_folders(folders):
    """Remove ``folders`` once nothing reads them. One that is still locked stays: no error."""
    gc.collect()
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)


def generate_basemap(proj_dem, options, folder, iface=None, road_picker=None):
    """Make the basemap layers for a metre-based DEM and register the ``Basemap`` group.

    ``proj_dem`` should already be cut to the target range: contours of a large
    DEM are what takes the time. ``road_picker`` returns a local road file path
    ("" when the user cancels, which only skips the roads).
    """
    clock = StepClock()
    os.makedirs(folder, exist_ok=True)
    contours = generate_contours(
        proj_dem,
        interval=options.contour_interval,
        index_interval=options.index_interval,
        label_mode=options.label_mode,
        aux_interval=options.aux_interval if options.aux_enabled else None,
    )
    clock.lap("等高線")
    streams = None
    if options.streams:
        streams = generate_streams(
            proj_dem, threshold_ha=options.stream_threshold, min_slope=options.stream_min_slope
        )
        clock.lap("沢")
    roads = None
    if options.fetch_roads:
        roads = fetch_osm_roads(
            proj_dem,
            timeout=15,
            iface=iface,
            fallback_file_picker=road_picker,
            gsi_fallback=True,
            prefer_gsi=options.prefer_gsi,
        )
    clock.lap("道路")
    made = [*contours, streams, roads]
    scratch = _scratch_folders(made)
    saved = {layer.name(): layer for layer in persist_layers(made, folder, "basemap")}
    contours = [saved[layer.name()] for layer in contours]
    roads = None if roads is None else saved.get(roads.name())
    streams = None if streams is None else saved.get(streams.name())
    made = None  # let go of the scratch files before their folders are removed
    _remove_folders(scratch)
    create_basemap_groups(contours, road_layer=roads, stream_layer=streams)
    clock.lap("保存と表示")
    log_info(f"Basemap timing: {clock.text()}")
    return BasemapResult(
        roads_missing=options.fetch_roads and roads is None,
        timing=clock.text(),
        streams_missing=options.streams and streams is None,
    )


def clip_layer(proj_dem, extent):
    """Temporary DEM layer cut to ``extent`` = ``(QgsRectangle, crs authid)``."""
    rect, authid = extent
    rect = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem(authid), proj_dem.crs(), QgsProject.instance()
    ).transformBoundingBox(rect)
    path = os.path.join(tempfile.mkdtemp(prefix="geol_clip_"), "dem_clip.tif")
    clip_dem_to_extent(
        proj_dem.source(),
        [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()],
        path,
    )
    layer = QgsRasterLayer(path, f"{proj_dem.name()}_clip")
    if not layer.isValid():
        raise RuntimeError("切り抜いた DEM を読み込めません。")
    return layer


def remember_basemap_extent(proj_dem):
    """Keep the extent of the last basemap with the project (Tab 3 can reuse it)."""
    rect = proj_dem.extent()
    QgsProject.instance().writeEntry(
        "geol_route_mapper",
        "basemap_extent",
        f"{rect.xMinimum()},{rect.yMinimum()},{rect.xMaximum()},{rect.yMaximum()},"
        f"{crs_text(proj_dem.crs())}",
    )


@dataclass
class BasemapRun:
    """What ``build_basemap`` made: the result, the DEM it used, and the filled copy."""

    result: BasemapResult
    dem: object
    filled_dem: object = None  # the ``_filled`` layer when the fill changed the DEM
    proj_dem: object = None
    mosaic_dem: object = None  # the joined DEM when other DEMs were joined to it


def _extent_bounds(extent, crs):
    """``(xmin, ymin, xmax, ymax)`` of ``extent`` ``(QgsRectangle, authid)`` in ``crs``."""
    rect, authid = extent
    rect = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem(authid), crs, QgsProject.instance()
    ).transformBoundingBox(rect)
    return (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())


def join_dems(proj_dem, extra_dems, folder, extent=None):
    """``proj_dem`` joined with the ``extra_dems`` layers, as a new layer (None: nothing to join).

    Only the part inside ``extent`` (plus two cells) is joined when it is given.
    """
    extras = [
        layer.source()
        for layer in extra_dems or []
        if layer is not None and layer.isValid() and layer.source() != proj_dem.source()
    ]
    if not extras:
        return None
    if folder is None:
        raise ValueError("DEM をつなげるには出力フォルダ（folder）の指定が必要です。")
    bounds = None if extent is None else _extent_bounds(extent, proj_dem.crs())
    output = os.path.join(folder, f"DEM_mosaic_{uuid.uuid4().hex[:6]}.tif")
    if mosaic_dems(proj_dem.source(), extras, output, bounds=bounds) != output:
        return None
    layer = QgsRasterLayer(output, "DEM_mosaic")
    if not layer.isValid():
        raise RuntimeError(f"つなげた DEM を読み込めません: {output}")
    return layer


def build_basemap(
    dem,
    options,
    fill_distance=None,
    extent=None,
    road_picker=None,
    iface=None,
    folder=None,
    extra_dems=None,
):
    """The whole basemap run, shared by the panel and the Python API.

    Order: check the DEM, fill NoData (if ``fill_distance``), project to metres,
    join the ``extra_dems`` layers to it (if any), cut to ``extent``
    ``(QgsRectangle, authid)``, then ``generate_basemap``.
    Never opens a dialog; ``road_picker`` is the only way a file is asked for.

    Raises:
        ValueError: The DEM cannot be used (Japanese message with the next step).
    """
    check_dem(dem)
    folder = folder or outputs_dir(default_trials_dir())
    os.makedirs(folder, exist_ok=True)
    source, filled = dem, None  # ``source`` stays the layer the person chose
    if fill_distance:
        used = fill_nodata(dem, fill_distance, output_dir=folder, iface=iface)
        if used is not dem:
            filled = dem = used
    proj_dem = ensure_projected_dem(dem, iface=iface)
    mosaic = join_dems(proj_dem, extra_dems, folder, extent)
    if mosaic is not None:
        proj_dem = mosaic
    if extent is not None:
        proj_dem = clip_layer(proj_dem, extent)
    result = generate_basemap(proj_dem, options, folder, iface, road_picker)
    remember_basemap_extent(proj_dem)
    return BasemapRun(
        result=result, dem=source, filled_dem=filled, proj_dem=proj_dem, mosaic_dem=mosaic
    )
