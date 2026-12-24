# -*- coding: utf-8 -*-
"""Layer tree layout of hypotheses: flat ``Trial_NN_<model name>`` groups.

Top-level order, top to bottom: trials (newest first), imported packages (GeoTrail),
``Basemap``, then the person's own layers, which are never moved.

Projects from older versions kept trials inside ``Model_<name>`` groups, or used
``試行_NN_<name>``. Those are still listed and can be removed, but nothing creates
them any more and nothing is removed automatically.
"""

import re
import unicodedata

from qgis.core import QgsLayerTreeGroup, QgsLayerTreeLayer, QgsProject

LEGACY_MODEL_PREFIX = "Model_"
SUMMARY_KEY = "geolroutemapper/summary"
IMPORT_KEY = "geolroutemapper/import"
BASEMAP_NAME = "Basemap"
BASEMAP_PREFIX = BASEMAP_NAME + "_"  # ``Basemap_<survey area>``: one basemap per area
RANK_TRIAL, RANK_IMPORT, RANK_BASEMAP, RANK_OTHER = range(4)
_TRIAL = re.compile(r"^(?:Trial|試行)_(\d+)_(.*)$")
_COMPOSITE = re.compile(r"^Composite_(\d+)$")


def _child_groups(node):
    return [child for child in node.children() if isinstance(child, QgsLayerTreeGroup)]


def _number(group):
    return int(_TRIAL.match(group.name()).group(1))


def is_trial(node):
    return isinstance(node, QgsLayerTreeGroup) and _TRIAL.match(node.name()) is not None


def is_composite(node):
    """True for a ``Composite_NN`` group (the layers of one stratigraphic composition)."""
    return isinstance(node, QgsLayerTreeGroup) and _COMPOSITE.match(node.name()) is not None


def list_composites(root):
    """Composition groups, oldest first."""
    found = [g for g in _child_groups(root) if is_composite(g)]
    return sorted(found, key=lambda g: int(_COMPOSITE.match(g.name()).group(1)))


def auto_model_name(mode, target_boundary=None):
    """Group name for a new trial: ``Planar``, or the target boundary in ASCII letters and digits."""
    if mode == "planar":
        return "Planar"
    cleaned = re.sub(r"[^0-9A-Za-z]+", "_", unicodedata.normalize("NFKC", target_boundary or "")).strip("_")
    return cleaned or ("Curved" if mode == "curved" else "Boundary")


def model_name_of(group):
    """The model name part of a trial group's name."""
    return _TRIAL.match(group.name()).group(2)


def list_trials(root):
    """Trial groups, oldest first (top level, plus those inside legacy ``Model_*``)."""
    trials = []
    for child in _child_groups(root):
        if child.name().startswith(LEGACY_MODEL_PREFIX):
            trials += [g for g in _child_groups(child) if is_trial(g)]
        elif is_trial(child):
            trials.append(child)
    return sorted(trials, key=_number)


def all_group_names(root):
    """Names of every top-level group and every trial group (for numbering)."""
    return [g.name() for g in _child_groups(root)] + [g.name() for g in list_trials(root)]


def _rank(node):
    """Where a top-level node belongs in the order (see the module docstring)."""
    if isinstance(node, QgsLayerTreeLayer) and _is_managed(node.layer()):
        return -1  # the panel's own layers stay on top: nothing is inserted above them
    if isinstance(node, QgsLayerTreeGroup):
        if is_trial(node) or is_composite(node) or node.name().startswith(LEGACY_MODEL_PREFIX):
            return RANK_TRIAL
        if node.customProperty(IMPORT_KEY):
            return RANK_IMPORT
        if node.name() == BASEMAP_NAME or node.name().startswith(BASEMAP_PREFIX):
            return RANK_BASEMAP
    return RANK_OTHER


def _is_managed(layer):
    from .map_layers import is_managed  # that module imports this one indirectly

    return is_managed(layer)


def insertion_index(root, rank):
    """Index for a new top-level group of ``rank``: above the first node of the same or a lower place."""
    for index, child in enumerate(root.children()):
        if _rank(child) >= rank:
            return index
    return len(root.children())


def add_trial_group(root, name):
    """A new top-level group at the very top (the newest trial is the first one)."""
    return root.insertGroup(insertion_index(root, RANK_TRIAL), name)


def add_composite_group(root, name):
    """A new ``Composite_NN`` group at the very top, level with the trials."""
    return root.insertGroup(insertion_index(root, RANK_TRIAL), name)


def add_import_group(root, name):
    """A new top-level group for imported data: below the trials, above ``Basemap``."""
    group = root.insertGroup(insertion_index(root, RANK_IMPORT), name)
    group.setCustomProperty(IMPORT_KEY, True)
    return group


def add_basemap_group(root, name=BASEMAP_NAME):
    """A basemap group (``Basemap`` or ``Basemap_<area>``): below trials and imports,
    above the person's own layers.

    Field readings drawn with strike and dip marks stay above it: the marks hide
    next to nothing, and contours drawn over them make them hard to read.
    """
    children = root.children()
    index = insertion_index(root, RANK_BASEMAP)
    while index < len(children) and _shows_marks(children[index]):
        index += 1
    return root.insertGroup(index, name)


def _shows_marks(node):
    from .outcrop_points import STYLE_PROPERTY  # that module imports this one

    layer = node.layer() if isinstance(node, QgsLayerTreeLayer) else None
    return bool(layer and layer.customProperty(STYLE_PROPERTY))


def collapse_other_trials(root, keep):
    """Fold every trial group but ``keep``, which stays open."""
    for group in list_trials(root):
        group.setExpanded(group is keep)
    keep.setExpanded(True)


def remove_trial(group, project=None):
    """Remove a trial group and its layers (and an emptied legacy ``Model_*`` group)."""
    proj = project or QgsProject.instance()
    parent = group.parent()
    layer_ids = [node.layerId() for node in group.findLayers()]
    parent.removeChildNode(group)
    proj.removeMapLayers(layer_ids)
    if parent.name().startswith(LEGACY_MODEL_PREFIX) and not parent.children():
        parent.parent().removeChildNode(parent)
