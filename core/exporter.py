# -*- coding: utf-8 -*-
"""Export geological vectors (GeoJSON / FlatGeobuf) with style attributes and MBTiles."""

import os

import processing
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsProject,
    QgsReferencedRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)

from . import layer_select
from .roads import credit_of
from .utils import log_error, log_info, make_field, resolve_algorithm_id

_make_field = make_field  # the tests and the older name


def _sanitize_filename(name):
    """Sanitize a layer name into a safe filename."""
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if c in invalid else c for c in name).strip()
    return cleaned or "layer"


def _log_style_fallback(layer, what, exc):
    """Say why an exported style value is the default and not the layer's own."""
    log_info(f"Export: default {what} for '{layer.name()}' ({type(exc).__name__}: {exc})")


def _extract_layer_style_attrs(layer, stratum_name=None):
    """Extract stroke color, fill color, stroke width, opacity and stratum name from a vector layer."""
    color_hex = "#333333"
    fill_hex = "#14b8a6"
    width_val = 0.5
    opacity_val = 1.0
    is_polygon = layer.geometryType() == QgsWkbTypes.PolygonGeometry
    renderer = layer.renderer()
    if renderer is not None:
        sym = None
        if hasattr(renderer, "symbol") and renderer.symbol() is not None:
            sym = renderer.symbol()
        elif hasattr(renderer, "rootRule") and renderer.rootRule() is not None:
            children = renderer.rootRule().children()
            if children and children[0].symbol() is not None:
                sym = children[0].symbol()
        if sym is not None:
            try:
                sym_color = sym.color().name()
                if is_polygon:
                    fill_hex = sym_color
                    color_hex = sym_color
                    if hasattr(sym, "symbolLayerCount") and sym.symbolLayerCount() > 0:
                        sl = sym.symbolLayer(0)
                        if hasattr(sl, "strokeColor"):
                            color_hex = sl.strokeColor().name()
                        if hasattr(sl, "strokeWidth"):
                            width_val = float(sl.strokeWidth())
                else:
                    color_hex = sym_color
            except Exception as exc:
                # One block reads the fill, the outline colour and the outline width.
                _log_style_fallback(layer, "colour or stroke", exc)
            if not is_polygon:
                try:
                    if hasattr(sym, "width"):
                        width_val = float(sym.width())
                except Exception as exc:
                    _log_style_fallback(layer, "width", exc)
            try:
                opacity_val = float(sym.opacity())
            except Exception as exc:
                _log_style_fallback(layer, "opacity", exc)

    resolved_name = stratum_name if stratum_name is not None else layer.name()
    return str(color_hex), str(fill_hex), float(width_val), str(resolved_name), float(opacity_val)


def _style_fields_to_add(existing_names, is_polygon, credit, is_lithology):
    """Build the list of missing style, attribution, and lithology ``QgsField``s."""
    fields = []
    if "stroke_color" not in existing_names:
        fields.append(_make_field("stroke_color", "string", 16))
    if is_polygon and "fill_color" not in existing_names:
        fields.append(_make_field("fill_color", "string", 16))
    if "stroke_width" not in existing_names:
        fields.append(_make_field("stroke_width", "double"))
    if "stroke_opacity" not in existing_names:
        fields.append(_make_field("stroke_opacity", "double"))
    if "stratum_name" not in existing_names:
        fields.append(_make_field("stratum_name", "string", 128))
    if credit and "attribution" not in existing_names:
        fields.append(_make_field("attribution", "string", 254))
    if is_lithology:
        for fname, flen in (("unit_name", 128), ("fill_color", 16), ("line_certainty", 32)):
            if fname not in existing_names:
                fields.append(_make_field(fname, "string", flen))
    return fields


def _copy_feature_with_style(
    src_feat,
    target_fields,
    existing_fields,
    existing_names,
    style_attrs,
    is_polygon,
    credit,
    is_lithology,
):
    """Copy ``src_feat`` onto ``target_fields`` and populate style attributes."""
    color_hex, fill_hex, width_val, s_name, opacity_val = style_attrs
    dst_feat = QgsFeature(target_fields)
    dst_feat.setGeometry(src_feat.geometry())
    for f in existing_fields:
        dst_feat.setAttribute(f.name(), src_feat[f.name()])
    dst_feat.setAttribute("stroke_color", color_hex)
    if is_polygon:
        dst_feat.setAttribute("fill_color", fill_hex)
    dst_feat.setAttribute("stroke_width", width_val)
    dst_feat.setAttribute("stroke_opacity", opacity_val)
    dst_feat.setAttribute("stratum_name", s_name)
    if credit:
        dst_feat.setAttribute("attribution", credit)
    if is_lithology:
        if "unit_name" not in existing_names:
            dst_feat.setAttribute("unit_name", s_name)
        if "fill_color" not in existing_names:
            dst_feat.setAttribute("fill_color", color_hex)
        if "line_certainty" not in existing_names:
            dst_feat.setAttribute("line_certainty", "solid")
    return dst_feat


