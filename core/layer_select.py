# -*- coding: utf-8 -*-
"""Pick layers by object, ID, name or group name, and draw only those.

Used by the vector export, the MBTiles export and the print layout, so the
panel and the Python API pick layers the same way.
"""

from contextlib import contextmanager

from qgis.core import QgsLayerTreeGroup, QgsMapLayer, QgsRasterLayer, QgsVectorLayer

from .map_layers import is_guide


def kind_of(layer):
    """``"vector"``, ``"raster"`` or ``"other"``."""
    if isinstance(layer, QgsVectorLayer):
        return "vector"
    if isinstance(layer, QgsRasterLayer):
        return "raster"
    return "other"


def tree_layers(project):
    """Every layer in the layer tree, top to bottom (the drawing order, front first)."""
    return [node.layer() for node in project.layerTreeRoot().findLayers() if node.layer()]


def order_like_tree(project, layers):
    """``layers`` sorted top to bottom like the layer tree; layers outside the tree go last."""
    position = {layer.id(): i for i, layer in enumerate(tree_layers(project))}
    return sorted(layers, key=lambda layer: position.get(layer.id(), len(position)))


def _by_name(project, name):
    matches = project.mapLayersByName(name)
    if not matches:
        lowered = name.casefold()
        matches = [l for l in project.mapLayers().values() if l.name().casefold() == lowered]
    if len(matches) > 1:
        raise ValueError(f"レイヤ名「{name}」が複数あります。レイヤ ID で指定してください。")
    return matches[0] if matches else None


def resolve_layers(project, items):
    """Layers for a list of picks, without duplicates, in the order given.

    Each pick is matched in this order: a layer object, a layer ID, a layer
    name (exact, then case-insensitive; it must be unique), a group name (every
    layer inside the group, nested groups included). A pick that matches
    nothing raises ``ValueError``. An empty list raises ``ValueError`` too.
    """
    if items is None or isinstance(items, (str, QgsMapLayer)):
        items = [items] if items is not None else []
    items = list(items)
    if not items:
        raise ValueError("レイヤが 1 つも指定されていません。")
    found = {}
    for item in items:
        for layer in _resolve_one(project, item):
            found[layer.id()] = layer
    return list(found.values())


def _resolve_one(project, item):
    if isinstance(item, QgsMapLayer):
        return [item]
    text = str(item)
    layer = project.mapLayer(text) or _by_name(project, text)
    if layer is not None:
        return [layer]
    group = project.layerTreeRoot().findGroup(text)
    if group is None:
        raise KeyError(f"レイヤまたはグループ「{item}」が見つかりません。")
    inside = [node.layer() for node in group.findLayers() if node.layer()]
    if not inside:
        raise ValueError(f"グループ「{item}」にレイヤがありません。")
    return inside


def split_by_kind(layers, kind):
    """``(layers of that kind, number of the others)``."""
    wanted = [layer for layer in layers if kind_of(layer) == kind]
    return wanted, len(layers) - len(wanted)


def _groups(node):
    for child in node.children():
        if isinstance(child, QgsLayerTreeGroup):
            yield child
            yield from _groups(child)


def _holds(group, wanted):
    return any(node.layerId() in wanted for node in group.findLayers())


@contextmanager
def only_these_visible(project, layers):
    """Show exactly ``layers`` while the block runs, then restore every checkbox.

    A hidden group that holds a chosen layer is switched on, and the other
    layers are switched off. Layer and group boxes are set one by one (never
    recursively) and put back one by one, so the tree ends as it was.
    """
    root = project.layerTreeRoot()
    wanted = {layer.id() for layer in layers}
    nodes = list(root.findLayers())
    missing = wanted - {node.layerId() for node in nodes}
    if missing:
        raise ValueError("レイヤツリーにないレイヤは描画できません。")
    groups = list(_groups(root))
    saved = [(node, node.itemVisibilityChecked()) for node in nodes + groups]
    try:
        for group in groups:
            group.setItemVisibilityChecked(_holds(group, wanted))
        for node in nodes:
            node.setItemVisibilityChecked(node.layerId() in wanted)
        yield
    finally:
        for node, state in saved:
            node.setItemVisibilityChecked(state)


def without_guides(project, layers):
    """``layers``; for None (follow the canvas), the visible layers when a guide is drawn.

    A guide such as "Target range" is on screen only. A map that follows the
    canvas would draw it, so while one is shown the visible layers without it
    are fixed instead. None stays None otherwise.
    """
    if layers is not None:
        return layers
    nodes = project.layerTreeRoot().findLayers()
    if any(node.isVisible() and is_guide(node.layer()) for node in nodes):
        return visible_layers(project)
    return None


def visible_layers(project):
    """Layers drawn now (their own box and all their groups are on), top to bottom."""
    return [
        node.layer() for node in project.layerTreeRoot().findLayers()
        if node.isVisible() and node.layer() and not is_guide(node.layer())
    ]
