# -*- coding: utf-8 -*-
"""Keep generated layers and trial JSON in a folder next to the project."""

import os
import tempfile

from osgeo import gdal
from qgis.core import QgsFeatureRequest, QgsProject, QgsVectorFileWriter, QgsVectorLayer
from qgis.PyQt.QtXml import QDomDocument


def safe_stem(name):
    """``name`` as a file name part: no folder separators or reserved characters."""
    cleaned = "".join("_" if c in '\\/:*?"<>|' or c < " " else c for c in str(name))
    return cleaned.strip(" .") or "model"


def outputs_dir(fallback_root, project=None):
    """``<project>_geol/`` beside a saved project, else a folder in ``fallback_root``."""
    path = (project or QgsProject.instance()).fileName()
    if path and os.path.isdir(os.path.dirname(path)):
        stem = os.path.splitext(os.path.basename(path))[0]
        return os.path.join(os.path.dirname(path), f"{stem}_geol")
    return os.path.join(fallback_root, "outputs")


def trials_dir(fallback_root, project=None):
    """``<project>_geol/trials`` for a saved project, else ``fallback_root``."""
    folder = outputs_dir(fallback_root, project)
    if folder == os.path.join(fallback_root, "outputs"):
        return fallback_root
    return os.path.join(folder, "trials")


def unused_path(folder, stem, extension=".gpkg"):
    """A path in ``folder`` that does not overwrite an earlier result."""
    path, number = os.path.join(folder, f"{stem}{extension}"), 1
    while os.path.exists(path):
        number += 1
        path = os.path.join(folder, f"{stem}_{number}{extension}")
    return path


def is_temporary(path):
    """True if ``path`` is inside the system temporary folder."""
    temp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    return os.path.normcase(os.path.realpath(path)).startswith(temp + os.sep)


def persist_raster(source, folder, stem):
    """Save a compressed copy of a raster in ``folder`` without overwriting.

    Raises:
        RuntimeError: If the copy cannot be written.
    """
    os.makedirs(folder, exist_ok=True)
    safe = safe_stem(stem)
    path = unused_path(folder, safe, ".tif")
    copy = gdal.Translate(path, source, creationOptions=["COMPRESS=DEFLATE"])
    if copy is None:
        raise RuntimeError(f"ラスタを保存できませんでした: {path}")
    copy = None  # close and flush
    return path


def resolve_path(stored, folder):
    """``stored`` if it exists, else the same file name in ``folder``, else None.

    The second case covers a project folder that was moved or copied.
    """
    if not stored:
        return None
    for path in (stored, os.path.join(folder, os.path.basename(stored))):
        if os.path.exists(path):
            return path
    return None


def persist_layers(layers, folder, stem):
    """Copy valid vector layers into one GeoPackage and return file-backed layers.

    Names and styles are preserved.

    Raises:
        RuntimeError: If a layer cannot be written or reopened.
    """
    os.makedirs(folder, exist_ok=True)
    safe = safe_stem(stem)
    path = unused_path(folder, safe)
    saved = []
    for source in layers:
        if source is None or not source.isValid():
            continue
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        options.layerName = source.name()
        if os.path.exists(path):
            options.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
        result = QgsVectorFileWriter.writeAsVectorFormatV3(
            source, path, QgsProject.instance().transformContext(), options
        )
        if result[0] != QgsVectorFileWriter.NoError:
            raise RuntimeError(f"結果を保存できませんでした ({path}): {result[1]}")
        copy = QgsVectorLayer(f"{path}|layername={source.name()}", source.name(), "ogr")
        if not copy.isValid():
            raise RuntimeError(f"保存した結果を読み込めません: {path}")
        style = QDomDocument()
        source.exportNamedStyle(style)
        copy.importNamedStyle(style)
        saved.append(copy)
    return saved


def scratch_copies(layers):
    """Memory (scratch) copies of the valid vector layers, written to no file.

    Like ``persist_layers``: names, styles and custom properties are kept, and
    ``None`` or invalid layers are left out. A filtered layer keeps only its features.
    """
    copies = []
    for source in layers:
        if source is None or not source.isValid():
            continue
        copy = source.materialize(QgsFeatureRequest())
        copy.setName(source.name())
        style = QDomDocument()
        source.exportNamedStyle(style)
        copy.importNamedStyle(style)
        for key in source.customPropertyKeys():
            copy.setCustomProperty(key, source.customProperty(key))
        copies.append(copy)
    return copies