def _clone_with_style_attributes(layer, stratum_name=None):
    """Create a temporary memory copy of ``layer`` with style attribute fields."""
    geom_str = QgsWkbTypes.displayString(layer.wkbType())
    mem_layer = QgsVectorLayer(geom_str, layer.name(), "memory")
    mem_layer.setCrs(layer.crs())  # also a CRS without an authority id
    prov = mem_layer.dataProvider()

    is_polygon = layer.geometryType() == QgsWkbTypes.PolygonGeometry
    existing_fields = list(layer.fields())
    existing_names = {f.name() for f in existing_fields}
    credit = credit_of(layer)
    is_lithology = layer.name().startswith("Lithology_") or bool(
        existing_names & {"unit_name", "fill_color", "line_certainty"}
    )

    new_fields = list(existing_fields) + _style_fields_to_add(
        existing_names, is_polygon, credit, is_lithology
    )
    prov.addAttributes(new_fields)
    mem_layer.updateFields()

    style_attrs = _extract_layer_style_attrs(layer, stratum_name=stratum_name)
    target_fields = mem_layer.fields()
    feats = [
        _copy_feature_with_style(
            src_feat,
            target_fields,
            existing_fields,
            existing_names,
            style_attrs,
            is_polygon,
            credit,
            is_lithology,
        )
        for src_feat in layer.getFeatures()
    ]

    if feats:
        prov.addFeatures(feats)
    mem_layer.updateExtents()
    return mem_layer


def _unique_stem(name, used_names):
    """Return a case-insensitive unique sanitized stem and record it in ``used_names``."""
    stem = base = _sanitize_filename(name)
    number = 1
    while stem.lower() in used_names:
        number += 1
        stem = f"{base}_{number}"
    used_names.add(stem.lower())
    return stem


def _write_vector_file(styled_copy, out_path, driver_name, target_crs, proj):
    """Write ``styled_copy`` to ``out_path`` in ``target_crs`` and return the written path."""
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = driver_name
    options.fileEncoding = "UTF-8"
    options.ct = QgsCoordinateTransform(
        styled_copy.crs(), target_crs, proj.transformContext()
    )

    err, err_msg, new_filename, _ = QgsVectorFileWriter.writeAsVectorFormatV3(
        styled_copy,
        out_path,
        proj.transformContext(),
        options,
    )
    if err != QgsVectorFileWriter.NoError:
        log_error(f"{driver_name} export failed for {styled_copy.name()}: {err_msg}")
        raise RuntimeError(f"Failed to export {styled_copy.name()}: {err_msg}")

    return new_filename or out_path


def export_layers_to_vector(
    layers,
    output_dir,
    driver_name="GeoJSON",
    project=None,
    stratum_name=None,
    stratum_names=None,
):
    """Batch-export vector layers to EPSG:4326 UTF-8 GeoJSON or FlatGeobuf.

    Adds ``stroke_color``, ``stroke_width``, ``stroke_opacity`` and ``stratum_name`` attribute
    fields to each exported feature using ``QgsVectorFileWriter.writeAsVectorFormatV3``.

    Args:
        layers (list[QgsVectorLayer]): Vector layers to export.
        output_dir (str): Destination directory.
        driver_name (str): OGR driver name (``'GeoJSON'`` or ``'FlatGeobuf'``).
        project (QgsProject, optional): Project providing transform context.
        stratum_name (str, optional): Stratum/model name recorded in ``stratum_name``.
        stratum_names (dict, optional): Layer id to name; takes precedence. Layers
            without an entry use ``stratum_name``, else their own name.

    Returns:
        list[str]: Paths of exported vector files.
    """
    ext_map = {
        "GeoJSON": ".geojson",
        "FlatGeobuf": ".fgb",
    }
    if driver_name not in ext_map:
        raise ValueError(
            f"Unsupported vector driver '{driver_name}'. Expected one of {list(ext_map)}"
        )

    os.makedirs(output_dir, exist_ok=True)
    proj = project or QgsProject.instance()
    target_crs = QgsCoordinateReferenceSystem("EPSG:4326")
    exported_paths = []
    ext = ext_map[driver_name]
    used_names = set()

    for layer in layers:
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            continue

        styled_copy = _clone_with_style_attributes(
            layer, stratum_name=(stratum_names or {}).get(layer.id(), stratum_name)
        )
        stem = _unique_stem(layer.name(), used_names)
        out_path = os.path.join(output_dir, f"{stem}{ext}")
        final_path = _write_vector_file(
            styled_copy, out_path, driver_name, target_crs, proj
        )
        exported_paths.append(final_path)
        log_info(f"Exported {driver_name} (EPSG:4326): {final_path}")

    return exported_paths


