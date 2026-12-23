"""The layers the panel keeps in step with its inputs: entered outcrops and target ranges.

The panel's values are the source of truth; each layer only mirrors them, so
nothing is drawn on the canvas outside the layer tree.
"""

import json

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QTimer

from . import outcrop_points

ENTERED_PROPERTY = "grm/entered"  # the outcrops of the table
RANGE_PROPERTY = "grm/range"  # a guide on screen: never printed or exported
ENTERED_NAME = "Outcrops"
RANGE_NAME = "Target range"
_STYLE_KEY = "grm/style_key"


def is_guide(layer):
    """True for a layer that only guides the person at the screen."""
    return bool(layer is not None and layer.customProperty(RANGE_PROPERTY))


def is_managed(layer):
    return bool(layer is not None and (layer.customProperty(ENTERED_PROPERTY) or is_guide(layer)))


def managed_layer(prop, project=None):
    """The layer marked with ``prop``, or None."""
    for layer in (project or QgsProject.instance()).mapLayers().values():
        if layer.customProperty(prop):
            return layer
    return None


def _refill(project, prop, name, uri, crs, rows):
    """Make the layer marked ``prop`` hold ``rows`` = ``[(geometry, attributes)]``.

    The layer is kept (with its tick and place in the tree) while there are rows,
    and removed when there are none. A new one goes to the top of the tree.
    """
    layer = managed_layer(prop, project)
    if not rows:
        if layer is not None:
            if layer.providerType() == "memory":  # never empty a file someone saved
                layer.dataProvider().truncate()
                layer.triggerRepaint()
            # removed on the next turn of the event loop: this can run while the
            # project is being cleared, when removing a layer crashes QGIS
            QTimer.singleShot(0, lambda: _drop_if_empty(project, prop))
        return None
    if layer is None:
        layer = QgsVectorLayer(uri, name, "memory")
        layer.setCustomProperty(prop, True)
        project.addMapLayer(layer, False)
        project.layerTreeRoot().insertLayer(0, layer)
    elif layer.providerType() != "memory":
        # made permanent: the file has other columns (fid, the strike as stored values),
        # so go back to a mirror of the panel and style it again
        layer.setDataSource(uri, layer.name(), "memory")
        layer.removeCustomProperty(_STYLE_KEY)
    if crs is not None and crs.isValid():
        layer.setCrs(crs)
    provider = layer.dataProvider()
    provider.truncate()
    features = []
    for geometry, attributes in rows:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(geometry)
        feature.setAttributes(attributes)
        features.append(feature)
    provider.addFeatures(features)
    layer.updateExtents()
    layer.triggerRepaint()
    return layer


def _drop_if_empty(project, prop):
    try:
        layer = managed_layer(prop, project)
    except RuntimeError:  # the project object is gone
        return
    if layer is not None and (layer.providerType() != "memory" or not layer.featureCount()):
        project.removeMapLayer(layer.id())


def sync_entered(marks, crs, colours=None, project=None):
    """Mirror the table's outcrops (dicts from the panel, positions in ``crs``)."""
    project = project or QgsProject.instance()
    rows = [
        (
            QgsGeometry.fromPointXY(QgsPointXY(m["x"], m["y"])),
            [m["row"], m["label"], m["kind_text"], m["measured_strike"], m["dip"], m["z"], f"{m['row']} 行目"],
        )
        for m in marks
    ]
    uri = (
        "Point?field=row:integer&field=label:string(32)&field=kind:string(8)"
        "&field=strike:double&field=dip:double&field=elev_m:double&field=name:string(32)"
    )
    layer = _refill(project, ENTERED_PROPERTY, ENTERED_NAME, uri, crs, rows)
    if layer is None:
        return None
    # restyled only when what decides the look changes, so hand edits of the style stay
    key = json.dumps(
        [outcrop_points.symbol_mode(), sorted((colours or {}).items()), sorted({m["label"] for m in marks})],
        ensure_ascii=False,
    )
    if layer.customProperty(_STYLE_KEY) != key:
        outcrop_points.style_input_layer(layer, colours=colours)
        layer.setCustomProperty(_STYLE_KEY, key)
    return layer


def sync_range(key, title, polygon, authid, project=None):
    """Keep one outline per range choice; ``polygon`` None takes ``key``'s outline away."""
    project = project or QgsProject.instance()
    layer = managed_layer(RANGE_PROPERTY, project)
    rows = []
    crs = QgsCoordinateReferenceSystem(authid) if authid else None
    if layer is not None:
        crs = crs if crs is not None and crs.isValid() else layer.crs()
        rows = [(QgsGeometry(f.geometry()), [f["key"], f["title"]]) for f in layer.getFeatures() if f["key"] != key]
        if layer.crs() != crs:
            rows = [(g, a) for g, a in rows if g.transform(_between(layer.crs(), crs, project)) == 0]
    if polygon is not None:
        rows.append((polygon, [key, title]))
    created = layer is None
    layer = _refill(project, RANGE_PROPERTY, RANGE_NAME, "Polygon?field=key:string(16)&field=title:string(48)",
                    crs or project.crs(), rows)
    if layer is not None and created:
        layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
            {"style": "no", "outline_color": "120,120,120,200", "outline_style": "dot", "outline_width": "0.4"}
        )))
    return layer


def _between(source, target, project):
    from qgis.core import QgsCoordinateTransform

    return QgsCoordinateTransform(source, target, project)