def export_layers_to_geojson(layers, output_dir, project=None, stratum_name=None):
    """Batch-export vector layers to EPSG:4326 UTF-8 GeoJSON with style attributes."""
    return export_layers_to_vector(
        layers,
        output_dir,
        driver_name="GeoJSON",
        project=project,
        stratum_name=stratum_name,
    )


MBTILES_ZOOM_MAX = 22


def check_zoom_range(min_zoom, max_zoom):
    """``(min_zoom, max_zoom)`` as ints; ValueError unless ``0 <= min <= max <= 22``."""
    z_min, z_max = int(min_zoom), int(max_zoom)
    if not 0 <= z_min <= z_max <= MBTILES_ZOOM_MAX:
        raise ValueError(
            f"ズームは 0 以上 {MBTILES_ZOOM_MAX} 以下で、最小が最大以下になるように指定してください"
            f"（最小 {z_min}、最大 {z_max}）。"
        )
    return z_min, z_max


def export_to_mbtiles(
    output_mbtiles,
    extent,
    crs,
    min_zoom=12,
    max_zoom=20,
    dpi=96,
    layers=None,
):
    """Package map layers into a single offline MBTiles file.

    The algorithm draws the layers that are visible in the layer tree. With
    ``layers`` only those are drawn (their groups are switched on for the run
    and every checkbox is restored afterwards). ``None`` keeps the visible
    layers; an empty list is an error.

    Uses ``native:tilesxyzmbtiles`` (or ``qgis:tilesxyzmbtiles``) directly
    for the requested extent and zoom range without global WMS scanning.

    Args:
        output_mbtiles (str): Destination ``.mbtiles`` file path.
        extent (QgsRectangle): Export spatial extent.
        crs (QgsCoordinateReferenceSystem): CRS of ``extent``.
        min_zoom (int): Minimum zoom level (default 12).
        max_zoom (int): Maximum zoom level (default 20).
        dpi (int): Tile rendering DPI (default 96).
        layers (list, optional): Layers to draw; ``None`` means the visible ones
            (a shown "Target range" guide is left out).

    Returns:
        str: Path to the generated MBTiles file.
    """
    if layers is not None and not layers:
        raise ValueError("MBTiles に描くレイヤが 1 つも指定されていません。")
    min_zoom, max_zoom = check_zoom_range(min_zoom, max_zoom)
    layers = layer_select.without_guides(QgsProject.instance(), layers)
    os.makedirs(os.path.dirname(os.path.abspath(output_mbtiles)), exist_ok=True)
    alg_mbtiles = resolve_algorithm_id(
        ["native:tilesxyzmbtiles", "qgis:tilesxyzmbtiles"]
    )

    params = {
        "EXTENT": QgsReferencedRectangle(extent, crs),
        "ZOOM_MIN": int(min_zoom),
        "ZOOM_MAX": int(max_zoom),
        "DPI": int(dpi),
        "TILE_FORMAT": 0,  # PNG
        "QUALITY": 75,
        "METATILESIZE": 4,
        "OUTPUT_FILE": output_mbtiles,
    }
    if layers is None:
        result = processing.run(alg_mbtiles, params)
    else:
        with layer_select.only_these_visible(QgsProject.instance(), layers):
            result = processing.run(alg_mbtiles, params)

    out_file = result.get("OUTPUT_FILE") or output_mbtiles
    log_info(f"Exported MBTiles (Z{min_zoom}-Z{max_zoom}): {out_file}")
    return out_file
